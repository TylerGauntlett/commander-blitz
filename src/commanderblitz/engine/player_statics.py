"""Player-wide static effects: what the permanents a player controls do to
the rules that apply to that player -- attack and block restrictions, taxes,
cost reduction, land-drop and casting permissions, token replacements.

Every function here is a wrapper over ``characteristics._active_player_statics``;
the layer engine itself stays in ``characteristics``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .carddef import CardDef, CastWindow
from .characteristics import (
    _battlefield_statics,
    _compare_printed,
    _matches,
    _matches_printed,
    _static_active,
    _static_value,
    activation_source_traits,
    card_in_exile_characteristics,
    chars,
    compare_pt,
    is_chosen_player_spec,
    off_battlefield_face,
    prevention_reaches,
    resolve_chosen_color_list,
    resolve_chosen_colors,
    resolve_chosen_subtypes,
    static_timestamp,
    with_granted_types,
)
from .enums import Step, Supertype, Zone
from .mana import ManaCost, parse_mana_production
from .objects import GameObject
from .player import MAX_HAND_SIZE
from .structs import CASTABLE_ZONES

if TYPE_CHECKING:  # pragma: no cover
    from .state import GameState


def _active_player_statics(
    state: GameState, effect: str, *, derived: bool = False
) -> Iterator[tuple[GameObject, Mapping[str, Any]]]:
    """Every *active* player-wide ``effect`` static on the battlefield, with its source.

    The player-wide twin of :func:`_battlefield_statics`, and the reason it
    exists is the one thing the two used to disagree about. That function gates
    each static on :func:`_static_active`; the four hand-rolled walks that read
    the `affects_player` effects did not, so a `condition` written beside
    `play_lands_from_library_top` was validated by the loader, stored on the
    ability, and then never asked. The card loaded clean, printed its "as long
    as" clause and granted the permission unconditionally -- a silent
    over-grant, which is worse than refusing the card.

    Verge Rangers is the witness: "**as long as an opponent controls more lands
    than you**, you may play lands from the top of your library" would otherwise
    have been Oracle of Mul Daya's unconditional permission on a 3/2 first
    striker.

    The condition reads pipeline *inputs* here exactly as it does in
    `_battlefield_statics`, and the acyclicity argument is easier rather than
    harder: these readers run at legality, payment, trigger collection,
    serialization and the cleanup step -- outside the characteristics pipeline
    entirely -- so there is no layer whose output one could come to depend on.

    The source is yielded beside the static because two of the callers need it:
    `affects_player` is resolved against its controller, and a `condition`'s
    "you" and its `counters` head are both relative to the permanent carrying it.

    **The command zone too**, since eminence and emblems put statics there. This
    is the third of the three separate walks `_compile_emblems` used to name when
    it refused an emblem static -- the characteristic layers and the cost
    reductions both reach `characteristics._command_zone_statics` through
    `_battlefield_statics`, and this one has its own walk and so needs its own
    line. An emblem is only ever in the command zone (114.1), so a player-wide
    emblem static that this walk did not see would load clean and grant nothing.

    ``derived`` lets a condition read current characteristics (`exists_derived`),
    passed only by the readers of an effect in
    `loader.vocabulary.STATIC_DERIVED_CONDITION_EFFECTS`; see `_static_active`.
    """
    for oid in state.battlefield:
        obj = state.objects.get(oid)
        if obj is None:
            continue
        for ability in state.card_of(obj).abilities:
            static = ability.static
            if not ability.is_static or not static:
                continue
            if static.get("effect") != effect:
                continue
            # Druid Class's "You may play an additional land on each of your
            # turns" is a level-2 ability: at level 1 the Class does not have it
            # (716.2b), and a Case's "Solved —" one is not there unsolved
            # (719.3c). Asked here because this walk reads the printed face.
            if not ability.present_on(obj):
                continue
            if Zone.BATTLEFIELD not in ability.active_zones:
                # The command-zone walk below refuses a battlefield static on a
                # commander waiting there; this is the same refusal the other
                # way. Gravecrawler's graveyard-only permission is printed on a
                # creature, and on the battlefield it is not the card's to use.
                continue
            if not _static_active(state, obj, static, derived=derived):
                continue
            yield obj, static
    for player in state.players:
        for oid in player.command:
            obj = state.objects.get(oid)
            if obj is None:
                continue
            for ability in state.card_of(obj).abilities:
                static = ability.static
                if not ability.is_static or not static:
                    continue
                if static.get("effect") != effect:
                    continue
                if Zone.COMMAND not in ability.active_zones:
                    # A battlefield static on a commander waiting in the command
                    # zone -- which is every commander with an anthem. Not active
                    # here, and letting it through would be the inverse of the
                    # printed card, exactly as it is for Anger on the battlefield.
                    continue
                if not _static_active(state, obj, static, derived=derived):
                    continue
                yield obj, static


def _reaches_player(source: GameObject, static: Mapping[str, Any], pid: int) -> bool:
    """Does a player-wide static's ``affects_player`` name ``pid``?

    Defaulting to ``"you"`` matches the loader, which requires the key on every
    effect that reaches here -- so the default is unreachable from an authored
    card and is only a floor under hand-built states.
    """
    who = static.get("affects_player", "you")
    if is_chosen_player_spec(who):
        # "…to **the chosen player**" (Sawhorn Nemesis): the seat the source
        # remembered, and nobody before it has chosen.
        return source.chosen_player is not None and source.chosen_player == pid
    if who == "you":
        return source.controller == pid
    if who == "opponent":
        return source.controller != pid
    return True


def life_loss_multiplier(state: GameState, pid: int) -> int:
    """What a life loss by ``pid`` is multiplied by right now.  Usually 1.

    Bloodletter of Aclazotz: "If an opponent would lose life during your turn,
    they lose twice that much life instead."  The "during your turn" half is an
    ordinary ``condition`` on the static and is honoured by
    `_active_player_statics`, which is the whole reason this reads through that
    function rather than walking the battlefield itself -- a condition written
    beside a player-wide static and never asked is the silent over-grant that
    function exists to stop.

    **Multiplied, not summed.**  Two Bloodletters are two separate replacements
    of one event, each applying once (614.5), and a loss doubled twice is
    quadrupled -- which is also why the empty case has to return 1 rather than
    0.  616.1 lets the affected player order two applicable replacements and
    this engine does not ask, the same divergence `_token_creation_plan`
    records; for a product the order cannot show, so here it costs nothing.

    Short-circuits on an empty battlefield walk, because this is asked on every
    point of life any player loses -- every damage to a player, every paid life,
    every drain -- so the games playing none of these cards must pay nothing.
    """
    multiplier = 1
    for obj, static in _active_player_statics(state, "replace_life_loss"):
        if _reaches_player(obj, static, pid):
            multiplier *= int(static.get("loss_multiplier", 1))
    return multiplier


def life_gain_multiplier(state: GameState, pid: int) -> int:
    """What a life gain by ``pid`` is multiplied by right now.  Usually 1.

    Alhammarret's Archive: "If you would gain life, you gain twice that much
    life instead."  The mirror of :func:`life_loss_multiplier`, and read the
    same way for the same reasons: through `_active_player_statics`, so an "as
    long as" clause beside it is asked; **multiplied**, not summed, because two
    Archives are two replacements of one event each applying once (614.5) and
    a gain doubled twice is quadrupled; and 616.1's ordering is not asked,
    which for a product cannot show -- it shows against an addend, and
    :func:`life_gain_addend` owns that.

    Asked by `primitives.gain_life` only, which is the one place a life total
    goes up -- lifelink reaches it too (702.15b), so a lifelinking creature
    under an Archive gains twice the damage it dealt, while the damage itself
    is untouched.
    """
    multiplier = 1
    for obj, static in _active_player_statics(state, "replace_life_gain"):
        if _reaches_player(obj, static, pid):
            multiplier *= int(static.get("gain_multiplier") or 1)
    return multiplier


def life_gain_addend(state: GameState, pid: int) -> int:
    """What is added to a life gain by ``pid`` right now.  Usually 0.

    Angel of Vitality: "If you would gain life, you gain that much life **plus
    1** instead."  The additive axis of ``replace_life_gain``, read exactly as
    :func:`life_gain_multiplier` is -- through `_active_player_statics`, so a
    condition is asked and the static lifts when its source leaves -- and
    **summed**, because two Angels are two replacements each applying once to
    the event (614.5): plus 1, then plus 1 again.

    A static carries one axis or the other (the loader refuses both), so an
    addend static contributes 0 here and a multiplier static contributes 0 to
    this sum while contributing its factor to the product.

    **616.1 and the order against a doubler.**  The affected player -- the one
    gaining the life -- chooses which replacement applies first, and here the
    order shows: under an Angel and an Archive a gain of 3 is (3+1)*2 = 8 or
    3*2+1 = 7.  `primitives.gain_life` is not a generator (lifelink reaches it
    from inside combat damage), so it cannot ask; it applies every addend
    **before** every multiplier, which is the larger gain and the order the
    gaining player picks.  The divergence -- a player who wanted the smaller
    gain cannot have it -- is recorded in ``docs/rules-coverage.md``.
    """
    addend = 0
    for obj, static in _active_player_statics(state, "replace_life_gain"):
        if _reaches_player(obj, static, pid):
            addend += int(static.get("gain_addend") or 0)
    return addend


def life_gain_becomes_loss(state: GameState, pid: int) -> bool:
    """Would a life gain by ``pid`` become a loss of that much life?  Usually false.

    Plague Drone, Tainted Remedy: "If an opponent would gain life, that player
    loses that much life instead."  The ``lose_instead`` axis of
    ``replace_life_gain``, read through `_active_player_statics` like the other
    two, so a condition is asked and the replacement lifts when its source
    leaves.

    **616.1 against the other axes.**  The gaining player orders the
    replacements, and once this one applies the event is a life loss, which no
    gain replacement touches any more (616.1f: only the replacements that now
    apply are considered).  So the gaining player, given the choice, applies it
    first and loses the unmodified amount rather than a doubled or increased
    one; `primitives.gain_life` cannot ask and makes that pick for them.  A
    second Drone has nothing left to replace (614.5).  The loss is an ordinary
    one, so a loss replacement such as Bloodletter of Aclazotz still applies to
    it.
    """
    return any(
        _reaches_player(obj, static, pid)
        for obj, static in _active_player_statics(state, "replace_life_gain")
        if static.get("lose_instead")
    )


def player_cant_gain_life(state: GameState, pid: int) -> bool:
    """Is ``pid`` forbidden from gaining life right now?  Usually false.

    Erebos, God of the Dead: "Your opponents can't gain life."  A prohibition
    on a *player*, read through `_active_player_statics` like every other
    player-wide static, so it lifts the moment its source leaves the
    battlefield and an "as long as" clause beside it is asked.

    One reader, `primitives.gain_life`, because that is the one place a life
    total goes up -- the `gain_life` op and lifelink both arrive there -- and it
    is asked **before** `life_gain_multiplier`: a gain that cannot happen is not
    doubled into one that can (101.2, "can't" beats every effect that would
    make it happen, a replacement included).
    """
    return any(
        _reaches_player(obj, static, pid)
        for obj, static in _active_player_statics(state, "cant_gain_life")
    )


def damage_cant_be_prevented(state: GameState) -> bool:
    """Is every prevention effect switched off right now?  Usually false.

    Everlasting Torment: "Damage can't be prevented." A "can't" over every
    prevention effect at once (615.12), so it beats each of them however it was
    made (101.2) -- shields from the `prevent_damage` ops, the `prevent_damage`
    and `prevent_all_but` statics, fogs, Panther Habit's "prevent that damage
    and put counters", and protection's damage half (702.16e). Read by
    `primitives.damage_player` and `primitives.damage_permanent`, which own
    every one of those hooks. Not a player-wide static in the `affects_player`
    sense: it reaches all damage, to anything, from anything.

    A shield counter is **not** a prevention: 122.1c makes it a replacement
    ("instead remove a shield counter"), so it still answers damage under this.
    Nor is a redirect (614.9) or a life floor (614.1a).
    """
    return next(_active_player_statics(state, "damage_cant_be_prevented"), None) is not None


def all_damage_withers(state: GameState) -> bool:
    """Is all damage dealt as though its source had wither right now?  Usually false.

    Everlasting Torment: "All damage is dealt as though its source had
    wither." Every source -- a creature, a spell on the stack, an ability whose
    source has left, either player's -- so it cannot be a `grant_keyword`
    static, which reaches only the permanents its `affects` matches. Read at
    the one place damage to a creature becomes -1/-1 counters
    (`primitives.damage_permanent`, 702.80a); damage to a player is unchanged,
    as wither's is.
    """
    return next(_active_player_statics(state, "all_damage_wither"), None) is not None


def outcome_barred_by_static(state: GameState, pid: int, effect: str) -> bool:
    """Does an active ``cant_lose_the_game`` / ``cant_win_the_game`` static name ``pid``?

    Gideon of the Trials' emblem: "As long as you control a Gideon planeswalker,
    you can't lose the game and your opponents can't win the game" (104.3b). The
    continuous twin of the `cant_lose_the_game` op's turn-scoped `OutcomeLock`;
    its "as long as" is the static's ordinary `condition`, which
    `_active_player_statics` honours -- the emblem stops protecting anybody the
    moment the last Gideon leaves, and starts again when one arrives.
    """
    return any(
        _reaches_player(obj, static, pid) for obj, static in _active_player_statics(state, effect)
    )


def lose_game_replacement(
    state: GameState, pid: int
) -> tuple[GameObject, Mapping[str, Any]] | None:
    """The `replace_lose_game` static that would replace ``pid`` losing, if any.

    The Golden Throne: "If you would lose the game, instead exile The Golden
    Throne and your life total becomes 1." Its source beside it, because the
    replacement's effects run with that permanent as their source and its
    controller as "you".

    The first in battlefield order when several apply. 616.1 gives the losing
    player the choice and this does not ask -- `sba.replace_loss` runs where no
    question can be put -- and every printed card in the family removes its
    own source, so a second one is what replaces the next loss.
    """
    for obj, static in _active_player_statics(state, "replace_lose_game"):
        if _reaches_player(obj, static, pid):
            return obj, static
    return None


def damage_causes_no_life_loss(state: GameState, pid: int) -> bool:
    """Whether an active `damage_doesnt_cause_life_loss` static reaches ``pid``.

    Archon of Coronation: "As long as you're the monarch, damage doesn't cause
    you to lose life." 120.3a makes the loss a *result* of damage to a player,
    and this removes that one result: the damage is dealt, so lifelink still
    gains, `DAMAGE_DEALT` still fires, commander damage is still tallied and a
    combat hit still takes the crown -- the reminder text the card prints.
    `prevent_damage` is the near miss and stops all of those. The condition is
    the static's own, asked at each damage event, so a monarch who loses the
    crown to the first hit of a combat damage step loses the protection with it.
    """
    return any(
        _reaches_player(obj, static, pid)
        for obj, static in _active_player_statics(state, "damage_doesnt_cause_life_loss")
    )


def static_life_floor(state: GameState, pid: int) -> int | None:
    """The highest life floor an active `damage_life_floor` static gives ``pid``.

    Worship, and Serra the Benevolent's emblem: "If you control a creature,
    damage that would reduce your life total to less than 1 reduces it to 1
    instead." The continuous twin of the `damage_life_floor` op's timed
    `LifeFloor`. Its "if you control a creature" is the static's ordinary
    `condition`, which `_active_player_statics` asks **now** -- this is read at
    each damage event, so a floor whose last creature died earlier in the same
    combat damage step no longer holds, and one whose creature arrived a moment
    ago does. That is why it cannot be a one-shot: Angel's Grace's op records a
    floor once and never re-reads anything.

    The highest of several, for `temp_effects.life_floor`'s reason: two floors
    are two prohibitions and the stricter one bites.
    """
    floor: int | None = None
    for obj, static in _active_player_statics(state, "damage_life_floor"):
        if not _reaches_player(obj, static, pid):
            continue
        value = _static_value(state, static.get("amount"), obj)
        floor = value if floor is None else max(floor, value)
    return floor


def draw_cap(state: GameState, pid: int) -> int | None:
    """The most cards ``pid`` may draw this turn, or ``None`` for no cap (`draw_limit`).

    Narset, Parter of Veils: "Each opponent can't draw more than one card each
    turn." The cap is on the turn, not on the time the static has existed, so
    the caller compares it with `cards_drawn_this_turn` -- a card drawn before
    Narset entered still counts (the printed ruling). Two caps are the smaller
    of them: each is a separate "can't", and both have to be obeyed.
    """
    cap: int | None = None
    for obj, static in _active_player_statics(state, "draw_limit"):
        if not _reaches_player(obj, static, pid):
            continue
        amount = max(0, _static_value(state, static.get("amount"), obj))
        cap = amount if cap is None else min(cap, amount)
    return cap


def plot_cost_reduction(state: GameState, pid: int) -> int:
    """How much less generic mana ``pid`` pays to plot a card (`plot_cost_reduction`).

    Doc Aurlock, Grizzled Genius: "Plotting cards from your hand costs {2}
    less." Plot (702.171a) is a special action (116.2k), so neither
    `spell_cost_reduction` nor `ability_cost_reduction` is asked when it is
    priced; this is. Several add up, as every cost reduction does. The total is
    clamped against the plot cost's generic part by `suspend.plot_price`.
    """
    total = 0
    for obj, static in _active_player_statics(state, "plot_cost_reduction"):
        if _reaches_player(obj, static, pid):
            total += max(0, _static_value(state, static.get("amount"), obj))
    return total


def blitz_cost_reduction(state: GameState, pid: int) -> int:
    """How much less generic mana ``pid`` pays for a blitz cost (`blitz_cost_reduction`).

    Henzie "Toolbox" Torre: "Blitz costs you pay cost {1} less for each time
    you've cast your commander from the command zone this game."
    `plot_cost_reduction`'s shape for a spell line: the discount belongs to the
    *cost being paid* rather than to the spell, so `spell_cost_reduction`'s
    filter -- which reads what a spell is -- cannot say it. Asked only on a line
    that pays a blitz cost, granted (`Action.blitzed`) or printed (`evoked`
    under `evoke_label: "blitz"`), by `casting._cast_variant` and `Game._cast`
    alike. Several add up; the total is netted into the line's generic part
    with every other discount and clamped at zero there (601.2f), so it never
    reaches a coloured pip.
    """
    total = 0
    for obj, static in _active_player_statics(state, "blitz_cost_reduction"):
        if _reaches_player(obj, static, pid):
            total += max(0, _static_value(state, static.get("amount"), obj))
    return total


def search_forbidden(state: GameState, searcher: int, cause_controller: int | None) -> bool:
    """May ``searcher`` not search their own library right now (`cant_search_library`)?

    Ashiok, Dream Render: "Spells and abilities your opponents control can't
    cause **their controller** to search **their** library." Only the case where
    the searcher is the controller of the spell or ability doing the asking: my
    Path to Exile making an opponent search is not named, and neither is an
    opponent's effect searching somebody else's library -- the caller asks this
    only about the searcher's own library.
    """
    if cause_controller is None or cause_controller != searcher:
        return False
    return any(
        _reaches_player(obj, static, searcher)
        for obj, static in _active_player_statics(state, "cant_search_library")
    )


def forced_discard_or_sacrifice_barred(
    state: GameState, pid: int, cause_controller: int | None
) -> bool:
    """May a spell or ability ``cause_controller`` controls not make ``pid`` discard or sacrifice?

    Tamiyo, Collector of Tales: "Spells and abilities your opponents control
    can't cause you to discard cards or sacrifice permanents." Keyed on who
    controls the *cause*, the fact `primitives.discard_cards`' ``caused_by``
    already carries for Orvar: ``None`` (the cleanup discard, a cost the player
    pays for their own spell) is nobody's doing and is never barred, and neither
    is ``pid``'s own spell. Any other seat is an opponent (102.2).
    """
    if cause_controller is None or cause_controller == pid:
        return False
    return any(
        _reaches_player(obj, static, pid)
        for obj, static in _active_player_statics(
            state, "opponents_cant_force_discard_or_sacrifice"
        )
    )


def draw_replacements(state: GameState, pid: int) -> list[tuple[int, int]]:
    """The ``replace_draw`` statics that apply to ``pid``'s next draw right now.

    Thought Reflection: "If you would draw a card, draw two cards instead." Bard,
    King of Dale and Alhammarret's Archive add "except the first one you draw in
    each of your draw steps", which is ``except_first_in_draw_step``.

    Each entry is ``(source oid, draw_multiplier)``. The oid is the identity
    `replacements.draw` uses to keep 614.5 -- a replacement never applies twice
    to the same event, so the draws a doubler produced are not doubled by that
    doubler again, while a *second* doubler (a different oid) still applies to
    each of them, which is how two compound (616.1).

    Asked **per draw**, never once for a batch, because the exemption moves:
    the answer for the first card of a draw step is not the answer for the
    second (121.2 -- each card drawn is its own draw).
    """
    out: list[tuple[int, int]] = []
    for obj, static in _active_player_statics(state, "replace_draw"):
        if not _reaches_player(obj, static, pid):
            continue
        if static.get("except_first_in_draw_step") and _first_draw_of_draw_step(state, pid):
            continue
        out.append((obj.oid, int(static.get("draw_multiplier", 1))))
    return out


def wins_on_empty_draw(state: GameState, pid: int) -> bool:
    """Does ``pid`` win instead of drawing from an empty library?

    Jace, Wielder of Mysteries and Laboratory Maniac: "If you would draw a card
    while your library has no cards in it, you win the game instead."

    A plain yes/no rather than a multiplier, because the replacement has no
    size -- it substitutes a different outcome for the draw rather than scaling
    it, which is exactly why it could not be spelled as a `replace_draw` whose
    only key is a number the loader refuses below 2.

    Read in `replacements._draw_one`, the seam every post-opening-hand draw
    passes through one card at a time, so it applies to a `draw` op, the draw
    step, and a `draw` rider on somebody else's card alike.
    """
    return any(not static.get("effects") for _, static in empty_draw_replacements(state, pid))


def empty_draw_replacements(
    state: GameState, pid: int
) -> list[tuple[GameObject, Mapping[str, Any]]]:
    """Every active `replace_empty_draw` static that reaches ``pid``, with its source.

    Two shapes share the static. Without `effects` it is Laboratory Maniac's
    "you win the game instead" (`wins_on_empty_draw`). With them it is Out of
    the Tombs' "instead return a creature card from your graveyard to the
    battlefield. If you can't, you lose the game": the effects are the
    "instead", run as the static's controller with its source, and the "if you
    can't" is an ordinary `if` inside them.

    A list rather than a yes/no because two of them applying to the same draw
    is a choice the drawing player makes (616.1), which `replacements._draw_one`
    asks when there is more than one.
    """
    return [
        (obj, static)
        for obj, static in _active_player_statics(state, "replace_empty_draw")
        if _reaches_player(obj, static, pid)
    ]


def mill_multiplier(state: GameState, pid: int) -> int:
    """How many times over ``pid`` mills, right now (`replace_mill`).

    Bruvac the Grandiloquent: "If an opponent would mill one or more cards, they
    mill twice that many cards instead." Fraying Sanity says it of one player.

    Returns a single factor rather than `draw_replacements`' list of
    ``(source, multiplier)`` pairs, and the difference is a rules one rather
    than a convenience. 701.13a makes milling N cards **one** event, where 121.2
    makes drawing N cards N separate draws -- so a mill is replaced once, in
    place, by multiplying its count, and there is no per-card recursion for
    614.5 to guard against. Two Bruvacs are two different replacements applying
    to the same event, so they compound (616.1) to four, which is the product
    taken here; and because each source is visited once, none applies twice.
    """
    factor = 1
    for obj, static in _active_player_statics(state, "replace_mill"):
        if not _reaches_player(obj, static, pid):
            continue
        factor *= max(1, int(static.get("mill_multiplier", 1)))
    return factor


def surveil_additions(state: GameState, pid: int) -> list[tuple[GameObject, int, bool]]:
    """The ``replace_surveil`` statics that enlarge ``pid``'s next surveil.

    Enhanced Surveillance: "You may look at an additional two cards each time
    you surveil." Each entry is ``(source, surveil_addend, surveil_optional)``
    in battlefield order, and the caller -- `op_surveil`, the only place a
    surveil's number lives -- asks each optional one and sums what is taken.

    A list rather than `mill_multiplier`'s folded number because the "may" is
    per static: two Enhanced Surveillances are two choices, each of two cards,
    and the cards they add are one surveil (701.25a), not two.
    """
    out: list[tuple[GameObject, int, bool]] = []
    for obj, static in _active_player_statics(state, "replace_surveil"):
        if _reaches_player(obj, static, pid):
            out.append(
                (obj, max(0, int(static.get("surveil_addend", 0))), bool(static.get("surveil_optional")))
            )
    return out


def proliferate_times(state: GameState, pid: int) -> int:
    """How many proliferates one "proliferate" by ``pid`` becomes (`replace_proliferate`).

    Tekuthal, Inquiry Dominus: "If you would proliferate, proliferate twice
    instead." Proliferate (701.27a) is an action with no number in it, so the
    replacement is to *perform it again* -- each time with its own choice, the
    second seeing the counters the first added. Two Tekuthals are two
    replacements of the same event, each applying once (614.5) to the event the
    other produced (616.1), so one proliferate becomes four: the product, as in
    `mill_multiplier`.
    """
    times = 1
    for obj, static in _active_player_statics(state, "replace_proliferate"):
        if _reaches_player(obj, static, pid):
            times *= 2
    return times


def explore_times(state: GameState, oid: int) -> int:
    """How many explores one "explores" by ``oid`` becomes (`replace_explore`).

    Topography Tracker: "If a creature you control would explore, instead it
    explores, then it explores again." Explore (701.40a) is an action with no
    number in it, so -- as for `proliferate_times` -- the replacement is to
    *perform it again*: each repetition reveals its own card and fires its own
    EXPLORED. Unlike Tekuthal it is about an **object**, the exploring
    permanent, so it is matched through ``affects`` against the explorer as it
    is when the explore would happen. Two Trackers compound to four (616.1),
    each applying once (614.5) to the events the other produced: the product.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return 1
    times = 1
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "replace_explore":
            continue
        if _matches(state, obj, source_obj, static.get("affects")):
            times *= 2
    return times


def _first_draw_of_draw_step(state: GameState, pid: int) -> bool:
    """Would the card ``pid`` is about to draw be the first of *their* draw step?

    "Your draw steps": only the active player has one, so an opponent drawing
    during it is never exempt. And "the first one you **draw**", a card rather
    than the turn-based action: if that draw was skipped or dredged, whatever
    card is drawn first in the step is still the first.
    """
    return (
        state.step is Step.DRAW
        and state.active_player == pid
        and state.cards_drawn_this_draw_step.get(pid, 0) == 0
    )


def player_doubles_land_mana(state: GameState, pid: int) -> bool:
    """Vorinclex: "whenever you tap a land for mana, add one mana of any type
    that land produced"."""
    return _player_static(state, pid, "double_land_mana")


#: The permanent each doubling static is printed about, as a predicate over the
#: tapped permanent's *current* types. The filter used to be the inline
#: ``is_land`` at each mana choke point, which made "a land" the only sentence
#: the engine could say: Kinnan, Bonder Prodigy prints the same line with one
#: word changed ("**nonland** permanent") and had no spelling at all. Keyed by
#: effect name rather than carried as an author-written selector because the
#: printed class is what names the card -- an author who writes
#: `double_nonland_mana` cannot then also claim it is about lands -- and because
#: a third member ("a permanent", Mana Reflection) is one line here.
_MANA_DOUBLER_CLASS: Mapping[str, Any] = {
    "double_land_mana": lambda tapped: "Land" in tapped.types,
    "double_nonland_mana": lambda tapped: "Land" not in tapped.types,
}


def player_doubles_mana_from(state: GameState, pid: int, oid: int) -> bool:
    """Does a doubling static apply to the mana ``pid`` gets from tapping ``oid``?

    Vorinclex ("whenever you tap a land for mana, add one mana of any type that
    land produced") and Kinnan, Bonder Prodigy, which is that printed sentence
    about a **nonland** permanent. Both are triggered mana abilities (605.1b):
    they resolve immediately and never use the stack (605.4a), so they are
    answered here at the mana choke point rather than queued -- mana that
    arrives on the stack arrives after the payment it was printed to pay for.

    Read against the tapped permanent's *current* characteristics, so a
    creature-land animated this turn is a land for Vorinclex and is not a
    nonland permanent for Kinnan. One permanent is never both, so the two
    statics cannot stack on the same tap; two Kinnans still only double, which
    is the same simplification `mana_produced` already makes for two
    Vorinclexes.

    The "of any type that permanent produced" half is `mana_produced`'s job and
    is unchanged: whatever the option yielded is doubled in place rather than
    offering a free choice of type, because a mana ability cannot ask. Recorded
    in ``docs/rules-coverage.md``.
    """
    tapped: Any = None
    for effect, matches in _MANA_DOUBLER_CLASS.items():
        for source, static in _active_player_statics(state, effect):
            if not _reaches_player(source, static, pid):
                continue
            if tapped is None:
                tapped = chars(state, oid)
            if matches(tapped):
                return True
    return False


def mana_added_on_tap(
    state: GameState, pid: int, oid: int, produced: Sequence[int], *, tapping: bool = True
) -> list[tuple[int, tuple[int, ...]]]:
    """What ``add_mana_on_tap`` statics add when ``pid`` taps ``oid`` for mana.

    Crypt Ghast: "Whenever you tap a Swamp for mana, add an additional {B}." A
    triggered mana ability (605.1b): it triggers off a mana ability and resolves
    immediately, never using the stack (605.4a), so it is answered here at the
    mana choke point beside `player_doubles_land_mana` rather than queued.

    Returns ``(source oid, mana)`` pairs, one per applicable static, so the pool
    can tag each pip with the permanent whose ability made it -- the Ghast, not
    the Swamp. Two Ghasts add two {B}: each is its own triggered ability.

    ``tapped_permanent`` is matched against the tapped permanent's *current*
    characteristics, so a land Urborg, Tomb of Yawgmoth has made a Swamp is a
    Swamp. ``affects_player`` names whose taps count -- "you" for Crypt Ghast,
    "any" for "whenever a Forest is tapped for mana, its controller adds"
    (Vernal Bloom). The mana always goes to the player who tapped.

    ``attached`` is the Aura form -- Wild Growth's "whenever enchanted land is
    tapped for mana". It is checked against ``source.attached_to`` rather than
    against the tapped permanent's characteristics, because it names *one*
    permanent and every other key names a class: written as Vernal Bloom's
    ``{"types": ["Land"]}`` the card would pay out for every land its controller
    taps, which is a different and far larger card. An Aura attached to nothing
    matches nothing, which is the same answer a state-based action is about to
    give by binning it.

    ``produced`` is what the tap made -- the mana ability's option as the solver
    or the payment will add it -- and is read by the one key that describes the
    *tap* rather than the permanent: Forsaken Monument's "whenever you tap a
    permanent **for {C}**" is ``{"produced": "{C}"}``, met when the tap made at
    least one of that mana. Once per tap however much of it there was: a Sol
    Ring's {C}{C} is one tap for {C}, so one more {C}. It may also be
    ``{"chosen_color_of": "self"}`` -- Caged Sun's "mana **of the chosen
    color**" -- read off the source as the mana is made, and met by nothing
    while the source has chosen no colour.

    ``tapping`` is whether the mana ability being activated has {T} in its cost
    (106.12). A static only answers an ability that does not tap when its
    ``tapped_permanent`` says ``"any_mana_ability": true``: Caged Sun's
    "whenever **a land's ability causes you to add**" mana counts Molten
    Slagheap's remove-counters ability, which Crypt Ghast's "whenever you tap
    a Swamp for mana" does not.
    """
    return [
        (source.oid, _mana_added(source, static.get("add_mana", "")))
        for source, static in _tap_statics(state, pid, oid, produced, tapping=tapping)
        if not _adds_any_color(static)
    ]


def any_color_added_on_tap(
    state: GameState, pid: int, oid: int, produced: Sequence[int]
) -> list[int]:
    """The sources of the ``add_mana_on_tap`` statics that add **one mana of
    any color** when ``pid`` taps ``oid`` for mana, one oid per pip.

    Regal Behemoth: "Whenever you tap a land for mana while you're the monarch,
    add an additional one mana of any color." The colour is chosen as the
    triggered mana ability resolves (605.1b), so it is not a production tuple
    `mana_added_on_tap` could return. Matched by the same walk; the payment
    solver offers every colour (`costs._sources_of`) and a by-hand activation
    asks (`Game._activate_mana`), and both name the pick to
    `costs.activate_mana_ability` as ``extra_colors``.
    """
    return [
        source.oid
        for source, static in _tap_statics(state, pid, oid, produced)
        if _adds_any_color(static)
    ]


def _adds_any_color(static: Mapping[str, Any]) -> bool:
    add_mana = static.get("add_mana")
    return isinstance(add_mana, Mapping) and "any_color" in add_mana


def _tap_statics(
    state: GameState, pid: int, oid: int, produced: Sequence[int], *, tapping: bool = True
) -> list[tuple[Any, Mapping[str, Any]]]:
    """Every ``add_mana_on_tap`` static that applies to this tap, with its
    source: the matching half of `mana_added_on_tap`, shared with
    `any_color_added_on_tap` so the two cannot disagree about what applies."""
    out: list[tuple[Any, Mapping[str, Any]]] = []
    tapped: Any = None
    for source, static in _active_player_statics(state, "add_mana_on_tap"):
        if not _reaches_player(source, static, pid):
            continue
        wanted = static.get("tapped_permanent") or {}
        if not tapping and not wanted.get("any_mana_ability"):
            continue
        if wanted.get("attached") and source.attached_to != oid:
            continue
        if tapped is None:
            tapped = chars(state, oid)
        if not all(t in tapped.types for t in wanted.get("types", [])):
            continue
        if not all(t in tapped.supertypes for t in wanted.get("supertypes", [])):
            continue
        subtypes = wanted.get("subtypes", [])
        if subtypes and not any(t in tapped.subtypes for t in subtypes):
            continue
        if (tapped_for := wanted.get("produced")) is not None and not _made(
            source, tapped_for, produced
        ):
            continue
        out.append((source, static))
    return out


def _made(source: Any, tapped_for: Any, produced: Sequence[int]) -> bool:
    """Did the mana ability make at least one of ``tapped_for``?

    A literal symbol (Forsaken Monument's ``"{C}"``) or the source's chosen
    colour (Caged Sun's ``{"chosen_color_of": "self"}``). A source that has
    chosen nothing is met by no mana at all, rather than by every colour.
    """
    if isinstance(tapped_for, Mapping):
        colors = resolve_chosen_color_list([tapped_for], source)
        if not colors:
            return False
        tapped_for = "".join(f"{{{c}}}" for c in colors)
    return all(produced[i] >= 1 for i, n in enumerate(parse_mana_production(tapped_for)) if n)


def _mana_added(source: Any, add_mana: Any) -> tuple[int, ...]:
    """The mana one ``add_mana_on_tap`` static adds, as a production tuple.

    Almost always the literal the card printed. ``{"chosen_color_of": "self"}``
    is Utopia Sprawl's "one mana of the chosen color", where the symbol is a
    question about the Aura and cannot be known until the colour has been
    chosen. The same spelling and the same reader as the ``add_mana`` *op*, so
    one card cannot mean two things by it.

    A source that has chosen no colour yet adds **nothing** -- the match-nothing
    default the chosen colour has everywhere else, and the only safe answer here,
    since this runs inside cost payment where nothing may stop to ask (605.1a).
    """

    if isinstance(add_mana, Mapping):
        colors = resolve_chosen_color_list([add_mana], source)
        return parse_mana_production("".join(f"{{{c}}}" for c in colors))
    return parse_mana_production(str(add_mana))


def players_freezing_opponent_lands(state: GameState) -> frozenset[int]:
    """Everyone whose ``freeze_opponent_lands`` static is on the battlefield.

    Returned as a set of players rather than asked per-player, because the
    question at the mana choke point is "does *anybody but this land's
    controller* have it", and asking once is cheaper than asking per opponent
    inside a payment.
    """
    return frozenset(
        obj.controller for obj, _ in _active_player_statics(state, "freeze_opponent_lands")
    )


def players_doubling_land_triggers(state: GameState) -> frozenset[int]:
    """Everyone whose ``double_land_triggers`` static is on the battlefield.

    Ancient Greenwarden. Shaped like `players_freezing_opponent_lands` and read
    by `triggers._land_trigger_doublers`, which owns the much narrower question
    of *which* event doubles; this owns only who is switched on, so the
    "as long as…" gate lives in one place with the other six.
    """
    return frozenset(
        obj.controller for obj, _ in _active_player_statics(state, "double_land_triggers")
    )


def maximum_hand_size(state: GameState, pid: int) -> int | None:
    """This player's maximum hand size, or ``None`` for no maximum (402.2, 514.1).

    Seven unless an effect says otherwise. Three kinds of effect say otherwise:
    the ``no_hand_limit`` static (Reliquary Tower, Thought Vessel), the
    ``maximum_hand_size`` static that sets a number (Twenty-Toed Toad's "Your
    maximum hand size is twenty"), and the one-shot
    `PlayerState.has_no_maximum_hand_size` (Sea Gate Restoration's "for the rest
    of the game"), which outlives the spell that wrote it.

    **The newest applicable effect wins.** A hand-size effect changes a game
    rule rather than an object, and 613.11 applies those after every other
    continuous effect, in timestamp order -- so a later "is twenty" overwrites
    an earlier "no maximum", and a later "no maximum" overwrites an earlier
    "is twenty". A static's timestamp is its source's (`static_timestamp`,
    613.7a-c); the one-shot's is the moment it resolved
    (`PlayerState.no_maximum_hand_size_timestamp`). Two effects sharing a
    timestamp -- two statics on one permanent, or permanents that arrived
    together, whose order 613.7e would have the active player choose -- resolve
    to the larger maximum, no maximum being the largest: the choice is not
    modelled, and the reading that never discards a card the other would keep
    is the one that cannot take something the printed cards give.

    Every reader of the hand limit asks here, so the cleanup step and
    `player_has_no_hand_limit` cannot disagree.
    """
    player = state.players[pid]
    # (timestamp, unlimited, size): `max` picks the newest, and on a tie the
    # unlimited one, then the larger number.
    best: tuple[int, bool, int] | None = None
    if player.has_no_maximum_hand_size:
        best = (player.no_maximum_hand_size_timestamp, True, 0)
    for obj, static in _active_player_statics(state, "no_hand_limit"):
        if _reaches_player(obj, static, pid):
            candidate = (static_timestamp(obj), True, 0)
            best = candidate if best is None else max(best, candidate)
    for obj, static in _active_player_statics(state, "maximum_hand_size"):
        if not _reaches_player(obj, static, pid):
            continue
        size = max(0, _static_value(state, static.get("amount"), obj))
        candidate = (static_timestamp(obj), False, size)
        best = candidate if best is None else max(best, candidate)
    if best is None:
        return MAX_HAND_SIZE
    _, unlimited, size = best
    return None if unlimited else size


def player_has_no_hand_limit(state: GameState, pid: int) -> bool:
    """Whether this player has no maximum hand size (402.2, 514.1).

    Reliquary Tower, Thought Vessel, Nezahal, and the one-shot
    `PlayerState.has_no_maximum_hand_size`. Written as a player-wide static
    like ``extra_land_drops`` rather than as a characteristic, because it is a
    fact about the *player* and there is no object for it to attach to.

    The answer is `maximum_hand_size`'s, not a walk of its own: a newer
    ``maximum_hand_size`` static sets a number over an older "no maximum", and
    a second walk that ignored it would say the limit is gone while cleanup
    still trimmed the hand.
    """
    return maximum_hand_size(state, pid) is None


def player_has_hexproof(state: GameState, pid: int) -> bool:
    """Whether this player has hexproof (702.11d).

    "You have hexproof" -- Metropolis Reformer, Leyline of Sanctity. The player
    can't be the target of spells or abilities their **opponents** control;
    their own and a teammate's still reach them, which is the whole difference
    from shroud and from protection. Read by `targeting._player_allowed`, the
    one place a seat is offered as a target, so declaring and the 608.2b
    re-check both see it.

    Two sources answer it: the static, and the timed `PlayerHexproof` a
    one-shot installs (Lazotep Plating's "you … gain hexproof until end of
    turn"), which the cleanup step sweeps.
    """
    if any(entry.player == pid for entry in state.player_hexproofs):
        return True
    return _player_static(state, pid, "player_hexproof")


def player_pays_life_for_black(state: GameState, pid: int) -> bool:
    """Whether every ``{B}`` in a cost this player pays may be paid with 2 life.

    K'rrik, Son of Yawgmoth: "For each {B} in a cost, you may pay 2 life rather
    than pay that mana." A fact about the *payer*, read wherever a cost is
    priced -- the cast line in `casting._cast_variant` and `Game._cast`, and
    every other cost through `costs.can_pay` / `costs.pay` -- by turning each
    black pip into a Phyrexian one with `ManaCost.black_as_phyrexian`.
    """
    return _player_static(state, pid, "black_mana_as_phyrexian")


def player_spends_mana_as_any_color(
    state: GameState, pid: int, card: CardDef | None = None
) -> bool:
    """Whether every coloured pip this player pays may be paid with any mana.

    **A spell filter**, `affects_spells`, is Oath of Nissa: "You may spend mana
    as though it were mana of any color **to cast planeswalker spells**." That
    is a claim about a spell being cast, so it is answered only when ``card``
    -- the face being cast -- is passed and matches the printed filter. The
    two cast-line sites (`casting._cast_variant` and `Game._cast`) pass it;
    every other cost (`costs.spendable_requirement`, `costs.affordable_mana`:
    activated abilities, "unless pays", madness and the rest) asks without one
    and so is loosened only by an unfiltered static -- a planeswalker's own
    loyalty-free activations, or any other ability, are not "casting".

    Chromatic Orrery: "You may spend mana as though it were mana of any color."
    The unrestricted twin of the permission `permission.playable_any_color`
    already carries -- Elder Brain's "you may spend mana as though it were mana
    of any color **to cast it**", which rides on one card some effect made
    playable. This one rides on nothing: it is a fact about the *payer*, so it
    reaches every cost that player pays, and it is read in the same places
    `player_pays_life_for_black` is -- the cast line in `casting._cast_variant`
    and `Game._cast`, and `costs.ability_mana` / `costs.most_life_for_mana` for
    every other cost.

    **Activated abilities are the half that is easy to lose.** A version that
    loosened only spell costs is a different card: an Orrery's own
    ``{5}, {T}`` line, an equip, a morph, "unless its controller pays {B}" --
    all of them are costs this player pays, and all of them are loosened.

    Colourless mana counts (the Mycosynth Lattice ruling: mana spent as though
    it were of a colour is spent as that colour), and ``{C}`` in a cost does
    not, because colourless is not a colour. Both fall out of
    `ManaCost.as_any_color`, which is what does the reading.
    """
    for obj, static in _active_player_statics(state, "spend_mana_as_any_color"):
        if not _reaches_player(obj, static, pid):
            continue
        filt = static.get("affects_spells")
        if not filt:
            return True
        if card is not None:
            resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, obj), obj)
            if _matches_printed(card, resolved):
                return True
    return False


def retained_mana_symbols(state: GameState, pid: int) -> frozenset[str]:
    """The mana symbols this player does not lose as steps and phases end.

    Leyline Tyrant: "You don't lose unspent red mana as steps and phases end."
    Omnath, Locus of Mana says it of green and Upwelling of every type for every
    player. The exception 500.4 itself names: the pool empties at the end of
    each step and phase *unless* an effect says otherwise, and this is that
    effect. Read by `GameState.empty_all_mana_pools` -- the one place a pool
    empties as a step ends -- and by nothing else, so "loses all unspent mana"
    (Mana Short, a player leaving the game) still takes everything.

    Player-wide and continuous: it asks the battlefield at each boundary, so the
    mana is kept across turns for exactly as long as the permanent stays, and
    the first boundary after it leaves empties the pool. A union over every
    active static reaching ``pid``, since two of them keep both sets.
    """
    return retained_mana_by_player(state).get(pid, frozenset())


def retained_mana_by_player(state: GameState) -> dict[int, frozenset[str]]:
    """:func:`retained_mana_symbols` for every seat, from one battlefield walk.

    The shape the step boundary wants: it empties every pool at once, and
    walking the battlefield once per seat at every boundary of every turn is
    the cost the games playing none of these cards would pay for nothing.
    """
    kept: dict[int, set[str]] = {}
    for obj, static in _active_player_statics(state, "mana_retention"):
        symbols = static.get("colors") or ()
        for player in state.players:
            if _reaches_player(obj, static, player.pid):
                kept.setdefault(player.pid, set()).update(symbols)
    return {pid: frozenset(symbols) for pid, symbols in kept.items()}


def colorless_instead_players(state: GameState) -> frozenset[int]:
    """The seats whose unspent mana becomes colorless instead of being lost.

    Kruphix, God of Horizons, Horizon Stone and Omnath, Locus of the Void: "If
    you would lose unspent mana, that mana becomes colorless instead." A
    replacement (614.1a) on the emptying 500.4 and 106.4 describe, read by
    `GameState.empty_all_mana_pools` beside :func:`retained_mana_by_player` and
    from one battlefield walk for that function's reason.

    The difference from `mana_retention` is the colour, and it matters: kept
    red mana still pays {R}, and converted mana pays only generic costs and {C}.
    The two compose -- a pip `mana_retention` keeps is never lost, so it is
    never converted.
    """
    seats: set[int] = set()
    for obj, static in _active_player_statics(state, "mana_becomes_colorless"):
        for player in state.players:
            if _reaches_player(obj, static, player.pid):
                seats.add(player.pid)
    return frozenset(seats)


def player_skips_draw_step(state: GameState, pid: int) -> bool:
    """Whether any ``skip_draw_step`` static stops this player's turn-based draw.

    Necropotence, Yawgmoth's Bargain, Solitary Confinement. Player-wide like
    `player_has_no_hand_limit` and read at the same kind of place -- the turn
    walk, in `turn._draw_step` -- because a step that does not happen is a fact
    about the turn rather than a characteristic of any permanent.

    What it does **not** suppress is the step itself. 505.1 still has a draw
    step; only its turn-based action (504.1) is skipped, so
    ``EventType.DRAW_STEP`` still fires and the abilities that watch for the
    step -- Sagas' lore tick, "at the beginning of your draw step" triggers --
    keep working under a Necropotence. Suppressing the event too is the tempting
    one-line version and is a different game: it would silently stop a Saga
    advancing, and nothing on screen would say why.

    Only the *turn-based* draw. A `draw_cards` op resolving from a spell is
    untouched, which is what the printed card says -- Necropotence's own
    controller may still cast Ancestral Recall.
    """
    return _player_static(state, pid, "skip_draw_step")


def player_skips_extra_turn(state: GameState, pid: int) -> bool:
    """Whether a ``skip_extra_turn`` static makes this player skip an extra turn.

    Trouble in Pairs: "If an opponent would begin an extra turn, that player
    skips that turn instead." Read by `turn._take_extra_turn` at the moment a
    scheduled extra turn would begin, which is when a replacement effect applies
    (614.10) -- not by the `extra_turn` op, whose job is only to schedule.

    Only **extra** turns. The printed line is inert against the ordinary turn
    order, and nothing else reads this, so there is no path by which it could
    skip one.
    """
    return _player_static(state, pid, "skip_extra_turn")


def player_must_attack_with_one(state: GameState, pid: int) -> bool:
    """Whether a ``must_attack_with_at_least_one_creature`` static binds ``pid``.

    Seeker of Slaanesh: "Each opponent must attack with at least one creature
    each combat if able." A requirement on the player's declaration, not on any
    creature, so it answers for a seat; `combat.attack_with_one_unmet` decides
    whether the declaration being built obeys it.
    """
    return _player_static(state, pid, "must_attack_with_at_least_one_creature")


def attack_forbidden(state: GameState, oid: int) -> bool:
    """Is this creature under a global "can't attack" static?

    Stormtide Leviathan's "creatures without flying or islandwalk can't
    attack". Unlike every other static, its filter routinely names creatures its
    controller does not control -- the card is a lock on the whole table -- so
    `affects` here is written with an explicit ``controller: "any"``.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "cant_attack":
            continue
        # Asked again with the creature in hand: a condition reading derived
        # characteristics was deferred by `_battlefield_statics` (Rhonas).
        if _matches(state, obj, source_obj, static.get("affects")) and _static_active(
            state, source_obj, static, affected=obj
        ):
            return True
    return False


def attack_defender_forbidden(
    state: GameState, oid: int, defender: int, *, permanent: int | None = None
) -> bool:
    """May this creature **not** attack ``defender``, or a planeswalker they control?

    Combat Calligrapher -- "Inklings can't attack you or planeswalkers you
    control." A prohibition that is a *continuous ability of a permanent*,
    scoped to one seat and filtered on the attacking creature's
    characteristics. None of the three near misses is that shape.

    Written as `attack_tax`'s twin, with the price taken out: `affects` says
    which creatures are stopped and the static's own controller is the seat they
    are stopped from attacking -- "creatures can't attack **you**" is the same
    sentence in both, once as a toll and once as a wall.
    `cant_attack`/`attack_forbidden` is the wrong one because no defender is in
    the question at all, so an Inkling under it could not attack *anybody* --
    strictly stronger than the printed line, and it would switch off
    Calligrapher's own second ability, which hands opponents Inklings expressly
    to keep them swinging at each other. The `cant_attack_player` op has the
    right scope and carries no creature filter at all, and its `duration` is
    required precisely because it is a resolving one-shot with no permanent to
    hang off, so it cannot be a creature's continuous ability.

    **Planeswalkers are included here**, which is the opposite answer from that
    op, and it is opposite for the reason goad's is opposite to Ghostly
    Prison's: the answer follows the printed sentence rather than a house rule.
    "You can't attack that player" is 506.2's reading -- attacking somebody's
    planeswalker is not attacking them -- and the sentence *this* effect exists
    for says "or planeswalkers you control" out loud, so neither half is
    inferred. A planeswalker's controller **is** the defending player (506.2)
    and `combat.legal_permanent_defenders` passes it, so the one seat test
    below covers the walker as well as the chair, exactly as goad's does.

    ``player_only`` on the static takes the walkers back out, for the sentence
    that names only "you" -- Queen Mother Ramonda's "creatures with power 2 or
    less can't attack you". ``permanent`` is the planeswalker or battle being
    attacked, ``None`` for an attack on the player, and such a static is
    consulted only for the latter (506.2, 508.1).

    The filter reads the attacker **as it now is** (``derived``): a restriction
    on declaring attackers is no layer (613), and "creatures with power 2 or
    less" is a fact about the creature at declaration -- an anthem lifts a 2/2
    over the wall, a shrink drops a 4/4 under it.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "cant_attack_you":
            continue
        # The wall protects the seat the permanent is under -- the line
        # `attack_tax` already draws, and the whole shape of the family.
        if source_obj.controller != defender:
            continue
        if permanent is not None and static.get("player_only"):
            continue
        if _matches(state, obj, source_obj, static.get("affects"), derived=True):
            return True
    return False


def defender_waived(state: GameState, oid: int) -> frozenset[int] | None:
    """May this creature attack as though it didn't have defender -- and whom?

    Felothar's "creatures you control can attack as though they didn't have
    defender", Assault Formation's and Wakestone Gargoyle's timed form, and
    Weathered Sentinels' "can attack players who attacked you during their last
    turn as though it didn't have defender". The creature keeps the keyword for
    every other reader -- a "creature with defender" filter, an anthem for
    walls -- which is why `lose_keyword` cannot say any of them.

    ``None`` means no waiver applies. `ALL_DEFENDERS` means any attack the
    creature could otherwise make: a `TempEffect(kind="attack_despite_defender")`
    on it (the op), or a static with no ``defending``. Otherwise the seats a
    ``defending`` static names, relative to its controller -- the creature may
    attack only those players, and none of their planeswalkers or battles.
    Several statics' seats are united; an unrestricted waiver beats them all.

    `affects` is read off the creature as it now is (``derived``): attacking is
    no layer, so a wall that became a creature this turn is one of "creatures
    you control".
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return None
    if any(temp.kind == "attack_despite_defender" for temp in obj.until_eot):
        return ALL_DEFENDERS
    seats: set[int] = set()
    found = False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "attack_despite_defender":
            continue
        if not _matches(state, obj, source_obj, static.get("affects"), derived=True):
            continue
        if not _static_active(state, source_obj, static, affected=obj):
            continue
        word = static.get("defending")
        if word is None:
            return ALL_DEFENDERS
        found = True
        seats |= _defending_seats(state, source_obj.controller, str(word))
    return frozenset(seats) if found else None


#: `defender_waived`'s answer for a waiver naming nobody: every player.
ALL_DEFENDERS: frozenset[int] = frozenset({-1})


def assigns_damage_by_toughness(state: GameState, oid: int) -> bool:
    """Does this creature assign combat damage equal to its toughness?

    Rule 510.1a: "each creature assigns combat damage equal to its power",
    unless an effect says it "assigns combat damage equal to its toughness
    rather than its power" -- Doran, Assault Formation, Felothar the Steadfast,
    and Baldin, Century Herdmaster's "during your turn, each creature …". A
    substitution at assignment and nothing else: the creature's power is
    untouched for every other reader, which is why neither `buff` nor `set_pt`
    can say it.

    Two sources. The timed one is a `TempEffect(kind="combat_damage_by_toughness")`
    on the creature (Walking Bulwark, the op of the same name). The continuous
    one is the `combat_damage_by_toughness` static, its `affects` read off the
    creature as it now is (``derived``): combat damage is no layer, so a land
    animated into a creature this turn is one of "each creature you control".
    The static's `condition` is asked per creature, Baldin's ``is_your_turn``
    measured against the static's own controller.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    if any(temp.kind == "combat_damage_by_toughness" for temp in obj.until_eot):
        return True
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "combat_damage_by_toughness":
            continue
        if _matches(
            state, obj, source_obj, static.get("affects"), derived=True
        ) and _static_active(state, source_obj, static, affected=obj):
            return True
    return False


def assigns_damage_as_though_unblocked(state: GameState, oid: int) -> bool:
    """May this creature's controller have it assign its combat damage as
    though it weren't blocked?

    Rule 510.1c-d: a blocked creature assigns its combat damage to the
    creatures blocking it, unless an effect lets it assign that damage "as
    though it weren't blocked" -- Thorn Elemental, Lone Wolf, Rhox, Siege
    Behemoth, and Indomitable Might's "enchanted creature's controller may
    have it …". The `assign_damage_as_though_unblocked` static, its `affects`
    read off the creature as it now is and its `condition` asked per creature.
    This answers only whether the option exists; the choice itself is asked of
    the creature's controller by `combat.deal_combat_damage`.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "assign_damage_as_though_unblocked":
            continue
        if _matches(
            state, obj, source_obj, static.get("affects"), derived=True
        ) and _static_active(state, source_obj, static, affected=obj):
            return True
    return False


def attacked_player_forbidden(
    state: GameState, oid: int, defender: int, *, permanent: int | None = None
) -> bool:
    """Has this creature already attacked ``defender`` this turn, under a static
    saying it may not do so again?

    Port Razer: "This creature can't attack a player it has already attacked
    this turn." A continuous prohibition on the creature, read off the turn
    ledger's per-creature record of the seats it was declared against
    (`TurnLedger.players_attacked_by`), so the second combat Port Razer itself
    grants cannot point it at the same opponent twice.

    **Players only.** The ledger records nothing for an attack on a
    planeswalker or a battle (506.2), and the sentence names a player, so a
    walker or battle that player controls stays attackable -- the card's own
    ruling -- and an earlier attack on a walker does not close its controller.

    The record is the creature's, keyed by oid and dropped when it leaves the
    battlefield (400.7), so a flickered Port Razer has attacked nobody.
    `affects` reads the attacker as it now is (``derived``), the way every
    other attack prohibition does.
    """
    if permanent is not None:
        return False
    seats = state.turn_ledger.players_attacked_by.get(oid)
    if not seats or defender not in seats:
        return False
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "cant_attack_attacked_players":
            continue
        if _matches(state, obj, source_obj, static.get("affects"), derived=True) and (
            _static_active(state, source_obj, static, affected=obj)
        ):
            return True
    return False


def any_defender_attack_prohibition(state: GameState) -> bool:
    """Is there a ``cant_attack_you`` or ``cant_attack_attacked_players``
    static on the battlefield at all?

    The cheap half of `combat.can_attack`'s guard against a creature with
    nowhere left to attack, beside the `attack_restrictions` list test that
    guard already had. The expensive half -- "has this creature any legal
    defender left" -- walks every seat and every planeswalker through
    `attack_target_forbidden`, and is worth asking only in a game that plays one
    of these cards.
    """
    return any(
        static.get("effect") in ("cant_attack_you", "cant_attack_attacked_players")
        for _, static in _battlefield_statics(state)
    )


def attack_tax(
    state: GameState, oid: int, defender: int, *, planeswalker: bool = False
) -> str:
    """The mana a creature's controller must pay to declare it against ``defender``.

    "Creatures can't attack you unless their controller pays {2} for each
    creature they control that's attacking you" -- Propaganda, and the whole
    pillowfort family behind it (Ghostly Prison, Norn's Annex, Sphere of
    Safety).

    Neither near miss can say it. `cant_attack` and the `cant_attack_player` op
    are absolute prohibitions with no cost to them, so a card built on either is
    a *lock* rather than a tax -- strictly stronger than what is printed, and it
    would look entirely normal on screen. `ward` is the only other
    cost-parameterised static and it prices *targeting*, paying out as a
    triggered counter that never reaches the declare-attackers step.

    Returned as a mana string rather than a `Cost`, so this module stays free of
    `costs`, which imports it. Taxes from several permanents add up, which is
    what two Propagandas do.

    The per-creature scaling in the printed text falls out of *where* this is
    charged: the price is settled once per attacker as it is declared, so a
    three-creature attack pays {2} three times, exactly as 508.1g totals it.

    ``planeswalker`` asks about an attack on one of ``defender``'s
    planeswalkers rather than on the player. Only a static written with
    ``or_planeswalkers`` taxes that -- Archangel of Tithes and Sphere of
    Safety say "you **or planeswalkers you control**" out loud, Propaganda does
    not, and attacking a planeswalker is not attacking its controller (506.2),
    so the printed sentence decides it and nothing is inferred.

    A static carrying ``x_per_attacker`` prices ``{X}`` per creature instead:
    X is read off ``oid`` itself (`attacker_x`), so Nils, Discipline
    Enforcer's three-counter creature pays {3} where a one-counter one pays {1}.

    The timed taxes on `GameState.attack_taxes` (the `attack_tax` op, Summon:
    Yojimbo) are added to the same sum, so a Propaganda and a Yojimbo chapter
    together charge {4}.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return ""
    specs: list[Any] = []
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "attack_tax":
            continue
        # The tax protects the seat the permanent is under, which is the whole
        # shape of the card: "creatures can't attack **you**". A planeswalker's
        # controller is the defending player (506.2), so the same seat test
        # covers "planeswalkers you control".
        if source_obj.controller != defender:
            continue
        if planeswalker and not static.get("or_planeswalkers"):
            continue
        if not _matches(state, obj, source_obj, static.get("affects")):
            continue
        x_spec = static.get("x_per_attacker")
        if x_spec is not None:
            # Nils, Discipline Enforcer's {X}, "where X is the number of
            # counters on **that creature**": read off this attacker now, as it
            # is declared (508.1g-h), so the same price goes in the label, the
            # payability check and the charge. X of 0 is a tax of nothing --
            # the creature attacks free, as "unless its controller pays {0}"
            # asks nothing of anybody.
            x = attacker_x(obj, x_spec)
            if x > 0:
                specs.append({"mana": "{" + str(x) + "}"})
            continue
        specs.append(static.get("cost"))
    # The timed form (`structs.AttackTax`), installed by a resolving ability
    # and owned by no permanent. Same seat test; never on a planeswalker,
    # because the sentence names "you" (506.2); and no creature filter,
    # because "creatures can't attack you" names every one of them.
    if not planeswalker:
        specs.extend({"mana": tax.mana} for tax in state.attack_taxes if tax.player == defender)
    return _summed_mana(specs)


def attacker_x(obj: GameObject, spec: Mapping[str, Any]) -> int:
    """The X of an ``x_per_attacker`` tax, read off the attacking creature.

    One leaf, ``counters``: a counter kind, or ``"any"`` for every kind summed
    -- the spelling `counters_had` already uses for "counters on it", where the
    kinds are open-ended and no list of them would be the printed card. Live
    counters, not a snapshot: the tax is determined as the creature is declared
    (508.1g), and a counter placed or removed before then is part of the price.
    """
    kind = str(spec.get("counters", "any"))
    if kind == "any":
        return sum(n for n in obj.counters.values() if n > 0)
    return obj.counter(kind)


def _summed_mana(specs: list[Any]) -> str:
    """Several taxes' `cost` mappings as one mana string.

    The same `cost` mapping ward stores, so every tax goes through one validator
    and there is one place for a price to be written. Summed rather than
    concatenated where they are plain generic, so two Propagandas read as {4}
    instead of an unpayable "{2}{2}".
    """
    generic = 0
    parts: list[str] = []
    for spec in specs:
        inner = str((spec or {}).get("mana") or "").strip() if isinstance(spec, Mapping) else ""
        if inner.startswith("{") and inner.endswith("}") and inner[1:-1].isdigit():
            generic += int(inner[1:-1])
        elif inner:
            parts.append(inner)
    if generic:
        parts.insert(0, "{" + str(generic) + "}")
    return "".join(parts)


def block_tax(state: GameState, oid: int) -> str:
    """The mana a creature's controller must pay to declare it as a blocker.

    "As long as this creature is attacking, creatures can't block unless their
    controller pays {1} for each of those creatures" -- Archangel of Tithes.
    `attack_tax`'s twin at declare-blockers (509.1d), and none of the blocking
    near misses can say it: `cant_block` and the `cant_block` op are absolute,
    and `block_restriction` refuses a blocker by what it *is* with no payment
    path at all. Built on either, the Archangel would be a lock on blocking
    rather than a toll on it.

    No seat test, unlike `attack_tax`: the printed sentence names no player to
    protect, only "creatures", and the `affects` filter is the whole of who
    pays. Charged once per blocking creature, as it is declared -- a creature
    blocks one attacker here, so one block is one creature and one price, which
    is how 509.1d totals "for each of those creatures".
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return ""
    specs = [
        static.get("cost")
        for source_obj, static in _battlefield_statics(state)
        if static.get("effect") == "block_tax"
        and _matches(state, obj, source_obj, static.get("affects"))
    ]
    return _summed_mana(specs)


def block_forbidden(state: GameState, oid: int) -> bool:
    """Is this creature under a "can't block" static?

    Unleash's "this creature can't block as long as it has a +1/+1 counter on
    it", and the plain "can't block" printed on a hundred aggressive commons.
    The exact mirror of `attack_forbidden`, down to reusing `_matches`, and a
    static rather than a `Keyword` for the reason `block_restriction` is one:
    a keyword is a characteristic and this is a permission.

    Unlike `attack_forbidden` this is nearly always self-referential -- the
    static sits on the creature it stops -- but the filter is the same one, so
    a global "creatures your opponents control can't block" costs nothing extra.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "cant_block":
            continue
        # As `attack_forbidden`: a deferred derived condition is answered here.
        if _matches(state, obj, source_obj, static.get("affects")) and _static_active(
            state, source_obj, static, affected=obj
        ):
            return True
    return False


def block_only_refused(state: GameState, blocker_oid: int, attacker_oid: int) -> bool:
    """Does a "can block only creatures with …" static stop this pair?

    Brazen Borrower's "this creature can block only creatures with flying": a
    restriction on the **blocker** (509.1b), naming which attackers it may
    block by an ``attackers`` filter. The mirror of `block_restriction`, which
    sits on the attacker and filters blockers, and the partial form of
    `cant_block`, which is this static with an ``attackers`` filter nothing
    matches.

    ``affects`` names the blockers it binds, read like `block_forbidden`'s. The
    ``attackers`` filter is read on the attacker's derived characteristics, the
    way `block_restriction`'s ``blockers`` is read on the blocker's: a creature
    that was granted flying this turn is a creature with flying. Its
    ``controller`` defaults to ``any`` for that filter's reason -- the attacker
    is an opponent's by definition, so "you" would refuse every block. Two such
    statics on one creature are two restrictions, and an attacker must match
    both.
    """
    blocker = state.objects.get(blocker_oid)
    attacker = state.objects.get(attacker_oid)
    if blocker is None or attacker is None or not blocker.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "can_block_only":
            continue
        # Not a layer (613): a restriction reads the blocker as it now is.
        if not _matches(
            state, blocker, source_obj, static.get("affects"), derived=True
        ) or not _static_active(state, source_obj, static, affected=blocker):
            continue
        spec = {"controller": "any", **dict(static["attackers"])}
        if not _matches(state, attacker, source_obj, spec, derived=True):
            return True
    return False


def _alone_forbidden(state: GameState, oid: int, effect: str) -> bool:
    """Is this creature under a "…alone" static of this kind?

    The shared body of the two below, which differ only in the effect name they
    look for. Deliberately **not** folded into `attack_forbidden` and
    `block_forbidden` with a flag: those two answer "may this creature do it at
    all", and every caller of them treats a `True` as an absolute prohibition.
    A creature that can't attack alone can attack, so it must not be visible to
    that question at all -- which is why this is a separate effect name rather
    than an extra key on `cant_attack`.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != effect:
            continue
        if _matches(state, obj, source_obj, static.get("affects")):
            return True
    return False


def attack_alone_forbidden(state: GameState, oid: int) -> bool:
    """ "This creature can't attack alone" -- may it be the *only* attacker?

    A restriction on the declaration as a whole (508.1c), not on the creature,
    so the answer here is only half of it: this says the creature carries the
    restriction, and `combat.attacks_valid` decides whether the declaration
    being built breaks it.
    """
    return _alone_forbidden(state, oid, "cant_attack_alone")


def block_alone_forbidden(state: GameState, oid: int) -> bool:
    """ "This creature can't block alone" -- may it be its controller's only blocker?

    The mirror of `attack_alone_forbidden`, read by `combat.blocks_valid`
    (509.1b) beside menace and `require_all`, which have the same shape: a
    legality that only exists once the whole declaration does.
    """
    return _alone_forbidden(state, oid, "cant_block_alone")


#: The `affects_spells` keys that read the zone a spell is cast **from**.
CAST_ZONE_KEYS = frozenset({"from_zone", "not_from_zone"})


def cast_zone_matches(filt: Mapping[str, Any], zone: Any) -> bool:
    """Does a cast made from ``zone`` satisfy ``filt``'s zone keys?

    ``from_zone`` names the zone (or zones) the spell must be cast from --
    "spells you cast **from your graveyard**" (Emet-Selch of the Third Seat);
    ``not_from_zone`` the zone(s) it must not be -- "spells you cast **from
    anywhere other than your hand**" (Advanced Reconstruction). Either is one
    zone name or a list of them. A filter with neither matches every zone.

    ``zone`` is the zone the card was cast from, as a `Zone` or its string
    value. 601.2a puts the card on the stack before 601.2f totals its cost, but
    the engine prices before `push_spell` moves the object, so every pricer
    reads the origin straight off the object.
    ``None`` -- a caller that did not say -- fails closed on either key, so a
    new pricing lane that forgets the zone discounts nothing rather than
    everything.
    """
    wanted = filt.get("from_zone")
    refused = filt.get("not_from_zone")
    if wanted is None and refused is None:
        return True
    if zone is None:
        return False
    here = str(getattr(zone, "value", zone))

    def names(spec: Any) -> set[str]:
        return {spec} if isinstance(spec, str) else {str(z) for z in spec}

    if wanted is not None and here not in names(wanted):
        return False
    return not (refused is not None and here in names(refused))


def spell_cost_reduction(
    state: GameState,
    pid: int,
    card: CardDef,
    targets: Sequence[Any] | None = None,
    *,
    zone: Any = None,
    owner: int | None = None,
) -> int:
    """How much less ``pid`` pays for ``card`` because of statics on the board.

    "Creature spells with flying you cast cost {1} less to cast." The card-level
    `cost_reduction` field points the other way -- it discounts the card that
    *carries* it, by counting permanents -- so Warden of Evos Isle cannot be
    written with it. This discounts a **different** card, picked out by that
    card's own printed characteristics.

    The filter is matched against the printed face rather than a permanent,
    which is why it reuses `_matches_printed` and nothing else: the spell is
    still in hand while legality prices it, so there is no board state to read
    and no derived characteristics to recurse into.

    Returns a total, clamped and applied by `cost_reduction.cost_reduction` -- the one
    function both legality and payment already call, so a spell offered at the
    reduced price is also paid at it.

    ``exclude_self`` is the printed word "**other**" -- "other Dragon spells you
    cast cost {1} less" (The Ur-Dragon). It only became sayable, and necessary,
    with the command zone: a commander is cast *out of* the zone its own
    eminence static is collected from, and `Game._cast` prices the spell while
    `obj.zone` is still `COMMAND`, so without this The Ur-Dragon would discount
    its own nine-mana cast by the {1} it prints for everything else. Matched on
    the **card** rather than the object, because this function is handed a
    `CardDef` and never an oid: a singleton format makes the two the same
    question, and the divergence it leaves -- a second physical copy of the same
    card, which no Commander deck may run -- is smaller than threading an oid
    through three pricing call sites that have no use for it.

    ``targeting`` is the clause that reads the **cast** rather than the board --
    "Aura spells you cast *that target enchanted creature*" (Strong Back) -- and
    is matched against the refs the cast chose, as an ordinary static filter
    resolved against this permanent. ``targets`` is ``None`` while the price is
    a gate asked before any target exists, and the clause is read generously
    then; see `ability_cost_reduction`, which takes the same shape for the same
    reason.

    ``zone`` is the zone the spell is being cast **from**, read by the
    ``from_zone`` / ``not_from_zone`` keys through `cast_zone_matches` -- a
    graveyard discount must reach flashback, a granted graveyard cast and a
    resolving `cast_card` alike, and never the hand or the command zone.

    ``owner`` is the owner of the object being cast (108.3), read by the
    ``not_owned`` key -- "spells you cast **but don't own**" (Gonti, Canny
    Acquisitor). A printed face has no owner, so every pricer hands down the
    object's, and a copy's caster (707.10). ``None`` fails closed, as ``zone``
    does: a lane that does not say discounts nothing.
    """
    total = 0
    # The spell is on the stack under ``pid``'s control while its cost is
    # locked in (601.2f), so an `off_battlefield` `add_subtype` -- Maskwood
    # Nexus's "creature spells you control" -- is part of the face priced.
    card = with_granted_types(state, card, pid)
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "spell_cost_reduction":
            continue
        filt = static.get("affects_spells")
        if not filt:
            # The loader requires one. Defaulting to `{}` here would make an
            # empty filter match *every* spell, so a compile bug would silently
            # discount the whole game rather than nothing.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        if filt.get("exclude_self") and card.id == state.card_of(source_obj).id:
            continue
        if not cast_zone_matches(filt, zone):
            continue
        if filt.get("not_owned") and (owner is None or owner == pid):
            continue
        filt = {k: v for k, v in filt.items() if k not in CAST_ZONE_KEYS}
        # "Creature spells you cast **of the chosen type** cost {1} less."
        # Herald's Horn. The substitution needs the permanent that made the
        # choice, and this loop has had it all along -- `_battlefield_statics`
        # yields the source beside the static, and only `_matches_printed`'s
        # signature (a printed card, no object) suggested otherwise.
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if not _matches_printed(card, resolved):
            continue
        # "Creature spells you cast **with power 4 or greater**" (Goreclaw).
        if (spec := filt.get("power")) is not None and not compare_pt(
            _spell_power(state, pid, card), spec
        ):
            continue
        if (
            (aimed := static.get("targeting")) is not None
            and targets is not None
            and not any(
                (obj := state.objects.get(getattr(ref, "id", -1))) is not None
                and _matches(state, obj, source_obj, aimed)
                for ref in targets
                if getattr(ref, "kind", "") == "object"
            )
        ):
            continue
        total += _static_value(state, static.get("amount"), source_obj)
    return total


def _spell_power(state: GameState, pid: int, card: CardDef) -> int:
    """The power of ``pid``'s ``card`` as it is being cast.

    Printed, except a `*/*`: 604.3 gives a characteristic-defining ability a
    function in every zone, so a Broodstar in hand has the power its CDA says
    and not the 0 printed beside it. The CDA needs the object it is measured
    from and this function is handed a `CardDef`, so the object is found the way
    `exclude_self` matches -- by card, among ``pid``'s cards off the
    battlefield, which a singleton format makes the same question.
    """
    has_cda = any(
        ability.is_static
        and (static := ability.static)
        and static.get("effect") == "set_pt"
        and not static.get("condition")
        and dict(static.get("affects") or {}) == {"self_only": True}
        for ability in card.abilities
    )
    if has_cda:
        for obj in state.objects.values():
            if obj.owner == pid and not obj.on_battlefield and state.card_of(obj).id == card.id:
                return card_in_exile_characteristics(state, obj)[0]
    return card.power or 0


def spell_life_tax(
    state: GameState, pid: int, card: CardDef, targets: Sequence[Any] | None = None
) -> int:
    """How much **life** ``pid`` must pay on top to cast ``card`` (601.2f).

    "Spells your opponents cast that target this creature cost an additional 3
    life to cast." Terror of the Peaks. The `spell_cost_increase` static, and
    the mirror of `spell_cost_reduction` in everything except the two things
    that matter: the direction, and the currency.

    It is a **cost**, which settles three questions at once. It is paid as the
    spell is cast rather than when it resolves, so a countered spell has still
    been paid for. It is not optional -- there is no "unless", and nothing on
    the stack to decline. And a player who cannot pay it simply cannot cast the
    spell at all: legality never offers the line, which is the whole difference
    from `ward`, where the spell is cast first and dies unpaid.

    Life, not mana, and that is why the size lives in a `cost` node instead of
    an `amount`. `spell_cost_reduction` is generic-mana arithmetic end to end --
    subtracted and clamped at zero by `cost_reduction.cost_reduction` -- so it could
    neither add nor charge a different resource. Keeping life out of the mana
    price also keeps the payment solver out of it: the tax never touches a pip,
    so it cannot make a spell unpayable for a reason the solver would have to
    explain.

    ``affects_spells`` says whose spells and which, matched against the printed
    face by `_matches_printed`, exactly as the reduction matches it.
    ``targeting`` is the clause that reads the **cast** rather than the board --
    "that target *this creature*" -- and is matched against the refs the cast
    chose.

    ``targets`` is ``None`` while the price is a gate asked before any target
    exists, and a `targeting` clause is then read **meanly**: the tax is left
    out. That is the opposite convention from the two reductions and it is the
    same principle -- be generous to the caster at a gate, exact per tuple. A
    gate that charged the tax speculatively would refuse a spell the player can
    afford to aim somewhere else, and `casting._priced_tuples` drops the tuples
    that really cannot be paid for.

    Read on the cast path only -- `casting._cast_variant` offers the line and
    `Game._cast` charges it -- which leaves the gap strive already has: the
    resolution-time casts that pay no mana of their own (`suspend.cast_for_free`,
    madness, miracle) reach neither, so they collect no surcharge. Narrower than
    601.2f, which taxes a free cast like any other.
    """
    total = 0
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "spell_cost_increase":
            continue
        filt = static.get("affects_spells")
        if not filt:
            # The loader requires one, for `spell_cost_reduction`'s reason: an
            # empty filter would match *every* spell, so a compile bug would
            # tax the whole table rather than nothing.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if not _matches_printed(card, resolved):
            continue
        if (aimed := static.get("targeting")) is not None:
            if targets is None:
                continue
            if not any(
                (obj := state.objects.get(getattr(ref, "id", -1))) is not None
                and _matches(state, obj, source_obj, aimed)
                for ref in targets
                if getattr(ref, "kind", "") == "object"
            ):
                continue
        total += int((static.get("cost") or {}).get("pay_life") or 0)
    return total


def spell_mana_tax(
    state: GameState, pid: int, card: CardDef, targets: Sequence[Any] | None = None
) -> int:
    """How much more **generic mana** ``pid`` must pay to cast ``card`` (601.2f).

    "Spells your opponents cast that target a creature or planeswalker you
    control cost {2} more to cast." Kasmina, Enigmatic Mentor. The same
    `spell_cost_increase` static as `spell_life_tax`, with the price written as
    ``cost.mana`` instead of ``cost.pay_life``. The loader holds it to generic
    mana alone.

    The filters read exactly as the life tax reads them: ``affects_spells`` on
    the printed face, and ``targeting`` against the refs the cast chose, read
    **meanly** while ``targets`` is ``None``. At a gate, before any target
    exists, the tax is left out, so a spell affordable aimed elsewhere is not
    refused, and each tuple is then priced exactly.

    Netted into `cost_reduction.cost_reduction` as a negative discount, which is
    the number legality, `casting._priced_tuples` and `Game._cast` all already
    share. So the offer and the charge cannot disagree, and 601.2f's order
    (increases, then reductions, generic never below zero) is the clamp the
    solver already applies.
    """

    total = 0
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "spell_cost_increase":
            continue
        mana = (static.get("cost") or {}).get("mana")
        if not mana:
            continue
        filt = static.get("affects_spells")
        if not filt:
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if not _matches_printed(card, resolved):
            continue
        if (aimed := static.get("targeting")) is not None:
            if targets is None:
                continue
            if not any(
                (obj := state.objects.get(getattr(ref, "id", -1))) is not None
                and _matches(state, obj, source_obj, aimed)
                for ref in targets
                if getattr(ref, "kind", "") == "object"
            ):
                continue
        total += ManaCost.parse(str(mana)).generic
    return total


def spell_mana_tax_targeted(state: GameState) -> bool:
    """Is a mana-priced `spell_cost_increase` with a `targeting` clause active?

    Such a tax changes the price per target tuple, so `casting._cast_variant`
    has to price each tuple on its own, as it does for a targeted discount.
    """
    return any(
        static.get("effect") == "spell_cost_increase"
        and (static.get("cost") or {}).get("mana")
        and static.get("targeting") is not None
        for _, static in _battlefield_statics(state)
    )


def spell_life_tax_on_board(state: GameState) -> bool:
    """Is any `spell_cost_increase` static active at all?

    The cheap test that keeps `spell_life_tax` off the hot path. Legality prices
    every castable card in hand against every target tuple, and on a board with
    no tax on it the answer is 0 every time -- so this asks once per cast line
    and the per-tuple walk happens only for the boards that have one.
    """
    return any(
        static.get("effect") == "spell_cost_increase"
        # A mana-priced one (Kasmina) is `spell_mana_tax`'s, and taxes no life.
        and (static.get("cost") or {}).get("pay_life")
        for _, static in _battlefield_statics(state)
    )


def ability_mana_tax(
    state: GameState,
    pid: int,
    ability,
    source_oid: int | None,
    targets: Sequence[Any] | None = None,
) -> int:
    """How much more **generic mana** ``pid`` pays to activate ``ability`` (602.2b, 601.2f).

    "Abilities your opponents activate that target a Merfolk you control cost
    {2} more to activate." Kopala, Warden of Waves. The `ability_cost_increase`
    static, and the mirror of `ability_cost_reduction` in the way
    `spell_mana_tax` mirrors `spell_cost_reduction`: the same three filters
    picking the activation out, pointing the other way, and priced in a
    ``cost.mana`` node the loader holds to generic mana.

    ``affects_abilities`` is the class (``equip``, ``boast``, ``any`` beside a
    `targeting` clause, or ``non_mana``), ``activated_by`` the activating player (default
    ``"you"``), and ``affects`` the permanent the ability is printed on.
    ``targeting`` is matched against the refs the activation chose, and read
    **meanly** while ``targets`` is ``None``: at the gate, before any target
    tuple exists, the tax is left out -- `spell_mana_tax`'s convention, the
    opposite of a reduction's and the same principle, generous to the activator
    at a gate and exact per tuple. `legality._ability_aims` then prices every
    tuple with it, and `Game._activate` charges the action's own targets.

    A mana ability is never taxed by a `targeting` clause, because it has no
    targets (605.1a); the loader refuses ``any`` without one, since the payment
    solver activates tap-only mana abilities without reaching this function.
    ``non_mana`` is the class with no clause at all -- "abilities your
    opponents activate cost {1} more to activate **unless they're mana
    abilities**" (Tithe Taker) -- and it skips a mana ability here, by
    `Ability.is_mana_ability`, so the one activated by hand is exempt exactly
    as the one the solver taps is. "During your turn" is the static's ordinary
    ``is_your_turn`` condition, asked by `_battlefield_statics`.

    Netted into `costs.ability_mana` as a negative discount -- the one function
    legality, `can_pay` and `pay` all reach -- so the offer and the charge
    cannot disagree, and 601.2f's order (increases, then reductions, generic
    never below zero) is the clamp `Requirement.with_generic` already applies.
    """
    if ability is None:
        return 0
    total = 0
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "ability_cost_increase":
            continue
        mana = (static.get("cost") or {}).get("mana")
        if not mana:
            continue
        classes = static.get("affects_abilities") or {}
        if not classes:
            # Required by the loader: an empty class would tax every activated
            # ability on the table, so a compile bug reads as none.
            continue
        if classes.get("equip") and not getattr(ability, "is_equip", False):
            continue
        if classes.get("boast") and not getattr(ability, "is_boast", False):
            continue
        if classes.get("non_mana") and getattr(ability, "is_mana_ability", False):
            continue
        who = str(static.get("activated_by", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        if (filt := static.get("affects")) is not None:
            obj = state.objects.get(source_oid) if source_oid is not None else None
            if obj is None or not _matches(state, obj, source_obj, filt):
                continue
        if (aimed := static.get("targeting")) is not None:
            if targets is None:
                continue
            if not any(
                (obj := state.objects.get(getattr(ref, "id", -1))) is not None
                and _matches(state, obj, source_obj, aimed)
                for ref in targets
                if getattr(ref, "kind", "") == "object"
            ):
                continue
        total += ManaCost.parse(str(mana)).generic
    return total


def ability_mana_tax_targeted(state: GameState) -> bool:
    """Is an `ability_cost_increase` with a `targeting` clause active?

    Such a tax changes an activation's price per target tuple, so every path in
    `legality._ability_aims` that enumerates tuples has to price each one on
    its own -- the question `spell_mana_tax_targeted` answers for a cast.
    """
    return any(
        static.get("effect") == "ability_cost_increase"
        and static.get("targeting") is not None
        for _, static in _battlefield_statics(state)
    )


def ability_cost_reduction(
    state: GameState,
    pid: int,
    ability,
    source_oid: int | None,
    targets: Sequence[Any] | None = None,
) -> int:
    """How much less ``pid`` pays to activate ``ability`` because of the board.

    "Equip abilities you activate … cost {3} less to activate" -- Strong Back.
    The mirror of `spell_cost_reduction`: that one discounts a *spell* picked
    out by its printed face, this one an **activated ability** picked out by
    what kind of ability it is and whose permanent it is printed on.

    `Cost.mana_reduction` is the near miss and is a different sentence
    altogether: it lives inside the ability's own cost node, so only the card
    printing the ability could ever discount it. Strong Back is an Aura
    discounting somebody else's Equipment.

    ``affects_abilities`` says which abilities. ``equip`` is the reason
    `Ability.is_equip` exists -- an equip ability is otherwise
    indistinguishable from any other that attaches something -- ``boast``
    reads `Ability.is_boast` (Dragonkin Berserker), and ``any`` is
    every activated ability (Professor Hojo), which the loader accepts only
    beside a `targeting` clause -- a mana ability has no targets (605.1a) --
    or `first_each_turn`, which counts mana abilities: a tap-only one is the
    payment solver's and has no mana to discount, and one with a mana cost is
    activated by hand and priced here.
    ``affects`` says whose permanent prints it, matched as an ordinary static
    filter against the permanent the ability is on.

    ``targeting`` is the third clause and the one that reads the *activation*
    rather than the board: "equip abilities you activate **that target
    enchanted creature**". The filter is matched against the refs the activation
    actually chose, and ``{"attached": true}`` resolves against the static's own
    source, so it means the creature this Aura enchants.

    ``targets`` is ``None`` when the price is being asked **before** the targets
    are known -- `legality._ability_aims` gates on payability once, before it
    enumerates a single target tuple -- and a `targeting` clause is then read
    **generously**, as though it applied. That is the only reading a gate can
    take: refusing there would drop an activation that is affordable at the
    discounted price, and the per-aim check below prices each tuple exactly, so
    nothing unaffordable survives to be offered. `pay` is handed the action's
    own targets, so the charge is the number the offer showed.

    ``first_during_your_turn`` limits the discount to the activator's first
    matching activation of their own turn; see `_first_matching_activation`.
    ``first_each_turn`` limits it to the activator's first activation, on any
    turn, of an ability whose source matches ``affects``, mana abilities
    included; see `_first_activation_each_turn`.

    ``from_graveyard`` is "activated abilities **of cards in your
    graveyard**" (Convergence of Dominion): the ability's source must be a card
    in the graveyard of the static's controller, and is never a permanent.

    Returns a total, clamped and applied by `costs.ability_mana` -- the one
    function `can_pay` and `pay` both reach, so an ability offered at the
    reduced price is also charged at it. A static with a ``mana_floor`` is not
    in it; `ability_cost_floored_reductions` answers for those.
    """
    return sum(
        amount
        for static, amount in _ability_cost_reductions(state, pid, ability, source_oid, targets)
        if static.get("mana_floor") is None
    )


def ability_cost_floored_reductions(
    state: GameState,
    pid: int,
    ability,
    source_oid: int | None,
    targets: Sequence[Any] | None = None,
) -> list[tuple[int, int]]:
    """The discounts that may not take an ability's mana below a floor.

    "This effect can't reduce the mana in that ability's activation cost to
    less than one mana" -- Convergence of Dominion. ``(floor, amount)`` per
    matching `ability_cost_reduction` with a ``mana_floor``, highest floor
    first: `costs.ability_mana` applies them after every unfloored discount, and
    in that order, because 601.2f lets the payer order reductions and that
    order leaves the cheapest total.
    """
    found = [
        (int(static["mana_floor"]), amount)
        for static, amount in _ability_cost_reductions(state, pid, ability, source_oid, targets)
        if static.get("mana_floor") is not None
    ]
    return sorted(found, key=lambda pair: -pair[0])


def _ability_cost_reductions(
    state: GameState,
    pid: int,
    ability,
    source_oid: int | None,
    targets: Sequence[Any] | None,
) -> Iterator[tuple[Mapping[str, Any], int]]:
    """Each `ability_cost_reduction` that reaches this activation, with its amount."""
    if ability is None:
        return
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "ability_cost_reduction":
            continue
        classes = static.get("affects_abilities") or {}
        if not classes:
            # The loader requires a class; an empty one would discount every
            # activated ability on the table, so a compile bug reads as none.
            continue
        if classes.get("equip") and not getattr(ability, "is_equip", False):
            continue
        if classes.get("boast") and not getattr(ability, "is_boast", False):
            continue
        # "abilities **you** activate". The activating player, not the
        # permanent's controller: an opponent equipping your Equipment is their
        # activation, and the discount is written about yours.
        who = str(static.get("activated_by", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        if static.get("from_graveyard"):
            # "Cards in **your** graveyard": the card's owner is the static's
            # controller, since a card goes to its owner's graveyard (400.3).
            obj = state.objects.get(source_oid) if source_oid is not None else None
            if obj is None or obj.zone is not Zone.GRAVEYARD or obj.owner != source_obj.controller:
                continue
        elif static.get("first_each_turn"):
            # Asks `affects` of a snapshot, this activation's and every earlier
            # one's alike, so both are judged on the same characteristics.
            if not _first_activation_each_turn(state, pid, source_oid, source_obj, static):
                continue
        elif (filt := static.get("affects")) is not None:
            obj = state.objects.get(source_oid) if source_oid is not None else None
            if obj is None or not _matches(state, obj, source_obj, filt):
                continue
        if (
            (aimed := static.get("targeting")) is not None
            and targets is not None
            and not any(
                (obj := state.objects.get(getattr(ref, "id", -1))) is not None
                and _matches(state, obj, source_obj, aimed)
                for ref in targets
                if getattr(ref, "kind", "") == "object"
            )
        ):
            continue
        if static.get("first_during_your_turn") and not _first_matching_activation(
            state, pid, source_obj, static
        ):
            continue
        yield static, _static_value(state, static.get("amount"), source_obj)


def _first_matching_activation(
    state: GameState, pid: int, source_obj: GameObject, static: Mapping[str, Any]
) -> bool:
    """Would an activation by ``pid`` now be the first one this static counts?

    "**The first** activated ability you activate **during your turn** that
    targets a creature you control" -- Professor Hojo. Two questions: is it
    ``pid``'s turn, and has ``pid`` activated, earlier this turn, an ability of
    the static's class aimed at something its `targeting` names? The earlier
    ones are asked of `TurnLedger.targeted_activations`, the snapshot filed as
    each was activated, because their targets may have died or changed since.

    Every activation counts, including one made before this permanent arrived:
    "the first" is a fact about the activation, the reading the rulings give
    Esper Sentinel's "the first noncreature spell". The count is of
    **matching** activations only -- an ability aimed at an opponent's
    creature, or at no creature, leaves the discount for the next one that
    does (Hojo's rulings: the discount goes to "the first activated ability
    you activate during your turn that targets a creature"). Whether the
    *current* activation matches is `ability_cost_reduction`'s own
    `targeting` check; this answers only "first".

    One use per turn whether or not the discount saved anything: an ability
    costing {G} still is the first (the {2} "will have no effect"), and the
    next one is not.
    """
    if state.active_player != pid:
        return False
    aimed = static.get("targeting") or {}
    equip_only = bool((static.get("affects_abilities") or {}).get("equip"))
    for is_equip, targets in state.turn_ledger.targeted_activations.get(pid, ()):
        if equip_only and not is_equip:
            continue
        if any(_snapshot_matches(snap, source_obj, aimed) for snap in targets):
            return False
    return True


def _first_activation_each_turn(
    state: GameState,
    pid: int,
    source_oid: int | None,
    source_obj: GameObject,
    static: Mapping[str, Any],
) -> bool:
    """Is an activation by ``pid`` from ``source_oid`` the first this static counts?

    "**The first** activated ability **of an artifact** you activate **each
    turn** costs {2} less to activate" -- Tezzeret, Betrayer of Flesh. Two
    questions, both about the activation's *source*: is it a permanent matching
    the static's ``affects`` (109.2: "an artifact" is a permanent), and has
    ``pid`` activated, earlier this turn -- any turn, not only their own -- an
    ability whose source matched? The earlier sources are asked of
    `TurnLedger.ability_sources`, because the cost may have sacrificed them.

    **Mana abilities count** (605.1a; Tezzeret's rulings): tapping Sol Ring
    for mana is the turn's first activated ability of an artifact, so the
    discount is spent even though a {T} has no mana to reduce. That is why the
    payment solver files its taps. A mana ability with a mana cost -- a
    Signet's {1} -- is activated by hand and priced through `costs.pay`, which
    reaches this function, so it is the one mana ability the {2} can save.

    As with `_first_matching_activation`, every activation of the turn counts,
    one made before this permanent arrived included, and a first activation
    whose cost had no generic mana to reduce still spends the use.
    """
    filt = static.get("affects") or {}
    now = activation_source_traits(state, source_oid)
    if now is None or not _origin_matches(now, source_obj, filt):
        return False
    return not any(
        _origin_matches(earlier, source_obj, filt)
        for earlier in state.turn_ledger.ability_sources.get(pid, ())
    )


def _origin_matches(origin: Any, source_obj: GameObject, filt: Mapping[str, Any]) -> bool:
    """An ``affects`` filter asked of a filed activation source, as `_snapshot_matches`."""
    return _snapshot_matches(
        (origin.controller, frozenset(origin.types), frozenset(origin.subtypes)),
        source_obj,
        filt,
    )


def _snapshot_matches(
    snap: tuple[int, frozenset[str], frozenset[str]],
    source_obj: GameObject,
    filt: Mapping[str, Any],
) -> bool:
    """A `targeting` filter asked of one snapshotted target.

    The keys `FIRST_ACTIVATION_TARGETING_KEYS` admits, read as `_matches`
    reads them: ``controller`` defaults to "you" and is relative to the
    static's source, ``types`` is a conjunction, ``subtypes`` any of.
    """
    controller, types, subtypes = snap
    who = str(filt.get("controller", "you"))
    if who == "you" and controller != source_obj.controller:
        return False
    if who == "opponent" and controller == source_obj.controller:
        return False
    if (want := filt.get("types")) and not set(want) <= types:
        return False
    if (want := filt.get("subtypes")) and not set(want) & subtypes:
        return False
    return True


def attack_compelled(state: GameState, oid: int) -> bool:
    """Is this creature under a continuous "attacks each combat if able"?

    The permanent counterpart of the `must_attack` op. That op writes a
    one-shot flag on the object -- Bident of Thassa's "this turn", Trench
    Behemoth's "next combat" -- and is spent once the declaration is locked in.
    A printed "This creature attacks each combat if able" is not spent: it is
    true again next turn, and it stops being true the moment its source leaves
    or its condition turns off. That is a static, so it is read live off the
    battlefield rather than stored.

    One effect covers all the printed variants -- "This creature…", "Creatures
    your opponents control…", "Enchanted creature…" -- because they differ only
    in `affects`. Like `cant_attack`, that filter routinely names creatures the
    static's own controller does not control.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "attacks_if_able" or static.get("defending"):
            continue
        # An attack requirement is no layer (613), so its filter reads the
        # creature as it now is: Graaz's Juggernauts include the creatures its
        # own third line made Juggernauts.
        if _matches(state, obj, source_obj, static.get("affects"), derived=True):
            return True
    return False


def block_compelled(state: GameState, oid: int) -> bool:
    """Is this creature under a continuous "blocks each combat if able"?

    The blocking half of Khârn the Betrayer's "attacks or blocks each combat if
    able" (the attacking half is `attacks_if_able`), and the permanent
    counterpart of the `must_block_any` op: that op records one turn on the
    object, and a printed line is true in every combat for as long as it
    applies, so it is read live off the battlefield like `attack_compelled`.

    It names no attacker, so any block obeys it (509.1c); whether the creature
    is *able* to block -- an attacker coming at its controller, untapped, no
    block tax -- is `combat.block_any_required`'s question, not this one.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "blocks_if_able":
            continue
        # A block requirement is no layer (613), so its filter reads the
        # creature as it now is, as `attack_compelled`'s does.
        if _matches(state, obj, source_obj, static.get("affects"), derived=True):
            return True
    return False


def static_attack_defenders(state: GameState, oid: int) -> list[frozenset[int]]:
    """The defending players each "attacks <a player> each combat if able"
    static names for this creature -- one set per static.

    Galactus, Devourer of Worlds: "attacks an opponent with the most life
    among your opponents each combat if able". The `attacks_if_able` static
    with ``defending``, which `attack_compelled` leaves out: a requirement that
    names whom to attack is obeyed only by attacking one of them, so it is a
    different question from "must it attack at all" and is weighed by
    `combat.required_attack_defenders` beside the creature marks.

    ``defending`` is read relative to the **static's controller** ("your
    opponents"), live at declaration:

    ``opponent_most_life``  every opponent of that player whose life is at
                            least every other such opponent's -- the tie is the
                            attacking player's choice among them.

    A set may be empty (no opponent left); `combat` drops it, and an
    unsatisfiable requirement owes nothing.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return []
    out: list[frozenset[int]] = []
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "attacks_if_able" or not static.get("defending"):
            continue
        if not _matches(state, obj, source_obj, static.get("affects"), derived=True):
            continue
        if not _static_active(state, source_obj, static, affected=obj):
            continue
        out.append(_defending_seats(state, source_obj.controller, str(static["defending"])))
    return out


def goaders(state: GameState, oid: int) -> set[int]:
    """Every player this creature is goaded by right now (701.38).

    Two sources, one answer. The `goad` op writes a resolving spell's goad onto
    the object (`GameObject.goaded_by`), with a clock the goader's untap step
    reads. A ``goaded`` static -- the Impetus Auras' "Enchanted creature … is
    goaded" -- is a continuous effect with no clock at all: it holds exactly as
    long as the static applies to the creature, so it is read live off the
    battlefield here and never written onto the object. Written down, it would
    outlive the Aura leaving or moving, which is the one thing the printed
    sentence rules out.

    The goader is the **static's controller**. A creature its own controller
    goads this way is goaded all the same: it attacks each combat if able, and
    "a player other than you" is every player it could attack anyway. That is
    the Impetus ruling, and why the timed op's refusal of a self-goad does not
    apply -- here there is an author, the Aura on the battlefield.

    Every reader of goad asks this, never the field alone:
    `combat.attack_required` (the compulsion), `combat.attack_target_forbidden`
    and the 508.1d count (the target restriction), and the ``goaded`` selector
    and trigger-filter keys.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return set()
    out = set(obj.goaded_by)
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "goaded":
            continue
        if source_obj.controller in out or not state.is_alive(source_obj.controller):
            continue
        # A requirement and a restriction on attacking are no layer (613), so
        # the filter reads the creature as it now is, as `attack_compelled`'s
        # does.
        if _matches(state, obj, source_obj, static.get("affects"), derived=True):
            out.add(source_obj.controller)
    return out


def attack_goaders(state: GameState, oid: int) -> set[int]:
    """Every player this creature must attack around because of goad's requirements.

    `goaders`, plus the players in `GameObject.goad_requirements_by`: goad's
    two requirements laid on a creature that is not goaded (Kardur,
    Doomscourge -- "attack each combat if able and attack a player other than
    you if able"). Combat asks this -- `combat.attack_required` (the
    compulsion), `combat.attack_target_forbidden` and the 508.1d count (the
    target restriction) -- and anything asking whether the creature **is**
    goaded asks `goaders` instead.
    """
    out = goaders(state, oid)
    obj = state.objects.get(oid)
    if obj is not None and obj.on_battlefield:
        out |= obj.goad_requirements_by
    return out


def static_control_claims(state: GameState) -> list[tuple[int, int, int | None, int]]:
    """Every ``(source, permanent, seat, timestamp)`` a `control` static claims now.

    "You control enchanted creature" (Control Magic, Become the Pilot) and "The
    monarch controls enchanted creature" (Fealty to the Realm): a layer-2
    control effect (613.1b) for as long as the static applies. ``seat`` is the
    static's ``controller`` spec read now -- ``"you"`` the source's controller,
    ``"monarch"`` whoever holds `GameState.monarch` -- and ``None`` when it
    names nobody: no monarch, or a seat that has left the game. The static
    still applies then; it just gives the permanent to nobody.

    ``timestamp`` is the effect's (613.7, `static_timestamp`: an Aura's is
    when it became attached), and the claims come oldest first, because effects
    in one layer apply in timestamp order. Only
    a permanent on the battlefield and phased in is ever claimed: the walk is
    `_battlefield_statics`, and `_matches` refuses everything else.

    Read by `primitives.reconcile_static_control` and by nothing else -- the
    field `GameObject.controller` is what every other reader asks.
    """
    claims: list[tuple[int, int, int | None, int]] = []
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "control":
            continue
        spec = static.get("controller")
        if spec == "you":
            seat: int | None = source_obj.controller
        elif spec == "monarch":
            seat = state.monarch
        else:  # pragma: no cover - the loader guards
            raise ValueError(f"unknown control static controller {spec!r}")
        if seat is not None and not state.is_alive(seat):
            seat = None
        for oid in state.battlefield:
            obj = state.objects.get(oid)
            if obj is None or oid == source_obj.oid:
                continue
            if _matches(state, obj, source_obj, static.get("affects")):
                claims.append((source_obj.oid, oid, seat, static_timestamp(source_obj)))
    claims.sort(key=lambda claim: claim[3])
    return claims


def _defending_seats(state: GameState, pid: int, word: str) -> frozenset[int]:
    """The seats a static's ``defending`` word names, relative to ``pid``."""
    opponents = state.opponents(pid)
    if word == "opponent_most_life":
        if not opponents:
            return frozenset()
        top = max(state.players[p].life for p in opponents)
        return frozenset(p for p in opponents if state.players[p].life == top)
    if word == "attacked_you_last_turn":
        # Each opponent's last completed turn, seats only (506.2): the record
        # `turn._cleanup_step` keeps for Avenge and the condition of that name.
        record = state.attacked_last_turn
        return frozenset(p for p in opponents if p in record and pid in record[p][1])
    raise ValueError(f"unknown static defending {word!r}")  # pragma: no cover


def untap_also(state: GameState, active_pid: int) -> list[int]:
    """Permanents that untap during *someone else's* untap step.

    Murkfiend Liege: "Untap all green and/or blue creatures you control during
    each other player's untap step." A fact about a set of permanents rather
    than a characteristic of any one of them, so it is read here at the untap
    step rather than layered into `chars` -- the same shape as the player-wide
    statics below, which is what `extra_land_drops` and `no_hand_limit` already
    are.

    "each *other* player's" is the whole of it: on your own untap step these
    creatures untap anyway, so a version that ignored whose turn it is would
    look identical every time you tested it.
    """
    out: list[int] = []
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "untap_during_each_untap_step":
            continue
        if source_obj.controller == active_pid:
            continue
        for oid in state.battlefield:
            obj = state.objects.get(oid)
            if obj is None or obj.controller != source_obj.controller:
                continue
            if _matches(state, obj, source_obj, static.get("affects")):
                out.append(oid)
    return out


def untap_caps(state: GameState, active_pid: int) -> list[tuple[int, list[int]]]:
    """How many of which permanents ``active_pid`` may untap -- `untap_limit`.

    Winter Orb: "As long as this artifact is untapped, players can't untap more
    than one land during their untap steps."

    The distinction from :func:`untap_held` next door is a **count**, and it is
    the whole reason this is a separate static. `skip_untap_step` marks each
    matching permanent and `untap_all` skips every one of them: an
    all-or-nothing hold with no number and nobody choosing. Written with it,
    Winter Orb would stop *all* of a player's lands untapping -- which is
    Rising Waters, a strictly harsher card, and exactly the approximation the
    gap record refused.

    Returns one ``(maximum, candidates)`` pair per applicable static, where the
    candidates are the tapped permanents this player controls that the static's
    filter describes. The *caller* asks which of them untap, because that choice
    belongs to the untapping player (Winter Orb's own wording) and
    `primitives.untap_all` is not a generator -- see `turn._untap_step`.

    ``affects_player`` is read the ordinary way, so "players can't untap" is
    `"any"` and a one-sided version would be `"opponent"`. The condition on the
    static -- Winter Orb's "as long as this artifact is untapped", which is how
    the card is beaten by tapping the Orb -- is honoured by
    `_active_player_statics` like any other, so nothing extra is needed for it.
    """
    caps: list[tuple[int, list[int]]] = []
    for source_obj, static in _active_player_statics(state, "untap_limit"):
        if not _reaches_player(source_obj, static, active_pid):
            continue
        maximum = max(0, _static_value(state, static.get("amount"), source_obj))
        candidates = [
            oid
            for oid in state.battlefield
            if (obj := state.objects.get(oid)) is not None
            and obj.controller == active_pid
            and obj.tapped
            and _matches(state, obj, source_obj, static.get("affects"))
        ]
        if candidates:
            caps.append((maximum, candidates))
    return caps


def untap_held(state: GameState, active_pid: int) -> set[int]:
    """Permanents a static stops from untapping (`skip_untap_step`).

    "Nonbasic lands don't untap during their controllers' untap steps" (Back to
    Basics); "Creatures don't untap during their controllers' untap steps"
    (Intruder Alarm); "This artifact doesn't untap during your untap step"
    (Mana Vault, `affects: {"self": true}`).

    The exact inverse of :func:`untap_also` directly above, and read in the same
    place for the same reason: whether a permanent untaps is a fact about a set
    of permanents at one moment in the turn, not a characteristic of any one of
    them, so it belongs at the untap step rather than layered into `chars`.

    Three things this has to get right, each of which would be a different card:

    * **Any controller, not just the source's.** Both printed sentences say
      "their controllers' untap steps" -- Intruder Alarm stops the whole table
      untapping, which is the drawback the card is built around. `untap_also`
      filters to `source_obj.controller` because Murkfiend Liege says "you
      control"; this one must not.
    * **It is a printed characteristic with no lifetime of its own.** It holds
      for exactly as long as the source is on the battlefield, and is spent by
      nothing -- unlike `skip_next_untap`, which `untap_all` consumes in the
      untap step it skips.
    * **It must not fight `skip_next_untap`.** A permanent already held by this
      static must not *also* burn its one-shot: `untap_all` checks this set
      first and leaves the flag alone, or Mana Vault's own static would eat the
      skip a Winter Orb effect had put there and release it a turn early.

    Explicit `untap` effects are untouched -- this is read only by the untap
    step, so Mana Vault's own upkeep payment still untaps it (302.6 / the
    printed card), exactly as `frozen_by` leaves targeted untaps alone.

    **The condition is asked per held permanent.** "Enchanted creature doesn't
    untap during its controller's untap step unless that player is the monarch"
    (Fall from Favor) names the *held creature's* controller, not the Aura's,
    so its `{"is_monarch": "affected_controller"}` cannot be answered once per
    static. `_battlefield_statics` defers such a condition and this walk asks
    it with each permanent the filter matched; a condition naming only the
    source was already settled there and asking it again changes nothing.
    """
    held: set[int] = set()
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "skip_untap_step":
            continue
        for oid in state.battlefield:
            obj = state.objects.get(oid)
            if obj is None:
                continue
            # The active player's untap step is the only one being resolved, so
            # a permanent somebody else controls is not untapping now anyway;
            # narrowing here keeps the set to what this step would have touched.
            if obj.controller != active_pid:
                continue
            if not _matches(state, obj, source_obj, static.get("affects")):
                continue
            # Asked again with the permanent in hand: `_battlefield_statics`
            # deferred a condition naming the affected permanent's controller,
            # and this is where it has one.
            if _static_active(state, source_obj, static, affected=obj):
                held.add(oid)
    return held


def _player_static(state: GameState, pid: int, effect: str) -> bool:
    """Whether any *active* permanent grants ``effect`` to this player.

    "Active" is the whole of what `_active_player_statics` adds: an "as long
    as…" clause on a player-wide static is honoured here rather than dropped.
    """
    return any(
        _reaches_player(obj, static, pid) for obj, static in _active_player_statics(state, effect)
    )


#: Every zone a spell can be cast from. A `CastLock` that shuts all of them is
#: total, and `player_cant_cast_spells` answers it as the prohibition it is.
_SHUTS_EVERY_ZONE = frozenset(CASTABLE_ZONES)


def in_cast_window(state: GameState, pid: int, window: CastWindow) -> bool:
    """Whether ``pid`` is inside a card's `cast_only_during` window right now.

    "An opponent's turn" is the active player being one of ``pid``'s
    opponents (`GameState.opponents`), not merely somebody else.
    """
    if window.turn == "yours" and state.active_player != pid:
        return False
    if window.turn == "opponents" and state.active_player not in state.opponents(pid):
        return False
    return window.steps is None or state.step in window.steps


def controls_a_legend_that_casts(state: GameState, pid: int) -> bool:
    """Whether ``pid`` controls a legendary creature or legendary planeswalker.

    The condition 205.4e puts on casting a legendary instant or sorcery. The
    derived characteristics, not the printed ones: an animated legendary
    artifact is a legendary creature while it is animated, and a copy made
    "except it's legendary" is one.
    """
    for oid in state.battlefield:
        obj = state.objects.get(oid)
        if obj is None or obj.controller != pid:
            continue
        current = chars(state, oid)
        if Supertype.LEGENDARY.value in current.supertypes and (
            "Creature" in current.types or "Planeswalker" in current.types
        ):
            return True
    return False


def player_cant_cast_spells(
    state: GameState, pid: int, card: CardDef | None = None, *, x: int = 0
) -> bool:
    """ "Your opponents can't cast spells during your turn." Voice of Victory.

    A prohibition on the *player*, read everywhere a spell can be cast rather
    than at one of those places: `casting._cast_actions` withholds the cast
    actions, and the three resolution-time casts -- `suspend.cast_for_free`
    (suspend, rebound, cascade, ripple, `cast_from_hand`, `play_exiled`,
    `look_at_top`'s `cast_free`), `replacements._offer_cast` (madness, miracle)
    and `op_cast_copy` (707.12: casting a copy *is* casting) -- refuse it. Rule
    101.2 is why the last three matter: when a rule or effect says a player
    may cast something and another says they can't, the "can't" wins, so a
    cascade trigger an opponent already has on the stack does not slip a free
    spell past the lock.

    What it does **not** stop, each on purpose: copying a spell (707.10 -- a
    copy put on the stack was never cast), activating abilities, playing a
    land, and the special actions suspend and foretell (116.2), none of which
    is casting. Grand Abolisher's second half is a different static.

    `affects_player` picks out the stopped seats and `condition` is the
    "during your turn", both answered through `_active_player_statics`, so the
    lock lifts the instant the source leaves or the turn passes.

    **A spell filter**, `affects_spells`, is Narset Transcendent's emblem:
    "Your opponents can't cast **noncreature** spells." A filtered lock is a
    claim about a *spell*, not about the seat, so it can only be answered with
    the spell in hand -- ``card`` is the face being cast. Asked without one
    (the seat-level early exits at the top of `_cast_actions` and the
    resolution-time offers), only the *unfiltered* locks answer, because "this
    player can cast nothing" is false while creature spells are still allowed.
    Every site that knows which card is about to be cast passes it, so the
    filtered lock is asked there -- `casting._cast_variant` for every offered
    cast, and each resolution-time cast listed above.
    """
    if (
        card is not None
        and card.cant_cast_first_turns is not None
        and state.active_player == pid
        and state.players[pid].turns_begun <= card.cant_cast_first_turns
    ):
        # "You can't cast Serra Avenger during your first, second, or third
        # turns of the game." A "can't" on the card rather than a static, asked
        # here so every cast path that asks about a lock asks about this.
        return True
    if card is not None and card.cast_only_during is not None and not in_cast_window(
        state, pid, card.cast_only_during
    ):
        # "Cast this spell only during the declare blockers step on an
        # opponent's turn." Illusionist's Gambit. 601.3: the restriction holds
        # for every cast, so it is a "can't" asked here, where the free casts
        # (cascade, suspend, madness, a copy) ask as well -- not a timing
        # window in `casting._timing_ok`, which those casts skip.
        return True
    if (
        card is not None
        and card.is_legendary
        and not card.is_permanent
        and not controls_a_legend_that_casts(state, pid)
    ):
        # 205.4e: "A player can't cast a legendary instant or sorcery spell
        # unless that player controls a legendary creature or a legendary
        # planeswalker." Urza's Ruinous Blast. Read off the printed supertype,
        # so the card needs no key of its own, and asked here because the
        # restriction holds for every cast, the free ones included (601.3).
        return True
    if any(
        pid in lock.affects and set(lock.zones) >= _SHUTS_EVERY_ZONE for lock in state.cast_locks
    ):
        # "If you do, you can't cast additional spells this turn" -- Conduit of
        # Worlds. The timed, one-shot form of this static: a `CastLock` row
        # that shuts every zone, written by the `cant_cast_spells` op. Read here
        # rather than left to `cast_locked_zones` because a zone lock has one
        # road it cannot see -- casting a copy (707.12), which has no zone to
        # compare -- and "can't cast spells" stops that cast as well.
        return True
    for obj, static in _active_player_statics(state, "cant_cast_spells"):
        if not _reaches_player(obj, static, pid):
            continue
        filt = static.get("affects_spells")
        if not filt:
            return True
        if card is not None:
            resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, obj), obj)
            if _matches_printed(card, resolved, x=x):
                return True
    return False


#: How far `cast_lock_min_x` looks for an X that lifts a mana-value lock. Every
#: printed threshold is a single digit, so an X past this is never the answer.
_MAX_LOCK_X = 32


def cast_lock_min_x(state: GameState, pid: int, card: CardDef) -> int | None:
    """The smallest X ``card`` may be cast for under the casting locks, or None.

    "Your opponents can't cast spells with mana value 3 or less" -- Brisela,
    Voice of Nightmares. 202.3e counts the X a spell is cast with, so the lock
    is a question about the cast and not about the card in hand: a Fireball is
    castable for X = 3 (mana value 4) and not for X = 2. 601.2b announces X
    before 601.2f totals the cost, so the answer is a *floor* on the X the
    caster may announce rather than a yes or a no.

    0 when nothing locks the cast -- which is every cast but one under a
    mana-value lock. None when no X lifts it: an unfiltered lock, a filter that
    does not read mana value, or a card with no X to raise.
    """
    if not player_cant_cast_spells(state, pid, card):
        return 0
    if not card.mana_cost.x_count:
        return None
    return next(
        (
            x
            for x in range(1, _MAX_LOCK_X + 1)
            if not player_cant_cast_spells(state, pid, card, x=x)
        ),
        None,
    )


def static_cast_locked_zones(state: GameState, pid: int) -> set[str]:
    """The zones a `cant_cast_spells_from_zones` **static** shuts for ``pid``.

    "Your opponents can't cast spells from anywhere other than their hands."
    -- Drannith Magistrate. The battlefield-bound twin of the timed
    `structs.CastLock` row Avatar's Wrath leaves, and deliberately not a
    reader of its own: `primitives.cast_locked_zones` unions this into the
    table it already answers from, so every road that asks about a timed lock
    -- `casting._cast_actions`, `suspend.cast_for_free`,
    `replacements._offer_cast` -- asks about this one by the same call.

    The zones were resolved at load time (``except_zones`` subtracted from
    `ops_player.CASTABLE_ZONES`), so the static carries the positive list the
    lock row does. Read through `_active_player_statics`, so the lock lifts the
    instant Magistrate leaves and an "as long as" `condition` is honoured.
    """
    shut: set[str] = set()
    for obj, static in _active_player_statics(state, "cant_cast_spells_from_zones"):
        if _reaches_player(obj, static, pid):
            shut.update(static.get("zones", ()))
    return shut


def player_casts_only_at_sorcery_speed(state: GameState, pid: int) -> bool:
    """ "Each opponent can cast spells only any time they could cast a sorcery."

    Teferi, Time Raveler. A *timing* restriction on the player: 307.1's
    window -- their own main phase, the stack empty -- for every spell they
    cast, instants and flash spells included.

    Read in `casting._timing_ok` **before** its flash branches, because the
    printed card and `cast_as_though_flash` both say "may" and this says
    "only": 101.2 gives the restriction the last word. And read at every
    resolution-time cast (`suspend.cast_for_free`, `replacements._offer_cast`,
    the "you may cast" offers and `cast_copy`), because each of those happens
    while a spell or ability is resolving -- the stack is not empty, so the
    player could not cast a sorcery then and cannot cast this.
    """
    return _player_static(state, pid, "cast_only_at_sorcery_speed")


def player_cant_cast_while_resolving(
    state: GameState, pid: int, card: CardDef | None = None
) -> bool:
    """May ``pid`` not cast a spell in the middle of a resolution right now?

    The question every resolution-time cast asks: a prohibition
    (`player_cant_cast_spells`, filtered by ``card`` when it is known) or a
    sorcery-timing lock, which a resolving effect can never satisfy.
    """
    return player_cant_cast_spells(state, pid, card) or player_casts_only_at_sorcery_speed(
        state, pid
    )


def player_cant_activate(state: GameState, pid: int, oid: int) -> bool:
    """ "…or activate abilities of artifacts, creatures, or enchantments."

    Grand Abolisher's second half, and Myrel, Shield of Argive's first line. The
    twin of :func:`player_cant_cast_spells` directly above, which stops the
    *casting* half and says in its own docstring that it deliberately does not
    stop this one.

    It takes the **object** as well as the player, which is the whole difference
    between the two. Casting is a thing a player does; activating is a thing a
    player does *to a permanent*, and every printed card in this family names
    which permanents -- so the filter is required vocabulary rather than a
    refusable extra, and this predicate cannot be answered from the seat alone.

    Read in two places, and the second is not optional. `legality._activate_actions`
    withholds the actions, and `costs._sources_of` withholds the **mana** ones:
    605.1a makes a mana ability an activated ability, the printed line excepts
    nothing, and a locked permanent that still taps for mana makes the lock worth
    nothing against the only decks that mind it. That is the same argument
    `ObjectState.abilities_locked` already makes for `lock_abilities`, which is
    why both sites check this beside that flag rather than instead of it.

    The filter's `controller` defaults to the source's, as everywhere else in
    this language, so a card means "permanents your opponents control" by writing
    `controller: "opponent"` beside its types. That is exact rather than
    approximate for this family: a player may only activate abilities of
    permanents they control, so the two readings name the same activations.

    `_matches` gates on the battlefield, which is also the printed reading --
    these cards stop abilities of artifact, creature and enchantment
    *permanents*, and leave an opponent free to cycle a card from hand or
    activate one from a graveyard.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return False
    return any(
        _reaches_player(source_obj, static, pid)
        and _matches(state, obj, source_obj, static.get("affects"))
        for source_obj, static in _active_player_statics(state, "cant_activate_abilities")
    )


def static_cascade_instances(state: GameState, item: Any) -> int:
    """How many instances of cascade `spells_have_cascade` statics give this spell.

    "During your turn, spells you cast from your hand with mana value X or less
    have cascade, where X is the total amount of life your opponents have lost
    this turn." -- Abaddon the Despoiler. Asked of a spell on the stack, at the
    moment its cast triggers are gathered and whenever anything asks again, so
    the answer is the board's *now* (611.3a): the "as long as" `condition`, the
    caster being the static's controller, the cast's origin zone (`from_zone` /
    `not_from_zone` in ``affects_spells``), the printed face and the spell's
    mana value -- its X included (202.3e) -- against ``max_mana_value``, a
    static value re-read each time it is asked. A copy was never cast (707.10)
    and has no origin zone, so a zone key never matches it.

    The ability each instance stands for is the rules' `carddef.CASCADE_TRIGGER`,
    sourced from the spell, so a cascade that has triggered resolves whatever
    becomes of the permanent that granted it.
    """
    if not getattr(item, "is_spell", False) or item.oid is None:
        return 0
    obj = state.objects.get(item.oid)
    if obj is None:
        return 0
    count = 0
    for source_obj, static in _active_player_statics(state, "spells_have_cascade"):
        if source_obj.controller != item.controller or obj.cast_step is None:
            continue
        filt = static.get("affects_spells") or {}
        if not cast_zone_matches(filt, obj.cast_from_zone):
            continue
        card = state.card_of(obj)
        printed = {k: v for k, v in filt.items() if k not in CAST_ZONE_KEYS}
        printed = resolve_chosen_colors(resolve_chosen_subtypes(printed, source_obj), source_obj)
        if printed and not _matches_printed(card, printed):
            continue
        if (ceiling := static.get("max_mana_value")) is not None:
            overrides = obj.live_copy_overrides
            mana_value = (
                0
                if overrides and overrides.get("no_mana_cost")
                else card.mana_value + item.x * card.mana_cost.x_count
            )
            if mana_value > _static_value(state, ceiling, source_obj):
                continue
        count += 1
    return count


def player_casts_as_though_flash(
    state: GameState, pid: int, card: CardDef | None = None
) -> bool:
    """"Any player may cast spells as though they had flash." Tidal Barracuda.

    Also Leyline of Anticipation and Vedalken Orrery, with
    ``affects_player: "you"``. The permissive twin of `player_cant_cast_spells`,
    and the first thing in the engine that can widen a *timing* window rather
    than a zone one.

    Read in `casting._timing_ok`, which is why that function had to learn
    `state` and `pid`: it decided casting speed from printed characteristics
    alone (`card.is_instant or FLASH in card.keywords`) and took neither, so no
    permanent on the board could be consulted from it. One seam, twelve callers,
    and every zone a spell can be cast from goes through it -- hand, graveyard,
    exile, a Citadel top, a second face -- which is the whole reason the check
    lives there and not in `_cast_actions` beside the prohibition.

    Granting `Keyword.FLASH` is the tempting substitute and is wrong three times
    over: `_timing_ok` reads the **CardDef**'s keywords and never an object's
    granted ones; a static's filter has no `zone`, so it could not name the cards
    in hand even if it did; and the permission covers cards drawn after the
    source arrived, which no pool resolved once could reach.

    It permits and never compels, so it cannot make a spell castable that some
    other rule forbids: 101.2 still gives a "can't" the last word, and
    `player_cant_cast_spells` is checked before any of this.

    **A spell filter**, `affects_spells`, is Shimmer Myr: "You may cast
    **artifact** spells as though they had flash" (and Yeva, Nature's Herald's
    green creature spells). The same shape `player_spends_mana_as_any_color`
    reads for Oath of Nissa: a filtered permission is a claim about a spell,
    so it answers only when ``card`` -- the face being cast -- is passed and
    matches the printed filter. `_timing_ok` always passes it; asked without
    one, only an unfiltered permission answers.

    **A condition on current characteristics**, `exists_derived`, is Kianne,
    Corrupted Memory: "as long as Kianne's power is even, you may cast
    noncreature spells as though they had flash" reads Kianne's power with its
    counters. This runs at legality, never inside `chars`, so the walk asks
    with ``derived`` and the board it reads is finished.
    """
    for obj, static in _active_player_statics(state, "cast_as_though_flash", derived=True):
        if not _reaches_player(obj, static, pid):
            continue
        filt = static.get("affects_spells")
        if not filt:
            return True
        if card is not None:
            resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, obj), obj)
            if _matches_printed(card, resolved):
                return True
    return False


def player_reveals_library_top(state: GameState, pid: int) -> bool:
    """ "Play with the top card of your library revealed." Vampire Nocturnus.

    Purely a *visibility* change -- it grants no permission and moves no card,
    which is what separates it from `play_lands_from_library_top`. The whole of
    it is that the client is allowed to draw the card, so this is read by
    `serialize` and by nothing in the rules.

    It matters anyway, and not only as flavour: Vampire Nocturnus is a card you
    cannot pilot without it. Whether your team has flying is a fact you are
    supposed to know before declaring attackers, and the condition that decides
    it is otherwise invisible.
    """
    return _player_static(state, pid, "reveal_library_top")


def player_looks_at_library_top(state: GameState, pid: int) -> bool:
    """ "You may look at the top card of your library any time." Verge Rangers.

    The *private* half of the pair. `reveal_library_top` above is "play with the
    top card revealed": the card becomes public and `serialize` sends it to
    every seat, because an opponent who cannot see a revealed card is playing
    against information they are entitled to. This one grants no such
    entitlement -- Verge Rangers never shows the card to anybody but its
    controller -- so `serialize` sends it to that player's seat and no other.
    Substituting the public static would have handed the opponent a card the
    printed card does not show them, which is a *different* card.

    It is not the `look_at_top` op either. That op looks once, at resolution,
    and is spent; this is a continuous permission, true again the next time you
    care and false the instant its source leaves. "Any time" is not a moment for
    a trigger to fire at.

    Like its public twin it changes no rule: it grants no permission to play or
    move the card, and it is read by `serialize` and by nothing else.
    """
    return _player_static(state, pid, "look_at_library_top")


def player_plays_lands_from_graveyard(state: GameState, pid: int) -> bool:
    """Whether this player may play lands from their graveyard.

    Ramunap Excavator, Crucible of Worlds, Ancient Greenwarden. Widens *where* a
    land may be played from; the one-land-per-turn rule is untouched and still
    enforced by `lands_played`.
    """
    return _player_static(state, pid, "play_lands_from_graveyard")


#: The ledger slots a ``per_permanent_type`` graveyard permission bills, one
#: per permanent type (110.4a) -- Muldrotha, the Gravetide's "a land and a
#: permanent spell **of each permanent type**". Keyed on the granting object
#: through `TurnLedger.activations` like `casting.GRAVEYARD_CAST_SLOT` (-1)
#: and below it, so neither a real ability index nor an ordinary
#: graveyard-cast count shares a counter with them. One Muldrotha's land play
#: and its casts read the same table: the land slot is the land play's.
PERMANENT_TYPE_SLOTS: dict[str, int] = {
    name: -2 - index
    for index, name in enumerate(
        ("Land", "Creature", "Artifact", "Enchantment", "Planeswalker", "Battle")
    )
}


def permanent_type_slot_open(state: GameState, source: GameObject, type_name: str) -> bool:
    """Is a ``per_permanent_type`` permission's ``type_name`` use unspent this turn?

    One use per type per turn, counted per granting object -- two Muldrothas
    are two creatures a turn, the way two Edgars are two artifacts.
    """
    slot = PERMANENT_TYPE_SLOTS.get(type_name)
    return slot is not None and not state.turn_ledger.activations(source.oid, slot)


def graveyard_land_permission(
    state: GameState, pid: int, obj: GameObject
) -> tuple[GameObject, bool] | None:
    """The `play_lands_from_graveyard` a drop of *this* land would use, if any.

    The per-card half of the permission. Crucible of Worlds prints no filter and
    lets every land out; Hazezon, Shaper of Sand's "Desert lands" and Titania,
    Nature's Force's "Forests" carry an ``affects_spells`` filter on the printed
    face, the same filter and the same matcher `graveyard_cast_allows` uses,
    because a card in a graveyard has a printed face and nothing else to read.
    Any one permission covering the card is enough: two statics are two
    separate permissions (Hazezon beside Crucible frees every land).

    Eye of Duskmantle's ``surveilled_this_turn`` is asked of the land's
    *object*, for `graveyard_cast_arrival_ok`'s reason.

    A ``per_permanent_type`` permission -- Muldrotha's "you may play a land
    … from your graveyard" -- covers a land only while its land use is unspent
    this turn, and an unmetered one is preferred to it: a drop Crucible could
    make by itself spends nothing, so Muldrotha's use is not taken for no
    reason. Returned as ``(grantor, metered)``; `Game._play_land` bills the
    grantor's land slot when ``metered``, so the permission offered and the
    permission spent are the same one.
    """
    card = state.card_of(obj)
    metered: tuple[GameObject, bool] | None = None
    for source, static in _active_player_statics(state, "play_lands_from_graveyard"):
        if not _reaches_player(source, static, pid):
            continue
        if static.get("surveilled_this_turn") and not obj.surveilled_this_turn(state.turn):
            continue
        ways = static.get("graveyard_arrival_this_turn")
        if ways is not None and not obj.arrived_in_graveyard_this_turn(state.turn, ways):
            continue
        filt = static.get("affects_spells")
        if filt is not None and not _matches_printed(card, filt):
            continue
        if not static.get("per_permanent_type"):
            return source, False
        if metered is None and permanent_type_slot_open(state, source, "Land"):
            metered = (source, True)
    return metered


def graveyard_land_play_allows(state: GameState, pid: int, obj: GameObject) -> bool:
    """Whether some `play_lands_from_graveyard` reaching ``pid`` covers *this* land.

    `graveyard_land_permission`, as a yes or no.
    """
    return graveyard_land_permission(state, pid, obj) is not None


def graveyard_cast_permissions(
    state: GameState, pid: int
) -> list[tuple[GameObject, Mapping[str, Any]]]:
    """ "…you may cast an artifact spell from your graveyard." Edgar.

    The permissions currently reaching ``pid``, each with the permanent granting
    it -- the source matters because the rate limit is counted per granting
    permanent, so two Edgars are two casts a turn the way two Welcoming Vampires
    each draw.

    A list rather than a bool, which is the whole difference from
    `player_plays_lands_from_graveyard`: that one answers a yes/no the land drop
    asks, while this has to say *which* spells and *how many times*.
    """
    out = [
        (obj, static)
        for obj, static in _active_player_statics(state, "cast_from_graveyard")
        if _reaches_player(obj, static, pid)
    ]
    # The floating, turn-scoped half. A permission granted by a resolving
    # effect rather than by a permanent still on the battlefield -- Urabrask's
    # third chapter, which exiles the Saga in the same breath -- so it is read
    # off the table and joins the same list. Everything downstream (the
    # `affects_spells` filter, `max_per_turn`, `grants_flashback`, and the
    # `cast_from_graveyard` mark that exiles the spell as it resolves) is then
    # the code that already existed.
    #
    # The granting object is looked up even though it has left the battlefield:
    # a `GameObject` outlives its zone, the rate limit is counted against its
    # oid, and `graveyard_cast_allows` resolves a chosen type against it.
    for grant in state.graveyard_cast_grants:
        if grant.turn != state.turn or grant.player != pid:
            continue
        source = state.objects.get(grant.source)
        if source is not None:
            out.append((source, grant.static))
    return out


def own_graveyard_cast_permission(state: GameState, pid: int, oid: int) -> bool:
    """ "You may cast this card from your graveyard as long as you control a Zombie."

    Gravecrawler. A `cast_from_graveyard` static with ``active_zones:
    ["graveyard"]``: the permission is printed on the card being cast and works
    only while that card sits in its owner's graveyard, so it is read off the
    card itself rather than gathered from the battlefield with the Edgar-shaped
    permissions in `graveyard_cast_permissions`.

    Not in that list, for two reasons. It covers exactly one card -- the one
    carrying it -- so it has no `affects_spells` for `graveyard_cast_allows` to
    match; and it has no per-turn count to bill, because each use moves the card
    out of the graveyard and the permission with it.

    The ``condition`` is asked here, which is when legality offers the cast:
    601.2a/601.3 need the permission to hold as the cast *begins*, and once the
    card is on the stack nothing re-asks it. "You" is the card's owner, which is
    its controller in a graveyard -- `reset_permanent_state` hands control back
    on the way out of the battlefield.
    """
    obj = state.objects.get(oid)
    if obj is None or obj.zone is not Zone.GRAVEYARD or obj.owner != pid:
        return False
    for ability in state.card_of(obj).abilities:
        static = ability.static
        if not ability.is_static or not static:
            continue
        if static.get("effect") != "cast_from_graveyard":
            continue
        if Zone.GRAVEYARD not in ability.active_zones:
            continue
        if _static_active(state, obj, static):
            return True
    return False


def graveyard_cast_allows(
    state: GameState, source_obj: GameObject, static: Mapping[str, Any], card: CardDef
) -> bool:
    """Does this permission let *this* card out of the graveyard?

    The same `affects_spells` filter `spell_cost_reduction` matches a card in
    hand with, and matched the same way -- `_matches_printed`, because a card in
    a graveyard has a printed face and an owner and no board state.
    """
    filt = static.get("affects_spells")
    if not filt:
        # The loader requires one. Defaulting to `{}` would make an empty filter
        # free the whole graveyard, so a compile bug would hand over everything
        # rather than nothing.
        return False
    resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
    return _matches_printed(card, resolved)


def graveyard_cast_arrival_ok(state: GameState, static: Mapping[str, Any], obj: GameObject) -> bool:
    """ "…put there **from anywhere other than the battlefield this turn**".

    Banon, the Returners' Leader. Asked of the *object* rather than the printed
    card, because when a card reached a graveyard and from where are facts about
    this copy of it and not about the card -- which is why they could not go in
    `affects_spells` beside the type filter.

    Absent from the static, every card in the yard qualifies, which is Edgar.

    ``surveilled_this_turn`` is the other fact about how this copy arrived:
    "cards in your graveyard you've surveilled this turn" (Eye of Duskmantle).
    """
    if static.get("surveilled_this_turn") and not obj.surveilled_this_turn(state.turn):
        return False
    ways = static.get("graveyard_arrival_this_turn")
    if ways is not None and not obj.arrived_in_graveyard_this_turn(state.turn, ways):
        return False
    arrival = static.get("arrived_this_turn_from")
    if arrival is None:
        return True
    if obj.graveyard_turn != state.turn:
        return False
    allowed = [str(z) for z in arrival]
    if allowed == ["any"]:
        return True
    forbidden = [z[1:] for z in allowed if z.startswith("!")]
    if forbidden:
        # "from anywhere **other than** the battlefield" -- a complement, and
        # written as one because the printed line is: listing the four zones a
        # card could otherwise have come from would silently miss the fifth.
        return obj.graveyard_from not in forbidden
    return obj.graveyard_from in allowed


def library_top_cast_permissions(
    state: GameState, pid: int, oid: int
) -> list[tuple[GameObject, Mapping[str, Any]]]:
    """The permanents letting this player cast ``oid`` off the top of their library.

    Two shapes of one permission, and a board may hold both at once.

    * **Bolas's Citadel**, ``pay_life_instead``: any nonland top card, for life
      equal to its mana value rather than its mana cost. `Game._cast` charges
      the life; the line is `Action.from_library_top`.
    * **Thundermane Dragon**, an ``affects_spells`` filter: "creature spells
      with power 4 or greater", at their printed cost and every way of paying
      it -- kicker, an additional cost, Dracogenesis' free line -- so the top
      card is offered through `_cast_options` like a card in hand.
      ``cast_gains_keywords`` is its rider, "it gains haste until end of turn".

    The casting twin of `player_plays_lands_from_library_top`, which is
    documented as lands only and so grants nothing for a nonland spell -- and
    unlike it this returns the granting statics rather than a bool, because the
    price and the rider ride on them and `Game._cast` has to read both.

    The filter is matched against the **object** where it sits, not only the
    face: ``power`` and ``toughness`` are its values with its own
    characteristic-defining abilities applied (604.3), which are numbers in a
    library as in every other zone. A card with no power -- a noncreature --
    never passes a power clause.
    """
    out: list[tuple[GameObject, Mapping[str, Any]]] = []
    card = state.card(oid)
    for obj, static in _active_player_statics(state, "cast_from_library_top"):
        if not _reaches_player(obj, static, pid):
            continue
        filt = static.get("affects_spells")
        if filt is not None:
            if not filt:
                # The loader refuses an empty one; `{}` read here would be the
                # unpriced permission on every spell, so it fails closed.
                continue
            resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, obj), obj)
            printed = {k: v for k, v in resolved.items() if k not in ("power", "toughness")}
            if not _matches_printed(card, printed):
                continue
            if "power" in resolved or "toughness" in resolved:
                power, toughness, _ = card_in_exile_characteristics(state, state.objects[oid])
                sizes = {"power": power, "toughness": toughness}
                if any(
                    key in resolved
                    and (sizes[key] is None or not _compare_printed(sizes[key], resolved[key]))
                    for key in ("power", "toughness")
                ):
                    continue
        out.append((obj, static))
    return out


def free_cast_permission(
    state: GameState, pid: int, card: CardDef, zone: str | None = None
) -> bool:
    """May ``pid`` cast ``card`` right now **without paying its mana cost**?

    "You may cast Dragon spells without paying their mana costs" --
    Dracogenesis. Omniscience with a filter on it, and the third casting
    permission beside `graveyard_cast_permissions` and
    `library_top_cast_permissions`: those two say *where* a spell may be cast
    from and leave the price alone, and this one says nothing about the zone
    and replaces the price entirely.

    **Not a discount.** `spell_cost_reduction` is the nearest static and cannot
    stand in for this at any amount: `cost_reduction.cost_reduction` clamps every
    reduction to the *generic* part of a cost, so no reduction reaches a
    coloured pip -- and 601.2b's "without paying its mana cost" is not a
    reduction to zero in any case. The difference shows on an X spell, where a
    discounted cost still has an X to announce and this one has X = 0 (107.3b).
    So the caller prices the cast on `casting.FREE_COST` instead.

    **Not a grant either.** `grant_playable`'s cards are "paid for at their
    printed price", and it marks only the objects it can see as it resolves --
    the snapshot problem `grant_graveyard_cast` exists to avoid. This is read
    afresh every time the cast actions are built, so a Dragon drawn after the
    permanent arrived is covered and the permission is repeatable within a
    turn, both of which the printed sentence promises.

    The filter reads the printed face and nothing else, for
    `graveyard_cast_allows`' reason: a card in hand has an owner and a face and
    no board state. ``controller`` inside it is honoured beside
    ``affects_player`` rather than ignored -- they are two spellings of "whose
    spells", and a key this walk read past would be a silent over-grant.
    """
    for source_obj, static in _active_player_statics(state, "free_cast_permission"):
        if not _reaches_player(source_obj, static, pid):
            continue
        filt = static.get("affects_spells")
        if not filt:
            # The loader requires one. Defaulting to `{}` here would match
            # *every* spell, so a compile bug would hand the player Omniscience
            # rather than nothing.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        # "…from your hand" (Tamiyo, Field Researcher's emblem; Omniscience).
        # ``zone`` is where this cast is being made from; a caller that does not
        # say is refused rather than freed, so a new cast lane fails closed.
        if not cast_zone_matches(filt, zone):
            continue
        filt = {k: v for k, v in filt.items() if k not in CAST_ZONE_KEYS}
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if _matches_printed(card, resolved):
            return True
    return False


def granted_warp_cost(state: GameState, pid: int, card: CardDef) -> str | None:
    """The warp cost a static hands this card in ``pid``'s hand, or None.

    "Artifact cards and red creature cards in your hand have warp {2}{R}" --
    Tannuk, Steadfast Second. `free_cast_permission`'s shape one step further
    along: that one says a whole class of spell costs *nothing*, and this says a
    whole class of card has a **second, separate price** beside its printed one.

    Nothing in `card_level_cost_keys` could stand in, because every entry there
    is a field on the card that prints the word, and Tannuk's artifacts print
    nothing. `grant_keyword` cannot reach it twice over -- warp is not one of
    the ability keywords, and it is a price rather than an ability even if it
    were -- and `grant_ability` hands over a triggered, activated or static
    ability, which a cost is none of. `spell_cost_reduction` is the only static
    that touches what a spell costs and it can only discount the printed one; a
    {2}{R} discount on every artifact in hand is a different card.

    Read afresh by `casting.warp_cost` every time the cast lines for an object
    are built, for the reason `free_cast_permission` is: a card drawn after
    Tannuk arrived has warp, and the grant does not spend itself.

    The filter reads the printed face alone -- a card in hand has an owner and a
    face and no board state -- and may write `any_of`, which is the only way to
    say the union of two printed shapes the printed sentence actually is.

    **The first grant wins.** Two Tannuks are one warp cost, not two cast lines
    at the same price, and two *different* prices is a card nobody has printed;
    taking the first keeps the action list from growing a duplicate row that a
    player could not tell apart.
    """
    for source_obj, static in _active_player_statics(state, "grant_warp"):
        if not _reaches_player(source_obj, static, pid):
            continue
        filt = static.get("affects_spells")
        price = static.get("warp_cost")
        if not filt or not price:
            # The loader requires both. Defaulting either here would hand warp
            # to every card in the hand, or hand it over free.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if _matches_printed(card, resolved):
            return str(price)
    return None


def granted_evoke_cost(state: GameState, pid: int, card: CardDef) -> str | None:
    """The evoke cost a static hands this card as ``pid`` casts it, or None.

    "Elemental permanent spells you cast from your hand gain evoke {4} as you
    cast them" -- Ashling, the Limitless. `granted_warp_cost`'s shape with
    evoke's rider (702.74a): a second price beside the printed one, and a
    permanent cast for it is sacrificed when it enters. The price is a fact
    about the granter (``evoke_cost``), so it is read here and carried on the
    action (`Action.granted_evoke`) for `Action.warp`'s reason.

    Hand-only, and not through a zone key on the filter: "from your hand" is
    the printed sentence, and the engine offers a printed evoke from the hand
    alone too, so `casting._cast_options` asks only for a card in a hand.

    **The first grant wins**, for `granted_warp_cost`'s reason.
    """
    for source_obj, static in _active_player_statics(state, "grant_evoke"):
        if not _reaches_player(source_obj, static, pid):
            continue
        filt = static.get("affects_spells")
        price = static.get("evoke_cost")
        if not filt or not price:
            # The loader requires both. Defaulting either would hand evoke to
            # every spell in the game, or hand it over free.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if _matches_printed(card, resolved):
            return str(price)
    return None


def granted_blitz(state: GameState, pid: int, card: CardDef) -> bool:
    """Whether a static gives this creature spell blitz as ``pid`` casts it.

    "Each creature spell you cast with mana value 4 or greater has blitz. The
    blitz cost is equal to its mana cost." -- Henzie "Toolbox" Torre.
    `granted_warp_cost`'s shape, with two differences that are the printed
    sentence. There is **no price on the static**: the grant prices each spell
    at that spell's own mana cost, so `casting._cast_options` reads it off the
    card. And there is **no zone**: the sentence is about spells you cast, not
    cards in your hand, so a creature cast from a graveyard or the command zone
    under another permission has blitz too -- the reason
    `granted_alternative_cost` takes no zone either.

    The filter reads the printed face, plus the literal ``mana_value``
    comparison Brisela's lock reads; `casting` never offers the grant on a card
    with X in its cost, whose mana value as a spell is not its face's (202.3e).

    A bool, not a count: a spell with blitz twice at one price is one cast line,
    for `granted_warp_cost`'s reason.
    """
    for source_obj, static in _active_player_statics(state, "grant_blitz"):
        if not _reaches_player(source_obj, static, pid):
            continue
        filt = static.get("affects_spells")
        if not filt:
            # The loader requires one. Defaulting to `{}` would hand blitz to
            # every spell in the game.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if _matches_printed(card, resolved):
            return True
    return False


def granted_pay_generic_with(state: GameState, pid: int, card: CardDef) -> frozenset[str]:
    """The ``pay_generic_with`` currencies statics hand ``card`` as ``pid`` casts it.

    "Nonartifact spells you cast have improvise" -- Inspiring Statuary. The
    spell has the keyword while it is being cast, exactly as if it were
    printed, so `casting.pay_generic_currencies` unions these with the card's
    own field and every reader of the currency sees one set. ``affects_spells``
    is matched against the face being cast, like every other cast-time grant.

    A union, not the first grant: two different keywords on one spell are both
    usable in the same cast (Statuary's improvise on a convoke spell taps
    creatures and artifacts alike), and two instances of one keyword on a spell
    are redundant, which a set says for free.
    """
    out: set[str] = set()
    for source_obj, static in _active_player_statics(state, "grant_pay_generic_with"):
        if not _reaches_player(source_obj, static, pid):
            continue
        currency = static.get("pay_generic_with")
        filt = static.get("affects_spells")
        if not currency or not filt:
            # The loader requires both; defaulting the filter would hand the
            # keyword to every spell.
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if _matches_printed(card, resolved):
            out.add(str(currency))
    return frozenset(out)


def granted_miracle_cost(state: GameState, pid: int, card: CardDef) -> str | None:
    """The miracle cost a static hands this card in ``pid``'s hand, or None.

    "Nonland cards in your hand have miracle {0}" -- Molecule Man.
    `granted_warp_cost`'s shape for the draw-time price: the grant is read by
    `replacements._miracle` once the drawn card is in hand, so the static must
    be active as the card is drawn (702.94a reveals it *as* it is drawn), and a
    card drawn before the granter arrived was never offered.

    **The first grant wins**, for `granted_warp_cost`'s reason: two Molecule
    Men are one miracle cost, not two identical offers.
    """
    for source_obj, static in _active_player_statics(state, "grant_miracle"):
        if not _reaches_player(source_obj, static, pid):
            continue
        filt = static.get("affects_spells")
        price = static.get("miracle_cost")
        if not filt or not price:
            # The loader requires both; defaulting either would hand miracle
            # to every card, or hand it over free.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if _matches_printed(card, resolved):
            return str(price)
    return None


def first_draw_reveals(state: GameState, pid: int) -> tuple[tuple[int, ...], bool]:
    """The `reveal_first_draw` statics reaching ``pid``, and whether one is a "must".

    "You may reveal the first card you draw each turn as you draw it"
    (Inquisitor Eisenhorn, `reveal_optional`); "Reveal the first card you draw
    each turn" (Primitive Etchings). Read by `replacements._reveal_first_draw`
    with the card just drawn, so a static must be active *as* the card is drawn
    -- the printed "as you draw it", and the moment `granted_miracle_cost` is
    read too.

    Returns the oids of every such static's source, which the reveal carries as
    `granted_by` so each "whenever you reveal a card this way" hears it, and
    ``True`` when any of them is mandatory: one card revealed is revealed for
    every ability that asked, so a "must" beside a "may" leaves nothing to ask.
    """
    sources: list[int] = []
    mandatory = False
    for source_obj, static in _active_player_statics(state, "reveal_first_draw"):
        if not _reaches_player(source_obj, static, pid):
            continue
        if source_obj.oid not in sources:
            sources.append(source_obj.oid)
        if not static.get("reveal_optional"):
            mandatory = True
    return tuple(sources), mandatory


def granted_alternative_cost(
    state: GameState, pid: int, card: CardDef
) -> Mapping[str, Any] | None:
    """The price a static lets ``pid`` pay *instead of* this spell's mana cost.

    "You may pay eight {E} rather than pay the mana cost for permanent spells
    you cast" -- Nissa, Worldsoul Speaker. An alternative cost (118.9) handed to
    a whole class of spell by a permanent, which `granted_warp_cost` is for a
    mana price and this is for any other: the returned mapping is a cost spec,
    ``{"pay_energy": 8}``, and the cast line prices the mana half free and
    charges it.

    No zone in the filter, because none is printed: a permanent spell cast from
    the command zone or from a graveyard under another permission is a spell
    you cast, and 118.9d still adds the commander tax on top.

    **The first grant wins**, for `granted_warp_cost`'s reason: two Nissas are
    one alternative cost, not two identical cast lines.
    """
    for source_obj, static in _active_player_statics(state, "granted_alternative_cost"):
        if not _reaches_player(source_obj, static, pid):
            continue
        filt = static.get("affects_spells")
        price = static.get("cost")
        if not filt or not price:
            # The loader requires both. Defaulting either would re-price every
            # spell, or hand it over free.
            continue
        who = str(filt.get("controller", "you"))
        if who == "you" and source_obj.controller != pid:
            continue
        if who == "opponent" and source_obj.controller == pid:
            continue
        resolved = resolve_chosen_colors(resolve_chosen_subtypes(filt, source_obj), source_obj)
        if _matches_printed(card, resolved):
            return price
    return None


def player_plays_lands_from_library_top(state: GameState, pid: int) -> bool:
    """Whether this player may play the top card of their library, if it is a land.

    Oracle of Mul Daya, Courser of Kruphix. Only the *top* card, which is what
    the cards say and also the only part of a hidden zone anybody is allowed to
    know about.
    """
    return _player_static(state, pid, "play_lands_from_library_top")


def player_extra_land_drops(state: GameState, pid: int) -> int:
    """Sum of every *active* ``extra_land_drops`` static affecting this player.

    A switched-off one contributes nothing rather than its amount -- the one
    place among the player-wide statics where the gate changes a number instead
    of a permission.
    """
    return sum(
        _static_value(state, static.get("amount"), obj)
        for obj, static in _active_player_statics(state, "extra_land_drops")
        if _reaches_player(obj, static, pid)
    )


def token_creation_replacements(state: GameState, pid: int) -> list[Mapping[str, Any]]:
    """The active ``replace_token_creation`` statics reaching ``pid``, in battlefield order.

    Academy Manufactor, Divine Visitation, Stridehangar Automaton, and the
    doublers -- Doubling Season, Parallel Lives, Bard, King of Dale. Read by
    `primitives._token_creation_plan` and by nothing else, the way
    `untap_during_each_untap_step` is read by the untap step alone: a token that
    is about to be created has no object for a characteristic to attach to, so
    this cannot be a layer -- it is a fact about what *will* be made.

    ``pid`` is the player the token will be created *under*. `affects_player` is
    optional here and defaults to ``"you"`` -- every card before Primal Vigor
    said "you" and was written without the key -- so the default is the
    source's controller, and ``"any"`` is Primal Vigor's "if one or more tokens
    would be created", which names nobody.
    Order is `state.battlefield` order, which is arrival order: rule 616.1 gives
    the choice of which replacement to apply first to the affected player, and
    this engine does not ask -- see `_token_creation_plan`, which owns that
    divergence and the once-per-event rule with it.
    """
    return [
        static
        for obj, static in _active_player_statics(state, "replace_token_creation")
        if _reaches_player(obj, static, pid) and "copy_instead" not in static
    ]


def token_copy_replacements(
    state: GameState, pid: int
) -> list[tuple[GameObject, Mapping[str, Any]]]:
    """The active ``copy_instead`` ``replace_token_creation`` statics reaching
    ``pid``, each beside its source, in battlefield order.

    Esix, Fractal Bloom. Kept apart from `token_creation_replacements` because
    this mode asks a question -- "you may instead choose a creature" -- and
    `primitives.create_token` cannot stop for one. The effect layer asks it
    just before the creation (`effects.tokens.ask_token_copies`) and hands the
    answer down; the source is returned because the choice is its
    controller's and "other than Esix" is resolved against it.
    """
    return [
        (obj, static)
        for obj, static in _active_player_statics(state, "replace_token_creation")
        if _reaches_player(obj, static, pid) and "copy_instead" in static
    ]


def counter_placement_replacements(
    state: GameState,
    oid: int,
    kind: str,
    *,
    as_cost: bool = False,
    by: int | None = None,
) -> list[Mapping[str, Any]]:
    """The active ``replace_counters`` statics that apply to this placement.

    High Score, Hardened Scales, Doubling Season, Corpsejack Menace. Read by
    `primitives.add_counters` and by nothing else, the way
    `token_creation_replacements` is read by `create_token` alone: a
    replacement is a fact about what *will* happen, not a characteristic of
    anything, so it cannot be a layer.

    Filtered here rather than in the caller so both halves of "would be put on
    **a creature you control**" and "**+1/+1** counters" are asked in one place.
    ``_matches`` refuses anything not on the battlefield, which is what keeps
    these statics away from the suspend counters on a card in exile.

    Order is `state.battlefield` order, which is arrival order. 616.1 gives the
    choice to the affected player and this engine does not ask -- see
    `primitives._replaced_counter_amount`, which owns that divergence together
    with 614.5.

    ``as_cost`` is a placement made while paying a cost -- a planeswalker's +N
    loyalty ability. An ``effects_only`` static (Doubling Season's "if **an
    effect** would put") skips it, because a cost is not an effect.

    ``by`` is the player **putting** the counters (122.6a), read by a static
    with ``put_by`` -- Innkeeper's Talent's "if **you** would put". Such a
    static names no recipient filter of its own and reaches every permanent.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return []
    out: list[Mapping[str, Any]] = []
    for source_obj, static in _battlefield_statics(state):
        if not _counter_static_applies(source_obj, static, kind, as_cost=as_cost, by=by):
            continue
        affects = static.get("affects")
        if affects is None and static.get("put_by") is not None:
            # "…on a permanent": any permanent, whoever controls it.
            affects = {"controller": "any"}
        if not _matches(state, obj, source_obj, affects):
            continue
        out.append(static)
    return out


def counters_prohibited(state: GameState, oid: int, kind: str) -> bool:
    """Can ``kind`` counters not be put on this permanent at all?

    Darksteel Angel, Melira, Sylvok Outcast: "Creatures you control can't have
    -1/-1 counters put on them." A ``cant_have_counters`` static, and a
    prohibition rather than a replacement (101.2: "can't" beats every "can"),
    so it is asked **before** any `replace_counters` static: a placement that
    cannot happen is not one Hardened Scales or Doubling Season would modify
    ("if one or more counters would be put" -- none would).

    Read by `primitives.add_counters` (every effect, wither and infect damage,
    proliferate, `double_counters`, a cost's counters), `zones._entering_counters`
    (every "enters with", persist and undying included -- the permanent simply
    enters without them) and `costs.can_pay`, which refuses a cost that would
    put such a counter on (Melira's ruling: that cost can't be paid). `counter`
    is required by the loader, so the kind always narrows.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return False
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "cant_have_counters":
            continue
        if str(static.get("counter")) != kind:
            continue
        if _matches(state, obj, source_obj, static.get("affects")):
            return True
    return False


def legend_rule_exempt(state: GameState, oid: int) -> bool:
    """Does the legend rule not apply to this permanent?

    Council of Reeds: "The \"legend rule\" doesn't apply to creatures you
    control." A ``legend_rule_exemption`` static, read by `sba._legend_rule`,
    which leaves a matching permanent out of the per-name grouping (704.5j) --
    so two legendary creatures named alike both stay, and a matching one never
    makes a non-matching namesake go. ``affects`` is required by the loader, so
    the filter always narrows: no card says the rule is off for everything.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return False
    return any(
        static.get("effect") == "legend_rule_exemption"
        and _matches(state, obj, source_obj, static.get("affects"))
        for source_obj, static in _battlefield_statics(state)
    )


def _counter_static_applies(
    source_obj: GameObject,
    static: Mapping[str, Any],
    kind: str,
    *,
    as_cost: bool,
    by: int | None,
) -> bool:
    """The recipient-independent half of a ``replace_counters`` static's test:
    the effect, the kind, cost versus effect, and who is putting them."""
    if static.get("effect") != "replace_counters":
        return False
    if as_cost and static.get("effects_only"):
        return False
    wanted = static.get("counter")
    if wanted is not None and str(wanted) != kind:
        return False
    if static.get("put_by") == "you" and (by is None or by != source_obj.controller):
        return False
    return True


def player_counter_replacements(
    state: GameState, pid: int, kind: str, *, by: int | None = None
) -> list[Mapping[str, Any]]:
    """The ``replace_counters`` statics that apply to counters put on a **player**.

    Innkeeper's Talent's "…on a permanent **or player**", Vorinclex's too: a
    poison counter is a counter (122.1), and "put on a player" is the printed
    reach. Only a static that names players through ``affects_player`` reaches
    one -- every recipient-keyed card before it ("a permanent you control")
    names a permanent, and a player is not one. Read by
    `primitives.add_poison` alone, in battlefield order for
    `counter_placement_replacements`' reasons.
    """
    out: list[Mapping[str, Any]] = []
    for source_obj, static in _battlefield_statics(state):
        if static.get("affects_player") is None:
            continue
        if not _counter_static_applies(source_obj, static, kind, as_cost=False, by=by):
            continue
        if not _reaches_player(source_obj, static, pid):
            continue
        out.append(static)
    return out


#: The keys a ``damage_source`` with ``any_zone`` may name beside
#: ``controller`` and ``exclude_self``: the face `_matches_printed` reads, and
#: nothing that only a permanent has. "A **Giant** source you control"
#: (Calamity Bearer), "a **red** source you control" (Torbran), "sources you
#: control **of the chosen type**" (Collective Inferno) -- each a quality the
#: instant on the stack has as readily as the creature on the battlefield,
#: where "tapped", "attached" or "entered this turn" would describe a
#: permanent and nothing else. The loader refuses any other key beside it.
DAMAGE_SOURCE_FACE_KEYS = frozenset(
    {
        "types",
        "any_types",
        "not_types",
        "subtypes",
        "not_subtypes",
        "supertypes",
        "not_supertypes",
        "colors",
        "min_colors",
        "colorless",
        "keywords",
        "not_keywords",
        "name",
        "mana_cost",
        "mana_value",
    }
)


def _dealer_controlled(obj: GameObject, source_obj: GameObject, dealer: Mapping[str, Any]) -> bool:
    """The ``controller`` and ``exclude_self`` half of an any-zone ``damage_source``.

    Off the dealer's controller wherever it stands: a spell's is whoever cast
    it, a permanent's whoever holds it now, an emblem's the player who has it
    (114.2). "**Another** source you control" (Thor, Asgard's Avenger) leaves
    the static's own permanent out: its abilities' damage is dealt by it, and
    a burn spell never is.
    """
    if dealer.get("exclude_self") and obj.oid == source_obj.oid:
        return False
    if is_chosen_player_spec(dealer.get("controller")):
        return source_obj.chosen_player is not None and obj.controller == source_obj.chosen_player
    who = str(dealer.get("controller") or "you")
    if who == "you":
        return obj.controller == source_obj.controller
    if who == "opponent":
        return obj.controller != source_obj.controller
    return True


def _matches_damage_source(
    state: GameState,
    obj: GameObject,
    source_obj: GameObject,
    dealer: Mapping[str, Any],
) -> bool:
    """Does ``obj`` answer a damage static's ``damage_source``?

    Two readings, and the printed noun picks between them (109.2, 109.5).

    **A source**, in any zone. "A source you control" covers the instant on
    the stack, the token, the ability -- anything that can deal damage -- and
    `op_damage`'s dealer for a burn spell is the resolving *spell* object.
    Twinflame Tyrant and Fiery Emancipation are about burn spells first and
    creatures second. A filter naming **only** ``controller`` (and
    ``exclude_self``) says it by its shape; a filter that also names a quality
    of the source -- "a **Giant** source", "a **red** source", "sources ...
    **of the chosen type**" -- says it with ``any_zone``, and its quality is
    read off the source's current characteristics wherever it stands: `chars`
    for a permanent, so a changeling and a creature granted the type (Arcane
    Adaptation, Maskwood Nexus, "it becomes a Dragon") count, and
    `off_battlefield_face` for anything else, so a Kindred instant of the
    chosen type doubles from the stack, changeling CDA and off-battlefield
    type grants included. A face-down spell shows no name, colour or
    creature type, so it matches no quality.

    **A permanent**, everywhere else: "equipped creature", "another
    creature", "a Lizard you control" all name a permanent (109.2), and
    `_matches` refuses anything off the battlefield by construction, so it
    answers them exactly. Read with ``derived`` -- the characteristics the
    dealer has *now*, after every layer -- because no layer reads damage,
    so asking `chars` here is no loop: "if a creature would deal damage"
    asks about a creature-land that is animated and not about one that is
    not.

    An **empty** filter is neither widened shape -- ``{}`` falls through to
    `_matches`, where the default ``controller: "you"`` makes it "a permanent
    you control".
    """
    if dealer.get("any_zone") or (
        "controller" in dealer and set(dealer) <= {"controller", "exclude_self"}
    ):
        if not _dealer_controlled(obj, source_obj, dealer):
            return False
        face_filter = {k: v for k, v in dealer.items() if k in DAMAGE_SOURCE_FACE_KEYS}
        if not face_filter:
            return True
        if obj.on_battlefield:
            return _matches(
                state, obj, source_obj, {**face_filter, "controller": "any"}, derived=True
            )
        if obj.face_down:
            return False
        face_filter = resolve_chosen_colors(
            resolve_chosen_subtypes(face_filter, source_obj), source_obj
        )
        return _matches_printed(off_battlefield_face(state, obj), face_filter, cdas=False)
    return _matches(state, obj, source_obj, dealer, derived=True)


def _damage_replacements(
    state: GameState,
    source_oid: int | None,
    target_oid: int | None,
    *,
    target_pid: int | None,
    is_combat: bool,
) -> Iterator[Mapping[str, Any]]:
    """Every `replace_damage` static that reaches this one damage event.

    ``target_oid`` is ``None`` when the damage is being dealt to a **player**,
    and ``target_pid`` names that player then. Exactly one of the two exists
    at a time, which is what makes the recipient side a **union** rather than
    the conjunction the two filters would otherwise form:

    * neither `affects` nor `affects_player` -- Furnace of Rath's "to a
      permanent or player", which names no recipient at all and reaches both;
    * `affects` alone -- "…to equipped creature", the Flail's second line. A
      player is not a permanent, so it never reaches the face;
    * `affects_player` alone -- "…to an opponent", naming a seat and nothing
      on the battlefield;
    * **both** -- Twinflame Tyrant's "to an opponent **or** a permanent an
      opponent controls". ANDing them would double nothing, because no single
      damage event is dealt to a player *and* a permanent.

    Each static is yielded once, which is 614.5: a replacement applies to an
    event at most once. :func:`damage_multiplier` and :func:`damage_addend`
    read the two axes off the same set, so they can never disagree about
    which statics apply.
    """
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "replace_damage":
            continue
        if static.get("combat_only") and not is_combat:
            continue
        dealer = static.get("damage_source")
        if dealer is not None:
            obj = state.objects.get(source_oid) if source_oid is not None else None
            if obj is None or not _matches_damage_source(state, obj, source_obj, dealer):
                continue
        recipient = static.get("affects")
        seats = static.get("affects_player")
        if recipient is not None or seats is not None:
            if target_oid is None:
                # Damage to a player: only the `affects_player` half can speak
                # for it. Absent, the static named permanents and this is not
                # one of them.
                if seats is None or target_pid is None:
                    continue
                if not _reaches_player(source_obj, static, target_pid):
                    continue
            else:
                # Damage to a permanent: symmetrically, only `affects` can.
                obj = state.objects.get(target_oid)
                if recipient is None or obj is None:
                    continue
                if not _matches(state, obj, source_obj, recipient):
                    continue
        yield static


def damage_multiplier(
    state: GameState,
    source_oid: int | None,
    target_oid: int | None,
    *,
    target_pid: int | None = None,
    is_combat: bool,
) -> int:
    """What this damage is multiplied by, after every `replace_damage` applies.

    Inquisitor's Flail, Furnace of Rath, Gratuitous Violence, Fiery
    Emancipation, Twinflame Tyrant. Which statics reach the event is
    :func:`_damage_replacements`' question; this is the product of their
    ``damage_multiplier`` (an addend static contributes 1). Multiplication
    commutes, so 616.1's unasked ordering cannot show between two of these --
    it shows against an addend, and :func:`replaced_damage` owns that.
    """
    multiplier = 1
    for static in _damage_replacements(
        state, source_oid, target_oid, target_pid=target_pid, is_combat=is_combat
    ):
        multiplier *= max(1, int(static.get("damage_multiplier") or 1))
    return multiplier


def damage_addend(
    state: GameState,
    source_oid: int | None,
    target_oid: int | None,
    *,
    target_pid: int | None = None,
    is_combat: bool,
) -> int:
    """What is added to this damage by every `replace_damage` that applies.

    Thor, Asgard's Avenger and Torbran: "it deals that much damage **plus 1**
    instead." The additive axis of the same static, read off the same set as
    :func:`damage_multiplier` and **summed**, because two such statics are two
    replacements each applying once to the event (614.5): plus 1, then plus 1
    again. A multiplier static contributes 0.
    """
    addend = 0
    for static in _damage_replacements(
        state, source_oid, target_oid, target_pid=target_pid, is_combat=is_combat
    ):
        addend += max(0, int(static.get("damage_addend") or 0))
    return addend


def replaced_damage(
    state: GameState,
    amount: int,
    source_oid: int | None,
    target_oid: int | None,
    *,
    target_pid: int | None = None,
    is_combat: bool,
    addends_first: bool = False,
) -> int:
    """``amount`` after every `replace_damage` multiplier and addend applies.

    **616.1 and the order of a doubler against an addend.** The affected
    player -- the player being dealt the damage, or the damaged permanent's
    controller -- chooses which replacement applies first, and here the order
    shows: under Furnace of Rath and Thor a 3-damage hit is 3*2+1 = 7 or
    (3+1)*2 = 8. The damage primitives are not generators (combat damage
    reaches them), so they cannot ask; this applies every multiplier
    **before** every addend, the smaller hit and the order the one being hit
    picks -- the same judgement `damage_player` makes in placing a prevention
    ahead of the doubling.

    ``addends_first`` is the one exception, the Panther Habit shield that turns
    the damage into +1/+1 counters: there the permanent's controller wants the
    *larger* number, so the addends go first. The divergence -- an affected
    player who wanted the other order cannot have it -- is recorded in
    ``docs/rules-coverage.md``.
    """
    multiplier = damage_multiplier(
        state, source_oid, target_oid, target_pid=target_pid, is_combat=is_combat
    )
    addend = damage_addend(
        state, source_oid, target_oid, target_pid=target_pid, is_combat=is_combat
    )
    if addends_first:
        return (amount + addend) * multiplier
    return amount * multiplier + addend


def damage_cap(
    state: GameState, target_oid: int | None, *, target_pid: int | None = None
) -> int | None:
    """The most of one damage event that may reach this recipient, or ``None``.

    Ajani Steadfast's emblem: "If a source would deal damage to you or a
    planeswalker you control, prevent all but 1 of that damage." Every
    `prevent_all_but` static that names the recipient caps the event at its
    ``amount``; with several, the smallest cap is the one that bites.

    The recipient side reads exactly as `damage_multiplier`'s does -- ``affects``
    for a permanent, ``affects_player`` for a seat, a union when both are
    written -- because it is the same printed "to you or a planeswalker you
    control" shape. Read by `primitives.damage_permanent` and
    `primitives.damage_player` alone.
    """
    cap: int | None = None
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "prevent_all_but":
            continue
        recipient = static.get("affects")
        seats = static.get("affects_player")
        if target_oid is None:
            if seats is None or target_pid is None:
                continue
            if not _reaches_player(source_obj, static, target_pid):
                continue
        else:
            obj = state.objects.get(target_oid)
            if recipient is None or obj is None:
                continue
            if not _matches(state, obj, source_obj, recipient):
                continue
        value = max(0, _static_value(state, static.get("amount"), source_obj))
        cap = value if cap is None else min(cap, value)
    return cap


def prevented_player_damage(
    state: GameState, pid: int, source_oid: int | None, *, is_combat: bool = False
) -> int:
    """How much of one damage event to the **player** ``pid`` is prevented.

    "If a source an opponent controls would deal damage to you, prevent 1 of
    that damage" (Heart-Shaped Herb); "if a creature would deal damage to you,
    prevent 1 of that damage" (Orbs of Warding). 615.1: a static prevention
    shield that subtracts N from **each** event and lets the rest through --
    the seat-side reading of the `prevent_damage` static's absorb, which
    `characteristics.prevented_damage` answers for a permanent.

    Summed over every `prevent_damage` static whose ``affects_player`` names
    ``pid`` and whose optional ``damage_source`` names the dealer, so two
    Herbs prevent 2. ``damage_source`` reads the dealer's **derived**
    characteristics (see `_matches_damage_source`); a controller-only filter
    -- the Herb's "a source an opponent controls" -- reaches a burn spell on
    the stack as well as a permanent. Damage with no source matches no
    ``damage_source``. A ``prevent_all`` static never reaches here: the
    loader refuses it beside ``affects_player``. Read by
    `primitives.damage_player` alone.
    """
    total = 0
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "prevent_damage":
            continue
        if static.get("affects_player") is None or static.get("prevent_all"):
            continue
        if not prevention_reaches(static, is_combat=is_combat):
            continue
        if not _reaches_player(source_obj, static, pid):
            continue
        dealer = static.get("damage_source")
        if dealer is not None:
            obj = state.objects.get(source_oid) if source_oid is not None else None
            if obj is None or not _matches_damage_source(state, obj, source_obj, dealer):
                continue
        total += max(0, _static_value(state, static.get("amount"), source_obj))
    return total


def printed_token_matches(state: GameState, def_id: str, selector: Mapping[str, Any]) -> bool:
    """Does the token about to be created match this filter?

    A token definition is nothing *but* a printed face -- there is no object yet,
    no controller on it and no board state -- so this is `_matches_printed` and
    only `_matches_printed`, shared with the counting filters rather than
    rewritten beside `create_token`, where the two spellings of "Artifact
    subtype Treasure" would drift.

    An empty selector matches everything, which is the one place the static
    filter language differs here on purpose: `_matches` refuses `None` because
    "every permanent gets +1/+1" is not a card, and "if you would create a
    token" with no filter at all is a shape a card really does print.
    """
    return _matches_printed(state.registry.get(def_id), selector)


def commander_subtypes(state: GameState, pid: int) -> frozenset[str]:
    """Every creature type this player's commanders currently have.

    The union across their commanders, so a partner pair contributes both
    halves' types -- "shares a creature type with your commander" is satisfied
    by either one.

    Read through `chars` where the commander is on the battlefield and off the
    printed card otherwise: an animated or type-changed general really does
    share its new type, and a commander sitting in the command zone -- where it
    is for most of the game -- has only what is printed on it.

    Lives here rather than in `selectors` because both halves of the filter
    language ask it: `selectors.matches` for effects, and
    `triggers.matches_card_filter` for trigger filters, which is the one Path of
    Ancestry actually reaches.
    """
    out: set[str] = set()
    for oid in state.commanders_of(pid):
        obj = state.objects.get(oid)
        if obj is None:
            continue
        if obj.zone is Zone.BATTLEFIELD:
            out |= set(chars(state, oid).subtypes)
        else:
            card = state.card_of(obj)
            out |= card.subtypes | card.cda_subtypes  # 604.3: changeling in the command zone
    return frozenset(out)
