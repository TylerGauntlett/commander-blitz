"""Low-level mutations shared by the effect ops, combat and the turn machine.

Each function here does exactly one rules-relevant thing and fires the events
that go with it.  Nothing in this module makes decisions or asks questions --
that is the effect layer's job.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from . import sagas
from .battles import DEFENSE as BATTLE_DEFENSE
from .characteristics import (
    chars,
    damage_into_counters,
    damage_prevented_with_effects,
    damage_removes_counters,
    player_protected_from,
    prevented_damage,
    prevents_all_damage,
    protected_from,
)
from .characteristics import chars as _chars
from .enums import KEYWORD_COUNTERS, Keyword, Step, Zone
from .events import EventType
from .objects import MINUS_ONE, PLUS_ONE, SHIELD, STUN, GameObject
from .player_statics import (
    all_damage_withers,
    counter_placement_replacements,
    counters_prohibited,
    damage_cant_be_prevented,
    damage_cap,
    damage_causes_no_life_loss,
    life_gain_addend,
    life_gain_becomes_loss,
    life_gain_multiplier,
    life_loss_multiplier,
    mill_multiplier,
    player_cant_gain_life,
    player_counter_replacements,
    prevented_player_damage,
    printed_token_matches,
    replaced_damage,
    static_cast_locked_zones,
    static_control_claims,
    token_creation_replacements,
    untap_held,
)
from .state import new_object
from .structs import CONTROL_DURATIONS, DamageRedirect, DelayedTrigger, TempEffect
from .temp_effects import (
    combat_fogged,
    damage_redirect,
    end_source_bound,
    life_floor,
    preventing_permanent_shield,
    preventing_shield,
    timed_token_multipliers,
)
from .triggers import fire
from .zones import graveyard_hosts, move_object

if TYPE_CHECKING:  # pragma: no cover
    from .carddef import Ability
    from .state import GameState

# ----------------------------------------------------------------------
# cards
# ----------------------------------------------------------------------


def draw_cards(state: GameState, pid: int, count: int) -> list[int]:
    """Draw ``count`` cards.  An empty library sets the "will lose" flag (104.3c)."""
    player = state.players[pid]
    drawn: list[int] = []
    for _ in range(max(0, count)):
        if not player.library:
            player.attempted_draw_from_empty = True
            break
        oid = player.library[0]
        move_object(state, oid, Zone.HAND, to_player=pid, cause="draw")
        drawn.append(oid)
        # "…for each card you've drawn this turn." Counted here rather than off
        # the DRAW event, so that every draw counts however it was caused and a
        # card can never be drawn without the tally seeing it.
        nth = state.cards_drawn_this_turn.get(pid, 0) + 1
        state.cards_drawn_this_turn[pid] = nth
        # The tally is a static's input (`cards_drawn_this_turn`), and `chars`
        # caches per `char_version`. The move above bumped it before this
        # write, so an answer read in between would otherwise miss the draw.
        state.bump_chars()
        # ...and the same fact per card, for "cards in your hand drawn this
        # turn" (Sylvan Library). Written here for the tally's reason: every
        # draw passes through this function, so a card cannot be drawn without
        # being marked.
        obj = state.objects.get(oid)
        if obj is not None:
            obj.drawn_turn = state.turn
        # "…except the first one you draw in each of your draw steps." A card,
        # not an attempt: counted here, after the move, so a dredged draw (which
        # never reaches this function) leaves the next draw still the first.
        if state.step is Step.DRAW:
            state.cards_drawn_this_draw_step[pid] = (
                state.cards_drawn_this_draw_step.get(pid, 0) + 1
            )
        # "Whenever you draw your **second** card each turn." The ordinal of
        # *this* draw, put on the event so the answer is fixed where the ability
        # queues. The tally itself cannot be asked later: it keeps moving, and a
        # trigger's `condition` is re-evaluated on resolution (603.4), so the
        # same draw-two spell that queued the trigger has already carried the
        # tally past 2 by the time anything re-reads it.
        fire(state, EventType.DRAW, player=pid, source=oid, oid=oid, nth=nth)
    return drawn


def discard_cards(
    state: GameState,
    pid: int,
    oids: Sequence[int],
    *,
    caused_by: int | None = None,
    batch: int | None = None,
) -> list[int]:
    """Discard these cards, recording who *made* the player discard them.

    ``caused_by`` is the controller of the spell or ability that caused it, and
    ``None`` when nobody did: the cleanup-step discard (a turn-based action) and
    a discard paid as a cost are both nobody's doing. "When a spell or ability an
    opponent controls causes you to discard this card" (Orvar, the All-Form) is
    exactly that distinction, and the event carried only the player who
    discarded -- which cannot tell an opponent's Mind Rot from your own
    rummaging, your cleanup step, or a cost you paid with this very card.

    Not the trigger's `controller` clause, which `_actor` answers with the
    discarding player: written there, Orvar's line would read "an opponent
    discarded a card".

    ``batch`` is the `state.event_batch` of the one discard these cards are
    part of, which `replacements.discard` opens; ``None`` reads the current
    one. Every DISCARD this call fires carries it, so "whenever you discard
    **one or more** land cards" fires once for the lot (603.2c).
    """
    if batch is None:
        batch = state.event_batch
    out = []
    for oid in oids:
        obj = state.objects.get(oid)
        if obj is None or obj.zone is not Zone.HAND:
            continue
        move_object(state, oid, Zone.GRAVEYARD, to_player=pid, cause="discard")
        # Mayhem's "if you discarded it this turn" (702.187a): recorded on the
        # object that arrived, and only if a graveyard is where it arrived --
        # Rest in Peace's exile leaves nothing to cast. See `TurnLedger.discarded`.
        if obj.zone is Zone.GRAVEYARD:
            state.turn_ledger.discarded[oid] = pid
        fire(
            state,
            EventType.DISCARD,
            player=pid,
            source=oid,
            oid=oid,
            cause_controller=caused_by,
            batch=batch,
        )
        out.append(oid)
    return out


def mill_cards(state: GameState, pid: int, count: int) -> list[int]:
    """Put the top ``count`` cards of ``pid``'s library into their graveyard.

    The one choke point every mill goes through -- the `mill` op, the `mill`
    cost and dredge (702.52a) -- which is why `replace_mill` is applied here:
    Bruvac the Grandiloquent doubles the mills an *opponent's own* cards cause,
    and a doubling written into the op would only ever see this card's side.

    701.13a: milling N cards is one event, so the replacement multiplies the
    count once rather than recursing per card the way a draw doubler must.
    """
    # "If an opponent would **mill one or more cards**" -- a mill of nothing is
    # no event, so there is nothing to replace and no doubler applies.
    if count > 0:
        count *= mill_multiplier(state, pid)
    player = state.players[pid]
    out = []
    for _ in range(max(0, count)):
        if not player.library:
            break
        oid = player.library[0]
        move_object(state, oid, Zone.GRAVEYARD, to_player=pid, cause="mill")
        out.append(oid)
    if out:
        fire(state, EventType.MILL, player=pid, count=len(out))
    return out


def shuffle_library(state: GameState, pid: int) -> None:
    state.rng.shuffle(state.players[pid].library)


# ----------------------------------------------------------------------
# designations
# ----------------------------------------------------------------------


def give_emblem(state: GameState, def_id: str, index: int, pid: int) -> int:
    """Put ``emblems[index]`` of card ``def_id`` into ``pid``'s command zone (114).

    114.2: an emblem is created in the command zone by an effect, and the player
    who gets it **owns** it -- which is who "you" is on the emblem, and so the
    difference between Ob Nixilis Reignited's ultimate draining the opponent and
    draining its own controller.

    Placed directly rather than through `move_object`: an emblem comes from
    nowhere and does not *enter* the command zone from anywhere, so no zone
    change happens and nothing that listens for one should hear it. It is not a
    token (111.1) and not a card, so no state-based action removes it, and no
    effect in the DSL moves an object out of the command zone that is not a
    commander. It lasts the rest of the game.
    """
    obj = new_object(state, def_id, owner=pid, zone=Zone.COMMAND)
    obj.emblem = index
    state.players[pid].command.append(obj.oid)
    state.emit(EventType.EMBLEM_CREATED, player=pid, source=obj.oid, card=def_id, emblem=index)
    return obj.oid


def become_monarch(state: GameState, pid: int, source: int | None = None) -> bool:
    """Make a player the monarch (721.2), taking it off whoever held it (721.4).

    One assignment, because the designation is one field: giving it away removes
    it from the previous holder with nothing written to do so, which is what
    makes exclusivity a property of the representation rather than a rule every
    caller has to remember. That matters most for the card that hands it to an
    *opponent* on purpose -- Éomer's "target player becomes the monarch" -- where
    the giving-away is the whole of the drawback.

    Returns whether the designation actually moved, and **fires nothing when it
    did not**. Becoming the monarch while already the monarch is not an event:
    "until an opponent becomes the monarch" (Palace Jailer) is a question about
    the designation changing hands, and a re-designation that changed nothing
    would end that exile while the Jailer's controller still held the crown.

    Both routes in go through here -- this and the combat-damage transfer in
    :func:`damage_player` -- so the event and the state cannot disagree about who
    the monarch is.
    """
    if not state.is_alive(pid) or state.monarch == pid:
        return False
    previous = state.monarch
    state.monarch = pid
    # A static's "as long as you're the monarch" is a pipeline input, so the
    # characteristic cache goes with the crown, as it goes with a life total.
    state.bump_chars()
    fire(
        state,
        EventType.BECAME_MONARCH,
        player=pid,
        source=source,
        previous=previous,
    )
    return True


# ----------------------------------------------------------------------
# life and damage
# ----------------------------------------------------------------------


def life_locked(state: GameState, pid: int) -> bool:
    """Is ``pid``'s life total unable to change right now?  Usually false.

    "Until your next turn, your life total can't change" (Teferi's Protection).
    Read by the three places a life total moves -- `gain_life`, `lose_life` and
    the loss half of `damage_player` -- and by `costs.can_pay`, because 118.4
    makes paying life a loss of life and a loss that cannot happen is a cost
    that cannot be paid.

    Three readers and not one, because there is no single choke point: the
    engine subtracts life in `damage_player` directly rather than routing damage
    through `lose_life`, on purpose (only the loss is multiplied, never the
    damage). A lock installed in two of the three would be a life total that
    holds still until somebody attacks.
    """
    if not state.life_locks:
        return False
    return any(lock.player == pid for lock in state.life_locks)


def cast_locked_zones(state: GameState, pid: int) -> frozenset[str]:
    """The zones ``pid`` can't cast a spell out of right now.  Usually empty.

    "Until your next turn, your opponents can't cast spells from anywhere other
    than their hands" (Avatar's Wrath).  The union over every
    :class:`structs.CastLock` reaching this seat, because two locks are two
    effects and "can't" beats "can" (101.2): a zone one of them names stays
    shut however permissive the other is.

    Three readers, not one, for `life_locked`'s reason -- there is no single
    choke point for a cast.  `casting._cast_actions` builds the ordinary
    priority-window offers; `suspend.cast_for_free` and
    `replacements._offer_cast` each put a spell on the stack at *resolution*
    time without passing through it, which is how cascade, madness, suspend and
    rebound work.  A lock installed in the first alone would be a prohibition
    that cascade walks straight past -- and cascade casts from exile, which is
    precisely one of the zones this card shuts.

    `ops_stack.op_cast_copy` is the fourth road and is deliberately **not**
    gated: a copy created on the stack was never in a zone to be cast from
    (707.12), so there is no zone for this to compare against.

    Returns strings rather than `Zone` members because `Zone` is a `str` enum
    and the rows come from JSON: comparing `costs.zone_of(...)` against this set
    works either way, and the loader is the thing that validated the spelling.

    **And the static form.** Drannith Magistrate prints the same sentence with
    no clock -- "as long as it is on the battlefield" is what a static *is* --
    so its `cant_cast_spells_from_zones` static is unioned in here, from
    `player_statics.static_cast_locked_zones`. Here rather than at each road,
    so the three readers above cover it without a line of their own, and a
    Magistrate and a Wrath on one table are simply two locks in one union.
    """
    shut: set[str] = static_cast_locked_zones(state, pid)
    for lock in state.cast_locks:
        if pid in lock.affects:
            shut.update(lock.zones)
    return frozenset(shut)


def _move_life(state: GameState, pid: int, delta: int) -> None:
    """Change a life total, and invalidate the characteristics that read it.

    A life total is a pipeline *input* to the static `condition` language --
    Angel of Vitality's "+2/+2 as long as you have 25 or more life", Guul Draz
    Vampire's "as long as an opponent has 10 or less life" -- and `chars` caches
    per `char_version`. A life total that moved without a bump left the cached
    answer standing: an Angel read at 40 stayed a 4/4 at 10 until something
    unrelated (a zone change, a resolution) happened to invalidate the cache.

    The three writers of a life total in play -- `gain_life`, `lose_life` and
    the damage branch of `damage_player` -- all come through here, so a fourth
    has one obvious place to go.
    """
    if not delta:
        return
    state.players[pid].life += delta
    state.bump_chars()


def gain_life(state: GameState, pid: int, amount: int, source: int | None = None) -> int:
    """Put life on a player, applying any replacement of the gain.

    Returns **what was actually gained**, and `LIFE_GAINED` carries the same
    number: under Alhammarret's Archive a "gain 3" is a gain of 6, and a
    "whenever you gain life, put that many +1/+1 counters" trigger that read
    the unreplaced 3 would disagree with the life total it is reacting to.

    The one place a life total goes up -- `op_gain_life` and lifelink both
    arrive here -- so it is the one place the replacement is read.
    """
    if amount <= 0:
        return 0
    # "Your life total can't change" (118.5). Nothing gained, and **no event**:
    # `LIFE_GAINED` is what Marauding Blight-Priest and its kin trigger off, and
    # a gain that fired the event while moving no life would pay out for a gain
    # that did not happen.
    if life_locked(state, pid):
        return 0
    # "Your opponents can't gain life" (Erebos). The same refusal as the lock
    # and for the same reason no event fires: a life-gain trigger paying out
    # for a gain that was forbidden is the card's opponent getting the payoff
    # anyway. Asked before the multiplier, so an Archive cannot double a
    # forbidden gain into a permitted one -- "can't" wins (101.2).
    if player_cant_gain_life(state, pid):
        return 0
    # "That player loses that much life instead" (Plague Drone). Asked after
    # "can't": a gain that cannot happen is no event to replace (101.2). Asked
    # before the addend and multiplier: once applied the event is a loss, which
    # no gain replacement reaches, and the gaining player orders them that way
    # (616.1, see `life_gain_becomes_loss`). No `LIFE_GAINED`; the loss fires
    # `LIFE_LOST` through `lose_life`, its own replacements included.
    if life_gain_becomes_loss(state, pid):
        lose_life(state, pid, amount, source)
        return 0
    # "You gain twice that much life instead" (614.1a). After the lock for the
    # reason `lose_life` reads its multiplier after it: twice nothing is nothing.
    #
    # "...that much life plus 1 instead" (Angel of Vitality) is added **first**:
    # 616.1 gives the gaining player the order, (n+1)*2 is the larger gain and
    # the one they pick, and this funnel cannot ask (see `life_gain_addend`).
    # Below the `amount <= 0` return on purpose -- a gain of 0 is no life-gain
    # event, so there is nothing for the Angel to add 1 to (its ruling).
    amount = (amount + life_gain_addend(state, pid)) * life_gain_multiplier(state, pid)
    _move_life(state, pid, amount)
    fire(state, EventType.LIFE_GAINED, player=pid, source=source, amount=amount)
    return amount


def lose_life(
    state: GameState,
    pid: int,
    amount: int,
    source: int | None = None,
    *,
    batch: int | None = None,
) -> int:
    """Take life off a player, applying any replacement of the loss.

    Returns **what was actually lost**, not what was asked for, and the
    difference is load-bearing: "each opponent loses life equal to the number of
    Vampires you control. You gain life equal to the life lost this way"
    (Malakir Bloodwitch) reads this number back, so a doubled loss has to gain
    the doubled amount or the two halves of one sentence disagree.

    The multiplier applies to life paid as a *cost* too (`costs.pay_life`),
    which is right: 118.4 makes paying life a loss of life like any other, and
    Bloodletter of Aclazotz says "would lose life" without naming a source.

    ``batch`` is the simultaneous life-loss event this loss belongs to, put on
    `LIFE_LOST` for a ``batched`` `life_lost` trigger to group by: the effect
    op or cost payment taking it, `state.event_batch`, unless the caller says.
    """
    if amount <= 0:
        return 0
    # The lock is checked before the multiplier, not after: a doubled loss of
    # nothing is still nothing, and reading `life_loss_multiplier` first would
    # be a walk of the battlefield for an answer that cannot matter.
    if life_locked(state, pid):
        return 0
    amount *= life_loss_multiplier(state, pid)
    _move_life(state, pid, -amount)
    fire(
        state, EventType.LIFE_LOST, player=pid, source=source, amount=amount,
        batch=state.event_batch if batch is None else batch,
    )
    return amount


def damage_player(
    state: GameState,
    pid: int,
    amount: int,
    source_oid: int | None,
    *,
    is_combat: bool = False,
    batch: int | None = None,
    redirected: tuple[DamageRedirect, ...] = (),
) -> int:
    """Deal damage to a player, applying lifelink and commander damage tracking.

    ``batch`` is the simultaneous damage event this damage belongs to, put on
    the `LIFE_LOST` it causes for a ``batched`` `life_lost` trigger to group
    by and on the `DAMAGE_DEALT` for a `deals_damage` trigger to, and handed
    to `damage_permanent` when a redirect moves it. Combat
    damage passes the step's own (510.2); anything else is part of the effect
    op dealing it, `state.event_batch`.

    ``redirected`` is the redirects this damage has already been through, so
    none applies to it twice (614.5); only the redirect itself passes it.
    """
    if amount <= 0:
        return 0
    # "…all damage that would be dealt to you … is dealt to the chosen creature
    # instead" (Heroic Sacrifice, 614.9). **Before every prevention and
    # multiplier**, the 616.1 order this engine picks because it cannot ask:
    # the damage is replaced once, by whatever actually receives it, so the
    # chosen creature's shields and doublers apply and this seat's do not. The
    # source is unchanged (120.3), so lifelink, deathtouch, infect and wither
    # all read it in `damage_permanent`, and no life, poison or commander
    # damage reaches this player.
    if (redirect := damage_redirect(state, pid=pid, applied=redirected)) is not None:
        return damage_permanent(
            state, redirect.to, amount, source_oid,
            is_combat=is_combat, batch=batch, redirected=(*redirected, redirect),
        )
    # "Damage can't be prevented" (Everlasting Torment): every prevention below
    # is skipped -- the shield, protection, the dealer's shield, the fog, absorb
    # and the all-but cap. After the redirect, which is a replacement and not a
    # prevention (614.9), so it still moves the damage.
    preventable = not damage_cant_be_prevented(state)
    # "Prevent all damage that would be dealt to you this turn" (615.1). Checked
    # *first*, above everything, because prevented damage was never dealt: no
    # life lost, no poison counters, no lifelink for the attacker, no
    # commander-damage tally and no `DAMAGE_DEALT` for the turn ledger to count.
    # Every one of those is a separate way the shield would leak if this sat
    # further down, and the infect branch is the sharpest -- a shielded player
    # who still took the poison would lose to a fog.
    #
    # This is the point the gap record said did not exist: the function went
    # straight from the infect check to `life -= amount`, so there was nowhere in
    # the player-damage path for a prevention to be consulted at all. The
    # permanent path has had one since absorb (`damage_permanent`, twenty lines
    # down); this is its player-side counterpart.
    if preventable and (shield := preventing_shield(state, pid, is_combat=is_combat)) is not None:
        # `fire`, not `emit`: emit only writes the log, which is what both
        # existing DAMAGE_PREVENTED sites did and is why `damage_prevented`
        # could not be a trigger. Selfless Squire's second line reads `amount`
        # off this event, so a prevention nothing announces is a shield that
        # eats the damage and pays nothing back.
        #
        # `to="player"`, matching `DAMAGE_DEALT`'s key of the same name: the
        # event covers both shapes and the trigger has to tell them apart, or a
        # blocked creature's absorb would give the Squire counters too.
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=pid,
            source=source_oid,
            oid=None,
            amount=amount,
            to="player",
            reason="damage_shield",
            # "If damage is prevented **this way**" (615.5): which shield, so
            # the rider its spell installed (`DelayedTrigger.shield`) answers
            # this prevention and no other. Only a linked shield says.
            **({"shield": shield.link} if shield.link is not None else {}),
        )
        return 0
    # Protection over a seat (702.16d): "any damage that would be dealt to it is
    # prevented". Beside the shield rather than below it, because it prevents in
    # exactly the same way and for exactly the same reasons -- no life, no
    # poison, no lifelink, no commander tally -- and the infect branch two lines
    # down is again the sharpest: a protected player who still took the poison
    # would lose through Teferi's Protection.
    #
    # A separate branch and not a widening of `shielded`, because the two are
    # different questions: a shield stops *all* damage this turn whatever dealt
    # it, and protection is parameterised by the source. Only the second needs
    # `source_oid`.
    if preventable and player_protected_from(state, pid, source_oid):
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=pid,
            source=source_oid,
            oid=None,
            amount=amount,
            to="player",
            reason="protection",
        )
        return 0
    # "Until your next turn, prevent all damage target permanent would deal"
    # (Gideon of the Trials, Kiora, the Crashing Wave). A shield on the
    # *dealer*, so it is asked here as well as in `damage_permanent`: the
    # creature it was aimed at is exactly the one about to hit this player.
    if preventable and (
        dealer_shield := preventing_permanent_shield(
            state, source_oid, by=True, is_combat=is_combat
        )
    ) is not None:
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=pid,
            source=source_oid,
            oid=None,
            amount=amount,
            to="player",
            reason="permanent_shield",
            **({"shield": dealer_shield.link} if dealer_shield.link is not None else {}),
        )
        return 0
    # "Prevent all combat damage that would be dealt this turn by non-Spider
    # creatures" (Arachnogenesis): keyed to the dealer, beside its shield.
    if preventable and is_combat and combat_fogged(state, source_oid):
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=pid,
            source=source_oid,
            oid=None,
            amount=amount,
            to="player",
            reason="fog",
        )
        return 0
    # "If a creature would deal damage to you, prevent 1 of that damage"
    # (Orbs of Warding, Heart-Shaped Herb): absorb over a seat (615.1). The
    # player-side twin of `damage_permanent`'s absorb, and placed where that
    # one is -- after the all-or-nothing preventions, which have already taken
    # the whole event, and before the doubling, the order the protected player
    # would choose (616.1): prevent 1 of 3 then double is 4, double then
    # prevent is 5. What is prevented was never dealt, so nothing below sees it.
    if preventable and (
        absorbed := prevented_player_damage(state, pid, source_oid, is_combat=is_combat)
    ) > 0:
        blocked = min(absorbed, amount)
        amount -= blocked
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=pid,
            source=source_oid,
            oid=None,
            amount=blocked,
            to="player",
            reason="prevent_damage",
        )
        if amount <= 0:
            return 0
    # The player-side half of the doubling, placed for `damage_permanent`'s
    # stated reasons: after the two preventions, which were never dealt, and
    # before the infect branch, which changes where the number lands rather
    # than how big it is -- so a doubled infect hit is twice the poison.
    #
    # `target_pid` is the seat being hit, which is what `affects_player` reads:
    # "if a source you control would deal damage to **an opponent**" names a
    # player the way `affects` names a permanent, and without it the recipient
    # side of the static was all-or-nothing here.
    amount = replaced_damage(
        state, amount, source_oid, None, target_pid=pid, is_combat=is_combat
    )
    # "Prevent all but 1 of that damage" (Ajani Steadfast's emblem). **After**
    # the doubling, which is the order the protected player would pick (616.1):
    # a doubled hit capped at 1 is still 1, where capping first and doubling
    # after would let 2 through. The surplus was never dealt.
    if preventable:
        amount = _apply_damage_cap(state, amount, source_oid, None, pid)
    if amount <= 0:
        return 0
    # Infect (702.90c): damage to a *player* is poison counters instead of life
    # loss. Wither is deliberately not here -- 702.90b is about damage to
    # permanents only, so a wither creature that gets through hits for life in
    # the ordinary way, and that asymmetry is the whole difference between the
    # two keywords.
    poisons = source_oid is not None and _has(state, source_oid, Keyword.INFECT)
    if poisons:
        add_poison(state, pid, amount, source=source_oid)
    else:
        # "Damage causes loss of life", so a replacement of the *loss* reaches
        # damage too -- Bloodletter of Aclazotz prints that reminder precisely
        # because it is not obvious.
        #
        # **Only the life loss is multiplied, never the damage.** The damage
        # dealt is still `amount`, and everything below this branch reads that
        # unchanged: lifelink gains what was dealt (702.15b), `DAMAGE_DEALT`
        # carries what was dealt, and the commander-damage tally counts what was
        # dealt. This is the same separation the wither and infect rows make --
        # it is still damage, and only where the number lands changes -- and
        # getting it wrong would make a doubled hit from a lifelinking commander
        # gain double life and kill on half the commander damage.
        lost = (
            0
            if life_locked(state, pid) or damage_causes_no_life_loss(state, pid)
            else amount * life_loss_multiplier(state, pid)
        )
        # "Until end of turn, damage that would reduce your life total to less
        # than 1 reduces it to 1 instead." -- Angel's Grace. 614: a replacement
        # on the *loss*, applied after the multiplier for the reason the
        # multiplier sits where it does -- Furnace of Rath doubling a hit that is
        # then floored at 1 still leaves you at 1, and flooring first would let
        # the doubling take you below it.
        #
        # A **floor on the life total**, not a prevention: the damage was still
        # dealt, so `DAMAGE_DEALT` below is unchanged, lifelink still gains what
        # was dealt, and the commander-damage tally still counts it. That is the
        # whole difference from `prevent_damage`, which is a Fog and would leave
        # you at 40 rather than at 1.
        #
        # `LIFE_LOST` fires with the *floored* number, because that is what was
        # actually lost -- a Bloodthirsty Conqueror paying out for life that
        # never left is the same failure the life-lock branch above avoids.
        if lost > 0 and (floor := life_floor(state, pid)) is not None:
            lost = max(0, min(lost, state.players[pid].life - floor))
        _move_life(state, pid, -lost)
        # "Whenever an opponent loses life… (Damage causes loss of life.)"
        # Bloodthirsty Conqueror. Damage really is a loss of life, so it fires
        # the same event a `lose_life` does rather than a second one a card
        # would have to listen for separately.
        #
        # Inside the else on purpose: infect damage becomes poison counters and
        # no life is lost at all, so an infect hit must not fire this.
        # Not fired when the life total is locked: the damage was dealt and
        # `DAMAGE_DEALT` below still says so, but no life was lost, and
        # Bloodthirsty Conqueror paying out for a loss that did not happen is
        # the failure this branch exists to avoid. The lock stops the *change*,
        # not the damage -- protection is the effect that stops the damage, and
        # Teferi's Protection prints both sentences because they differ.
        if lost:
            fire(
                state, EventType.LIFE_LOST, player=pid, source=source_oid, amount=lost,
                batch=state.event_batch if batch is None else batch,
            )
    # Toxic N (702.164b, 120.3g): *combat* damage to a player from a creature
    # with toxic also gives that player N poison counters -- "in addition to the
    # damage's other results", so it sits after the branch above rather than in
    # it, and an infect creature with toxic gives both. N is the total of every
    # printed instance (702.164c), `CardDef.toxic`; the keyword is read on the
    # **derived** characteristics, so a Mite that has lost all abilities gives
    # none. After every prevention and on the dealt amount being positive: the
    # poison is a result of damage dealt, and damage never dealt has no results.
    if is_combat and source_oid is not None and _has(state, source_oid, Keyword.TOXIC):
        toxic = state.card_of(state.objects[source_oid]).toxic
        if toxic > 0:
            add_poison(state, pid, toxic, source=source_oid)
    src = state.objects.get(source_oid) if source_oid is not None else None
    fire(
        state,
        EventType.DAMAGE_DEALT,
        player=pid,
        source=source_oid,
        amount=amount,
        to="player",
        combat=is_combat,
        # The two keys `deals_damage_to_player` needs, and neither is a second
        # way of saying `player`. `player` on this event is *whom the damage
        # landed on*, which the trigger layer reads as the actor for every event
        # whose subject is a player -- so a trigger asking "damage **I** dealt"
        # would compare against the victim and mean the opposite of itself.
        # `controller` is the dealing permanent's, matching the key
        # COMBAT_DAMAGE_TO_PLAYER below has carried for the same reason, and
        # `defender` is what a `defending` clause compares against so
        # "…deals damage to **an opponent**" can be said in a pod, where the
        # difference between "an opponent" and "a player" is visible.
        #
        # Written on the player half only. `damage_permanent` fires its own
        # DAMAGE_DEALT with `to="permanent"`, and neither key means anything
        # there -- there is no defending player when a Shock hits a Bear.
        controller=None if src is None else src.controller,
        defender=pid,
        # The simultaneous damage event, as on the permanent half: what a
        # `deals_damage` trigger folds one dealer's recipients together by.
        batch=state.event_batch if batch is None else batch,
    )
    _apply_lifelink(state, source_oid, amount)

    # `src is not None` implies `source_oid is not None`, which the lookup above
    # is the only source of.
    if is_combat and src is not None:
        if src.is_commander:
            taken = state.players[pid].commander_damage_taken
            taken[src.controller] = taken.get(src.controller, 0) + amount
        fire(
            state,
            EventType.COMBAT_DAMAGE_TO_PLAYER,
            player=pid,
            source=source_oid,
            amount=amount,
            controller=src.controller,
            defender=pid,
        )
    return amount


def _apply_damage_cap(
    state: GameState,
    amount: int,
    source_oid: int | None,
    oid: int | None,
    pid: int,
) -> int:
    """Cap one damage event under every `prevent_all_but` static that reaches it.

    ``oid`` is the damaged permanent, or ``None`` for damage to the player
    ``pid``. Fires `DAMAGE_PREVENTED` for the surplus and returns what is left.
    """
    cap = damage_cap(state, oid, target_pid=None if oid is not None else pid)
    if cap is None or amount <= cap:
        return amount
    fire(
        state,
        EventType.DAMAGE_PREVENTED,
        player=pid,
        source=source_oid,
        oid=oid,
        amount=amount - cap,
        to="player" if oid is None else "permanent",
        reason="prevent_all_but",
    )
    return cap


def damage_permanent(
    state: GameState,
    oid: int,
    amount: int,
    source_oid: int | None,
    *,
    is_combat: bool = False,
    batch: int | None = None,
    redirected: tuple[DamageRedirect, ...] = (),
) -> int:
    """Mark damage on a permanent.  State-based actions destroy it later.

    ``batch`` is the simultaneous damage event this damage belongs to, put on
    `DAMAGE_DEALT` for a ``batched`` `dealt_damage` trigger to group by.
    Combat damage passes the step's own (510.2); anything else is part of the
    effect op or cost payment dealing it, `state.event_batch`.

    ``redirected`` is `damage_player`'s: the redirects already applied.
    """
    if amount <= 0:
        return 0
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return 0
    # "…all damage that would be dealt to … creatures you control is dealt to
    # the chosen creature instead" (Heroic Sacrifice). First, for the reason
    # given in `damage_player`: the new recipient's replacements apply, this
    # permanent's do not.
    if (redirect := damage_redirect(state, oid=oid, applied=redirected)) is not None:
        return damage_permanent(
            state, redirect.to, amount, source_oid,
            is_combat=is_combat, batch=batch, redirected=(*redirected, redirect),
        )
    # "Damage can't be prevented" (Everlasting Torment), as in `damage_player`:
    # every prevention below is skipped. The shield counter is not one of them
    # -- 122.1c makes it a replacement -- and still answers the damage.
    preventable = not damage_cant_be_prevented(state)
    # "If equipped creature would be dealt damage, prevent that damage and put
    # that many +1/+1 counters on it" (Panther Habit). One replacement (615):
    # the damage is never dealt -- no mark, no deathtouch, no lifelink, no
    # ledger, no `DAMAGE_DEALT` -- and the counters arrive inside the same
    # event, so a lethal hit leaves a bigger creature rather than a dead one
    # waiting on a trigger.
    #
    # **First of every prevention, and after the doubling**, both for 616.1:
    # the damaged permanent's controller orders the replacements, and the
    # loader allows only +1/+1 counters here, so the order that controller
    # would choose is always the one that turns the most damage into counters
    # -- this shield ahead of protection, a total shield, absorb, a shield
    # counter or a cap (each of which would leave fewer or none), and a
    # `replace_damage` doubling applied before it rather than after, with any
    # addend ahead of the doubling for the same reason.
    if preventable and (into := damage_into_counters(state, oid, is_combat=is_combat)) is not None:
        shield_source, kind = into
        amount = replaced_damage(
            state, amount, source_oid, oid, is_combat=is_combat, addends_first=True
        )
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=obj.controller,
            source=source_oid,
            oid=oid,
            amount=amount,
            to="permanent",
            reason="prevent_into_counters",
        )
        if amount > 0:
            add_counters(state, oid, kind, amount, source=shield_source.oid)
        return 0
    # Protection prevents the damage entirely -- so nothing is marked, no
    # deathtouch is recorded, and the source's lifelink gains nothing, which is
    # why this returns before all three rather than zeroing `amount` later.
    if preventable and protected_from(state, oid, source_oid):
        # `fire`, not `emit`, and `to="permanent"`: see the player-side site in
        # `damage_player`. This one has always been a log line with nothing
        # subscribed; putting it on the bus costs nothing and makes the two
        # halves of the event answerable by the same trigger name.
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=obj.controller,
            source=source_oid,
            oid=oid,
            amount=amount,
            to="permanent",
            reason="protection",
        )
        return 0
    # "Prevent **all** damage that would be dealt to..." (Rescue Retriever).
    # Beside protection above rather than beside absorb below, because it is the
    # same shape as protection -- it answers the whole event however big it is --
    # and only the *breadth* differs: protection also stops the creature being
    # blocked, enchanted and targeted, which this does not.
    #
    # Before absorb, so a shielded permanent never reports a partial prevention:
    # with both on one creature the total shield has already taken everything,
    # and absorb would otherwise fire a second DAMAGE_PREVENTED for damage that
    # no longer exists.
    if preventable and prevents_all_damage(state, oid, is_combat=is_combat):
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=obj.controller,
            source=source_oid,
            oid=oid,
            amount=amount,
            to="permanent",
            reason="prevent_all",
        )
        return 0
    # The one-shot counterpart of the total shield above: "prevent all damage
    # that would be dealt to him this turn" (Gideon Jura) on the recipient, and
    # "…target permanent would deal" (Gideon of the Trials) on the dealer. Both
    # answer the whole event however big it is, so they sit beside it.
    # Either shield may carry a "prevented this way" rider (615.5); a linked one
    # prevents first, the order the protected player would pick (616.1).
    shields = [
        shield
        for shield in (
            preventing_permanent_shield(state, oid, by=False, is_combat=is_combat),
            preventing_permanent_shield(state, source_oid, by=True, is_combat=is_combat),
        )
        if shield is not None
    ]
    if preventable and (shields or (is_combat and combat_fogged(state, source_oid))):
        link = next((shield.link for shield in shields if shield.link is not None), None)
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=obj.controller,
            source=source_oid,
            oid=oid,
            amount=amount,
            to="permanent",
            reason="permanent_shield",
            **({"shield": link} if link is not None else {}),
        )
        return 0
    # Absorb (702.63a): "prevent N of that damage", per source and per instance.
    # After protection, which prevents all of it, and before everything else --
    # what is prevented was never dealt, so nothing below should see it: no
    # deathtouch mark, no lifelink, no ledger entry, and a `DAMAGE_DEALT` event
    # carrying the reduced number rather than the printed one.
    if preventable and (shield := prevented_damage(state, oid, is_combat=is_combat)) > 0:
        blocked = min(shield, amount)
        amount -= blocked
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=obj.controller,
            source=source_oid,
            oid=oid,
            amount=blocked,
            to="permanent",
            reason="prevent_damage",
        )
        if amount <= 0:
            return 0
    # Shield counter (122.1c): "if it would be dealt damage ... remove a shield
    # counter from it instead". A **replacement, not a reduction** -- one counter
    # answers the whole event however big it is, so lethal damage to a shielded
    # creature costs exactly one counter and marks nothing. Written as an early
    # return for the same reason protection is: what was replaced was never
    # dealt, so no deathtouch mark, no lifelink, no damage ledger, no
    # `DAMAGE_DEALT`, and a `damaged_this_turn` that still reads no.
    #
    # After absorb, and that ordering is the one judgement call. Both are
    # replacement-ish shields over the same event and 616.1 would let the
    # affected player pick; checked this way round the counter is spent only on
    # damage that would otherwise land, so a 2-damage ping into "prevent the next
    # 3" leaves the shield counter on the permanent, which is what its controller
    # would have chosen. Before the planeswalker and wither branches, because
    # each of those is a *different place to put the damage* rather than a reason
    # it is not dealt -- a shielded planeswalker must not lose loyalty and a
    # shielded creature must not take -1/-1 counters from a withering source.
    if spend_shield_counter(state, oid, source=source_oid):
        fire(
            state,
            EventType.DAMAGE_PREVENTED,
            player=obj.controller,
            source=source_oid,
            oid=oid,
            amount=amount,
            to="permanent",
            reason="shield_counter",
        )
        return 0
    # "If damage would be dealt to Khârn the Betrayer, prevent that damage and
    # an opponent of your choice gains control of it." A total shield whose
    # additional effect "takes place immediately afterward" (615.5): the
    # prevention happens here, and the effects -- which may ask, and this
    # primitive cannot -- are armed to run off the stack at the next moment
    # the engine can suspend, as the `prevent_damage` ops' riders are. Run as
    # the static's controller *now* (the "you" of "of your choice"), with the
    # shielded permanent bound as `shielded` and the damage as `amount`.
    #
    # After every free shield, beside the Horde's and for its reason (616.1):
    # the effects cost the controller something, so every shield that costs
    # nothing applies first. Once per combat damage event (510.2), as the
    # Horde's counter is: two blockers are one event and one control change.
    # Under "damage can't be prevented" the additional effect still happens
    # (615.12) and the damage carries on below.
    if (rider := damage_prevented_with_effects(state, oid, is_combat=is_combat)) is not None:
        shield_source, static = rider
        armed = is_combat and batch is not None and _prevention_marked(
            state, oid, batch, PREVENT_WITH_EFFECTS
        )
        mark = {"batch": batch} if is_combat and batch is not None else {}
        if preventable:
            fire(
                state,
                EventType.DAMAGE_PREVENTED,
                player=obj.controller,
                source=source_oid,
                oid=oid,
                amount=amount,
                to="permanent",
                reason=PREVENT_WITH_EFFECTS,
                **mark,
            )
        else:
            state.emit(
                PREVENT_WITH_EFFECTS, player=obj.controller, source=source_oid,
                oid=oid, reason=PREVENT_WITH_EFFECTS, **mark,
            )
        if not armed:
            state.armed_delays.append(
                DelayedTrigger(
                    step="",
                    controller=shield_source.controller,
                    effects=tuple(static["effects"]),
                    bindings={"shielded": oid, "amount": amount},
                    source_oid=shield_source.oid,
                    description=str(static.get("text") or state.card_of(shield_source).name),
                    turn=state.turn,
                )
            )
        if preventable:
            return 0
    # "If this creature would be dealt damage, prevent that damage and remove
    # a +1/+1 counter from it" (Unbreathing Horde). One prevention (615), as
    # Panther Habit's is, with the counters going the other way and a fixed
    # number of them however big the hit. The damage is still prevented with
    # no counter left to remove; `remove_counters` simply takes none.
    #
    # **Last of the total shields**, the mirror of the Habit being first, for
    # 616.1: the damaged permanent's controller orders the replacements, and
    # the loader allows only +1/+1 counters here, so they always apply every
    # shield that costs nothing first -- protection, a total shield, a fog,
    # absorb, and a shield counter (whose loss shrinks nothing) -- and reach
    # this one only for damage that would otherwise land.
    #
    # **Once per event.** Combat damage is one simultaneous event (510.2), so
    # two blockers hitting the Horde cost it one counter, not two: a second
    # assignment in the same combat `batch` is prevented without paying again.
    #
    # Under "damage can't be prevented" 615.12 still applies it: it prevents
    # nothing, but its additional effect happens, so the counter comes off and
    # the damage carries on below.
    if (horde := damage_removes_counters(state, oid, is_combat=is_combat)) is not None:
        shield_source, kind, removed = horde
        paid = is_combat and batch is not None and _prevention_marked(
            state, oid, batch, PREVENT_REMOVE_COUNTERS
        )
        mark = {"batch": batch} if is_combat and batch is not None else {}
        if preventable:
            fire(
                state,
                EventType.DAMAGE_PREVENTED,
                player=obj.controller,
                source=source_oid,
                oid=oid,
                amount=amount,
                to="permanent",
                reason=PREVENT_REMOVE_COUNTERS,
                **mark,
            )
        else:
            # A log line, not a prevention: nothing was prevented, and a
            # `damage_prevented` trigger must not hear it. It is what a second
            # blow in the same combat event reads to know the counter is paid.
            state.emit(
                PREVENT_REMOVE_COUNTERS, player=obj.controller, source=source_oid,
                oid=oid, reason=PREVENT_REMOVE_COUNTERS, **mark,
            )
        if not paid:
            remove_counters(state, oid, kind, removed, by=shield_source.controller)
        if preventable:
            return 0
    # "If equipped creature would deal combat damage, it deals **double** that
    # damage instead" -- Inquisitor's Flail, Furnace of Rath, Fiery
    # Emancipation -- or "that much damage **plus 1**" (Thor, Asgard's
    # Avenger), which `replaced_damage` applies after every multiplier (616.1,
    # the order the damaged permanent's controller picks). A replacement, so
    # everything below reads the replaced number: deathtouch marks on it, lifelink gains it, the ledger records it,
    # `DAMAGE_DEALT` carries it, and a withering source puts that many -1/-1
    # counters on. A trigger that dealt the extra damage afterwards would be a
    # second event -- two DAMAGE_DEALTs, two lifelink gains, and a creature
    # dying to the first half before the second arrived.
    #
    # **After the preventions above and before the branches below**, and both
    # halves of that placement are deliberate. 616.1 lets the damaged object's
    # controller order a prevention against a doubling and this engine does not
    # ask; doubling last means a "prevent the next 3" answers 3 of the printed
    # damage rather than 3 of the doubled damage, which is the order its
    # controller would have chosen -- the same judgement the shield counter
    # makes twenty lines up. And it is before the planeswalker and wither
    # branches because each of those is a *different place to put the damage*
    # rather than a change to how much of it there is.
    amount = replaced_damage(state, amount, source_oid, oid, is_combat=is_combat)
    # "…or a planeswalker you control, prevent all but 1 of that damage." After
    # the doubling for the reason given in `damage_player`.
    if preventable:
        amount = _apply_damage_cap(state, amount, source_oid, oid, obj.controller)
    if amount <= 0:
        return 0
    # Wither and infect (702.90b/c): the damage is dealt "in the form of -1/-1
    # counters" instead of being marked. Not a `replacements` entry -- that
    # whitelist is about permanents *entering the battlefield* -- but a keyword
    # read at the one point every damage source already passes through, exactly
    # as deathtouch and lifelink are three lines below.
    #
    # It is still damage. Deathtouch still marks the victim, lifelink still
    # gains, the damage ledger still records who did it, and `DAMAGE_DEALT`
    # still fires with the same amount -- so enrage, Sengir and "damaged this
    # turn" all read a withering creature the way they read any other. Only
    # where the number lands changes.
    #
    # "All damage is dealt as though its source had wither" (Everlasting
    # Torment) reaches every source, a spell's and a departed one's included,
    # so it is asked here rather than granted as a keyword.
    withers = all_damage_withers(state) or (
        source_oid is not None
        and (_has(state, source_oid, Keyword.WITHER) or _has(state, source_oid, Keyword.INFECT))
    )
    # 306.8: damage dealt to a planeswalker removes that many loyalty counters.
    # Read here, beside wither, for the same reason wither is read here: this is
    # the one point every damage source already passes through, and marking
    # `obj.damage` on a planeswalker instead would be invisible -- nothing
    # compares a planeswalker's damage to anything, so it would take no damage
    # at all and never die.
    if "Planeswalker" in _chars(state, oid).types:
        remove_counters(state, oid, "loyalty", amount)
        if is_combat and source_oid is not None:
            # "Whenever that creature deals combat damage to a player **or
            # planeswalker** this turn, draw that many cards" -- Hunter's
            # Insight. Fired here, beside the loyalty removal, because this is
            # the one point every damage to a planeswalker passes through.
            #
            # After the counters come off, so a trigger that reads the board
            # sees the damage already done -- the ordering `chapters_reached`
            # keeps for the same reason.
            fire(
                state,
                EventType.COMBAT_DAMAGE_TO_PLANESWALKER,
                player=obj.controller,
                source=source_oid,
                # `planeswalker`, not `oid`. `_subject_oid` reads `oid` first
                # and would make the **walker** the trigger's subject, so
                # `source: "self"` would scope the ability to the permanent
                # being hit rather than to the creature connecting -- the exact
                # opposite of every card that prints this line. Left off, the
                # subject falls through to `event.source`, which is the dealer,
                # exactly as it does on the player half.
                planeswalker=oid,
                amount=amount,
                controller=(
                    src.controller
                    if (src := state.objects.get(source_oid)) is not None
                    else None
                ),
                defender=obj.controller,
            )
    # 310.6: damage dealt to a battle removes that many defense counters. The
    # planeswalker branch one line up with a different counter kind, and here
    # for the reason that one is here -- `obj.damage` on a battle would be
    # invisible, because nothing compares a battle's damage to anything.
    #
    # No per-connection event beside it. The planeswalker half has
    # `COMBAT_DAMAGE_TO_PLANESWALKER` because cards print "to a player or
    # planeswalker" one creature at a time; the printed battle line is "one or
    # more creatures you control deal combat damage to a player or battle",
    # which is a *batch* and is fired once, from `combat._fire_damage_batch`,
    # where the whole simultaneous event is knowable. A per-connection battle
    # event would have no card to serve and would be a second, wrong answer to
    # the same sentence.
    elif "Battle" in _chars(state, oid).types:
        remove_counters(state, oid, BATTLE_DEFENSE, amount)
    elif withers:
        add_counters(state, oid, MINUS_ONE, amount, source=source_oid)
    else:
        obj.damage += amount
    if source_oid is not None:
        # Recorded here rather than on the object: Sengir Vampire asks the
        # question about a creature that has already died, and anything stored
        # on the victim is wiped by `reset_permanent_state` on the way out.
        state.damage_ledger.setdefault(oid, set()).add(source_oid)
        # The same fact, ordered, for the UI's "Killed by X" caption. See
        # `GameState.last_damager` for why it is not folded into the ledger.
        state.last_damager[oid] = source_oid
    if source_oid is not None and _has(state, source_oid, Keyword.DEATHTOUCH):
        obj.deathtouched = True
    fire(
        state,
        EventType.DAMAGE_DEALT,
        player=obj.controller,
        source=source_oid,
        oid=oid,
        amount=amount,
        to="permanent",
        combat=is_combat,
        batch=state.event_batch if batch is None else batch,
    )
    _apply_lifelink(state, source_oid, amount)
    return amount


def _apply_lifelink(state: GameState, source_oid: int | None, amount: int) -> None:
    if source_oid is None or amount <= 0:
        return
    src = state.objects.get(source_oid)
    if src is None or not src.on_battlefield:
        return
    if _has(state, source_oid, Keyword.LIFELINK):
        gain_life(state, src.controller, amount, source=source_oid)


def _has(state: GameState, oid: int, keyword: Keyword) -> bool:
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    return keyword.value in chars(state, oid).keywords


# ----------------------------------------------------------------------
# permanents
# ----------------------------------------------------------------------


def tap_permanent(state: GameState, oid: int, *, attack_declaration: bool = False) -> bool:
    """Tap a permanent and fire TAPPED, or do nothing to one already tapped.

    ``attack_declaration`` is set by `combat` alone, for the tap rule 508.1f
    makes part of declaring an attacker, and every TAPPED event says which it
    was: "…becomes tapped, **if it isn't being declared as an attacker**"
    (Verity Circle) is a trigger that must tell that tap from every other.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield or obj.tapped:
        return False
    obj.tapped = True
    state.bump_chars()
    fire(
        state,
        EventType.TAPPED,
        player=obj.controller,
        source=oid,
        oid=oid,
        attack_declaration=attack_declaration,
    )
    return True


def untap_permanent(state: GameState, oid: int) -> bool:
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield or not obj.tapped:
        return False
    if not untap_or_stun(state, obj):
        return False
    state.bump_chars()
    fire(state, EventType.UNTAPPED, player=obj.controller, source=oid, oid=oid)
    return True


def untap_or_stun(state: GameState, obj: GameObject) -> bool:
    """Untap a tapped permanent, unless a stun counter replaces it (122.1d).

    "If a permanent with a stun counter on it would become untapped, instead
    remove a stun counter from it." One counter per untap, whatever is doing the
    untapping -- the untap step, an `untap` op, an {Q} cost -- which is why all
    three call this rather than writing ``tapped = False``. Returns whether the
    permanent became untapped; the caller says so, and a stunned one did not.
    """
    if obj.counter(STUN) > 0:
        remove_counters(state, obj.oid, STUN, 1)
        return False
    obj.tapped = False
    return True


def _replaced_counter_amount(
    state: GameState,
    oid: int,
    kind: str,
    amount: int,
    *,
    as_cost: bool = False,
    by: int | None = None,
) -> int:
    """How many counters are actually put on, after every replacement applies.

    "If one or more +1/+1 counters would be put on a creature you control,
    **that many plus one** +1/+1 counters are put on it instead" -- High Score.
    Hardened Scales prints the same sentence; Doubling Season and Corpsejack
    Menace print "twice that many".

    Two axes, and a card uses exactly one:

    - ``counter_addend`` -- "that many **plus one**". A flat number added to the
      batch, once, however many counters the batch holds. The whole reason this
      static could not be a counter-flavoured clone of `replace_token_creation`:
      every multiplier in that family is refused below 2 by the loader, and
      "plus one" is not a multiplier at any size.
    - ``counter_multiplier`` -- "**twice** that many".

    Three rules the loop is about, the same three `_token_creation_plan`
    answers:

    - **614.5, a replacement applies at most once to a given event.** One pass
      over a fixed list, each static seeing the amount as the ones before it
      left it -- so a Doubling Season does not double its own output.
    - **Several compound**, each applied once to the event as the last one
      modified it. Hardened Scales plus Doubling Season is the famous case, and
      it is *order-dependent*: (1+1)*2 = 4 but 1*2+1 = 3.
    - **616.1 gives the order to the affected player**, and this engine does
      not ask: it applies in `state.battlefield` order, which is arrival order.
      That divergence is invisible between two multipliers, and visible exactly
      when an addend and a multiplier are on the table together. Recorded in
      ``docs/rules-coverage.md`` with the rest of the narrow-replacement story.

    A batch is one event (614.1's "one or more … would be put"), so the addend
    is added once per *placement*, not once per counter -- which is what the
    printed "that many plus one" says.
    """
    statics = counter_placement_replacements(state, oid, kind, as_cost=as_cost, by=by)
    return _apply_counter_statics(statics, amount)


def _apply_counter_statics(statics, amount: int) -> int:
    """614.5: each static once, each seeing the amount the last one left."""
    for static in statics:
        multiplier = int(static.get("counter_multiplier") or 1)
        addend = int(static.get("counter_addend") or 0)
        amount = amount * multiplier + addend
    return amount


def _putter(state: GameState, source: int | None, fallback: int | None) -> int | None:
    """Who is putting the counters on (122.6a), for "if **you** would put".

    The controller of the spell or ability doing it -- ``source`` is the object
    every placement already names -- and, with no source, ``fallback``: the
    recipient's controller for a permanent, which is who puts the counters a
    permanent enters with, the lore counter a Saga ticks, and the loyalty a
    +N cost pays.
    """
    if source is not None and (src := state.objects.get(source)) is not None:
        return src.controller
    return fallback


def add_poison(
    state: GameState,
    pid: int,
    amount: int,
    *,
    source: int | None = None,
    by: int | None = None,
) -> int:
    """Give a player poison counters, after every counter replacement applies.

    The one funnel for poison -- the `add_poison` op and infect damage both
    come through -- so a replacement that reaches players (Innkeeper's
    Talent's "…on a permanent **or player**") applies once per placement and
    before POISON_ADDED reports the number that arrived.
    """
    if amount <= 0:
        return 0
    if by is None:
        by = _putter(state, source, None)
    amount = _apply_counter_statics(
        player_counter_replacements(state, pid, "poison", by=by), amount
    )
    state.players[pid].poison += amount
    # A poison count is an input to the static condition language (corrupted's
    # "as long as an opponent has three or more poison counters"), and `chars`
    # caches per `char_version` -- `_move_life`'s reason, for the other total.
    state.bump_chars()
    state.emit(
        EventType.POISON_ADDED,
        player=pid,
        source=source,
        amount=amount,
        total=state.players[pid].poison,
    )
    return amount


def add_energy(
    state: GameState,
    pid: int,
    amount: int,
    *,
    source: int | None = None,
    by: int | None = None,
) -> int:
    """Give a player energy counters, after every counter replacement applies.

    `add_poison`'s funnel for the other counter a player can have: the
    `add_energy` op and proliferate both come through, so Innkeeper's
    Talent's "…on a permanent **or player**" doubles energy exactly as it
    doubles poison (122.1: energy is a counter).
    """
    if amount <= 0:
        return 0
    if by is None:
        by = _putter(state, source, None)
    amount = _apply_counter_statics(
        player_counter_replacements(state, pid, "energy", by=by), amount
    )
    state.players[pid].energy += amount
    state.emit(
        EventType.ENERGY_ADDED,
        player=pid,
        source=source,
        amount=amount,
        total=state.players[pid].energy,
    )
    return amount


def add_player_counters(
    state: GameState,
    pid: int,
    kind: str,
    amount: int,
    *,
    source: int | None = None,
    by: int | None = None,
) -> int:
    """Put ``amount`` counters of ``kind`` on a player, through that kind's funnel.

    `remove_player_counters`' twin for an effect that names the kind only at
    resolution (proliferate's "each kind already there", a doubling's "each
    kind you have"): ``kind`` is one of `player.PLAYER_COUNTER_KINDS`, and the
    placement goes through `add_poison` or `add_energy`, so counter
    replacements that reach players apply. Keyed, not an if/else: a kind
    added to the list without a funnel raises here instead of arriving as
    another kind. Returns how many arrived.
    """
    funnel = {"poison": add_poison, "energy": add_energy}[kind]
    return funnel(state, pid, amount, source=source, by=by)


def pay_energy(state: GameState, pid: int, amount: int, *, source: int | None = None) -> None:
    """Spend ``amount`` of a player's energy, which `costs.can_pay` proved they have.

    A cost rather than a removal effect, so no counter replacement reads it --
    nothing modifies how many counters a payment takes off (122.8 is about
    putting counters, not paying them).
    """
    player = state.players[pid]
    player.energy -= amount
    state.emit(
        EventType.ENERGY_PAID, player=pid, source=source, amount=amount, total=player.energy
    )


def remove_player_counters(
    state: GameState, pid: int, kind: str, amount: int, *, source: int | None = None
) -> int:
    """Take up to ``amount`` counters of ``kind`` off a player, and return how many.

    The removal funnel for a player's counters, `remove_counters`' twin: an
    effect that takes them away (Final Act's "each opponent loses all
    counters") comes through here rather than writing the field. No counter
    replacement reads it -- 122.8 and every replacement the engine models are
    about counters being *put* -- and paying energy is a cost, which is
    `pay_energy`'s. ``kind`` is one of `player.PLAYER_COUNTER_KINDS`.

    Fires COUNTER_REMOVED with ``player`` set, ``counter``, the ``amount`` that
    came off and the ``total`` left; nothing fires when there was none.
    """
    player = state.players[pid]
    taken = min(max(amount, 0), getattr(player, kind))
    if taken <= 0:
        return 0
    setattr(player, kind, getattr(player, kind) - taken)
    # A poison count is a static-condition input (corrupted), cached per
    # `char_version` -- `add_poison`'s reason, on the way down.
    state.bump_chars()
    state.emit(
        EventType.COUNTER_REMOVED,
        player=pid,
        source=source,
        counter=kind,
        amount=taken,
        total=getattr(player, kind),
    )
    return taken


def add_counters(
    state: GameState,
    oid: int,
    kind: str,
    amount: int,
    source: int | None = None,
    *,
    as_cost: bool = False,
    by: int | None = None,
) -> int:
    """Put counters on a permanent, after every counter replacement applies.

    ``by`` is the player putting them, for "if **you** would put" (Innkeeper's
    Talent); omitted, it is the controller of ``source``, or with no source the
    permanent's own controller -- see `_putter`.

    ``as_cost`` marks a placement made while paying a cost (a planeswalker's
    +N loyalty ability, `costs.pay`). A cost is not an effect (118.1), so a
    replacement printed "if **an effect** would put" -- Doubling Season,
    ``effects_only`` -- leaves it alone, while "if counters **would be put**"
    and "if **you** would put" still apply.
    """
    obj = state.objects.get(oid)
    if obj is None or amount == 0:
        return 0
    if amount > 0:
        # Before the write and before the event, because this is a replacement
        # and not a second placement: `counter_placed` has to report the number
        # that really arrived, and a Saga chapter comparison below has to see
        # the same total the board does. Only on the way up -- "would be put on"
        # is nothing to do with counters coming off.
        if counters_prohibited(state, oid, kind):
            # "Can't have -1/-1 counters put on them" (Darksteel Angel): the
            # placement does not happen, so no replacement modifies it, no
            # `counter_placed` fires and nothing is written.
            return 0
        if by is None:
            by = _putter(state, source, obj.controller)
        amount = _replaced_counter_amount(
            state, oid, kind, amount, as_cost=as_cost, by=by
        )
    # Read before the write. A Saga's chapter ability triggers on the count
    # *becoming* its number (714.2c), so the comparison needs both sides and
    # this is the only moment both exist.
    before = obj.counter(kind)
    obj.add_counter(kind, amount)
    if amount > 0 and kind in KEYWORD_COUNTERS:
        # When, for a timestamped keyword removal to compare against (613.7):
        # a flying counter put on after "loses flying" gives flying back.
        obj.keyword_counter_at[kind] = state.alloc_timestamp()
    state.bump_chars()
    if amount > 0:
        fire(
            state,
            EventType.COUNTER_PLACED,
            player=obj.controller,
            source=source,
            oid=oid,
            counter=kind,
            amount=amount,
            # Who put them (122.6a), for "whenever **you** put one or more
            # +1/+1 counters on this creature" (Exemplar of Light). `player` is
            # the recipient's controller and answers a different question: an
            # opponent's spell putting a counter on my creature has `player`
            # me and `put_by` them.
            put_by=by,
            # The count of this kind just before the placement, for "when the
            # **tenth** +1/+1 counter is put on" (Shang-Chi and the Ten Rings):
            # an `nth` on `counter_placed` asks whether this placement carried
            # the count across N, the comparison 714.2c makes for chapters.
            before=before,
        )
        if kind == sagas.LORE:
            # Here rather than at each caller, because every way a lore counter
            # can arrive comes through this function -- the turn-based action,
            # `add_counters`, `move_counters` and `proliferate` -- and a Saga
            # whose chapter fired for only some of them would be wrong in
            # whichever direction nobody tested. Guarded on the kind first so
            # every other counter in the game pays one string comparison.
            #
            # After COUNTER_PLACED, so a trigger watching the counter and the
            # chapter it caused queue in that order.
            sagas.chapters_reached(state, oid, before, before + amount)
    return amount


def remove_counters(
    state: GameState, oid: int, kind: str, amount: int, *, by: int | None = None
) -> int:
    """Take up to ``amount`` counters of ``kind`` off a permanent, and return how many.

    The removal funnel for a permanent's counters -- an effect, a cost and
    vanishing's upkeep tick all come through here. Fires COUNTER_REMOVED with
    the ``amount`` that came off and the ``total`` of that kind left, through
    the trigger bus, so "when the last time counter is removed from it"
    (`last_counter_removed`) hears every road to zero; nothing fires when there
    was none to take.

    ``by`` is the player removing them, for "whenever **you** remove a time
    counter" (Watcher of Hours, `removed_by` on `counter_removed`): the
    controller of the removing effect, or suspend's suspending player;
    omitted, it is the object's own controller, which is who pays a cost.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return 0
    taken = obj.remove_counter(kind, amount)
    if taken:
        state.bump_chars()
        fire(
            state,
            EventType.COUNTER_REMOVED,
            player=obj.controller,
            source=oid,
            oid=oid,
            counter=kind,
            amount=taken,
            total=obj.counter(kind),
            removed_by=obj.controller if by is None else by,
        )
    return taken


PREVENT_REMOVE_COUNTERS = "prevent_remove_counters"
#: The `reason` of a Khârn-shaped total shield with a 615.5 rider.
PREVENT_WITH_EFFECTS = "prevent_with_effects"


def _prevention_marked(state: GameState, oid: int, batch: int, reason: str) -> bool:
    """Has this combat damage event already applied ``reason``'s shield to ``oid``?

    Unbreathing Horde's shield removes its counter, and Khârn's gives Khârn
    away, once per damage **event**, and combat damage is one (510.2) however
    many creatures deal it, while `damage_permanent` hears it one assignment
    at a time. So the second assignment looks back for the first one's mark --
    the `DAMAGE_PREVENTED` (or, under "damage can't be prevented", the log
    line) carrying this permanent, this `batch` and this reason -- and stops
    at the first event of an earlier batch, since batches only count up.
    """
    for event in reversed(state.events):
        data = event.data
        seen = data.get("batch")
        if seen is not None and seen < batch:
            return False
        if (
            seen == batch
            and data.get("oid") == oid
            and data.get("reason") == reason
        ):
            return True
    return False


def spend_shield_counter(state: GameState, oid: int, *, source: int | None = None) -> bool:
    """Try to spend one shield counter (122.1c).  True if one was there.

    The single consumer behind both halves of the shield counter, and the reason
    there is a function rather than two `if obj.counter(SHIELD)` lines: the two
    hook points are in different modules -- `zones.destroy` and
    `damage_permanent` above -- and the rule is that *one* counter is removed per
    event, whatever the event was and however large it was. Written twice, the
    two sites would drift on the one thing the card is bought for.

    It removes the counter and says so, and it does nothing else. What replaced
    what is the caller's sentence to say, because the two are not the same
    announcement -- prevented damage is a `DAMAGE_PREVENTED` the trigger bus
    already carries, and a replaced destruction is a log line beside
    `regenerated` and `totem_armor`.

    Note what it deliberately does **not** copy from regeneration (701.15a): the
    permanent is not tapped, it is not removed from combat, and its marked damage
    is not removed. A shield counter is not a regeneration shield, and a shielded
    creature that already has lethal damage marked on it therefore loses one
    counter per state-based-action check until it has none and dies -- which is
    the printed behaviour, and the reason the counter is worth spending *before*
    the damage is ever marked.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield or obj.counter(SHIELD) <= 0:
        return False
    remove_counters(state, oid, SHIELD, 1)
    # `emit`, not `fire`: a log line, in the same shape and for the same reason
    # as `regenerated` and `totem_armor` in `zones`. Nothing subscribes to a
    # replacement that stopped something happening, and inventing an `EventType`
    # for it would need narrating in the frontend to earn its keep.
    state.emit("shield_counter", player=obj.controller, source=source, oid=oid)
    return True


def _token_creation_plan(
    state: GameState, def_id: str, controller: int, count: int
) -> list[tuple[str, int, bool]] | None:
    """What this token creation actually creates, after the `replace_token_creation`
    statics that reach ``controller`` have had their say.

    Each entry is ``(token id, how many, substituted)``.  ``substituted`` is
    whether the entry is a *different* token from the one the creating effect
    asked for -- which is what decides whether that effect's ``overrides`` still
    describe it (see `create_token`).

    The static has three modes, and a card uses exactly one of them:

    - **``create_instead`` -- identity.**  Academy Manufactor ("if you would
      create a Clue, Food, or Treasure token, instead create one of each") and
      Divine Visitation ("if one or more creature tokens would be created under
      your control, that many 4/4 Angels are created instead") are two printed
      sentences and one mechanism: *each token that was about to be made becomes
      one of each id in ``create_instead``*.  Manufactor lists three ids, so one
      Treasure becomes a Clue, a Food and a Treasure; Divine Visitation lists
      one, so N Soldiers become N Angels and the count is preserved for free.
    - **``token_multiplier`` -- count.**  Doubling Season, Parallel Lives,
      Anointed Procession, Bard, King of Dale: "twice that many **of those
      tokens** are created instead".  The pending entry keeps its id -- and so
      its ``overrides``, which is what makes a doubled copy token two copies
      rather than a copy and a plain card -- and its count is multiplied.  The
      card names no token, so no id could be written in ``create_instead``, and
      listing one there would convert every other token into it.
    - **``and_create`` -- addition.**  Stridehangar Automaton: "those tokens
      **plus** an additional 1/1 colorless Thopter ... are created instead".
      The pending entries are all kept, and one of each id in ``and_create``
      joins them -- **once per creation**, not once per matching token, so a
      Treasure and three Treasures each bring one Thopter.  The added entry is
      part of the same event and not a trigger: it is ``substituted`` for
      `create_token`'s purposes (its rulings: the Thopter has none of the
      abilities the other tokens were created with, but is tapped, attacking
      and bound by "exile that token" exactly as they are), it fires in the
      same `token_created` batch, and the later replacements in the pass see
      it.

    A fourth mode, ``copy_instead`` (Esix, Fractal Bloom), is not read here:
    it asks a question, so the effect layer asks it before the call and
    `create_token` applies the answer to this plan's result, **after** every
    replacement below. 616.1 would let the controller order it; last is the
    order that copies every token the others made -- a doubler commutes with
    it, and an addition or a substitution applied first is turned into copies
    too rather than left beside them.

    **What this is not.** It is not rule 616 and it is not a general replacement
    system.  There is no event object, nothing else in the engine can be
    replaced, and nothing outside `create_token` consults these statics.
    ``docs/rules-coverage.md`` records the general system as engine work that
    has not been done.

    Three rules the shape of the loop is entirely about:

    - **614.5, a replacement applies at most once to a given event.**  One pass
      over a fixed list of statics, each one seeing the plan as the statics
      before it left it.  So a Divine Visitation does not re-apply to the Angels
      it just made -- which is not an optimisation, it is the difference between
      this card and an infinite loop -- two Academy Manufactors turn one
      Treasure into three of each rather than into nothing terminating, and a
      Parallel Lives doubles a creation once, not its own doubled output again.
    - **Several doublers compound.**  Each is a separate replacement of the one
      event, each applied once, each to the event as the last one modified it:
      one token under two doublers is 2 then 4, under three is 8.  The product
      is the same in whatever order they apply, which is why 616.1's "the
      affected player chooses the order" -- which this engine does not ask,
      applying in battlefield order instead -- is invisible between doublers,
      and between a doubler and an unfiltered substitution.  It is *not*
      invisible between a filtered doubler and a substitution that changes
      whether the filter matches (a Treasure-only doubler and a Manufactor); no
      printed doubler filters that way today, and the divergence is recorded in
      ``docs/rules-coverage.md``.
    - **An addition goes first.**  616.1 gives the token's controller the
      order, and between an addition and anything else that order shows: a
      Stridehangar applied before an Anointed Procession makes two Treasures
      and two Thopters, after it two Treasures and one Thopter (its printed
      ruling), and before a Divine Visitation its Thopter becomes an Angel too.
      This engine cannot ask from inside `create_token`, so every ``and_create``
      static is applied ahead of the rest, in battlefield order among
      themselves: the order the controller would pick, since the original
      tokens are kept either way and the added one is then itself subject to
      every later replacement, so it never leaves fewer tokens.  Two
      Stridehangars make two Thopters -- the second sees an artifact token in
      the event the first left.
    - **"Plus that many" is an addition counted per token.**  Chatterfang,
      Squirrel General's ``and_create_per_token`` adds each listed id once per
      matched token in the event, so three Treasures bring three Squirrels.
      It goes after the fixed additions and before everything else: a fixed
      addition first gives it one more token to count (a Stridehangar's
      Thopter brings a Squirrel too), and against a doubler the count is the
      same either way.  Its own Squirrels are not replaced again by it --
      614.5, the single pass -- so it terminates; a second Chatterfang sees
      the first one's Squirrels and adds that many more.
    - **A timed doubler is one more entry.**  "Until end of turn, … twice that
      many of those tokens are created instead" (Kaya, Geist Hunter) is a
      `structs.TokenMultiplier` a resolved ability left on the table, read by
      `temp_effects.timed_token_multipliers` in the static's shape and applied
      in the same pass -- with no source to stay on the battlefield, so it
      outlives the planeswalker that made it (611.2a).
    - **The replacement belongs to the *token's controller*.**  Every printed
      card says "under your control" or "you", so the list is gathered for
      ``controller`` -- the player the token arrives under -- rather than for
      whoever controls the effect that is creating it: a Bard doubles the Elk an
      opponent's Beast Within gives you, and not the token you give them.
      ``affects_player: "any"`` is Primal Vigor, whose sentence names nobody.

    ``None`` means nothing applied, which is every token creation in a game
    where none of these cards is on the battlefield: the caller then takes the
    original path unchanged, ``overrides`` and all.
    """
    if count <= 0:
        return None
    # The timed multipliers a resolved ability left (Kaya, Geist Hunter's -2)
    # after the statics: one more replacement each, in the same single pass.
    # Unfiltered multiplication commutes with everything in the list, so their
    # place in it is unobservable.
    replacements = token_creation_replacements(state, controller)
    statics = [
        # The additions first, the order the controller would pick (above).
        *(
            static
            for static in replacements
            if static.get("and_create") and not static.get("and_create_per_token")
        ),
        *(static for static in replacements if static.get("and_create_per_token")),
        *(static for static in replacements if not static.get("and_create")),
        *timed_token_multipliers(state, controller),
    ]
    if not statics:
        return None
    plan: list[tuple[str, int, bool]] = [(def_id, count, False)]
    replaced = False
    for static in statics:
        selector = static.get("affects_token") or {}
        if additions := static.get("and_create"):
            # "If one or more artifact tokens would be created": one match in
            # the event is enough, and the extra is made once for all of it --
            # or, "plus that many", once per matched token in the event as the
            # statics before this one left it.
            matched_count = sum(
                pending_count
                for pending_id, pending_count, _ in plan
                if pending_count > 0 and printed_token_matches(state, pending_id, selector)
            )
            if matched_count:
                each = matched_count if static.get("and_create_per_token") else 1
                plan = [*plan, *((str(extra), each, True) for extra in additions)]
                replaced = True
            continue
        substitutes = static.get("create_instead") or ()
        multiplier = int(static.get("token_multiplier") or 1)
        after: list[tuple[str, int, bool]] = []
        matched = False
        for pending_id, pending_count, substituted in plan:
            if not printed_token_matches(state, pending_id, selector):
                after.append((pending_id, pending_count, substituted))
                continue
            matched = True
            if substitutes:
                after.extend((str(sub), pending_count, True) for sub in substitutes)
            else:
                after.append((pending_id, pending_count * multiplier, substituted))
        if matched:
            plan = after
            replaced = True
    return plan if replaced else None


def token_plan(
    state: GameState,
    def_id: str,
    controller: int,
    count: int,
    copies: Sequence[tuple[str, Mapping[str, Any] | None]] = (),
) -> tuple[list[tuple[str, int, bool]], Mapping[str, Any] | None]:
    """What `create_token` will make: the plan, and the copied overrides.

    `_token_creation_plan` with the ``copy_instead`` answers applied on top,
    exactly as `create_token` applies them. Pure, so the effect layer can read
    the tokens about to be made and ask a question of each before the call
    (`effects.tokens.ask_token_enters_copies`).
    """
    plan = _token_creation_plan(state, def_id, controller, count)
    if plan is None:
        plan = [(def_id, count, False)]
    copy_overrides: Mapping[str, Any] | None = None
    for copied_id, copied_overrides in copies:
        total = sum(max(0, n) for _, n, _ in plan)
        if total <= 0:
            break
        plan = [(copied_id, total, True)]
        copy_overrides = copied_overrides
    return plan, copy_overrides


def create_token(
    state: GameState,
    def_id: str,
    controller: int,
    count: int = 1,
    *,
    tapped: bool = False,
    attacking: int | None = None,
    overrides: dict[str, Any] | None = None,
    source: int | None = None,
    enters_with: Mapping[str, int] | None = None,
    copies: Sequence[tuple[str, Mapping[str, Any] | None]] = (),
    embalmed: bool = False,
    enters_copies: Sequence[str | None] = (),
    copy_effect: Mapping[str, Any] | None = None,
) -> list[int]:
    """Put ``count`` copies of a token onto the battlefield under ``controller``.

    ``attacking`` is the player the token joins combat against.  A token put onto
    the battlefield attacking was **never declared** as an attacker, so it does
    not trigger anything that fires on attacking -- that is the actual rule, and
    it is also what stops a mobilize token making another mobilize token forever.

    ``overrides`` is embalm's "except it's a white Zombie Angel with no mana
    cost".  Set *before* the token enters, so its enters-trigger and every
    characteristic read afterwards see the token it actually is.

    What is created is not always what was asked for: `_token_creation_plan`
    gives the `replace_token_creation` statics their say first, and this is the
    one place in the engine that consults them, because it is the one place a
    token creation can still be intercepted.  Everything the *creating effect*
    said about the token still applies to whatever is created instead -- tapped,
    and attacking, which is the printed ruling -- but ``overrides`` do not
    survive a *substitution*: they describe the token that was replaced and
    never made, so a substituted entry drops them rather than painting somebody
    else's exception onto an Angel.  A *multiplied* entry keeps them, because
    "twice that many of those tokens" are still those tokens: a doubled embalm
    copy is two white Zombie copies.  An *added* token (``and_create``,
    Stridehangar's Thopter) is treated as a substitution: tapped and attacking
    like the rest, without their ``overrides``.

    ``source`` is the object whose effect is creating the tokens, and each one
    is recorded in its `created_tokens` -- "tokens created with this creature"
    (Faerie Artisans). A substituted token is recorded too: it is still the
    token that effect created.

    ``enters_with`` is "create an Incubator token **with N +1/+1 counters on
    it**" (incubate, 701.53a): counters each token is created with, handed to
    `move_object` so they are one placement with any other "enters with"
    (122.6) and every counter replacement that applies to the token as it
    arrives sees them -- the token is never on the battlefield without them.

    ``copies`` is the answer to a ``copy_instead`` static, asked by the effect
    layer before this call (`effects.tokens.ask_token_copies`): Esix, Fractal
    Bloom's "you may instead choose a creature ... and create that many tokens
    that are copies of that creature". Each entry is the chosen creature's
    copiable values -- its ``def_id`` and the ``copy_overrides`` its own
    creating effect set (707.2) -- and replaces the **whole** event as the
    other replacements left it: every token in the plan becomes one copy, the
    count kept. It goes after every other replacement (see
    `_token_creation_plan` on 616.1), which is the order that makes the most
    copies. A copy is a substitution for ``overrides``' purposes: the creating
    effect's exceptions described a token that was never made.

    ``embalmed`` is embalm's stamp (702.128a), set on every token that is not
    a substitution. ``enters_copies`` is the as-enters copy answer for each
    token in creation order (`GameObject.enters_copy_of`), asked by the effect
    layer a moment before this call over the same `token_plan`.

    ``copy_effect`` is the copy effect a copy of a permanent that was itself
    copying something inherits (`objects.CopiableValues.effect`, 707.2), set on
    every token that is not a substitution and applied as it arrives
    (`GameObject.enters_copy_effect`), with ``overrides`` live on top of it.
    """
    if count > 0:
        # The creation event, for "the first time you would create one or more
        # tokens" (`TurnLedger.token_creations`). Counted before anything is
        # replaced: the event is the one that *would* happen.
        ledger = state.turn_ledger.token_creations
        ledger[controller] = ledger.get(controller, 0) + 1
    plan, copy_overrides = token_plan(state, def_id, controller, count, copies)
    entering = list(enters_copies)
    # "Whenever you create **one or more** creature tokens" (Staff of the
    # Storyteller) fires once per creation, and every token this call makes --
    # doubled or substituted -- is that one creation (603.2c). Read once,
    # before any token moves, so nothing a token's arrival runs can split the
    # group. See `triggers.BATCHED_EVENTS`.
    batch = state.event_batch
    made: list[int] = []
    for token_id, token_count, substituted in plan:
        for _ in range(max(0, token_count)):
            obj = new_object(
                state,
                token_id,
                owner=controller,
                zone=Zone.EXILE,
                controller=controller,
                is_token=True,
            )
            if copy_overrides:
                obj.copy_overrides = dict(copy_overrides)
            elif overrides and not substituted:
                obj.copy_overrides = dict(overrides)
            # "Embalm" (702.128a): the token knows it was embalmed, for
            # Vizier of Many Faces' "except if this creature was embalmed".
            # A substituted token is not the one embalm made.
            obj.embalmed = embalmed and not substituted
            if copy_effect is not None and not substituted and not copy_overrides:
                obj.enters_copy_effect = dict(copy_effect)
            # And the as-enters copy its controller already chose for it
            # (`effects.tokens.ask_token_enters_copies`), one answer per token
            # in the order this loop makes them.
            if entering:
                obj.enters_copy_of = entering.pop(0)
            # Before the move, so the token's own enters-triggers already see
            # which object created it.
            creator = state.objects.get(source) if source is not None else None
            if creator is not None:
                creator.created_tokens.add(obj.oid)
            # The token is created "nowhere" and then enters the battlefield, so
            # ETB triggers and enters-tapped replacements run through the normal
            # path.
            state.players[controller].exile.append(obj.oid)
            move_object(
                state,
                obj.oid,
                Zone.BATTLEFIELD,
                tapped=tapped,
                cause="token",
                enters_with=enters_with,
            )
            if attacking is not None and state.combat is not None:
                state.combat.attackers[obj.oid] = attacking
            # `fire`, not `emit`: the event has always been recorded in the log
            # and nothing subscribed to it, so "whenever you create a token"
            # could not be said. Fired *after* the move, so the token is on the
            # battlefield by the time anything listening resolves.
            fire(
                state,
                EventType.TOKEN_CREATED,
                player=controller,
                source=obj.oid,
                card=token_id,
                batch=batch,
            )
            made.append(obj.oid)
    return made


def attach(state: GameState, aura_oid: int, target_oid: int) -> bool:
    aura = state.objects.get(aura_oid)
    target = state.objects.get(target_oid)
    if aura is None or target is None:
        return False
    if target.zone is Zone.GRAVEYARD:
        # "Enchant creature card in a graveyard" (Animate Dead): the one host
        # off the battlefield, and only for an Aura whose clause names it.
        # Protection is not asked below -- it is an ability of a permanent
        # (113.6) -- and the clause never offers the Aura itself.
        if target_oid not in graveyard_hosts(state, aura_oid, aura.controller):
            return False
    elif not target.on_battlefield:
        return False
    elif aura_oid == target_oid:
        # Rule 301.5c -- an Equipment can't equip itself. Unreachable until
        # reconfigure, which prints the first Equipment that is also a creature
        # and so the first one its own "target creature you control" can find.
        # The card says `exclude_self` and this is the backstop, because an
        # Equipment attached to itself is a permanent no rule can ever detach.
        return False
    # "Protection from Wizards" cannot be enchanted or equipped by one. The Aura
    # is left where it is; state-based actions bin an Aura attached to nothing.
    # Asked as an attachment, so "this effect doesn't remove this Aura" spares
    # the one Aura whose own static it is.
    elif protected_from(state, target_oid, aura_oid, attaching=True):
        return False
    if aura.attached_to == target_oid:
        # 701.3b: attaching to the object it is already attached to does
        # nothing -- no new timestamp, and no ATTACHED event for a
        # `becomes_attached` trigger to mistake for becoming attached. True,
        # because it is attached there: the refusals above are False.
        return True
    was = aura.attached_to
    aura.attached_to = target_oid
    aura.attached_timestamp = state.alloc_timestamp()
    # A fresh attachment supersedes the remembered one, so an Equipment moved to
    # a second creature cannot still answer for the first.
    aura.last_attached_to = None
    # An Aura is attached to exactly one thing (303.4), so moving one onto a
    # permanent takes it off whatever player it was on. Nothing prints that
    # today -- no card moves an Aura between a player and a permanent -- and it
    # is written anyway because the alternative is a permanent carrying two
    # hosts, where every reader would get a different answer.
    aura.attached_to_player = None
    state.bump_chars()
    if was is not None:
        # Moving it is becoming unattached from the first (701.3a's "attach
        # it to another"), heard before it is heard arriving.
        fire_unattached(state, aura_oid, was)
    fire(state, EventType.ATTACHED, player=aura.controller, source=aura_oid, oid=target_oid)
    return True


def fire_unattached(
    state: GameState, attachment_oid: int, host_oid: int, *, attachment_left: bool = False
) -> None:
    """Announce that ``attachment_oid`` stopped being attached to ``host_oid``.

    "Whenever this Equipment becomes unattached from a permanent, sacrifice
    that permanent" (Grafted Wargear). Every funnel that clears a permanent
    host calls this, after the field is cleared, so the event names the host
    it came off. ``attachment_left`` is the attachment itself leaving the
    battlefield, whose own trigger looks back (603.10a).
    """
    attachment = state.objects.get(attachment_oid)
    fire(
        state,
        EventType.UNATTACHED,
        player=attachment.controller if attachment is not None else None,
        source=attachment_oid,
        oid=host_oid,
        host=host_oid,
        attachment_left=attachment_left,
    )


def attach_to_player(state: GameState, aura_oid: int, player: int) -> bool:
    """ "Enchant opponent" -- attach an Aura to a **player** (303.4a, 702.5b).

    `attach` above with a seat where the permanent goes, and it is a separate
    function rather than a widened one for the reason `GameObject`'s two fields
    are separate: a player id and an oid are both `int`, so a single entry point
    taking either could not tell them apart, and the failure would be an Aura
    silently enchanting an unrelated permanent.

    Of the two restrictions `attach` enforces, one has no counterpart here:
    301.5c is about a permanent attaching to *itself*, which a seat cannot be.
    The other does. A player with protection can't be enchanted by an Aura with
    that quality (702.16c) -- "you have protection from enchantments" on
    Serra's Emissary -- so an Aura put onto a protected seat without being cast
    is refused, exactly as `attach` refuses a protected permanent. A cast one
    never gets this far: it targets the seat (303.4a) and the target check
    stops it first.

    Liveness is checked, unlike `attach`'s battlefield test, and it is the same
    check: a player who has lost the game is no more a legal host than a
    permanent in a graveyard, and `sba` bins the Aura either way.

    The ATTACHED event carries the seat in ``player_attached`` rather than in
    ``oid``: that key is an object id everywhere else in the log, and a seat
    number arriving in it would read as some unrelated permanent to anything
    that subscribes.
    """
    aura = state.objects.get(aura_oid)
    if aura is None or not aura.on_battlefield or not state.is_alive(player):
        return False
    if player_protected_from(state, player, aura_oid):
        return False
    if aura.attached_to_player == player:
        # 701.3b: attaching an Aura to the player it is already on does
        # nothing -- no ATTACHED event for a trigger to mistake for a move.
        return False
    was = aura.attached_to
    aura.attached_to_player = player
    aura.attached_to = None
    aura.last_attached_to = None
    state.bump_chars()
    if was is not None:
        fire_unattached(state, aura_oid, was)
    fire(
        state,
        EventType.ATTACHED,
        player=aura.controller,
        source=aura_oid,
        player_attached=player,
    )
    return True


def add_subtypes(
    state: GameState,
    oid: int,
    subtypes: Sequence[str],
    *,
    timed: bool = False,
    source: int | None = None,
    until_player: int | None = None,
    while_counter: str | None = None,
) -> tuple[str, ...]:
    """ "It becomes a Vampire in addition to its other types." Captivating Vampire.

    A one-shot with no duration, written onto the object.  The `add_subtype`
    *static* reads the same in English and is a different mechanism: a static
    applies continuously to whatever currently matches its filter and stops the
    moment its source leaves, while this stays on the one permanent it was
    pointed at until that permanent changes zones.

    ``timed`` is the same sentence with a clock on it: "**until end of turn**,
    Sarkhan becomes a Dragon in addition to its other types" (Sarkhan, Dragon
    Ascendant). The words go into a ``subtype`` `TempEffect` instead, which
    `clear_until_eot` sweeps at cleanup -- or, with ``until_player``, that
    seat's next untap step. Not `animate`, which would also set the base power
    and toughness, and not a granted static, which is an ability that a
    "loses all abilities" would strip where the printed effect survives.

    ``while_counter`` names a counter kind: "that land is an Island in addition
    to its other types **for as long as it has a flood counter on it**"
    (Xolatoyac, the Smiling Flood). The same ``subtype`` `TempEffect`, on
    `TempEffect.while_counter`'s clock: no cleanup or untap step ends it, nor
    ``source`` leaving, and `GameObject._last_counter_gone` drops it as the
    last counter of that kind goes. A permanent with no such counter gets
    nothing, because its duration is already over (611.2b) --
    `temp_effects.forbid_attack_while_counter`'s refusal, for the same words.

    "In addition to its other types" is the only reading offered, because it is
    what every printed line of this shape says.  Wholesale type *replacement* is
    what `animate` and the `set_types` static are for.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return ()
    if while_counter is not None:
        if obj.counter(while_counter) <= 0:
            return ()
        added = tuple(dict.fromkeys(subtypes))
        if not added:
            return ()
        obj.until_eot.append(
            TempEffect(
                kind="subtype",
                subtypes=added,
                source=source,
                timestamp=state.alloc_timestamp(),
                while_counter=while_counter,
            )
        )
        state.bump_chars()
        return added
    if timed:
        added = tuple(dict.fromkeys(subtypes))
        if not added:
            return ()
        obj.until_eot.append(
            TempEffect(
                kind="subtype",
                subtypes=added,
                source=source,
                timestamp=state.alloc_timestamp(),
                until_player=until_player,
            )
        )
        state.bump_chars()
        return added
    added = tuple(t for t in subtypes if t not in obj.added_subtypes)
    if not added:
        return ()
    obj.added_subtypes = obj.added_subtypes + added
    state.bump_chars()
    return added


def transform(state: GameState, oid: int, *, to_back: bool | None = None) -> bool:
    """ "Transform this creature." Rule 701.28.

    Turning the permanent over is one boolean, because ``GameState.card_of`` is
    a single choke point: every reader of a card's characteristics goes through
    it, so the layers, legality, combat and the serializer all see the other
    face at once and none of them needed changing.

    ``to_back`` forces a direction; the default is "turn it over", which is what
    every printed "transform this" says. A card with no back face does nothing
    rather than raising -- rule 701.28d, and it keeps a blanket "transform each
    creature" effect honest on a board of ordinary cards.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    if state.registry.get(obj.def_id).back_face is None:
        return False
    want = (not obj.transformed) if to_back is None else bool(to_back)
    if want == obj.transformed:
        return False
    obj.transformed = want
    state.bump_chars()
    fire(
        state,
        EventType.TRANSFORMED,
        player=obj.controller,
        source=oid,
        card=state.card_of(obj).id,
        face="back" if want else "front",
    )
    return True


def turn_face_up(state: GameState, oid: int, *, megamorph: bool = False) -> bool:
    """Turn a face-down permanent face up (708.8). Returns whether it turned.

    The one place a permanent turns face up, whoever asked: the special action
    (`Game._turn_face_up`, which pays the morph, disguise or mana cost first)
    and the `turn_face_up` op (708.8's "an effect turns it face up", no cost
    at all) both end here, so "when this is turned face up" hears either.

    ``megamorph`` puts the +1/+1 counter on, which only the special action
    passes and only when the card has megamorph: the counter comes with paying
    the megamorph cost (702.37b), so a megamorph creature an effect turns up
    gets none.

    A permanent already face up, or gone, does nothing. A face-down instant or
    sorcery card -- only manifest and cloak can put one there -- is revealed
    and stays face down, and nothing hears it turn, as the manifest and cloak
    rules say.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield or not obj.face_down:
        return False
    card = state.card_of(obj)
    if card.is_instant or card.is_sorcery:
        state.emit("reveal", player=obj.controller, source=oid, cards=[card.id])
        return False
    obj.face_down = False
    # The shell is gone, and the ward went with it: the card underneath is
    # face up now and has whatever abilities it prints.
    obj.cloaked = False
    obj.manifested = False
    obj.disguised = False
    obj.revealed_to.clear()
    state.bump_chars()
    if megamorph:
        add_counters(state, oid, PLUS_ONE, 1, source=oid)
    # `fire`, not `emit`: "When this creature is turned face up" and
    # "Whenever a permanent you control is turned face up" listen here.
    fire(
        state,
        EventType.TURNED_FACE_UP,
        player=obj.controller,
        source=oid,
        oid=oid,
        card=card.id,
    )
    return True


def change_control(
    state: GameState,
    oid: int,
    pid: int,
    source: int | None = None,
    duration: str = "permanent",
    clock: int | None = None,
    while_controller: int | None = None,
) -> bool:
    """ "Gain control of target creature." Rule 800.4a.

    ``clock`` is the seat whose turn ``"end_of_your_next_turn"`` counts --
    "until the end of **your** next turn", where "your" is the effect's
    controller -- and defaults to ``pid``, the player gaining control, which is
    the same seat on every printed card.  Ignored for the other durations.

    ``while_controller`` is the seat that must go on controlling ``source``
    for an ``"as_long_as_you_control_source"`` steal -- Yuffie, Materia
    Hunter's "…for as long as you control Yuffie" (611.2b) -- and is required
    by that duration and ignored by the others.  The entry is a
    `TempEffect.while_controller` like Thancred Waters' indestructible, and it
    ends the same way, in `temp_effects.end_source_bound`, whose handback for a
    control entry is this function pointed the other way.

    ``"while_source_on_battlefield"`` is Sower of Temptation's "…for as long
    as this creature remains on the battlefield" (611.2b): the same entry with
    `TempEffect.while_source_on_battlefield` in place of the seat, ended by
    ``source`` leaving the battlefield and by nothing else -- not by ``source``
    changing controller, which ends the other one.

    The object does not move: ``GameObject.controller`` is a field and
    ``state.battlefield`` is one shared list, so the whole change is that field
    plus the three things the rules hang off it.

    - **Rule 302.6.** It has not been under its new controller since their most
      recent turn began, so it is summoning sick.  ``entered_turn`` is what
      ``summoning_sick`` reads, so setting it to the current turn is both the
      record of when control changed and the sickness itself -- a stolen
      creature cannot attack or tap for its new controller this turn.
    - **Rule 506.4.** Changing control removes a permanent from combat.  Without
      this, a creature stolen mid-combat goes on dealing damage for the player
      who no longer controls it.
    - Every static filtered on ``controller`` now reads differently, so the
      characteristics cache has to be dropped.

    Zone destinations are unaffected on purpose: ``move_object`` sends a card to
    its **owner**, so a stolen creature that dies still goes to the graveyard of
    the player who brought it.

    ``duration`` is ``"permanent"`` (Captivating Vampire) or
    ``"until_end_of_turn"`` (Act of Treason).  The temporary form is this same
    call plus one ``TempEffect`` recording the seat it came from, and the
    handback in ``clear_until_eot`` is this same function pointed the other way
    -- which is the whole reason it is written as a re-entry rather than as an
    assignment to ``controller``.  All three rules above apply on the way *back*
    too, and none of them is symmetric with itself:

    - the permanent has not been under its original controller since **their**
      turn began either -- somebody else had it in between -- so ``entered_turn``
      is stamped with the handback rather than restored to what it was before
      the steal (302.6);
    - the handback is a second control change and removes it from combat
      (506.4).  Structural rather than observable: ``state.combat`` is ``None``
      by the cleanup step, so it is one branch inside a call being made anyway,
      and the alternative is a rule that holds only until somebody adds a phase;
    - and every ``controller``-filtered static reads differently a second time,
      so the characteristics cache is dropped in both directions.

    The tidy wrong version is to save the controller and ``entered_turn``
    together and put both back -- "as it was" -- which hands somebody a creature
    that is not newly under their control, and loses the cache drop outright.
    """

    if duration not in CONTROL_DURATIONS:  # pragma: no cover - loader guards
        raise ValueError(f"unknown control duration {duration!r}")
    source_bound = duration == "as_long_as_you_control_source"
    if source_bound and (source is None or while_controller is None):  # pragma: no cover
        raise ValueError("a source-bound control change needs its source and seat")
    while_present = duration == "while_source_on_battlefield"
    if while_present and source is None:  # pragma: no cover - the op passes it
        raise ValueError("a control change bound to its source needs the source")
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield or obj.controller == pid:
        # Including the no-op: "gain control of a permanent you control" changes
        # nothing, so there is nothing to hand back either.  Recording one would
        # invent a control change at cleanup that no card asked for.
        return False
    previous = obj.controller
    obj.controller = pid
    obj.entered_turn = state.turn
    # Echo's "if this came under your control since the beginning of your last
    # upkeep" (702.30a) is asked again of the new controller -- and of the old
    # one on a handback, for 302.6's reason above.
    obj.control_timestamp = state.alloc_timestamp()
    # "…for as long as you control <this>" (611.2b): whoever began it no
    # longer does, and a later handback does not begin it again.
    end_source_bound(state, oid)
    if state.combat is not None:
        state.combat.remove(oid)
    if duration in ("until_end_of_turn", "end_of_your_next_turn"):
        next_turn = duration == "end_of_your_next_turn"
        obj.until_eot.append(
            TempEffect(
                kind="control",
                source=source,
                previous_controller=previous,
                new_controller=pid,
                until_end_of_turn_of=(pid if clock is None else clock) if next_turn else None,
                since_turn=state.turn,
            )
        )
    elif source_bound or while_present:
        obj.until_eot.append(
            TempEffect(
                kind="control",
                source=source,
                previous_controller=previous,
                new_controller=pid,
                while_controller=while_controller if source_bound else None,
                while_source_on_battlefield=while_present,
            )
        )
    state.bump_chars()
    fire(
        state,
        EventType.CONTROL_CHANGED,
        player=pid,
        source=oid,
        card=obj.def_id,
        by=source,
        **{"from": previous, "to": pid},
    )
    return True


def _stats_changed(
    state: GameState,
    obj: GameObject,
    *,
    power: int | None = None,
    toughness: int | None = None,
    keyword: str | None = None,
) -> None:
    """Announce a change to what a permanent *is*, short of a counter or a move.

    ``pump``, ``animate`` and ``grant_keyword`` all mutate ``until_eot`` and call
    ``bump_chars()``, and all three used to do it in complete silence.  Nothing
    downstream could see them: a combat trick left no line in the play-by-play
    and the client had no event to animate, so "target creature gets +3/+3 until
    end of turn" happened entirely off screen and a creature simply survived
    damage that should have killed it.

    ``state.emit`` and not ``triggers.fire`` -- deliberately.  ``zones.py`` warns
    that keys added to a *fired* event's ``data`` become bindings a card's
    triggered ability can read, so firing this would quietly change what an
    ability matches against.  Nothing is meant to trigger off it; it exists to
    be watched.
    """
    data: dict[str, Any] = {"card": obj.def_id}
    if power is not None:
        data["power"] = power
    if toughness is not None:
        data["toughness"] = toughness
    if keyword is not None:
        data["keyword"] = keyword
    state.emit(
        EventType.STATS_CHANGED,
        player=obj.controller,
        source=obj.oid,
        **data,
    )


def pump(
    state: GameState,
    oid: int,
    power: int,
    toughness: int,
    source: int | None = None,
    *,
    until_player: int | None = None,
    while_controller: int | None = None,
) -> None:
    """ "Gets +3/+3 until end of turn" -- or, with ``until_player``, "gets -2/-1
    **until your next turn**" (Liliana, the Last Hope). See
    `TempEffect.until_player` for where the longer one wears off, and
    `TempEffect.while_controller` for "for as long as you control" ``source``."""

    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    obj.until_eot.append(
        TempEffect(
            kind="pump",
            power=power,
            toughness=toughness,
            source=source,
            until_player=until_player,
            while_controller=while_controller,
        )
    )
    state.bump_chars()
    _stats_changed(state, obj, power=power, toughness=toughness)


def set_base_toughness(
    state: GameState, oid: int, toughness: int, *, source: int | None = None
) -> None:
    """ "This creature's toughness becomes N", indefinitely (layer 7b, 613.4b).

    The toughness half of an exchange of a life total with a creature's
    toughness (Tree of Perdition, 701.12). A *setting* effect, not a pump: it
    goes on `GameObject.animations` with a timestamp, so it is read in the same
    timestamp-ordered 7b pass as an indefinite animation (the later one sets
    the base), and counters, anthems and pumps still layer on top of it. Power,
    types and colours are untouched -- what separates it from `animate`, which
    sets the whole body. It lasts as long as the permanent does; leaving the
    battlefield empties `animations`.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    obj.animations.append(
        TempEffect(
            kind="set_toughness",
            toughness=toughness,
            source=source,
            timestamp=state.alloc_timestamp(),
        )
    )
    state.bump_chars()
    _stats_changed(state, obj, toughness=toughness)


def add_colors(
    state: GameState, oid: int, colors: Sequence[str], *, source: int | None = None
) -> tuple[str, ...]:
    """ "It's black in addition to its other colors." Indefinitely, layer 5.

    The colour half of "it's a black Zombie in addition to its other colors and
    types" (Necromantic Selection, Grimoire of the Dead, Liliana, Death's
    Majesty); `add_subtypes` is the other half. An *adding* effect: the printed
    colours stay, and no type, subtype or size is touched -- what separates it
    from `animate`, which sets a base power and toughness on any creature
    animation.

    A ``color`` `TempEffect` on `GameObject.animations`, beside
    `set_base_toughness`'s, so `characteristics._compute` reads it in the same
    timestamp-ordered pass as the indefinite animations (613.7): an Oko's
    exact "becomes a green Elk" that began later replaces these colours, and
    one that began earlier is added to. It lasts as long as the permanent does;
    leaving the battlefield empties `animations` (400.7).
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return ()
    added = tuple(dict.fromkeys(colors))
    if not added:
        return ()
    obj.animations.append(
        TempEffect(kind="color", colors=added, source=source, timestamp=state.alloc_timestamp())
    )
    state.bump_chars()
    return added


def animate(
    state: GameState,
    oid: int,
    power: int,
    toughness: int,
    *,
    types: Sequence[str] = ("Creature",),
    subtypes: Sequence[str] = (),
    colors: Sequence[str] = (),
    keywords: Sequence[str] = (),
    your_turn_keywords: Sequence[str] = (),
    source: int | None = None,
    permanent: bool = False,
    exact: bool = False,
    until_player: int | None = None,
    keep_colors: bool = False,
    keep_pt: bool = False,
) -> None:
    """ "It becomes a 4/4 Elemental creature until end of turn. It's still a land."

    Stored as an until-end-of-turn effect like a pump, so the cleanup step
    already knows to remove it -- but unlike a pump it replaces the *base* power
    and toughness, which is what lets a +1/+1 counter and an anthem stack on top
    of an animated land the way they do on any other creature.

    Types and subtypes are added rather than replacing what is printed.  Every
    card that says this also says "it's still a land", so the additive reading is
    the ordinary case.

    ``permanent`` and ``exact`` are the other sentence: Oko, Thief of Crowns'
    "target artifact or creature ... becomes a green Elk creature with base
    power and toughness 3/3". No duration, so the entry goes on
    `GameObject.animations`, which cleanup does not sweep; and no "in addition
    to its other types", so the colours, card types and creature types named
    replace the permanent's own (`TempEffect.exact`). Its keywords, if any, are
    granted for as long as the permanent lasts. A your-turn-only keyword has no
    permanent form and is refused rather than silently timed.

    ``keep_colors`` and ``keep_pt`` are Vraska, Betrayal's Sting's "target
    creature becomes a Treasure artifact ... and loses all other card types":
    an exact type replacement that names no colour and no size, so both stay
    what they were (`TempEffect.keeps_colors`, `TempEffect.keeps_pt`).
    """

    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    if permanent and your_turn_keywords:
        raise ValueError("animate: your_turn_keywords has no permanent form")
    effect = TempEffect(
        kind="animate",
        power=power,
        toughness=toughness,
        types=tuple(types),
        subtypes=tuple(subtypes),
        colors=tuple(colors),
        source=source,
        exact=exact,
        timestamp=state.alloc_timestamp(),
        until_player=until_player,
        keeps_colors=keep_colors,
        keeps_pt=keep_pt,
    )
    if keep_pt:
        power = toughness = None  # nothing to announce: the size did not change
    if permanent:
        obj.animations.append(effect)
        for word in keywords:
            obj.granted_keywords.add(word)
            obj.granted_keyword_at[word] = effect.timestamp
        state.bump_chars()
        _stats_changed(state, obj, power=power, toughness=toughness)
        return
    obj.until_eot.append(effect)
    # Keywords the animated body carries. `your_turn_keywords` is the quoted
    # half of the Restless cycle -- "with \"During your turn, this creature has
    # first strike\"" -- and it has to ride the animation rather than be a
    # separate ability on the card: a static written beside the animation would
    # have no printed line of its own to claim, which is the residual gate's
    # objection and the reason Raging Ravine still fails.
    for word in keywords:
        obj.until_eot.append(
            TempEffect(kind="keyword", keyword=word, source=source, timestamp=effect.timestamp, until_player=until_player)
        )
    for word in your_turn_keywords:
        obj.until_eot.append(
            TempEffect(
                kind="keyword",
                keyword=word,
                source=source,
                only_your_turn=True,
                timestamp=effect.timestamp,
                until_player=until_player,
            )
        )
    state.bump_chars()
    _stats_changed(state, obj, power=power, toughness=toughness)


def grant_keyword(
    state: GameState,
    oid: int,
    keyword: str,
    source: int | None = None,
    *,
    permanent: bool = False,
    until_player: int | None = None,
    while_controller: int | None = None,
) -> None:
    """Give a permanent a keyword, until end of turn or for as long as it lasts.

    ``while_controller`` is the third length: "…gains indestructible **for as
    long as you control** Thancred Waters" -- the entry rides `until_eot` with
    no clock and ends when ``source`` leaves or changes hands
    (`TempEffect.while_controller`).

    ``permanent`` is riot's "or with **haste**", and the distinction is not
    cosmetic: an until-end-of-turn haste on a creature that entered this turn
    does the same thing today and nothing ever after, so a riot creature that
    took haste would be indistinguishable from one that took the counter by the
    following turn. The two durations are stored in different places because
    only one of them is swept by `clear_until_eot`.
    """

    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    if permanent:
        obj.granted_keywords.add(keyword)
        # When, for a later "loses all abilities" to compare against (613.7).
        obj.granted_keyword_at[keyword] = state.alloc_timestamp()
    else:
        obj.until_eot.append(
            TempEffect(
                kind="keyword",
                keyword=keyword,
                source=source,
                timestamp=state.alloc_timestamp(),
                until_player=until_player,
                while_controller=while_controller,
            )
        )
    state.bump_chars()
    _stats_changed(state, obj, keyword=keyword)


def lose_all_abilities_timed(
    state: GameState,
    oid: int,
    *,
    cutoff: int,
    source: int | None = None,
    until_player: int | None = None,
    while_source_on_battlefield: bool = False,
) -> None:
    """ "Target creature **loses all abilities** … until end of turn" (Warkite
    Marauder), as a `TempEffect(kind="lose_all_abilities")` on the permanent.

    The timed twin of the `lose_all_abilities` op's permanent flag, and it has
    to be **non-destructive** where that one is not: the permanent op deletes
    the grants older than itself (`_drop_earlier_grants`) because they are gone
    for good, but a grant for as long as the permanent lasts -- riot's haste, a
    one-shot `grant_ability` -- has to come back when this wears off. So
    nothing is removed here; ``timestamp`` records the cutoff and `chars`,
    `abilities_of` and `protection_from` ignore every ability grant older than
    it while the entry stands (613.7). A grant made later survives, and one
    made earlier in the same resolution does too (``cutoff`` is the
    resolution's `EffectContext.began_at`, as for the permanent op).

    It rides `until_eot`, so cleanup -- or, with ``until_player``, that seat's
    next untap step -- ends it, and a zone change (400.7) drops it with the
    old object. It is not itself an ability, so a second loss does not end it.
    With ``while_source_on_battlefield`` no clock ends it: ``source`` leaving
    the battlefield does (`TempEffect.while_source_on_battlefield`).
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    obj.until_eot.append(
        TempEffect(
            kind="lose_all_abilities",
            source=source,
            timestamp=cutoff,
            until_player=until_player,
            while_source_on_battlefield=while_source_on_battlefield,
        )
    )
    state.bump_chars()


def forbid_keyword(
    state: GameState,
    oid: int,
    keyword: str,
    source: int | None = None,
) -> None:
    """ "…**lose** hexproof and shroud **and can't have** hexproof or shroud",
    until end of turn. Arcane Lighthouse.

    A ``lose_keyword`` `TempEffect` on the permanent itself, which is 611.2c:
    an effect from a resolved ability that changes characteristics reaches only
    the objects it found as it resolved, so a creature that arrives, or comes
    under an opponent's control, later in the turn keeps its hexproof. The
    entry rides `until_eot`, so cleanup ends it and a zone change (400.7) drops
    it with the old object.

    It is not an ability, so a "loses all abilities" does not take it away, and
    `chars` reads it in the last keyword step: "can't have" outranks every
    grant whatever its timestamp, the same prohibition the `lose_keyword`
    static is.
    """

    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    obj.until_eot.append(
        TempEffect(
            kind="lose_keyword",
            keyword=keyword,
            source=source,
            timestamp=state.alloc_timestamp(),
        )
    )
    # No `_stats_changed`: its ``keyword`` is narrated as "gains", the
    # opposite of what happened.
    state.bump_chars()


def remove_keyword_timed(
    state: GameState,
    oid: int,
    keyword: str,
    source: int | None = None,
) -> None:
    """ "Nonland permanents your opponents control **lose indestructible** until
    end of turn." Exterminatus.

    A plain layer-6 removal with no "can't have": a
    ``lose_keyword_timestamped`` `TempEffect` on the permanent, stamped now.
    `chars` orders it among the keyword grants by timestamp (613.7), the way it
    orders the `lose_keyword_timestamped` static: the printed keyword goes and
    so does every grant older than the entry, while a grant made afterwards --
    a Jump, an anthem that arrives later, a keyword counter put on later --
    gives the keyword back.

    611.2c: only the permanent found as the effect resolved is affected. The
    entry rides `until_eot`, so cleanup ends it and a zone change (400.7)
    drops it with the old object. The prohibition is `forbid_keyword`.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    obj.until_eot.append(
        TempEffect(
            kind="lose_keyword_timestamped",
            keyword=keyword,
            source=source,
            timestamp=state.alloc_timestamp(),
        )
    )
    # No `_stats_changed`, for `forbid_keyword`'s reason.
    state.bump_chars()


def grant_ability(
    state: GameState,
    oid: int,
    ability_index: int,
    source: int,
    *,
    permanent: bool = False,
) -> None:
    """Hand one of ``source``'s grantable abilities to ``oid``.

    Stored as a pointer -- source oid plus index -- rather than a copy of the
    ability, so there is exactly one definition of what was granted and it stays
    the card file's.

    ``permanent`` is the distinction `grant_keyword` already draws, and it
    matters here for the same reason: Clavileño's "It gains 'when this creature
    dies, …'" prints no duration, and a grant swept at cleanup would be a
    strictly weaker card that looks identical on the turn it was made. The two
    durations live in different lists because only one of them is swept.

    A card **in a graveyard** takes a grant too: "each artifact creature card in
    your graveyard gains unearth {3} until end of turn" (Ghost Ark). The record
    sits on the card the same way, `clear_until_eot` sweeps graveyards beside
    the battlefield, and the card leaving the graveyard ends it (400.7,
    `reset_permanent_state`), so only the cards there as the grant resolved ever
    have it (611.2c).
    """

    obj = state.objects.get(oid)
    if obj is None or not (obj.on_battlefield or obj.zone is Zone.GRAVEYARD):
        return
    effect = TempEffect(
        kind="ability",
        ability_index=ability_index,
        source=source,
        timestamp=state.alloc_timestamp(),
    )
    if permanent:
        obj.granted_abilities_permanent.append(effect)
    else:
        obj.until_eot.append(effect)
    state.bump_chars()


def gain_activated_abilities(
    state: GameState, oid: int, card_oid: int, abilities: Sequence[Ability]
) -> None:
    """Lend ``oid`` every one of ``abilities`` -- ``card_oid``'s -- until end of turn.

    Havengul Lich: "…this creature gains all activated abilities of that card
    until end of turn." A layer-6 ability-adding effect (613.1f) on
    `until_eot`, so cleanup ends it and leaving the battlefield takes it
    (400.7). The abilities are the caller's snapshot of the card, not a pointer
    to it: once gained they are the permanent's own (113.6, 602.1) and stay so
    whatever becomes of the card. Nothing to lend lends nothing.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield or not abilities:
        return
    obj.until_eot.append(
        TempEffect(
            kind="borrowed_abilities",
            source=card_oid,
            abilities=tuple(abilities),
            timestamp=state.alloc_timestamp(),
        )
    )
    state.bump_chars()


def merge_permanents(state: GameState, host_oid: int, card_oid: int, *, on_top: bool) -> None:
    """Mutate: put one card over or under a permanent, making them one.

    702.140b -- "they mutate into the creature on top plus all abilities from
    under it" -- is implemented as a **synthesised `CardDef`** written onto the
    host, because `card_of` is the single place derived card identity is
    decided. Building the union once here means legality, triggers, `chars`, the
    stack's ability lookup and the serializer all see one ability list with one
    set of indices, and not one of them needed changing.

    It composes: mutating onto an already-mutated pile reads `card_of(host)`,
    which is the previous union, so a third card adds to it rather than
    replacing it.

    Nothing else about the permanent moves. Counters, damage, auras, tapped
    status and summoning sickness all stay, which is 702.140c and is also simply
    what happens when the object is never touched.

    The merged card goes to `Zone.BATTLEFIELD` and into **no zone list** -- the
    same place a card on the stack lives -- so nothing that walks the
    battlefield sees it twice.
    """

    host = state.objects.get(host_oid)
    newcomer = state.objects.get(card_oid)
    if host is None or newcomer is None:
        return
    arriving = state.card_of(newcomer)
    standing = state.card_of(host)
    top, under = (arriving, standing) if on_top else (standing, arriving)
    # Renumbered, not merely concatenated. `Ability.index` is a *position* in
    # the list `abilities_of` returns -- `Action.ability_index`,
    # `StackItem.ability_index` and `TriggerInstance.ability_index` all address
    # an ability by it, and resolution reads it back against that list. Both
    # halves of a merge start numbering at 0, so an ability from underneath
    # kept its old number and resolution looked up whatever the *top* card has
    # at that position: a trigger that fires and quietly does something else,
    # or nothing. The same promise `abilities_of` keeps when it appends a
    # granted ability.
    merged = tuple(top.abilities) + tuple(under.abilities)
    host.merged_card = dataclasses.replace(
        top,
        abilities=tuple(
            ability if ability.index == i else dataclasses.replace(ability, index=i)
            for i, ability in enumerate(merged)
        ),
    )
    host.merged_under = (*host.merged_under, card_oid)
    newcomer.zone = Zone.BATTLEFIELD
    newcomer.merged_into = host_oid
    newcomer.stack_id = None
    state.bump_chars()
    # `fire`, not `emit`: the moment has been in the log since mutation
    # existed, but `emit` only writes the log -- "the caller is responsible for
    # handing the event to the trigger bus" -- so "whenever this creature
    # mutates" had nothing to hear. After `merged_card` is assigned, which is
    # what puts the newcomer's own trigger on the permanent in time to hear it.
    fire(
        state,
        EventType.MUTATED,
        player=host.controller,
        source=host_oid,
        oid=host_oid,
        card=host.merged_card.id,
    )


def lock_abilities(
    state: GameState,
    oid: int,
    source: int | None = None,
    *,
    until_player: int | None = None,
) -> None:
    """ "Its activated abilities can't be activated this turn."

    Recorded as an until-end-of-turn effect like a pump, so the cleanup step
    already knows to remove it and no new lifetime has to be tracked -- and with
    ``until_player``, Dovin Baan's "…until your next turn", on the pump's longer
    clock for the same reason.
    """

    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return
    obj.until_eot.append(TempEffect(kind="lock_abilities", source=source, until_player=until_player))


def clear_until_eot(state: GameState) -> None:
    """Cleanup step: remove damage and every until-end-of-turn effect.

    Every kind but one ends by being dropped.  ``control`` ends by being *run*:
    the steal already happened, and what expires is the permanent sitting on the
    wrong side of the board, so the entries are collected on the way past and
    handed back below.
    """
    handbacks: list[tuple[int, TempEffect]] = []
    # 514.2 names them: damage is removed from permanents "including phased-out
    # permanents", and their until-end-of-turn effects end on the same clock
    # (702.26d). Walking only the battlefield list left a phased-out creature
    # carrying the turn's damage until it phased back in -- and died to it.
    phased_out = [oid for oid, obj in state.objects.items() if obj.phased_out]
    # A graveyard card's until-end-of-turn grant (`grant_ability` on a card in
    # a graveyard, Ghost Ark's "gains unearth {3} until end of turn") ends on
    # the same clock, read by the same `_ends_this_cleanup`.
    for player in state.players:
        for oid in player.graveyard:
            obj = state.objects.get(oid)
            if obj is not None and obj.until_eot:
                obj.until_eot = [t for t in obj.until_eot if not _ends_this_cleanup(state, t)]
    for oid in [*state.battlefield, *phased_out]:
        obj = state.objects.get(oid)
        if obj is None:
            continue
        obj.damage = 0
        obj.deathtouched = False
        # "The **next** time this permanent would be destroyed **this turn**."
        # Expiring is most of what a regeneration shield is worth paying for; one
        # that survived the turn would make every regenerator indestructible
        # from the first time its ability was used.
        obj.regeneration_shields = 0
        # "…would die **this turn**." The redirect expires with the turn, like
        # a regeneration shield and for the same reason: one that survived would
        # make every creature Gallifrey Falls ever touched permanently
        # un-buriable.
        obj.dies_to = None
        # "…become a copy of another target creature **until end of turn**."
        # Only the timed form is cleared here; a permanent copying something
        # indefinitely -- Clone's shape -- carries `copying_until_eot` false and
        # keeps its borrowed face, which is what makes the duration a real
        # distinction rather than a comment.
        if obj.copying_until_eot:
            obj.copying = None
            obj.copying_name = None
            obj.copying_keywords = None
            obj.copying_remove_supertypes = None
            obj.copying_add_types = None
            obj.copying_set_types = None
            obj.copying_add_subtypes = None
            obj.copying_colors = None
            obj.copying_no_mana_cost = False
            obj.copying_add_supertypes = None
            obj.copying_power = None
            obj.copying_toughness = None
            obj.copying_own_abilities = None
            obj.copying_add_abilities = None
            obj.copying_until_eot = False
        handbacks.extend(
            (oid, temp)
            for temp in obj.until_eot
            if temp.kind == "control" and _ends_this_cleanup(state, temp)
        )
        # "…until **your next turn**" rides the same list and outlives this
        # cleanup: it is `clear_until_next_turn`'s, in its player's untap step.
        # "…until the **end of your next turn**" outlives every cleanup but
        # one; see `_ends_this_cleanup`.
        obj.until_eot = [temp for temp in obj.until_eot if not _ends_this_cleanup(state, temp)]
    state.bump_chars()
    _hand_back_control(state, handbacks)


def _ends_this_cleanup(state: GameState, temp: TempEffect) -> bool:
    """Whether the cleanup step now running is the end of ``temp``'s duration.

    "Until end of turn" ends in every cleanup.  "Until your next turn" ends in
    none of them -- in its player's untap step instead -- and neither does "for
    as long as you control" its source or "for as long as" the source "remains
    on the battlefield" (`temp_effects.end_source_bound`), nor "for as long as
    it has a <kind> counter on it"
    (`GameObject._last_counter_gone`), nor a `control` static's hold
    (`reconcile_static_control`). "Until the end of your
    next turn" ends in the cleanup of the first of its seat's turns to *begin*
    after it was made, so the turn check is strict: made during that seat's own
    turn, this cleanup ends the turn it was made in, which is not "your next
    turn" -- the Light Up the Stage reading `turn._expire_permissions` makes for
    the same words.  Reading the active player rather than a stored turn number
    is what lets an extra turn, or a seat leaving, move the end with it.
    """
    if (
        temp.until_player is not None
        or temp.while_controller is not None
        or temp.while_source_on_battlefield
        or temp.while_counter is not None
        or temp.while_static
    ):
        return False
    if temp.until_end_of_turn_of is None:
        return True
    return temp.until_end_of_turn_of == state.active_player and temp.since_turn < state.turn


def end_effects_of_leaving_player(state: GameState, pid: int) -> None:
    """800.4a: "any effects which give that player control of any objects ...
    end" -- and the "until the end of your next turn" effects keyed to them.

    Called by `sba._eliminate` **before** it exiles what the leaving player
    still controls, because 800.4a orders it that way: the control effects end
    first, and only what is *still* theirs afterwards is exiled.  A permanent
    stolen until end of turn, or until the end of the thief's next turn, goes
    back to the seat it was taken from rather than out of the game with the
    thief -- it is not theirs to take with them.

    Two kinds of entry end here.  Every timed control entry that handed the
    permanent to ``pid`` is handed back now, through `_hand_back_control` and so
    with its newest-first order and its still-the-reason check.  And every entry
    on ``pid``'s "end of your next turn" clock is dropped -- the clock's seat
    never takes that turn, so the effect would otherwise stand for the rest of
    the game (800.4a's "until that turn would have begun", read the way
    `clear_until_next_turn` reads it); a control entry among them is handed back
    as well, because ending a control effect *is* the handback.

    A permanent taken *permanently* carries no entry and is not returned: there
    is no record of whom it came from.
    """
    handbacks: list[tuple[int, TempEffect]] = []
    changed = False
    for oid, obj in state.objects.items():
        if not obj.until_eot:
            continue
        kept = []
        for temp in obj.until_eot:
            if temp.kind == "control" and (
                temp.new_controller == pid or temp.until_end_of_turn_of == pid
            ):
                handbacks.append((oid, temp))
            elif temp.until_end_of_turn_of != pid:
                kept.append(temp)
        if len(kept) != len(obj.until_eot):
            obj.until_eot = kept
            changed = True
    if changed:
        state.bump_chars()
    _hand_back_control(state, handbacks)


def clear_until_next_turn(state: GameState, player: int) -> None:
    """ "…until your next turn" (611.2b): drop ``player``'s timed entries.

    Called from ``player``'s untap step -- the first thing their next turn does
    -- and from elimination, because a seat that has left never has that turn
    and its effects would otherwise stand for the rest of the game (800.4a's
    "until that turn would have begun", read the way every other
    ``until_your_next_turn`` table here reads it).

    Keyed by the **player** and never by a turn number, for detain's reason:
    eliminating somebody moves everybody else's "next turn". Walks every object
    rather than the battlefield list because a phased-out permanent keeps its
    effects (702.26d), and anything that has left the battlefield has had
    ``until_eot`` emptied already.
    """
    # "Until your next turn, whenever ..." -- the event-watching delayed
    # abilities on the same clock (Tamiyo, Field Researcher; Vraska the
    # Unseen), keyed by the player who created them.
    if state.delayed_triggers:
        state.delayed_triggers = [
            d
            for d in state.delayed_triggers
            if not (
                d.trigger is not None
                and d.duration == "until_your_next_turn"
                and d.controller == player
            )
        ]
    changed = False
    for obj in state.objects.values():
        if not obj.until_eot:
            continue
        kept = [temp for temp in obj.until_eot if temp.until_player != player]
        if len(kept) != len(obj.until_eot):
            obj.until_eot = kept
            changed = True
    if changed:
        state.bump_chars()


def _hand_back_control(state: GameState, handbacks: list[tuple[int, TempEffect]]) -> None:
    """ "…until end of turn" for a control change: give the permanents back.

    Three things decide who gets what, and each of them is a way of being wrong
    that a bare ``obj.controller = previous`` would be:

    * **Only permanents still on the battlefield.**  Free, and deliberately so:
      the entries were read out of ``state.battlefield``, and a permanent that
      died or was exiled during the turn had ``until_eot`` emptied by
      ``reset_permanent_state`` on the way out.  A stolen creature sacrificed
      for value is gone, not returned -- which is the whole reason the Act of
      Treason plus sacrifice-outlet line is a real line.
    * **Newest first.**  Two steals stack: A takes it from its owner, then B
      takes it from A, and both effects end in this same step.  Undone in the
      order they were made, the first handback would find the wrong controller
      and stop; undone newest-first, B gives it to A and A gives it to its
      owner, which is where it started.
    * **Only if the steal is still the reason.**  ``new_controller`` is checked
      against the current controller rather than trusted, because a *permanent*
      control change made afterwards outlives this one (a later continuous
      effect in the same layer still applies).  Mind Control on a creature
      somebody Act of Treason'd does not evaporate at end of turn, and handing
      it to the original controller would undo a card that never ended.

    A seat that has left the game is skipped for the same reason: 800.4 takes a
    departed player's permanents with them, so there is nobody to hand it to and
    the current controller keeps it rather than the permanent falling into a
    seat that is not playing.
    """
    for oid, temp in reversed(handbacks):
        obj = state.objects.get(oid)
        if obj is None or not obj.on_battlefield:
            continue
        previous, gained = temp.previous_controller, temp.new_controller
        if previous is None or (gained is not None and obj.controller != gained):
            continue
        if not state.is_alive(previous):
            continue
        # The reverse steal goes through `change_control` and not through the
        # field, so 302.6, 506.4 and the characteristics bump all apply coming
        # home as well.  `permanent` because this handback is the end of the
        # duration, not a new one to unwind next turn.
        change_control(state, oid, previous, source=temp.source, duration="permanent")


def reconcile_static_control(state: GameState) -> bool:
    """Make every `control` static's claim true: "You control enchanted creature."

    Rule 613.1b puts control-changing effects in layer 2, and a static one
    (Control Magic, Become the Pilot; Fealty to the Realm's "The monarch
    controls enchanted creature") applies for as long as the static does. Here
    control is the field `GameObject.controller`, not a characteristic `chars`
    derives, so the static is enforced by writing the field: this runs inside
    `sba.check`, so every state-based-action pass -- before any player gets
    priority, and after anything resolves -- leaves each claim true (ADR 0030).
    It returns whether it changed anything, and a second call on the same state
    changes nothing, so the SBA loop reaches its fixpoint.

    Each (static source, permanent) pair owns one `TempEffect(kind="control",
    while_static=True)` on the permanent, stamped with the effect's 613.7
    timestamp, recording the seat the static took it from
    (``previous_controller``) and the seat it last gave it to
    (``new_controller``). Three things are read off it:

    * **A new pair takes the permanent.** Created when the static starts to
      apply, and the move goes through `change_control`, so 302.6 summoning
      sickness, 506.4 removal from combat, the ``control_changed`` event and the
      characteristics drop all apply. Created even when the seat is nobody (no
      monarch) or is already the controller, because the entry is also the
      record that this effect predates what comes later.
    * **The newest pair on a permanent is the one in force, while the static is
      still the reason.** 613.7: the later timestamp wins. A pair moves control
      only while ``controller == new_controller``; anything else means a later
      effect (Act of Treason, a permanent steal) holds the permanent, and the
      pair waits -- and resumes when that effect hands it back to its seat. It
      follows its seat as the seat changes (the crown moving), and with nobody to
      give it to it hands the permanent back to ``previous_controller``. An
      older pair under a newer one does nothing until the newer one ends.
    * **A pair that no longer holds ends.** The source left the battlefield, was
      moved or re-attached (a new timestamp), or lost the static. Ending a
      control effect is the handback, through `_hand_back_control` and its
      still-the-reason check, so a permanent a later effect holds stays where it
      is. Ended while held by a later control effect, the entry is spliced out
      of the chain instead: a later entry that took the permanent from this
      one's seat takes it from this one's ``previous_controller`` now, so an Act
      of Treason over a Control Magic that left goes home to the owner.

    A phased-out permanent is never walked (702.26d keeps its effects), and one
    that left the battlefield had ``until_eot`` emptied by
    `reset_permanent_state`.
    """
    claims = static_control_claims(state)
    live = {(source, oid): timestamp for source, oid, _, timestamp in claims}
    changed = False
    for oid in list(state.battlefield):
        obj = state.objects.get(oid)
        if obj is None or not obj.until_eot:
            continue
        dead = [
            temp
            for temp in obj.until_eot
            if temp.kind == "control"
            and temp.while_static
            and live.get((temp.source, oid)) != temp.timestamp
        ]
        for temp in reversed(dead):
            index = next(i for i, t in enumerate(obj.until_eot) if t is temp)
            later = obj.until_eot[index + 1 :]
            del obj.until_eot[index]
            changed = True
            if obj.controller == temp.new_controller:
                _hand_back_control(state, [(oid, temp)])
                continue
            for above in later:
                if above.kind == "control" and above.previous_controller == temp.new_controller:
                    above.previous_controller = temp.previous_controller
    for source, oid, seat, timestamp in claims:
        obj = state.objects.get(oid)
        if obj is None or not obj.on_battlefield:
            continue
        holds = [t for t in obj.until_eot if t.kind == "control" and t.while_static]
        entry = next((t for t in holds if t.source == source), None)
        if entry is None:
            entry = TempEffect(
                kind="control",
                source=source,
                previous_controller=obj.controller,
                new_controller=obj.controller,
                timestamp=timestamp,
                while_static=True,
            )
            obj.until_eot.append(entry)
            changed = True
        elif entry is not holds[-1]:
            continue
        if obj.controller != entry.new_controller:
            continue
        target = entry.previous_controller if seat is None else seat
        if target is None or target == entry.new_controller or not state.is_alive(target):
            continue
        change_control(state, oid, target, source=source)
        entry.new_controller = target
        changed = True
    if changed:
        state.bump_chars()
    return changed


def untap_all(state: GameState, pid: int, *, capped_out: set[int] | None = None) -> list[int]:
    """Untap step: untap every permanent this player controls.

    Except the ones something is holding down.  The hold ends when its source
    leaves the battlefield -- "for as long as you control this creature" -- and
    this is where that is noticed, because the untap step is the only moment the
    lock has any effect.
    """
    # Read once for the whole step rather than per permanent: it is a scan of
    # every battlefield static, and Intruder Alarm on a full board would make
    # the untap step quadratic asked one permanent at a time.
    held = untap_held(state, pid)
    untapped = []
    for oid in list(state.battlefield):
        obj = state.objects.get(oid)
        if obj is None or obj.controller != pid:
            continue
        if oid in held:
            # Checked *before* `skip_next_untap` so the static does not spend
            # somebody else's one-shot. A permanent held by both is held by the
            # static for as long as its source is out, and the flag is still
            # waiting when that source leaves.
            continue
        if capped_out is not None and oid in capped_out:
            # Winter Orb: this permanent is one the untapping player did *not*
            # pick under an `untap_limit`. Beside the `held` check and before
            # `skip_next_untap` for the same reason -- a permanent the cap
            # already stopped must not also burn a one-shot skip that was
            # waiting for a later untap step.
            #
            # Decided by the caller rather than here, because the choice is the
            # untapping player's and this function cannot ask: see
            # `turn._untap_step`, which is a generator and does the asking.
            continue
        if obj.skip_next_untap:
            # Spent by *this* untap step whether or not there was anything to
            # skip. A permanent that happens to be untapped already still uses
            # the effect up -- holding the flag back until it is next tapped
            # would skip some later, unrelated untap step instead.
            obj.skip_next_untap = False
            continue
        if not obj.tapped:
            continue
        if obj.frozen_by is not None:
            holder = state.objects.get(obj.frozen_by)
            if holder is not None and holder.on_battlefield:
                continue
            obj.frozen_by = None
        if not untap_or_stun(state, obj):
            continue
        untapped.append(oid)
    if untapped:
        state.bump_chars()
        # One event per permanent, through the trigger bus, exactly as
        # `untap_permanent` has always done for the single case. It used to be
        # one aggregate `emit` carrying a `count` -- which meant the untap step
        # was the only way a permanent could become untapped without saying
        # which permanent it was, and it went through `emit` rather than `fire`
        # so nothing could have heard it anyway. Inspired ("whenever this
        # creature becomes untapped") fires almost exclusively here, so a
        # subscription to the aggregate would have been a keyword that never
        # triggered in a real game.
        for oid in untapped:
            obj = state.objects.get(oid)
            fire(
                state,
                EventType.UNTAPPED,
                player=obj.controller if obj else pid,
                source=oid,
                oid=oid,
            )
    return untapped


def counters_of(state: GameState, oids: Iterable[int], kind: str = PLUS_ONE) -> int:
    return sum(state.objects[oid].counter(kind) for oid in oids if oid in state.objects)
