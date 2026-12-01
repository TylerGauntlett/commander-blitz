"""The stack: putting spells and abilities on it, and resolving them.

Resolution is a generator so an effect can pause mid-resolution to ask its
controller a question ("sacrifice a creature", "choose a mode") without the
engine needing continuations or state snapshots.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from dataclasses import replace
from itertools import combinations
from typing import TYPE_CHECKING, Any

from .actions import DecisionOption, PendingDecision
from .carddef import (
    BESTOW_TARGET,
    BLITZ_DIES_DRAW,
    MUTATE_TARGET,
    Ability,
    CardDef,
    TargetSpec,
    is_repeatable,
    rules_ability,
)
from .characteristics import (
    abilities_of,
    borrowed_ability,
    granted_ability_origin,
    printed_abilities,
)
from .division import ability_division_caps, ask_damage_division, divided_effects
from .effects import execute
from .effects.conditions import evaluate
from .effects.context import EffectContext, ask_mode, ask_targets, ask_yes_no
from .effects.modes import (
    ask_none_or_exactly,
    chosen_at_random,
    modal_bounds,
    mode_labels,
    none_or_exactly,
    pick_at_random,
    record_per_turn,
    unspent,
)
from .effects.selectors import select_players
from .effects.values import evaluate_value
from .enums import DecisionKind, Step, Zone
from .events import EventType
from .primitives import (
    attach,
    attach_to_player,
    grant_ability,
    grant_keyword,
    merge_permanents,
    shuffle_library,
)
from .structs import CAST_CHOSEN_TYPE, DelayedTrigger, StackItem, TargetRef, TriggerInstance
from .targeting import (
    declared_by_spec,
    describe_ref,
    enumerate_target_tuples,
    filter_legal,
    kicked_targets,
    seat_groups,
    selectable_modes,
    target_count,
)
from .triggers import fire
from .zones import (
    link_exiled,
    move_object,
    offer_as_enters_effects,
    offer_enters_copy,
    offer_enters_costs,
    offer_enters_replacement,
    offer_read_ahead,
    offer_riot_choice,
)

if TYPE_CHECKING:  # pragma: no cover
    from .state import GameState


def push_spell(
    state: GameState,
    oid: int,
    controller: int,
    targets: Sequence[TargetRef] = (),
    *,
    x: int = 0,
    kicked: bool = False,
    gift_to: int | None = None,
    evoked: bool = False,
    warped: bool = False,
    blitzed: bool = False,
    evoke_sacrifice: bool = False,
    impending: bool = False,
    flashback: bool = False,
    granted_escape: bool = False,
    graveyard_permission: int | None = None,
    exiles_instead: bool = False,
    enters_tapped: bool = False,
    overloaded: bool = False,
    cost_option: int | None = None,
    spree_modes: tuple[int, ...] = (),
    spliced: tuple[str, ...] = (),
    face_down: bool = False,
    second_face: bool = False,
    fused: bool = False,
    bestowed: bool = False,
    mutated: bool = False,
    modes: tuple[int, ...] = (),
    modes_answered: bool = False,
    with_priority: bool = False,
) -> StackItem:
    """Move a card from hand (or the command zone) onto the stack as a spell."""
    obj = state.objects[oid]
    card = state.card_of(obj)

    # Removed by hand rather than via move_object: a spell going on the stack must
    # not fire leave-the-zone triggers or reset the state we are about to set.
    #
    # A spell that was **made** on the stack has no zone to leave -- a prepared
    # permanent's copy is created there, and the battlefield the permanent is
    # still standing on is not a player-owned list anyway.
    if obj.zone not in (Zone.STACK, Zone.BATTLEFIELD):
        source_list = state.players[obj.owner].zone_list(obj.zone)
        if oid in source_list:
            source_list.remove(oid)
    # Rebound reads this on resolution, and this is the only moment it is
    # knowable: by then the card is on the stack and every spell looks alike.
    obj.cast_from_hand = obj.zone is Zone.HAND
    obj.cast_from_zone = obj.zone.value
    # "If this spell was foretold" (702.143). Asked of the card as it leaves
    # exile, because the foretelling is a fact about the card in exile and is
    # forgotten the next time it moves (400.7). The cost paid is not read: a
    # foretold card cast for its foretell cost and one cast out of the same
    # exile some other way were both foretold.
    obj.cast_foretold = obj.zone is Zone.EXILE and obj.foretold_by is not None
    # Addendum (Ravnica Allegiance): "if you cast this spell during your main
    # phase". Stamped here, with `cast_from_hand`, because this is the moment
    # the sentence is about and the only moment it is knowable -- the spell can
    # be cast in a main phase and resolve after a response has carried the game
    # into combat, so a phase read at resolution answers a different question.
    # Both halves are recorded: which step, and whether the caster was the
    # active player, because "your main phase" is both.
    obj.cast_step = state.step
    obj.cast_on_own_turn = state.active_player == controller
    # 307.1, asked before this spell joins the stack: a sorcery may be cast by
    # the active player, holding priority, in a main phase, while the stack is
    # empty. `with_priority` is the caller's word for the second clause -- only
    # `Game._cast` casts with priority; every other caller is an effect
    # resolving, a turn-based action or a trigger, and none of those is a
    # moment a sorcery could have been cast.
    obj.cast_at_sorcery_timing = (
        with_priority
        and state.active_player == controller
        and state.step in (Step.PRECOMBAT_MAIN, Step.POSTCOMBAT_MAIN)
        and not state.stack
    )
    # Bestow (702.103a). Recorded on the object as well as the stack item,
    # because it outlives the spell: it is what makes the resolved permanent an
    # Aura, and `chars` asks the object rather than the stack.
    obj.cast_bestowed = bestowed
    # A second castable face -- an Adventure, an Aftermath half, one half of a
    # split card. Set before `card_of` is asked anything, for the reason
    # disturb's transform below is: everything from here on names the card, and
    # a spell that showed one face on the stack and another wherever it landed
    # would be two different cards to everyone watching.
    if second_face and card.second_face is not None:
        obj.showing_second_face = True
        card = state.card_of(obj)
    # Disturb: the card is cast **transformed**, so it is the back face from
    # here on -- name, types and effects included. Set before `card_of` is asked
    # anything, since a spell that showed its front face on the stack and its
    # back face on the battlefield would be two different cards.
    if flashback and card.graveyard_cast_transformed and card.back_face:
        obj.transformed = True
        obj.cast_transformed = True
        # Re-read: everything below names the card, and a spell that showed its
        # front face on the stack and its back face on the battlefield would be
        # two different cards to everyone watching.
        card = state.card_of(obj)
    obj.zone = Zone.STACK
    obj.controller = controller

    item = StackItem(
        sid=state.alloc_sid(),
        kind="spell",
        controller=controller,
        def_id=card.id,
        oid=oid,
        targets=tuple(targets),
        x=x,
        kicked=kicked,
        gift_to=gift_to,
        evoked=evoked,
        warped=warped,
        blitzed=blitzed,
        evoke_sacrifice=evoke_sacrifice,
        impending=impending,
        fused=fused,
        bestowed=bestowed,
        mutated=mutated,
        flashback=flashback,
        granted_escape=granted_escape,
        graveyard_permission=graveyard_permission,
        exiles_instead=exiles_instead,
        enters_tapped=enters_tapped,
        overloaded=overloaded,
        cost_option=cost_option,
        spree_modes=spree_modes,
        spliced=spliced,
        face_down=face_down,
        modes=modes,
        modes_answered=modes_answered,
        description="a face-down creature" if face_down else card.name,
    )
    obj.stack_id = item.sid
    state.stack.append(item)
    state.bump_chars()
    if card.as_cast:
        # "…as you cast this spell" (601.2): evaluated now, with the costs
        # paid and the card on the stack, and never again. A creature that
        # dies or shrinks in response changes the board, not the number.
        # Bound on the item, so a copy carries it (707.10) and the resolving
        # `spell_effects` read it with ``{"binding": name}``.
        cast_ctx = EffectContext(
            state=state,
            controller=controller,
            source_oid=oid,
            x=x,
            kicked=kicked,
            source_name=card.name,
            source_def_id=card.id,
        )
        for name, expr in card.as_cast.items():
            item.bindings[name] = evaluate_value(cast_ctx, expr)
    announce_targets(state, item)
    return item


def announce_targets(
    state: GameState, item: StackItem, refs: Sequence[TargetRef] | None = None
) -> None:
    """Fire `BECAME_TARGET` for everything this stack item targets.

    ``refs`` narrows it to the targets an effect has just *changed*
    (`choose_new_targets`, 115.7): an object becomes the target of a spell
    when the spell is retargeted onto it, and one the spell kept was a target
    already.

    Rule 603.2d: "becomes the target of" triggers fire as the spell or ability
    is *put on the stack*, not as it resolves. That timing is the whole of ward
    -- the point is to make the opponent pay before the removal spell does
    anything -- and it is why this is here rather than in `resolve`.

    Called from all three push sites, so nothing that reaches the stack with
    targets can miss it. `push_triggered_ability` chooses its targets after
    building the item, so it calls this itself once they are set.
    """

    source = item.oid if item.is_spell else item.source_oid
    for ref in item.targets if refs is None else refs:
        if ref.kind == "object":
            target = state.objects.get(ref.id)
            fire(
                state,
                EventType.BECAME_TARGET,
                # The caster. See `EventType.BECAME_TARGET`.
                player=item.controller,
                source=source,
                oid=ref.id,
                # The card *being targeted*, not the spell doing it: the log
                # line is "Alice targets Test Warded", and the spell already
                # named itself on the cast line above.
                card=state.card_of(target).id if target is not None else None,
                sid=item.sid,
                is_spell=1 if item.is_spell else 0,
                # "…the target of an **activated** ability" (Professor Hojo):
                # ``"activated"`` or ``"triggered"`` off the item, absent for a
                # spell. See `TriggerSpec.targeted_by`.
                ability_kind=item.ability_kind,
            )
        elif ref.kind == "player":
            # No object, so no permanent's trigger can be about it -- but the
            # event is still worth logging, and a future "whenever you become
            # the target" reads the same shape.
            fire(
                state,
                EventType.BECAME_TARGET,
                player=item.controller,
                source=source,
                target_player=ref.id,
                sid=item.sid,
                is_spell=1 if item.is_spell else 0,
                ability_kind=item.ability_kind,
            )


def pull_spell_off_stack(
    state: GameState,
    sid: int,
    to_zone: Zone,
    *,
    cause: str = "",
    by: int | None = None,
    to_index: int | None = None,
) -> StackItem | None:
    """Take a spell off the stack **without countering it**, and move its card.

    The counterpart of :func:`push_spell`, and deliberately not a counter.
    Countering is one specific action (701.5a) with three observable
    consequences the rules attach to it and to nothing else: it is stopped by
    "this spell can't be countered", it puts the card into its owner's
    graveyard, and it is the thing "whenever a spell is countered" watches.
    "Return target spell to its owner's hand" (Reprieve) shares none of them --
    it is a plain zone change of the card the spell is, so an uncounterable
    spell is returned like any other and nothing that watches for a countered
    spell sees anything happen.

    ``to_zone`` is a parameter rather than a constant because *where the card
    goes* is the only thing that varies between the effects that do this;
    everything above it -- unlinking the object, forgetting the face it was cast
    as, and a copy ceasing to exist -- is the same however far it travels.
    ``to_index`` is `move_object`'s, for a library: ``None`` is the bottom, 0
    the top (Endless Detour).

    Returns the removed :class:`StackItem`, or ``None`` when that ``sid`` is not
    a spell on the stack any more. That is not an error: targets are re-checked
    on resolution (608.2b), and a spell that has already left is simply no
    longer there to move.
    """
    item = state.stack_item(sid)
    if item is None or not item.is_spell:
        return None
    state.stack = [it for it in state.stack if it.sid != sid]
    obj = state.objects.get(item.oid) if item.oid is not None else None
    if obj is None:
        return item
    obj.stack_id = None
    # It has stopped being a spell, so it stops showing the face it was cast as
    # -- 715.3c and 702.127b exile an Adventure or a disturbed face *as it
    # resolves*, and this one never did.
    obj.showing_second_face = False
    if obj.is_token:
        # Rule 706.10: a copy of a spell is not a card, so there is no card to
        # put anywhere -- 704.5e removes it the moment it is no longer on the
        # stack. Bouncing a storm copy therefore puts nothing into anybody's
        # hand, and moving it to `to_zone` first would emit a zone change
        # saying a card arrived there, which is a card the owner never had.
        # Removed here rather than left to the token state-based action, which
        # deliberately exempts the stack (see `sba`) and so would never see it.
        state.objects.pop(obj.oid, None)
        state.bump_chars()
        return item
    move_object(
        state, obj.oid, to_zone, to_player=obj.owner, to_index=to_index, cause=cause, by=by
    )
    return item


def push_activated_ability(
    state: GameState,
    source_oid: int,
    ability_index: int,
    controller: int,
    targets: Sequence[TargetRef] = (),
    *,
    x: int = 0,
    modes: tuple[int, ...] = (),
    modes_answered: bool = False,
    bindings: dict[str, Any] | None = None,
    sid: int | None = None,
) -> StackItem:
    """Put an activated ability on the stack.

    ``sid`` is one `Game._activate` allocated before the cost was paid, so the
    ABILITY_ACTIVATED event it fired then could already name the item this
    becomes -- "copy **that ability**" (Ashnod the Uncaring). Omitted, a fresh
    one is allocated here.
    """
    card = state.card(source_oid)
    # The **derived** list, which is the one legality offered from and
    # `game._activate` paid off. The printed list is shorter than it whenever the
    # ability being activated was granted -- Urza's Saga's "{2}, {T}: Create a
    # Construct" is at position 3 on the Saga and nowhere on its printed face.
    ability = abilities_of(state, source_oid)[ability_index]
    # Where the definition *lives*, settled now while the permanent still has
    # it. 608.2: the ability resolves independently of its source, so by the
    # time it does the Saga may have been sacrificed after chapter III and the
    # grant with it. An index into the recipient's list would then read the
    # printed list and resolve whatever sits there -- on Urza's Saga, chapter II
    # -- so a granted ability goes on the stack as (granter, index into the
    # granter's `grantable_abilities`), the pair `ability_of` already reads for a
    # granted trigger.
    origin = granted_ability_origin(state, source_oid, ability_index)
    granted_by, stored_index = origin if origin is not None else (None, ability_index)
    granted_def_id = state.card(granted_by).id if granted_by is not None else ""
    # One borrowed off a card in exile (`grant_exiled_abilities`) lives in no
    # pool at all, so the ability itself rides on the item -- see
    # `TriggerInstance.granted_ability`.
    borrowed = ability if borrowed_ability(state, source_oid, ability_index) else None
    item = StackItem(
        sid=sid if sid is not None else state.alloc_sid(),
        kind="ability",
        controller=controller,
        def_id=card.id,
        source_oid=source_oid,
        ability_index=stored_index,
        ability_kind="activated",
        granted_by=granted_by,
        granted_def_id=granted_def_id,
        granted_ability=borrowed,
        targets=tuple(targets),
        x=x,
        modes=modes,
        modes_answered=modes_answered,
        # What the cost named as it was paid -- see `costs.bind_paid_object`.
        bindings=dict(bindings or {}),
        description=f"{card.name}: {ability.text or 'activated ability'}",
    )
    state.stack.append(item)
    announce_targets(state, item)
    return item


def ability_of(state: GameState, item_or_trig) -> Ability | None:
    """The ability a stack item or pending trigger refers to.

    A *granted* ability does not live on the card of the permanent that has it
    -- it lives in the granter's ``grantable_abilities`` -- so the lookup has to
    ask where it came from. One helper, because getting this wrong in one of the
    two places would resolve the wrong ability entirely.
    """
    index = item_or_trig.ability_index
    if index is None:
        return None
    # A **negative** index is an ability the rules supplied rather than one any
    # card prints -- every ward, cloak's included. Answered first and without
    # reading the board, which is the property that makes granted ward hold: by
    # the time the trigger resolves the static that granted it may be gone, and
    # a lookup that asked "who has ward right now" would fizzle exactly when the
    # opponent killed the granter in response. Resolved by index off
    # `card.abilities` it would instead run whatever that card prints first --
    # a different ability on a different object, and silently so.
    if index < 0:
        return rules_ability(index)
    borrowed = getattr(item_or_trig, "granted_ability", None)
    if borrowed is not None:
        # Borrowed off a card in exile and snapshotted as it was activated:
        # neither the recipient's printed list nor any granter's pool holds it.
        if getattr(item_or_trig, "mana_spent", False):
            return borrowed.mana_spent_trigger
        return borrowed
    granted_by = getattr(item_or_trig, "granted_by", None)
    if granted_by is not None:
        granter = state.objects.get(granted_by)
        if granter is not None:
            pool = state.card_of(granter).grantable_abilities
        else:
            # A granter that is a **token** and has since left: the token
            # state-based action pops it out of `state.objects`, so there is no
            # object to read the pool off -- the same hole the `def_id`
            # fallback below closes for a printed ability. 608.2 says the
            # ability resolves anyway, so the card is read off the id
            # snapshotted when it was activated.
            def_id = getattr(item_or_trig, "granted_def_id", "")
            if not def_id or def_id not in state.registry:
                return None
            pool = state.registry.get(def_id).grantable_abilities
    else:
        source = state.objects.get(item_or_trig.source_oid)
        if source is not None:
            # `printed_abilities` and not `card.abilities`: a text-changed
            # permanent (613.1c) resolves its **rewritten** ability, so a stolen
            # "{T}: Target Goblin gains haste" targets a Vampire. The statics on
            # such a permanent already come through `abilities_of`; without this
            # the activated and triggered halves of the same card would keep
            # their old tribe, which is the sort of split nobody would think to
            # test for. Indices are unaffected -- the substitution rewrites each
            # ability in place and adds and removes none.
            pool = printed_abilities(state, source)
            # The face it triggered on, if the permanent has turned over since:
            # see `TriggerInstance.face`. Only when the face differs, so a
            # permanent still showing it keeps `printed_abilities`' answer.
            face = getattr(item_or_trig, "face", "")
            if face and face != state.card_of(source).id and face in state.registry:
                pool = state.registry.get(face).abilities
        else:
            # A token that paid for its own ability by sacrificing itself is
            # *gone*: the token state-based action pops it out of
            # `state.objects` rather than moving it to a graveyard, so unlike
            # every other self-sacrificing permanent there is no object left to
            # read the ability off. `_resolve_ability` already says resolution
            # outlives the source; this is the one place that contradicted it.
            # Without the fallback every "{cost}, Sacrifice this token: ..."
            # ability -- a Clue's whole text -- resolves as a silent no-op.
            def_id = getattr(item_or_trig, "def_id", None)
            if def_id is None or def_id not in state.registry:
                return None
            pool = state.registry.get(def_id).abilities
    ability = pool[index] if index < len(pool) else None
    if ability is not None and getattr(item_or_trig, "mana_spent", False):
        # Study Hall's "When you spend this mana…": the index names the mana
        # ability, and what triggered is the ability riding its mana.
        return ability.mana_spent_trigger
    return ability


def push_triggered_ability(
    state: GameState, trig: TriggerInstance
) -> Generator[Any, list[int], StackItem]:
    """Put one triggered ability on the stack, asking for its modes and targets.

    Rule 603.3d: the controller chooses the modes and the targets **as the
    ability is put on the stack**, not as it resolves. This used to take
    `options[0]` off a `limit=1` enumeration, which is not a weaker choice but a
    fixed one -- and for a `kind: "player"` target the enumeration order is
    `state.alive()`, so the ability always named seat 0. Bojuka Bog exiled its
    own controller's graveyard in every game it was ever played in, and nothing
    on the board said so, because the ability did resolve and did exile a
    graveyard.

    The modes come **first** and the targets second, because 603.3d applies
    601.2b and 601.2c in that order -- and because that order is the whole of
    what a mode-owned target means: which targets the ability declares is not
    knowable until the modes are known. Recorded on the item so `op_choose_mode`
    finds the question already answered on resolution rather than asking a
    second time, in a moment where no target could be declared any more.

    A generator, so the choices can become real decisions. That is why
    `drain_to_stack` is one too, and why `_advance` drives it through `_run`.
    """
    obj = state.objects.get(trig.source_oid)
    # The trigger's own snapshot first: a token that triggers on its own death
    # is out of `state.objects` by now, and `"?"` is not a card id -- it reaches
    # `state.registry.get` in `_resolve_ability` and raises.
    def_id = obj.def_id if obj else (trig.def_id or "?")
    item = StackItem(
        sid=state.alloc_sid(),
        kind="ability",
        controller=trig.controller,
        def_id=def_id,
        source_oid=trig.source_oid,
        ability_index=trig.ability_index,
        ability_kind="triggered",
        bindings=dict(trig.bindings),
        x=int(trig.bindings.get("x", 0) or 0),
        description=trig.description,
        granted_by=trig.granted_by,
        granted_ability=trig.granted_ability,
        mana_spent=trig.mana_spent,
        face=trig.face,
    )
    ability = ability_of(state, item)
    if ability is not None and ability.cast_time_modes:
        item.modes = yield from _choose_trigger_modes(state, trig, ability)
        # Recorded even when the answer was "no modes": see
        # `StackItem.modes_answered`, and `op_choose_mode`, which reads the flag
        # rather than the tuple for exactly the "choose up to two" case.
        item.modes_answered = True
    specs = ability.specs_for_modes(item.modes) if ability is not None else ()
    # 601.2d via 603.3d: "deals 4 damage divided as you choose among any number
    # of target creatures" gives each target at least one, so the amount caps
    # the targets as they are chosen, and is divided among them right after --
    # before the ability is on the stack and anyone could respond to it.
    divided = divided_effects(ability.effects) if ability is not None else []
    caps = (
        ability_division_caps(
            state, trig.controller, trig.source_oid, ability, x=item.x, bindings=item.bindings
        )
        if divided
        else {}
    )
    if specs:
        item.targets = yield from _choose_trigger_targets(state, trig, specs, caps)
    if divided:
        card = state.registry.get(def_id) if def_id in state.registry else None
        division = yield from ask_damage_division(
            state,
            trig.controller,
            trig.source_oid,
            card.name if card is not None else trig.description,
            divided,
            declared_by_spec(specs, item.targets),
            x=item.x,
            bindings=item.bindings,
        )
        if division:
            item.bindings["distribution"] = division
    state.stack.append(item)
    announce_targets(state, item)
    return item


def _choose_trigger_modes(
    state: GameState, trig: TriggerInstance, ability: Ability
) -> Generator[Any, list[int], tuple[int, ...]]:
    """Which modes this trigger takes -- 603.3d, applying 601.2b.

    The ability-level twin of `Game._ask_modes`, and separate from it for the
    reason `_choose_trigger_targets` is separate from `legality`: a trigger has
    no cast action and `stack` cannot import `game`.

    Two things it must get right, each of which is a different card:

    * **601.2b: a mode with no legal target is not offered.** That is what makes
      Oltec Matterweaver's first bullet still available on the first creature
      you cast, when you control no artifact token for the second to copy. An
      unconditional ability-level target instead fizzles the whole trigger
      there, and an `optional` one lets the second bullet be taken with nothing
      to point at -- a mode that silently does nothing.
    * **"that hasn't been chosen" is filtered here too.** Henrika Domnathi's
      spent modes are struck off by `op_choose_mode`, which only does so on the
      branch that asks -- and it no longer asks, because this answered it. An
      unfiltered offer would put a spent mode back on the table. The "this
      turn" spelling (Parapet Thrasher) is also *spent* here, since this is
      where 603.3c chooses it.

    Returns the chosen indices in **printed** order for `StackItem.modes`;
    700.2e executes them that way and `Ability.specs_for_modes` splits the
    stored refs that way.
    """
    spec = ability.cast_time_modes or {}
    modes = list(spec.get("modes") or [])
    if not modes:
        return ()
    card = state.registry.get(trig.def_id) if trig.def_id in state.registry else None
    ctx = EffectContext(
        state=state,
        controller=trig.controller,
        source_oid=trig.source_oid,
        bindings=dict(trig.bindings),
        source_name=card.name if card else trig.description,
    )
    floor, up_to = modal_bounds(ctx, spec)
    labels = mode_labels(modes)
    # `targeting.selectable_modes` is the same question asked of a spell, and it
    # is deliberately not reused: it has no bindings to pass, and a trigger's
    # target line may name what the trigger *found* ("target creature other than
    # the one that died"). Asked without them, the offer would be computed
    # against a different board than the declaration a line below.
    #
    # A mode with no targets of its own enumerates as `[()]` -- one legal way to
    # take it -- so the Gnome bullet is always on offer without a special case.
    offered = [
        index
        for index in range(len(modes))
        if enumerate_target_tuples(
            state,
            trig.controller,
            ability.mode_targets.get(index, ()),
            trig.source_oid,
            limit=1,
            bindings=trig.bindings,
        )
    ]
    offered = unspent(state, trig.source_oid, spec, labels, offered)
    # A floor that outruns what is on offer is not an ability that chooses fewer
    # modes -- 601.2b makes it one that cannot choose at all, and 603.3d removes
    # it from the stack. Clamped rather than refused because the two are
    # indistinguishable from the board: with no mode chosen the ability resolves
    # having done nothing, which is what being removed looks like.
    if none_or_exactly(spec):
        # "You may choose two" (Shadrix Silverquill): none, or exactly two --
        # never the one in between, and never a pair whose targets cannot all
        # be declared together. Each mode's own target was checked above; the
        # pair is checked here, because the engine never lets one ref fill two
        # specs and so "each mode must target a different player" is a joint
        # question a lone mode cannot answer.
        subsets = list(combinations(offered, floor))
        legal = [
            subset
            for subset in subsets
            if enumerate_target_tuples(
                state,
                trig.controller,
                ability.specs_for_modes(subset),
                trig.source_oid,
                # Not `limit=1`: the cap is applied per spec, so one option for
                # the first mode's player leaves the second nobody else to name.
                # The same enumeration `_choose_trigger_targets` declares from.
                bindings=trig.bindings,
            )
        ]
        groups = None if len(legal) == len(subsets) else [
            [offered.index(i) for i in subset] for subset in legal
        ]
        picked = yield from ask_none_or_exactly(
            ctx, [labels[i] for i in offered], trig.controller, floor, groups
        )
        return tuple(sorted(offered[i] for i in picked))
    floor = min(floor, len(offered))
    if chosen_at_random(ctx, spec):
        # "Choose one at random" -- chosen here as well, as the trigger is put
        # on the stack (603.3c), from what could have been chosen.
        chosen = tuple(pick_at_random(state, offered, floor))
    else:
        picked = yield from ask_mode(
            ctx, "Choose", [labels[i] for i in offered], trig.controller, floor, up_to
        )
        chosen = tuple(sorted(offered[i] for i in picked))
    # "…that hasn't been chosen **this turn**" is spent here, as the trigger is
    # put on the stack (603.3c), not when it resolves -- see `record_per_turn`.
    record_per_turn(state, trig.source_oid, spec, labels, chosen)
    return chosen


def _choose_each_target(
    state: GameState,
    trig: TriggerInstance,
    specs: Sequence[TargetSpec],
    caps: Mapping[str, int],
) -> Generator[Any, list[int], tuple[TargetRef, ...] | None]:
    """"…any number of" / "…up to two" / "…two target permanents" as a
    pick-then-done, or ``None``.

    Deepglow Skate, Angel of the Ruins, Terastodon. `enumerate_target_tuples`
    offers whole subsets as single buttons, cut at `MAX_TARGET_OPTIONS`. Right
    for one target; for several it is a wall of "Ghostly Prison, Map" pairs in
    no order, mixing both sides of the table, with no art -- and past the cap
    the pair the player wanted is simply not offered. So a trigger whose one
    spec asks for more than one target asks for them one at a time over every
    legal single target, through the same `ask_targets` shape a mode-owned
    target uses, and the client draws it as cards to toggle.

    A spec with a cross-target rule (one per player, a total mana value or
    power -- `TargetSpec.constrains_the_set`) keeps the subset enumeration, which is the only thing that can check it. So does
    ``optional`` with a count above one -- "exactly N, or none" forbids the
    sizes in between, and a min/max pick cannot say that. "For each player,
    target … that player controls" (``count: "each"``) is asked seat by seat
    instead, by `_ask_one_from_each_seat`.

    ``caps`` is divided damage's ceiling on a spec (`engine.division`): each
    target is dealt at least one, so "any number" is at most the amount, and
    an exact count above it has no legal declaration.
    """

    if len(specs) != 1:
        return None
    spec = specs[0]
    if spec.count == "each":
        return (yield from _ask_one_from_each_seat(state, trig, spec))
    if spec.constrains_the_set:
        return None
    count = target_count(state, trig.controller, spec, trig.source_oid, bindings=trig.bindings)
    if count != "any" and (not isinstance(count, int) or count < 2 or spec.optional):
        return None
    single = replace(spec, count=1, optional=False, up_to=False, min_count=0)
    candidates = [
        combo[0]
        for combo in enumerate_target_tuples(
            state, trig.controller, [single], trig.source_oid, bindings=trig.bindings,
            limit=10_000,
        )
        if combo
    ]
    if count == "any":
        floor, ceiling = 0, len(candidates)
    elif spec.up_to:
        # "One, two, or three": below the floor the ability has no legal tuple,
        # the same call the exactly-N branch makes.
        if len(candidates) < spec.min_count:
            return None
        floor, ceiling = spec.min_count, count
    else:
        # Exactly N: with fewer than N legal targets the ability cannot be put
        # on the stack with all of them, and that is the enumeration's call.
        if len(candidates) < count:
            return None
        floor, ceiling = count, count
    if spec.id in caps:
        ceiling = min(ceiling, caps[spec.id])
        if floor > ceiling:
            return ()
    if not candidates or not ceiling:
        return ()
    chooser = target_chooser(state, trig, specs)
    if chooser is None:
        return ()
    ctx = EffectContext(
        state=state, controller=trig.controller, source_oid=trig.source_oid
    )
    chosen = yield from ask_targets(
        ctx,
        f"Choose targets for {trig.description}" if trig.description else "Choose targets",
        [(describe_ref(state, ref), ref) for ref in candidates],
        floor,
        ceiling,
        chooser,
        extra=_chosen_for(trig, chooser),
    )
    return tuple(chosen)


def _ask_one_from_each_seat(
    state: GameState, trig: TriggerInstance, spec: TargetSpec
) -> Generator[Any, list[int], tuple[TargetRef, ...]]:
    """"**For each player**, put a contested counter on target land that
    player controls" -- Turf War, ``one_per_player`` with ``count: "each"``.

    One pick per seat that controls a candidate, asked seat by seat over that
    seat's whole pool, starting with the controller's own and going round the
    table in turn order -- the declaration 601.2c makes, as a list of
    questions rather than as `targeting._one_from_each_seat`'s product of
    tuples, which a pod's worth of lands would cut to a few the controller
    did not want. Exactly one each: ``ask_targets`` with a floor and ceiling of
    one, so no seat is skipped and none gives two; a seat with one candidate is
    not asked at all, and a seat with none is owed nothing.
    """
    single = replace(spec, count=1, one_per_player=False)
    found = [
        combo[0]
        for combo in enumerate_target_tuples(
            state, trig.controller, [single], trig.source_oid, bindings=trig.bindings,
            limit=10_000,
        )
        if combo
    ]
    if not found:
        return ()
    chooser = target_chooser(state, trig, (spec,))
    if chooser is None:
        return ()
    order = {pid: i for i, pid in enumerate(state.turn_order(trig.controller))}

    def seat_of(pool: list[TargetRef]) -> int | None:
        obj = state.objects.get(pool[0].id)
        return None if obj is None else obj.controller

    pools = sorted(
        seat_groups(state, found),
        key=lambda pool: order.get(seat_of(pool), len(order)),  # type: ignore[arg-type]
    )
    ctx = EffectContext(state=state, controller=trig.controller, source_oid=trig.source_oid)
    what = f"Choose targets for {trig.description}" if trig.description else "Choose targets"
    picked: list[TargetRef] = []
    for pool in pools:
        seat = seat_of(pool)
        whose = "?" if seat is None else state.players[seat].name or f"p{seat}"
        chosen = yield from ask_targets(
            ctx,
            f"{what}: one that {whose} controls",
            [(describe_ref(state, ref), ref) for ref in pool],
            1,
            1,
            chooser,
            extra=_chosen_for(trig, chooser),
        )
        picked.extend(chosen or pool[:1])
    return tuple(picked)


def target_chooser(
    state: GameState, trig: TriggerInstance, specs: Sequence[TargetSpec]
) -> int | None:
    """The seat that declares this trigger's targets, or ``None`` for nobody.

    The controller (603.3d), unless the one spec's selector names another
    player with ``chooser`` -- Bladegriff Prototype's "destroy target nonland
    permanent **of that player's choice** that one of your opponents
    controls". The target is still the ability's: the candidates are the ones
    legal for the ability's *controller* (hexproof, ward and protection read
    the ability, not who pointed it), and only the seat answering the question
    changes. The loader allows the clause only on a triggered ability's one
    fixed-size spec, so there is no second spec with a different chooser.

    Resolved through `select_players` against the trigger's bindings, so
    ``{"binding": "event_player"}`` is the damaged player. ``None`` when the
    spec names nobody alive -- the selector ``chooser`` rule: nobody to ask,
    so nothing is chosen, rather than quietly letting the controller decide.
    """
    who = specs[0].selector.get("chooser") if len(specs) == 1 else None
    if who is None or who == "controller":
        return trig.controller
    ctx = EffectContext(
        state=state,
        controller=trig.controller,
        source_oid=trig.source_oid,
        bindings=dict(trig.bindings),
    )
    seats = select_players(ctx, who)
    return seats[0] if seats else None


def _chosen_for(trig: TriggerInstance, chooser: int) -> dict[str, int]:
    """The decision's ``chosen_for`` tag when someone else picks the target.

    Tells an agent answering for ``chooser`` that the ability is not its own:
    a seat choosing its opponent's removal wants the least of it, not the
    most.
    """
    return {} if chooser == trig.controller else {"chosen_for": trig.controller}


def _random_trigger_targets(
    state: GameState, trig: TriggerInstance, spec: TargetSpec
) -> tuple[TargetRef, ...]:
    """"…target instant or sorcery card from your graveyard **chosen at
    random**" -- Power Pack.

    Still a target (115.1): chosen as the ability goes on the stack (603.3d),
    re-checked on resolution, and an ability with no legal one is never put on
    the stack. Only *who* chooses changes -- nobody does; the game's seeded
    rng picks uniformly among the legal candidates, so a replay draws the same
    card. The loader allows it only as a triggered ability's one fixed-size
    spec, so there is no other spec to combine with and no size to ask.
    """
    count = spec.count if isinstance(spec.count, int) else 1
    single = replace(spec, count=1, optional=False, up_to=False, min_count=0)
    candidates = [
        combo[0]
        for combo in enumerate_target_tuples(
            state, trig.controller, [single], trig.source_oid, bindings=trig.bindings,
            limit=10_000,
        )
        if combo
    ]
    if len(candidates) < count:
        # Exactly N with fewer than N legal: the ability has no legal tuple.
        return ()
    return tuple(state.rng.shuffled(candidates)[:count])


def _choose_trigger_targets(
    state: GameState,
    trig: TriggerInstance,
    specs: Sequence[TargetSpec],
    caps: Mapping[str, int] | None = None,
) -> Generator[Any, list[int], tuple[TargetRef, ...]]:
    """Ask the trigger's controller -- or the spec's ``chooser`` -- which of
    the legal target tuples it takes.

    Enumerated at the ordinary cap, the same one casting uses -- a trigger is
    not entitled to fewer choices than a spell with the same targeting line.

    ``specs`` rather than the ability, because a modal trigger's target list is
    not the printed one: it is `Ability.specs_for_modes` of the modes just
    chosen, and resolution rebuilds the same list to split the refs by.

    Nothing is asked when there is one option or none, which is most triggers:
    "when this dies, it deals damage to *its controller*" has one legal tuple
    and asking would be a decision with a single button.

    ``caps`` holds divided damage's ceiling per spec: no tuple naming more
    targets than there is damage to give them is offered (601.2d).
    """

    caps = caps or {}

    def fits(refs: Sequence[TargetRef]) -> bool:
        declared = declared_by_spec(specs, refs)
        return all(len(declared.get(spec_id, ())) <= cap for spec_id, cap in caps.items())

    if any(spec.selector.get("random") for spec in specs):
        chosen = _random_trigger_targets(state, trig, specs[0])
        return chosen if fits(chosen) else ()

    picked = yield from _choose_each_target(state, trig, specs, caps)
    if picked is not None:
        return picked

    options = [
        combo
        for combo in enumerate_target_tuples(
            state, trig.controller, specs, trig.source_oid, bindings=trig.bindings
        )
        if fits(combo)
    ]
    if not options:
        return ()
    chooser = target_chooser(state, trig, specs)
    if chooser is None:
        return ()
    if len(options) == 1:
        return options[0]
    decision = PendingDecision(
        kind=DecisionKind.CHOOSE_OBJECTS,
        player=chooser,
        prompt=f"Choose targets for {trig.description}" if trig.description else "Choose targets",
        options=tuple(
            DecisionOption(
                label=", ".join(describe_ref(state, ref) for ref in combo) or "no targets",
                ref=combo[0] if len(combo) == 1 else None,
                value=index,
            )
            for index, combo in enumerate(options)
        ),
        min_count=1,
        max_count=1,
        context={
            "source": trig.source_oid,
            "source_name": trig.description,
            **_chosen_for(trig, chooser),
        },
    )
    answer = yield decision
    # An empty answer is not "decline": the targets are not optional at this
    # level -- `enumerate_target_tuples` already folded any optional spec in as
    # its own tuple. Falling back to the first keeps a seat that answers
    # nothing from silently fizzling its own trigger.
    return options[answer[0]] if answer else options[0]


def modal_cast_ok(state: GameState, pid: int, card, oid: int) -> bool:
    """Can this spell choose as many modes as it is required to? -- 601.2b.

    "Choose one -- * Target artifact card; * Target creature card" with an
    empty graveyard has no legal mode, and a spell that cannot choose its modes
    cannot be cast at all.  Asked by `legality._cast_variant` so the line is
    never offered, rather than left to fail inside the cast: an action a player
    can take and that then does nothing is the shape this whole capability
    exists to remove.

    Always ``True`` for a card with no mode-owned targets -- every mode of an
    ordinary modal spell is always choosable, which is why nothing asked this
    before.
    """
    if not getattr(card, "mode_targets", None):
        return True
    spec = card.cast_time_modes
    if not spec:  # pragma: no cover - the loader refuses `mode` without one
        return True
    ctx = EffectContext(state=state, controller=pid, source_oid=oid, source_name=card.name)
    floor, _ = modal_bounds(ctx, spec)
    offered = len(selectable_modes(state, pid, card, oid) or [])
    if is_repeatable(spec):
        # 700.2d: one choosable mode can fill every instance.
        return floor == 0 or offered >= 1
    return offered >= floor


def free_cast_modes(
    state: GameState, pid: int, card, oid: int
) -> tuple[tuple[int, ...], tuple[TargetRef, ...]]:
    """Modes and their targets for a spell nobody is being asked about.

    Cascade, suspend and "cast it without paying its mana cost" put a spell on
    the stack from inside another effect, with no decision loop of their own to
    hang 601.2b on -- and both callers already record the same simplification
    for targets: take the first legal tuple.  Modes get that rule too, so a
    cascaded modal spell resolves having chosen something rather than nothing.

    "The first legal modes up to the floor" is deliberately the *floor* and not
    the ceiling: an unasked seat should take what the card makes it take, and
    "choose up to two" cast for free chooses none, exactly as declining is the
    last option in :func:`targeting.enumerate_target_tuples`'s optional list.

    Returns ``((), ())`` for the ordinary case -- a card with no mode-owned
    targets, whose modes are answered by `op_choose_mode` on resolution as they
    always were.
    """
    if not getattr(card, "mode_targets", None):
        return (), ()
    spec = card.cast_time_modes
    if not spec:  # pragma: no cover - the loader refuses `mode` without one
        return (), ()
    ctx = EffectContext(state=state, controller=pid, source_oid=oid, source_name=card.name)
    floor, _ = modal_bounds(ctx, spec)
    offered = selectable_modes(state, pid, card, oid) or []
    if chosen_at_random(ctx, spec):
        modes = tuple(pick_at_random(state, list(offered), floor))
    elif is_repeatable(spec):
        # The first choosable mode, as often as the floor demands (700.2d).
        modes = tuple(offered[:1] * floor)
    else:
        modes = tuple(offered[:floor])
    refs: list[TargetRef] = []
    for index in modes:
        options = enumerate_target_tuples(
            state, pid, card.mode_targets.get(index, ()), oid, limit=1
        )
        refs.extend(options[0] if options else ())
    return modes, tuple(refs)


def resolve_top(state: GameState) -> Generator[Any, list[int]]:
    """Resolve the top object of the stack.  Yields decisions its effects need."""
    if not state.stack:
        return
    item = state.stack.pop()
    if item.is_spell:
        yield from _resolve_spell(state, item)
    else:
        yield from _resolve_ability(state, item)


def escaped(item: StackItem, card: CardDef | None) -> bool:
    """Whether ``item`` was cast for its card's own **escape** cost (702.138d).

    Escape is the card's graveyard-cost slot with escape's destination, so the
    cast must have taken that slot (`item.flashback`) on a card whose slot is
    escape and not flashback, jump-start or mayhem. `item.graveyard_permission`
    is deliberately not read: a card cast from a graveyard under a permanent's
    permission paid its mana cost, not its escape cost (702.138c) -- unless that
    permission granted escape (Underworld Breach), which `item.granted_escape`
    records: a card with granted escape escapes when cast with it.
    """
    if item.granted_escape:
        return True
    return bool(
        item.flashback
        and card is not None
        and card.flashback is not None
        and not card.graveyard_cast_exiles
        and not card.mayhem
    )


def spell_target_specs(state: GameState, item: StackItem, card: CardDef) -> tuple:
    """The target specs a spell on the stack declared its refs under.

    Resolution re-checks against them (608.2b) and `choose_new_targets`
    retargets against them (115.7), and the two have to agree -- the refs are
    split positionally, so a different list mis-buckets every one of them.
    """

    # Bestow (702.103a) is the one cast variant that changes what the spell
    # targets: the card declares none and the *rule* supplies "enchant
    # creature". Asked here as well as in legality so the two agree about what
    # is still legal -- a bestow spell whose creature died in response is
    # countered on resolution like any Aura spell, which is 608.2b and not a
    # special case at all.
    # Mode-owned specs come back in the same order `Game._ask_mode_targets`
    # declared them, which is what makes `filter_legal`'s positional split line
    # up with the refs the cast stored. For every card without them this is
    # `card.targets` unchanged.
    # And the side of the gift promise it was cast on, for the same reason:
    # "if the gift was promised, return target creature card…" is a spec only
    # the promised cast declared, so only its refs have a bucket for it.
    # And the tier it paid (702.183), whose list the cast declared, and the
    # spree modes it bought (702.172), whose targets only it declared.
    specs = card.specs_for_modes(
        item.modes,
        gift_promised=item.gift_to is not None,
        cost_option=item.cost_option,
        spree_modes=item.spree_modes,
    )
    if item.fused and card.second_face is not None:
        # Both halves' targets, in the order legality offered them.
        specs = tuple(card.targets) + tuple(state.registry.get(card.second_face).targets)
    if item.bestowed:
        specs = (BESTOW_TARGET,)
    elif item.mutated:
        specs = (MUTATE_TARGET,)
    # "If this spell was kicked, instead choose any number of target creatures
    # you own" -- The Eagles Are Coming!. Substituted here for the same reason
    # bestow's specs are asked here: **declaration and resolution have to agree
    # about what the specs are.**
    #
    # `filter_legal` splits the stored refs into per-spec buckets and reads
    # `TargetSpec.variable_size`, which is false for the printed `count: 1`. With
    # the substitution only in legality, a kicked Eagles stored two refs and then
    # bucketed one, orphaning the rest -- the card looked right at the prompt and
    # silently returned a single creature.
    if item.kicked and (swapped := kicked_targets(specs)) is not None:
        specs = swapped
    return tuple(specs)


def _resolve_spell(state: GameState, item: StackItem) -> Generator[Any, list[int]]:
    assert item.oid is not None
    obj = state.objects.get(item.oid)
    if obj is None:
        return
    card = state.card_of(obj)
    specs = spell_target_specs(state, item, card)
    targets, any_legal = filter_legal(
        # `item.x` so 608.2b re-checks the target against the X that was
        # actually paid: "target ... with mana value X" is a question with an X
        # in it, and re-asked at 0 the spell would fizzle every time.
        state,
        item.controller,
        specs,
        item.targets,
        item.oid,
        x=item.x,
    )
    if not any_legal:
        state.emit(
            EventType.SPELL_FIZZLED, player=item.controller, source=item.oid, card=card.id
        )
        obj.stack_id = None
        obj.cast_from_graveyard = (
            item.flashback or item.graveyard_permission is not None
        )
        # 715.3c and 702.127b both exile the card **as it resolves**, so a
        # second face that never resolves does not get the rider: an Adventure
        # whose target vanished is a card in the graveyard, not one in exile
        # waiting to be cast for free.
        obj.showing_second_face = False
        # A fizzled spell is still a spell that was cast, so the same rider
        # applies -- and the same exemption: an escape spell whose targets all
        # left is back in the graveyard to be escaped again.
        destination = (
            Zone.EXILE
            if (item.flashback and card.graveyard_cast_exiles) or item.exiles_instead
            else Zone.GRAVEYARD
        )
        move_object(state, item.oid, destination, to_player=obj.owner, cause="fizzled")
        return

    # Set before the effects run, not after: "if this spell was cast from a
    # graveyard, create ten of those tokens instead" is read *during*
    # `spell_effects`, so a flag written afterwards would always read False.
    # `or` the permission: a card cast out of a graveyard under Edgar's
    # permission was cast from a graveyard whichever route it took, and every
    # `cast_from_graveyard` condition asks that, not "was it flashed back".
    obj.cast_from_graveyard = item.flashback or item.graveyard_permission is not None
    # Same reason, same moment: "destroy each artifact instead of target
    # artifact" is an `if` inside `spell_effects`, so a flag written after them
    # would always read False and every overloaded spell would resolve as the
    # targeted half -- with no targets, which is nothing at all.
    obj.cast_overloaded = item.overloaded
    # And the tier, for the same reason at the same moment: a tiered spell's
    # whole effect is an `if` on which price was paid, so a flag written after
    # `spell_effects` would read None and every tier would resolve as none of
    # them.
    obj.cast_cost_option = item.cost_option
    # Spree (702.166a), at the same moment and for the same reason, and with
    # more riding on it: every printed mode of a spree card is an `if` on this,
    # so a set written after `spell_effects` would read empty and a spell the
    # player paid three extra prices for would do nothing at all.
    obj.cast_spree_modes = item.spree_modes
    # And the evoke slot, for the same reason. It shipped for Mulldrifter, whose
    # "it's sacrificed when it enters" reads the flag on the *permanent*, so the
    # write after `spell_effects` below was enough -- until an instant paid for
    # it. Baleful Mastery's "if the {1}{B} cost was paid, an opponent draws a
    # card" is an `if` inside `spell_effects`, and written only afterwards the
    # opponent never drew once: a strictly cheaper removal spell.
    obj.cast_evoked = item.evoked
    # Gift (702.164a), for the same reason and at the same moment as the two
    # above: "if the gift wasn't promised, return that cardâ€¦" is an `if` inside
    # `spell_effects`, and a promise written onto the object afterwards would
    # read "not promised" on every gift card ever cast. Written here as well as
    # onto the context so that whatever outlives the spell -- the delayed trigger
    # it schedules, the permanent it becomes -- can still ask who was promised
    # what, by which time the StackItem is gone.
    obj.cast_gift_to = item.gift_to
    # Escape (702.138d), at the same moment: "if this spell escaped" can be
    # an `if` inside `spell_effects`, and the permanent's "escapes with"
    # replacement reads the same stamp, written again below before it lands.
    obj.cast_escaped = escaped(item, card)
    obj.pending_face_down = item.face_down
    # "If this spell's additional cost was paid and the revealed card is **the
    # chosen type**" -- Celestial Reunion. The type was chosen while the cost
    # was paid and rode on the item (a copy's too, 707.10); written onto the
    # spell here, at the same moment as the flags above, so the ordinary
    # `{"chosen_type_of": "self"}` reads it inside `spell_effects`.
    if (cast_type := item.bindings.get(CAST_CHOSEN_TYPE)) is not None:
        obj.chosen_type = cast_type
        state.bump_chars()

    ctx = EffectContext(
        state=state,
        controller=item.controller,
        source_oid=item.oid,
        targets=targets,
        bindings=dict(item.bindings),
        x=item.x,
        kicked=item.kicked,
        gift_to=item.gift_to,
        modes=item.modes,
        modes_answered=item.modes_answered,
        source_name=card.name if card else item.description,
        source_def_id=card.id if card else "",
        resolving_spell=item,
    )
    if card.gift is not None and card.gift_ability is None:
        # 702.174: an instant or sorcery with a promised gift gives it as it
        # resolves, the gift's effect first -- as does any spell whose own
        # effects carry the gift (`CardDef.gift_ability`). Past the 608.2b
        # check above, so a spell countered for want of targets gave nothing.
        _give_gift(state, ctx, item.controller, item.oid, card.id)
    yield from execute(ctx, card.spell_effects)
    # "â€¦add this card's effects to that spell." After the host's own, in the
    # order they were spliced on, and through the *same* context -- which is
    # what makes them one spell rather than several, and is why a spliced card
    # may not declare targets of its own.
    for spliced_id in item.spliced:
        yield from execute(ctx, state.registry.get(spliced_id).spell_effects)
    # Fuse (702.102a): the second half's effects, after the first's and through
    # the **same** context -- which is what makes it one spell rather than two,
    # and is exactly the argument splice makes a line above. Countering the
    # fused spell stops all of it.
    if item.fused and card.second_face is not None:
        yield from execute(ctx, state.registry.get(card.second_face).spell_effects)

    if card.epic and not obj.is_token:
        # 702.50a. Recorded on the *player*, one-way and for the rest of the
        # game, like `has_city_s_blessing`: the card is in a graveyard a moment
        # later while the restriction and the copies go on, so there is no
        # object for it to live on.
        #
        # `not obj.is_token` **is** "except for its epic ability". A copy of a
        # spell is a token here, and it resolves through this same function --
        # so without the test each upkeep's copy would re-point `epic_source`
        # at itself, and the copy is removed by a state-based action a moment
        # later, which silently ends the copying after exactly one turn.
        state.players[item.controller].epic_source = item.oid
        state.emit("epic", player=item.controller, source=item.oid, card=card.id)
    state.emit(EventType.SPELL_RESOLVED, player=item.controller, source=item.oid, card=card.id)
    obj.stack_id = None
    obj.cast_x = item.x
    obj.cast_kicked = item.kicked
    obj.cast_evoked = item.evoked
    obj.cast_overloaded = item.overloaded
    # Impending (702.176a), written before the move for `cast_x`'s reason: the
    # replacement that puts the time counters on reads it *as* the permanent
    # enters, and `zones._enter_battlefield` keeps it only for this arrival.
    obj.cast_impending = item.impending
    # A granted evoke's sacrifice (702.74a), for impending's reason: the rules
    # trigger listens for *this* arrival, so the flag must be on the object as
    # it enters, and `zones._enter_battlefield` keeps it for this arrival only.
    obj.cast_evoke_sacrifice = item.evoke_sacrifice
    # Escape (702.138c), for impending's reason: "escapes with two +1/+1
    # counters" is a replacement read *as* the permanent enters, and only this
    # arrival keeps the stamp.
    obj.cast_escaped = escaped(item, card)
    # Mutate (702.140b): the spell does not become a permanent of its own, so
    # it never reaches `_place_after_resolution` -- it is merged into the one it
    # targeted instead, and which way round is the caster's choice.
    if item.mutated:
        yield from _merge_mutation(state, item, targets)
        return
    yield from _place_after_resolution(
        state,
        obj,
        card,
        enters_tapped=item.enters_tapped,
        warped=item.warped,
        blitzed=item.blitzed,
        exiles_instead=item.exiles_instead,
        flashback=item.flashback,
    )
    _attach_aura(state, obj, card, targets, specs)


def _merge_mutation(
    state: GameState, item: StackItem, targets
) -> Generator[Any, list[int]]:
    """Put a mutating creature over or under the permanent it targeted.

    "Over or under" is the caster's, and it is asked *here* rather than as the
    spell is cast because 702.140b puts it at resolution -- and because a choice
    made at cast time would be a choice made before anyone could respond to the
    spell, which is a different card.

    The host is re-read from the filtered targets rather than from the action:
    `filter_legal` has already run above, so a spell whose creature is gone has
    fizzled and never reaches here.
    """

    host_oid = next(
        (
            ref.id
            for ref in targets.get(MUTATE_TARGET.id) or []
            if ref.kind == "object" and ref.id in state.objects
        ),
        None,
    )
    if host_oid is None:  # pragma: no cover - filter_legal proved one is there
        return
    obj = state.objects[item.oid]
    ctx = EffectContext(
        state=state,
        controller=item.controller,
        source_oid=item.oid,
        source_name=state.card_of(obj).name,
    )
    on_top = yield from ask_yes_no(
        ctx,
        f"Put {state.card_of(obj).name} on top of {state.card(host_oid).name}?",
        item.controller,
    )
    merge_permanents(state, host_oid, item.oid, on_top=on_top)


def _place_after_resolution(
    state: GameState,
    obj,
    card: CardDef,
    *,
    enters_tapped: bool = False,
    warped: bool = False,
    blitzed: bool = False,
    exiles_instead: bool = False,
    flashback: bool = False,
):
    """A resolved permanent enters the battlefield; anything else goes to the graveyard.

    The object's zone is still ``STACK``; ``move_object`` handles that case by
    filtering the (already popped) stack list, so no cleanup is needed here.
    """
    destination = Zone.BATTLEFIELD if card.is_permanent else Zone.GRAVEYARD
    # "Then exile it." Flashback and jump-start are once-only, and this is what
    # makes them so: a spell cast from a graveyard goes to exile instead of back
    # to the graveyard it came from. A permanent still enters the battlefield --
    # the rider only replaces the graveyard.
    #
    # **Escape does not.** It is the same alternative cost with the same
    # legality widening, and the one thing that separates it is that the card
    # comes back for another go, so `graveyard_cast_exiles` is the whole
    # difference between the two keywords.
    # The card's own graveyard-cost slot (`item.flashback`) exiles unless it is
    # escape, which `graveyard_cast_exiles` turns off. A `cast_from_graveyard`
    # permission is not that slot: it exiles only when it grants flashback
    # (Lier, Urabrask's grant), which `Game._cast` stamps as `exiles_instead`
    # below, and otherwise the spell goes where it normally would (Eye of
    # Duskmantle).
    if destination is Zone.GRAVEYARD and (
        (flashback and card.graveyard_cast_exiles)
        # "If that spell would be put into your graveyard, exile it instead"
        # -- the rider on the stack item, put there by whoever cast it: an
        # effect's free cast (`cast_card`'s ``exiles``), or a `grant_playable`
        # / `exile` permission's ``playable_exiles`` (and ``as_flashback``),
        # stamped by `Game` as the spell was cast under it. Neither of the
        # above is true of a card Helmut Zemo cast from a graveyard, nor of one
        # Will of the Jeskai granted flashback, and both would otherwise come
        # back to be cast again.
        or exiles_instead
    ):
        destination = Zone.EXILE
    # Buyback: "put it into your hand instead of your graveyard as it
    # resolves". The same shape as the flashback rider pointing the other way,
    # and it only ever replaces the *graveyard* -- a buyback permanent spell
    # still enters the battlefield.
    if card.buyback and obj.cast_kicked and destination is Zone.GRAVEYARD:
        destination = Zone.HAND
    # Rebound (702.87a): "If you cast this spell from your hand, exile it as it
    # resolves." The third rider on the same slot, and like the other two it only
    # ever replaces the *graveyard*.
    #
    # "From your hand" is the loop guard, not flavour: the free cast at the next
    # upkeep happens from **exile**, so without the clause the card would rebound
    # again every upkeep for the rest of the game.
    # Cipher: "exile this spell card encoded on a creature you control". The
    # fourth rider on this slot, and like the others it only ever replaces the
    # *graveyard* -- the encoding is written by the `encode` op during
    # `spell_effects`, which is the only moment a creature is there to name.
    if obj.encoded_on is not None and destination is Zone.GRAVEYARD:
        destination = Zone.EXILE
    # "Exile Teferi's Protection." The sixth rider on this slot, and the
    # simplest: no condition on where it was cast from and nothing promised
    # back. Written as an `exile` op in the card's own effects it would reach
    # nothing -- the stack list is already popped by the time they run -- and
    # the printed line would silently do nothing.
    if card.exiles_itself and destination is Zone.GRAVEYARD:
        destination = Zone.EXILE
    # "Otherwise, put it into its owner's library **seventh from the top**" --
    # Approach of the Second Sun. The eighth rider on this slot, and the only one
    # whose destination is a library and that carries a depth. Like every other
    # rider it replaces only the *graveyard*, so a card that won the game (or was
    # countered, or exiled) never reaches it.
    #
    # `to_index` is the printed ordinal minus one, the same conversion
    # `op_put_on_top` makes and for its stated reason: the card says "seventh",
    # and a card tucked sixth is drawn a turn early, which is the whole of what
    # the depth buys.
    #
    # `"bottom"` is "put <this card> on the bottom of its owner's library"
    # (Ultimate Nullification). No ordinal names the bottom of a library whose
    # size varies, and none is needed: a library move with no index appends,
    # which is the bottom.
    #
    # `"shuffle"` is "shuffle <this card> into its owner's library" (the Sun's
    # Zenith cycle): the same move with no depth, then that library shuffled
    # (701.24a). It cannot be a `shuffle` op in the card's own effects -- those
    # run while the card is still on the stack, so the card would land on the
    # bottom of a library already shuffled without it.
    tuck_to = None
    shuffles_in = False
    if card.tucks_itself is not None and destination is Zone.GRAVEYARD:
        destination = Zone.LIBRARY
        if card.tucks_itself == "shuffle":
            shuffles_in = True
        elif card.tucks_itself != "bottom":
            tuck_to = max(0, int(card.tucks_itself) - 1)
    # `granted_rebound` beside the printed flag, and the disjunction is the
    # whole of Ojer Pakpatiq's "it gains rebound": a spell that prints rebound
    # and a spell that was handed it are the same spell from here on. Both are
    # still gated on `cast_from_hand`, which is 702.87a's own wording and the
    # loop guard -- the free cast at the next upkeep happens from **exile**, so
    # without it the card would rebound again every upkeep for ever.
    rebounds = (
        (card.rebound or obj.granted_rebound)
        and obj.cast_from_hand
        and destination is Zone.GRAVEYARD
    )
    # Plot's "exile that spell instead of putting it into your graveyard as it
    # resolves" -- the seventh rider on this slot, beside rebound's exile and
    # for its reasons. Gated on `cast_from_hand` because Lilah's trigger says
    # "from your hand", and it is the loop guard too: the plotted card is cast
    # from **exile** later, so without it a plotted spell would re-plot itself
    # every time it resolved and never leave.
    plots = obj.granted_plot and obj.cast_from_hand and destination is Zone.GRAVEYARD
    if plots:
        destination = Zone.EXILE
    if rebounds:
        destination = Zone.EXILE
    # Forger's Foundry's "exile that spell instead of putting it into its
    # owner's graveyard as it resolves" -- plot's slot again, with no
    # from-hand gate (the printed line has none) and a link instead of a
    # permission. Only a spell still bound for the graveyard: one a rider above
    # already sends to exile is not put into a graveyard to be replaced.
    exiled_with = (
        obj.exile_on_resolution_by if destination is Zone.GRAVEYARD else None
    )
    if exiled_with is not None:
        destination = Zone.EXILE
    # "Exile Rousing Refrain with three time counters on it." The card's own
    # instruction, carried out as the last step of its resolution (608.2c)
    # rather than a replacement of the graveyard, so it **overrides** every
    # rider above: the card never would be put into a graveyard, so flashback's
    # exile, a granted rebound or plot, and a cast-from-exile `exiles_instead`
    # have nothing to replace. A fizzled or countered spell never resolved and
    # never gets here, which is the printed card too. Suspending it is after
    # the move, below.
    suspends = card.suspends_itself is not None and not card.is_permanent
    if suspends:
        destination = Zone.EXILE
        rebounds = plots = False
        exiled_with = None
        tuck_to = None
        shuffles_in = False
    # "Return Haunting Imitation to its owner's hand." The card's own
    # instruction, written during `spell_effects` and carried out here as the
    # last step of the same resolution, so -- like suspending -- it overrides
    # every rider that only replaces the *graveyard*: buyback, rebound, plot,
    # cipher, `exiles_itself`, `tucks_itself` and a Foundry's exile have no
    # graveyard move left to replace. Flashback's exile is not one of those:
    # 702.34a exiles the card "instead of putting it anywhere else any time it
    # would leave the stack", so a card cast with flashback, or under a
    # permission's exile rider, still goes to exile. A spell countered on
    # resolution (608.2b) never ran its effects and was never marked.
    if (
        obj.returns_to_hand_on_resolution
        and not card.is_permanent
        and not suspends
        and not ((flashback and card.graveyard_cast_exiles) or exiles_instead)
    ):
        destination = Zone.HAND
        rebounds = plots = False
        exiled_with = None
        tuck_to = None
        shuffles_in = False
    # Adventure (715.3c) and aftermath (702.127b): the fifth rider on this slot,
    # and the only one that has to read the **printed** card rather than the one
    # that just resolved -- `card` here is the second face, and the flags that
    # say what happens to it belong to the card as a whole.
    #
    # The two keywords differ in one word afterwards, which `on_adventure`
    # below is: an Adventure may still be cast out of that exile, an Aftermath
    # half is finished with. A split half is neither and keeps the graveyard.
    printed = state.registry.get(obj.def_id)
    adventuring = (
        obj.showing_second_face
        and destination is Zone.GRAVEYARD
        and (printed.adventure or printed.second_face_zone == "graveyard")
    )
    if adventuring:
        destination = Zone.EXILE
    # It stops being a spell here, whatever it turned out to be, so it stops
    # showing the face it was cast as.
    obj.showing_second_face = False
    controller = obj.controller
    if destination is Zone.BATTLEFIELD:
        # "As this enters, you may pay â€¦" -- the permanent-spell half of the
        # same offer `game._play_land` makes for a land drop, and asked in the
        # same window and for the same reason.
        # "If this artifact would enter, you may discard a land card instead."
        # First, because it decides whether there is an arrival left to decorate
        # -- see `zones.offer_enters_replacement`.
        yield from offer_enters_replacement(state, obj.oid, controller)
        yield from offer_enters_costs(state, obj.oid, controller)
        yield from offer_enters_copy(state, obj.oid, controller)
        # "…with your choice of a +1/+1 counter or haste." The cast line, which
        # is where most riot creatures arrive. Last of the four: the copy offer
        # above decides what is arriving, and riot asks about a creature.
        yield from offer_riot_choice(state, obj.oid, controller)
        yield from offer_read_ahead(state, obj.oid, controller)
        yield from offer_as_enters_effects(state, obj.oid, controller)
    # A resolving spell's arrival is its own simultaneous event, not part of
    # whichever op last bumped the counter -- a token an ability made while this
    # spell waited is an Angel Giada's "already control" must count.
    state.event_batch += 1
    if tuck_to is None:
        move_object(state, obj.oid, destination, to_player=obj.owner, cause="resolved")
    else:
        # `to_player=obj.owner` is already what every other destination uses here,
        # which is also what "into its **owner's** library" needs -- the
        # difference only shows on a spell somebody else took control of.
        move_object(
            state,
            obj.oid,
            destination,
            to_player=obj.owner,
            to_index=tuck_to,
            cause="resolved",
        )
    if shuffles_in:
        shuffle_library(state, obj.owner)
    if exiled_with is not None and obj.zone is Zone.EXILE:
        # After the move, since `reset_permanent_state` runs on the way and
        # would wipe the link -- the ordering `link_exiled` documents.
        link_exiled(state, obj.oid, exiled_with)
    if obj.pending_face_down and destination is Zone.BATTLEFIELD:
        # Morph. Marked after the move for `cast_transformed`'s reason:
        # `reset_permanent_state` clears it on the way onto the battlefield,
        # which is right for every permanent except one arriving face down.
        obj.face_down = True
        obj.pending_face_down = False
        # Disguise: the same cast, and a shell with ward {2} (702.168a).
        obj.disguised = state.card_of(obj).disguise
        obj.revealed_to.add(obj.controller)
        state.bump_chars()
    if enters_tapped and destination is Zone.BATTLEFIELD:
        # "â€¦that artifact enters tapped" -- the rider on Edgar's graveyard-cast
        # permission. After the move for the reason the two neighbours here give:
        # `reset_permanent_state` runs on the way onto the battlefield and
        # untaps, so a flag set beforehand would be wiped.
        obj.tapped = True
        state.bump_chars()
    if obj.cast_transformed and destination is Zone.BATTLEFIELD:
        # `reset_permanent_state` cleared it on the way in -- 712.13a, "enters
        # front face up" -- which is right for every permanent except this one.
        # Disturb's whole content is that it arrives on the back face.
        obj.transformed = True
        state.bump_chars()
    if suspends:
        # 702.62: "with N time counters on it", suspended for its owner, so the
        # upkeep tick and the free cast come round again -- and a card cast
        # that way suspends itself once more as it resolves. After the move for
        # `rebound_by`'s reason: `move_object` resets the object on the way.
        # A commander its owner sent to the command zone is not suspended,
        # which `make_suspended` reports and nothing needs to act on.
        from commanderblitz.engine.suspend import make_suspended

        make_suspended(state, obj.oid, card.suspends_itself)
    if rebounds:
        # After the move: `move_object` runs `reset_permanent_state` on the way,
        # which would wipe this if it were set first -- the same ordering
        # `exiled_by` needs.
        obj.rebound_by = controller
    if plots:
        # After the move for `rebound_by`'s reason, and this one has four fields
        # to lose rather than one. "You may cast it as a sorcery on a later turn
        # without paying its mana cost" is the whole of plot (702.171a), and it
        # is three riders on the permission the engine already had.
        obj.playable_by = controller
        obj.playable_turn = state.turn
        obj.playable_duration = "later_turns"
        obj.playable_free = True
        obj.playable_sorcery_only = True
        state.emit("plotted", player=controller, source=obj.oid, card=obj.def_id)
    if warped and destination is Zone.BATTLEFIELD:
        # Warp's two riders, and they are the **rule's**: no warp card prints a
        # sentence saying the permanent is exiled or that it may be cast again,
        # so an author has no printed line to hang a `delayed_trigger` ability
        # on and the residual gate would reject one written anyway. The engine
        # owes them instead, here, where the permanent has just arrived.
        #
        # Scoped to **this object** through a binding rather than a selector
        # over the board: "exile that permanent" names the one that entered,
        # and a copy, a second printing or a later re-cast of the same card is
        # not it. The `battlefield` clause on the branch is the other half of
        # that scope -- a warped creature that died before the end step is a
        # card in a graveyard and a new object under 400.7, and exiling it
        # there would be this trigger reaching past what it was created for.
        #
        # `end_step` on `state.turn`: `turn.fire_delayed` fires delays as a step
        # is *entered*, so one created during an end step is not due until the
        # next turn's -- which is what "the **next** end step" says, and is the
        # one case where a delay created now and a delay created a moment later
        # differ.
        #
        # The later-cast permission rides on the same exile, because it is one
        # printed sentence and the permission is what warp is bought for.
        # `later_turns` is plot's duration and its "a turn after the one it was
        # granted on" is exactly warp's "on a later turn"; the price is the
        # printed one, so `playable_free` is deliberately not set.
        state.delayed_triggers.append(
            DelayedTrigger(
                step="end_step",
                controller=controller,
                effects=(
                    {
                        "op": "exile",
                        "objects": {"binding": "warped", "zone": "battlefield"},
                        "playable": "later_turns",
                    },
                ),
                bindings={"warped": [obj.oid]},
                source_oid=obj.oid,
                description=f"Warp ({card.name})",
                turn=state.turn,
            )
        )
    if blitzed and destination is Zone.BATTLEFIELD:
        # A **granted** blitz's three riders (702.152a), and like warp's they
        # are the rule's: the card has blitz only because something else said
        # so (Henzie "Toolbox" Torre), so it prints none of them. A printed
        # blitz writes the same three on its own `evoked` enters trigger, and
        # a card with both is two lines (`casting._cast_options`), each paying
        # for one set -- never both.
        #
        # "It gains haste and 'When this creature dies, draw a card.'" -- gains
        # for as long as it is this object, after the move for `rebound_by`'s
        # reason (`reset_permanent_state` would wipe a grant made first). The
        # draw is the rules' ability (`carddef.BLITZ_DIES_DRAW`), granted the
        # way a printed one is, so the creature has it and can lose it.
        grant_keyword(state, obj.oid, "haste", obj.oid, permanent=True)
        grant_ability(state, obj.oid, BLITZ_DIES_DRAW.index, obj.oid, permanent=True)
        # "Sacrifice it at the beginning of the next end step." Warp's delay,
        # scoped through a binding and to the battlefield for warp's reasons:
        # it names this permanent, and one that already died is not chased.
        # The sacrifice is the caster's (`controller: "you"`), so a creature
        # stolen before the end step is not sacrificed by them (701.17a).
        state.delayed_triggers.append(
            DelayedTrigger(
                step="end_step",
                controller=controller,
                effects=(
                    {
                        "op": "sacrifice",
                        "objects": {"binding": "blitzed", "zone": "battlefield"},
                    },
                ),
                bindings={"blitzed": [obj.oid]},
                source_oid=obj.oid,
                description=f"Blitz ({card.name})",
                turn=state.turn,
            )
        )
    if adventuring and printed.adventure:
        # After the move for `rebound_by`'s reason, and this one really is
        # cleared on the way back: the creature that comes off its adventure
        # onto the battlefield has finished adventuring, which is what
        # `reset_permanent_state` says.
        obj.on_adventure = True
        state.emit("adventure", player=controller, source=obj.oid, card=printed.id)


def _attach_aura(state: GameState, obj, card: CardDef, targets, specs) -> None:
    """An Aura enters attached to what its spell targeted.

    It has to happen *after* the permanent is placed, not during its
    ``spell_effects``: ``move_object`` calls ``reset_permanent_state`` on the way
    onto the battlefield, and that clears ``attached_to``.  An Aura attaching
    itself with the ``attach`` op would therefore arrive enchanting nothing and
    be put into the graveyard by state-based actions a moment later.

    The convention is that an Aura's *first object target* is what it enchants,
    which is exactly how the card is written: "Enchant creature" is the targeting
    clause of the spell.

    **Or its first player target.** 303.4a lets the enchant ability name a
    player -- "Enchant opponent" (Overencumbered), "Enchant player" (Sleeper's
    Robe) -- and that clause is written the same way, as the spell's target. So
    the two kinds are one loop and the first target of *either* kind wins, which
    is the printed reading: no Aura has two enchant clauses. Without the player
    branch such an Aura resolved, attached to nothing, and was put into the
    graveyard by `sba` before any of its abilities could matter -- the card
    played as a blank with its own mana cost.
    """
    # A **bestowed** creature is an Aura the printed card says nothing about, so
    # `is_aura` cannot be the whole test: 702.103a makes it one for as long as it
    # is attached, and the attaching is what this does.
    if not (card.is_aura or obj.cast_bestowed) or not obj.on_battlefield:
        return
    for spec in specs:
        for ref in targets.get(spec.id) or []:
            if ref.kind == "object" and ref.id in state.objects:
                attach(state, obj.oid, ref.id)
                return
            if ref.kind == "player":
                attach_to_player(state, obj.oid, ref.id)
                return


def _give_gift(
    state: GameState, ctx: EffectContext, giver: int, source: int | None, card_id: str
) -> None:
    """Fire `EventType.GIFT_GIVEN` if a gift is being given here (702.174).

    The recipient is asked exactly as the gift's own effect asks it -- the
    ``"gift_recipient"`` player spec -- so the event and the reward cannot
    disagree: no promise, or a promisee who has left the game, is no gift.
    """
    recipients = select_players(ctx, "gift_recipient")
    if not recipients:
        return
    fire(
        state,
        EventType.GIFT_GIVEN,
        player=giver,
        source=source,
        card=card_id,
        gift_to=recipients[0],
    )


def _resolve_ability(state: GameState, item: StackItem) -> Generator[Any, list[int]]:
    source = state.objects.get(item.source_oid) if item.source_oid is not None else None
    # The ability first, and the card only once there is something to resolve.
    # `ability_of` already copes with a source that is gone -- a token that
    # sacrificed itself to pay for its own ability -- but the card lookup did
    # not: `push_triggered_ability` writes `"?"` when it cannot name the card,
    # and `registry.get("?")` raises rather than returning nothing. So a trigger
    # whose source vanished took the game down instead of resolving to a no-op.
    ability = ability_of(state, item)
    if ability is None:
        return
    card = state.registry.get(item.def_id) if item.def_id in state.registry else None

    targets, any_legal = filter_legal(
        state,
        item.controller,
        # Mode-owned specs come back in the same order `push_triggered_ability`
        # declared them in, which is what makes `filter_legal`'s positional
        # split line up with the refs the trigger stored. 608.2b re-checks the
        # targets of *the modes that were chosen*, and this is how it knows
        # which those were. For every ability without them it is
        # `ability.targets` unchanged.
        ability.specs_for_modes(item.modes),
        item.targets,
        item.source_oid,
        # The same bindings the targets were *declared* against. A target line
        # that names something the trigger found -- "target player other than
        # its controller" -- has to be re-checked (608.2b) against the same
        # object, and control of it can have changed in between. Without this
        # the re-check reads an empty binding, which is not a stricter answer
        # than the declaration but a different one.
        bindings=item.bindings,
        # The X that was paid, for the reason the spell path above gives.
        x=item.x,
    )
    if not any_legal:
        state.emit(
            EventType.SPELL_FIZZLED,
            player=item.controller,
            source=item.source_oid,
            card=card.id if card else None,
            ability=item.ability_index,
        )
        return

    ctx = EffectContext(
        state=state,
        controller=item.controller,
        source_oid=item.source_oid,
        targets=targets,
        bindings=dict(item.bindings),
        x=item.x,
        modes=item.modes,
        modes_answered=item.modes_answered,
        source_name=card.name if card else item.description,
        source_def_id=card.id if card else "",
        granted_by=item.granted_by,
    )

    # Intervening-if clauses are checked again on resolution (rule 603.4); a
    # "while" clause (`recheck: false`) is not.
    trigger = ability.trigger
    condition = trigger.condition if trigger is not None and trigger.recheck else None
    if condition is not None and not evaluate(ctx, condition):
        state.emit(
            EventType.ABILITY_RESOLVED,
            player=item.controller,
            source=item.source_oid,
            card=card.id if card else None,
            ability=item.ability_index,
            skipped="condition",
        )
        return

    del source  # the ability resolves even if its source has left the battlefield
    # Counted here, on the way in, and not in the `ABILITY_RESOLVED` fold: that
    # event is emitted below, after the effects have run, and a card asking "is
    # this the second time this ability has resolved" has to count the one it is
    # in.  Both early returns above are past -- a fizzled trigger and one whose
    # intervening-if failed (603.4) never resolve, so neither may advance it.
    ctx.resolutions = state.turn_ledger.resolving(item.source_oid, item.ability_index)
    if (
        card is not None
        and card.gift_ability == item.ability_index
        and item.granted_by is None
    ):
        # A permanent's gift (702.174) is its enters trigger, so it is given as
        # that ability resolves -- after the intervening-if above, so a
        # permanent that entered without the promise gives nothing.
        _give_gift(state, ctx, item.controller, item.source_oid, card.id)
    yield from execute(ctx, ability.effects)
    if ability.is_crew:
        # 702.122d: the Vehicle "becomes crewed" as its crew ability resolves,
        # whoever or whatever put the ability on the stack. After the effects,
        # so the Vehicle is a creature by the time its trigger looks; and only
        # while it is still the object the ability came from (400.7).
        vehicle = state.objects.get(item.source_oid) if item.source_oid is not None else None
        if vehicle is not None and vehicle.on_battlefield:
            fire(
                state,
                EventType.BECAME_CREWED,
                player=item.controller,
                source=vehicle.oid,
                oid=vehicle.oid,
                card=vehicle.def_id,
            )
    # The records a cost named for this ability have been read for the last
    # time; without this every Station activation would leave one behind for
    # `zones.move_object` to walk for the rest of the game.
    for value in item.bindings.values():
        if isinstance(value, dict) and "paid_object" in value:
            state.paid_objects.pop(value["paid_object"], None)
    state.emit(
        EventType.ABILITY_RESOLVED,
        player=item.controller,
        source=item.source_oid,
        card=card.id if card else None,
        ability=item.ability_index,
    )
