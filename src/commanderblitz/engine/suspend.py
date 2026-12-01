"""Suspend -- paying a card out of your hand now to cast it for free later.

    Suspend 2—{G} (Rather than cast this card from your hand, you may pay {G}
    and exile it with two time counters on it. At the beginning of your upkeep,
    remove a time counter. When the last is removed, you may cast it without
    paying its mana cost.)

Three things make this unlike everything else the engine plays:

1. **Suspending is not casting.** Nothing goes on the stack, nobody gets
   priority, and the spell cannot be countered -- so it is a special action
   (`ActionKind.SUSPEND`) rather than a variant of `CAST`.
2. **The ticking is a rule, not an ability.** A suspended card is in exile with
   no abilities of its own; the upkeep counter removal belongs to the game, the
   way the untap step does, which is why it lives here and is called from
   `turn.py` rather than being written on any card.
3. **The free cast is still a cast.** It goes on the stack, it can be
   countered, and its targets are chosen then -- it simply costs nothing.

A creature cast this way has haste, which is the only reason suspend is ever
better than waiting. Recorded as `hasted_by_suspend` on the object and read by
`characteristics`, because it must survive until the creature leaves rather than
expiring at end of turn.
"""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from . import stack, triggers
from .carddef import Cost
from .costs import pay, zone_of
from .enums import Zone
from .events import EventType
from .mana import OTHER_PAYMENT, ManaCost
from .objects import NO_MANA_BY_COLOR, TIME_COUNTER
from .player_statics import player_cant_cast_while_resolving, plot_cost_reduction
from .primitives import cast_locked_zones, remove_counters
from .targeting import additional_sized_targets, enumerate_target_tuples
from .zones import exile, move_object

if TYPE_CHECKING:  # pragma: no cover
    from .carddef import CardDef
    from .state import GameState
    from .structs import CastRider


def suspend_card(state: GameState, pid: int, oid: int) -> Generator[Any, list[int], bool]:
    """Pay the suspend cost and exile the card with its time counters."""

    obj = state.objects[oid]
    card = state.card_of(obj)
    if card.suspend is None:
        return False
    cost, counters = card.suspend

    ok = yield from pay(state, pid, Cost(mana=cost), None, purpose=OTHER_PAYMENT)
    if not ok:  # pragma: no cover - legality already proved payability
        return False

    move_object(state, oid, Zone.EXILE, cause="suspended")
    obj.add_counter(TIME_COUNTER, counters)
    obj.suspended_by = pid
    state.emit(
        EventType.SUSPENDED, player=pid, source=oid, card=card.id, counters=counters
    )
    return True


def make_suspended(
    state: GameState, oid: int, counters: int, *, by: int | None = None
) -> bool:
    """ "…with N time counters on it. If it doesn't have suspend, it gains
    suspend." The effect-side road into the same state `suspend_card` reaches.

    Doom's Time Platform exiles a card out of a graveyard; Kang Prime's card is
    already in exile, put there by the walk before it. So the move happens only
    when the card is somewhere else, and the counters go on either way.

    **The owner, not the controller of the effect.** A card in exile is
    controlled by its owner, so suspend's "at the beginning of **your** upkeep"
    and "**you** may cast it" both name the owner -- whoever's ability put it
    there. `suspended_by` is written as `obj.owner`, which is the seat whose
    `exile` the card sits in and so the seat `tick` walks.

    "Gains suspend" has no other consequence in the engine than this mark:
    nothing reads the keyword off a card in exile except the tick, and the tick
    reads `suspended_by`. Written after the move, because `move_object` runs
    `reset_permanent_state` on the way.

    Returns whether the card ended up suspended -- a commander its owner sent
    to the command zone, or a token that ceased to exist, did not.
    """

    obj = state.objects.get(oid)
    if obj is None or counters <= 0:
        return False
    if obj.zone is not Zone.EXILE:
        exile(state, oid, cause="suspended", by=by)
        obj = state.objects.get(oid)
        if obj is None or obj.zone is not Zone.EXILE:
            return False
    obj.add_counter(TIME_COUNTER, counters)
    obj.suspended_by = obj.owner
    state.emit(
        EventType.SUSPENDED,
        player=obj.owner,
        source=oid,
        card=obj.def_id,
        counters=counters,
    )
    return True


#: What foretelling costs, fixed by rule 702.143a rather than by the card. The
#: card names only the *later* price.
FORETELL_COST = "{2}"


def foretell_card(state: GameState, pid: int, oid: int) -> Generator[Any, list[int], bool]:
    """Pay {2} and exile this card face down, to be cast on a later turn.

    Suspend's special action with a different ticking rule, which is why it
    lives here and shares `ActionKind.SUSPEND`: both exile a card from hand to
    be cast later, neither uses the stack, and neither can be countered.

    "Face down" is `revealed_to`, the engine's existing channel for information
    one seat holds -- the card is in exile and nobody else may look at it. That
    is the whole of what face-down means for a card *nobody can interact with*;
    it is a much smaller claim than a face-down **permanent**, which is a
    characteristics problem and remains unimplemented.
    """

    obj = state.objects[oid]
    card = state.card_of(obj)
    if card.foretell is None:
        return False

    ok = yield from pay(
        state, pid, Cost(mana=ManaCost.parse(FORETELL_COST)), None, purpose=OTHER_PAYMENT
    )
    if not ok:  # pragma: no cover - legality already proved payability
        return False

    move_object(state, oid, Zone.EXILE, cause="foretold")
    obj.foretold_by = pid
    obj.foretold_turn = state.turn
    # Only its own controller may see what it is. Written after the move, since
    # `reset_permanent_state` clears `revealed_to` on the way.
    obj.revealed_to.add(pid)
    state.emit("foretold", player=pid, source=oid, card=card.id)
    return True


def plot_price(state: GameState, pid: int, card: CardDef) -> ManaCost:
    """What ``pid`` pays to plot ``card`` right now: its plot cost, discounted.

    "Plotting cards from your hand costs {2} less" -- Doc Aurlock, Grizzled
    Genius (`player_statics.plot_cost_reduction`). Generic only and clamped at
    zero, like every other reduction: {2} less off a plot cost of {1}{R} is
    {R}, never less. One function, asked by the plot offer in `legality` and by
    the payment in `plot_card`, so a card offered at the reduced price is
    charged it.

    The later cast is untouched: a plotted card is cast without paying its
    mana cost (702.171a), so there is nothing left there to reduce.
    """
    cost = card.plot
    assert cost is not None
    less = plot_cost_reduction(state, pid)
    if not less or not cost.generic:
        return cost
    return replace(cost, generic=max(0, cost.generic - less))


def plot_card(state: GameState, pid: int, oid: int) -> Generator[Any, list[int], bool]:
    """Pay the plot cost and exile this card from hand, to cast free later.

    Plot (702.171a) is foretell with the price moved to the front: the card
    names what plotting costs, and the later cast is free. It shares
    `ActionKind.SUSPEND` for foretell's reason -- a card exiled from hand to be
    cast later, by a special action that uses no stack and cannot be
    countered.

    What it leaves behind is the permission a `grant_plot` spell leaves in
    `stack._place_after_resolution`, and deliberately the same one, so a
    plotted card is one thing however it was plotted: playable by this player
    on a later turn (`later_turns`, the "later turn" of 702.171a), free
    (`playable_free`, 601.2b), and only as a sorcery. Not face down -- plot
    exiles the card face up, so nothing is written to `revealed_to`.
    """

    obj = state.objects[oid]
    card = state.card_of(obj)
    if card.plot is None:
        return False

    ok = yield from pay(
        state, pid, Cost(mana=plot_price(state, pid, card)), None, purpose=OTHER_PAYMENT
    )
    if not ok:  # pragma: no cover - legality already proved payability
        return False

    move_object(state, oid, Zone.EXILE, cause="plotted")
    # After the move, since `reset_permanent_state` clears the permission on
    # the way -- the ordering `_place_after_resolution` keeps for the same
    # five fields.
    obj.playable_by = pid
    obj.playable_turn = state.turn
    obj.playable_duration = "later_turns"
    obj.playable_free = True
    obj.playable_sorcery_only = True
    state.emit("plotted", player=pid, source=oid, card=card.id)
    return True


def foretold_cards(state: GameState, pid: int) -> list[int]:
    """This player's foretold cards that may be cast **now** -- a later turn."""
    return [
        oid
        for oid in state.players[pid].exile
        if (obj := state.objects.get(oid)) is not None
        and obj.foretold_by == pid
        and obj.foretold_turn < state.turn
    ]


def suspended_cards(state: GameState, pid: int) -> list[int]:
    """This player's suspended cards, oldest first for a stable tick order."""
    return [
        oid
        for oid in state.players[pid].exile
        if state.objects[oid].suspended and state.objects[oid].suspended_by == pid
    ]


def tick(state: GameState, pid: int) -> None:
    """Upkeep: remove one time counter from each of this player's suspends.

    Anything that reaches zero is cast for free, in order.  The list is taken
    first because casting one can exile another -- otherwise a card suspended
    during this very upkeep would tick on the turn it arrived.
    """
    for oid in suspended_cards(state, pid):
        if remove_time_counter(state, pid, oid):
            cast_suspended(state, pid, oid)


def remove_time_counter(state: GameState, pid: int, oid: int) -> bool:
    """Take one time counter off ``pid``'s suspended card; True if it was the last.

    The one removal step behind the upkeep tick and time travel (701.55a),
    so both are the same event: through the removal funnel, a COUNTER_REMOVED
    like every other road a counter comes off by -- "whenever you remove a
    time counter from this card while it's exiled" (Watcher of Hours) hears
    each one, the last included, and its trigger is queued before the free
    cast and stacked above the spell, so it resolves first. A card that is no
    longer in exile, or has no counter to give, loses nothing.

    The caller owes the free cast (`cast_suspended`) when this says the last
    one came off: the tick makes it at once, time travel once its every choice
    is made.
    """
    obj = state.objects.get(oid)
    if obj is None or obj.zone is not Zone.EXILE or obj.counter(TIME_COUNTER) <= 0:
        return False
    remove_counters(state, oid, TIME_COUNTER, 1, by=pid)
    state.emit(
        EventType.TIME_COUNTER_REMOVED,
        player=pid,
        source=oid,
        card=obj.def_id,
        remaining=obj.counter(TIME_COUNTER),
    )
    return obj.counter(TIME_COUNTER) == 0


def cast_suspended(state: GameState, pid: int, oid: int) -> bool:
    """702.62a's "when the last is removed, you may cast it without paying its
    mana cost": the free cast, with suspend's haste, of a card still in exile
    and still marked suspended by ``pid`` with no time counter left.

    Asked again here rather than trusted from the removal, because time
    travel removes several counters before it casts anything, and a card that
    left exile in between (a trigger, an earlier free cast) is owed nothing.
    """
    obj = state.objects.get(oid)
    if (
        obj is None
        or obj.zone is not Zone.EXILE
        or obj.suspended_by != pid
        or obj.counter(TIME_COUNTER) > 0
    ):
        return False
    return cast_for_free(state, pid, oid, haste=True)


def rebound_tick(state: GameState, pid: int) -> None:
    """Rebound (702.87a): the free cast a rebounded spell is owed.

    Lives beside suspend because it *is* suspend's second half -- "you may cast
    this card from exile without paying its mana cost" is the same sentence, and
    :func:`cast_for_free` is the same code. What differs is only how the card got
    to exile and how long it waits: a time counter each upkeep, or exactly one.

    The mark is cleared **before** the cast rather than after, and that is the
    loop guard's second half: the free cast is itself a cast, so a spell that
    resolved again with the flag still set would owe another one next upkeep.
    (The first half is `cast_from_hand`, checked when the rider fires.)

    A rebounded spell with no legal target stays in exile, unmarked -- the same
    outcome suspend has, and what 702.87b says: the cast is optional and simply
    does not happen.
    """
    for oid in [o for o in state.players[pid].exile if state.objects[o].rebound_by == pid]:
        obj = state.objects.get(oid)
        if obj is None or obj.zone is not Zone.EXILE:
            continue
        obj.rebound_by = None
        state.emit(EventType.TIME_COUNTER_REMOVED, player=pid, source=oid, card=obj.def_id, remaining=0)
        cast_for_free(state, pid, oid)


def cast_for_free(
    state: GameState,
    pid: int,
    oid: int,
    *,
    haste: bool = False,
    exiles_instead: bool = False,
    rider: CastRider | None = None,
) -> bool:
    """Put a suspended card on the stack having paid nothing for it.

    Still a cast: it uses the stack, it can be countered, and its targets are
    chosen now.  A card with no legal target simply stays in exile with no time
    counters, which is what the rules say happens to it.

    Returns whether the card actually reached the stack. Every caller but one
    ignores it; `ops_cards.op_play_exiled` needs it, because "each player who
    owns a spell **you cast this way**" (Kefka) has to name the cards that were
    really cast and not the ones that were merely offered.

    ``exiles_instead`` is "if that spell would be put into your graveyard,
    exile it instead" (Power Pack), the replacement `StackItem.exiles_instead`
    carries for `cast_card`'s ``exiles`` too.

    ``rider`` is "if you cast a creature spell this way, it gains …" (Strago
    and Relm): staged on the spell only once it is on the stack and only for a
    creature spell, and cashed on the permanent it becomes. A cast refused
    below, or a noncreature spell, carries nothing.
    """

    obj = state.objects.get(oid)
    if obj is None:
        return False
    if zone_of(state, oid) in cast_locked_zones(state, pid):
        # "…can't cast spells from anywhere other than their hands."
        # (Avatar's Wrath.) A free cast is still a cast (601.2b), and this is
        # the road cascade, suspend and rebound take -- every one of them out
        # of **exile**, which is exactly a zone this lock shuts. Asked beside
        # `player_cant_cast_spells` and for its reason: the floor under every
        # free cast, so an op that forgets to ask first still cannot cast
        # through the lock. The card stays where it is, the same outcome the
        # total prohibition below produces.
        return False
    if player_cant_cast_while_resolving(state, pid, state.card_of(obj)):
        # Voice of Victory (101.2): a "may cast" meets a "can't cast" and the
        # "can't" wins. The card stays exactly where it is -- in exile for a
        # suspend or a rebound, which is the no-legal-target outcome below, and
        # wherever the calling op left it otherwise, so cascade still bottoms
        # it with the rest. The floor under every free cast, so an op that
        # forgets to ask first still cannot cast through the lock.
        return False
    card = state.card_of(obj)

    # Strive's surcharge is not charged here -- nothing on this path pays mana
    # -- so the spell takes at most one target, the most it can have for free.
    # Taking every target the board offered would be the printed card with its
    # cost increase deleted.
    options = enumerate_target_tuples(
        state,
        pid,
        # A free cast pays no optional additional cost, so an additional-sized
        # target is declared as paid zero times.
        additional_sized_targets(card.targets, 0),
        oid,
        limit=1,
        size_cap=1 if card.strive is not None else None,
    )
    if not options:
        return False
    # And its modes, on the one card shape whose targets belong to them. Same
    # simplification, same reason: there is no seat to ask here.
    modes, mode_refs = stack.free_cast_modes(state, pid, card, oid)
    obj.suspended_by = None
    # Nothing is spent on this cast, so "if {G}{G} was spent to cast it" reads
    # none -- not what the card was paid with the last time it was cast.
    obj.mana_spent_by_color = NO_MANA_BY_COLOR
    # Haste belongs to **suspend** and to nothing else that casts for free.
    # Cascade and ripple both put a creature onto the battlefield the ordinary
    # way, and one that could attack immediately would be a strictly better
    # card -- so the flag is opt-in rather than a property of casting free.
    obj.hasted_by_suspend = haste and card.is_creature

    item = stack.push_spell(
        state, oid, pid, options[0] + mode_refs, modes=modes, exiles_instead=exiles_instead
    )
    # After the push, so a cast refused above leaves the card owing nothing --
    # Thundermane Dragon's rider is staged at the same moment in `Game._cast`.
    obj.cast_rider = rider if rider is not None and card.is_creature else None
    triggers.fire(
        state,
        EventType.SPELL_CAST,
        player=pid,
        source=oid,
        oid=oid,
        spell_oid=oid,
        sid=item.sid,
        card=card.id,
        x=item.x,
        free=1,
    )
    return True
