"""Effect ops that act on the stack."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from itertools import combinations
from typing import Any

from ..characteristics import (
    _battlefield_statics,
    _matches_printed,
    resolve_chosen_colors,
    resolve_chosen_subtypes,
)
from ..enums import Zone
from ..errors import DslError
from ..events import EventType
from ..stack import StackItem, ability_of, announce_targets, spell_target_specs
from ..state import new_object
from ..structs import CONVOKED_BINDING, UNCOUNTERABLE_GRANT_DURATIONS, TriggerInstance
from ..targeting import describe_ref, enumerate_target_tuples, filter_legal
from ..temp_effects import (
    grant_next_spell_cascade,
    grant_uncounterable,
    uncounterable_grant_covers,
)
from ..triggers import fire
from ..zones import move_object
from .context import EffectContext, ask_mode
from .registry import register
from .selectors import resolve_pool, select_players
from .values import evaluate_value


def _spell_named_by(ctx: EffectContext, spec: Mapping[str, Any]):
    """The spell on the stack a spec is talking about, or None.

    Three spellings, because three kinds of card ask the question. ``sid`` is a
    value expression; ``target`` is "**target** instant or sorcery spell"
    (Expansion, Kitsa, Mizzix's Mastery, and Fork before all of them); and with
    neither, the spell that fired the trigger -- the `sid` a `spell_cast`
    trigger already carries in its bindings, which is storm, replicate,
    conspire, casualty and demonstrate.

    Extracted rather than written twice. `copy_spell` reads a declared target
    through `ctx.target_sids` exactly the way `counter` reads its own, on the
    stated grounds that they are the same question about the same kind of
    object and a second spelling would be a second bug -- and `grant_rebound`
    asking it a third time is where that stops being hypothetical.

    Returns None for a `sid` that names nothing and for a stack item that is an
    ability rather than a spell, so every caller can treat "no spell here" as
    one case.

    A fourth, ``this_spell``, is the spell whose own effects are running --
    "you may copy this spell" (Sevinne's Reclamation). It is answered from
    `EffectContext.resolving_spell` and not from the stack: a resolving spell
    has already left it (`stack.resolve_top`), so it is copied from that item,
    which is its last-known targets and choices (707.10).
    """

    if spec.get("this_spell"):
        item = ctx.resolving_spell
        return item if item is not None and item.is_spell else None
    if "sid" in spec:
        sid = evaluate_value(ctx, spec["sid"])
    elif "target" in spec:
        sids = ctx.target_sids(str(spec["target"]))
        sid = sids[0] if sids else None
    else:
        sid = ctx.bindings.get("sid")
    item = ctx.state.stack_item(int(sid)) if isinstance(sid, int) else None
    if item is None or not item.is_spell:
        return None
    return item


@register("copy_spell")
def op_copy_spell(ctx: EffectContext, spec: Mapping[str, Any]):
    """Copy a spell on the stack (rule 706.10).

    Storm, replicate, conspire, casualty and gravestorm are one capability, and
    this is it. Every one of them says "copy this spell" and differs only in how
    many times and what it costs.

    **A copy is not a card.** Rule 706.10 puts a copy on the stack without it
    being cast and without it existing anywhere else, so the copy is backed by a
    *token* object. That is not a trick: it is what makes the copy disappear
    correctly. An instant's copy resolves, goes to a graveyard, and the
    token state-based action removes it -- so the original card is still the
    only one that ends up in the graveyard, which is what the printed rules say
    and what a naive second `GameObject` would get wrong.

    ``sid`` names the spell, as a value expression. Storm and replicate copy
    *themselves*, so it defaults to the spell this ability belongs to -- the
    `sid` a `spell_cast` trigger already carries in its bindings.

    ``amount`` is how many copies. Storm's is a count of the turn's spells,
    which is why it is a value expression and not an integer.

    The copies go on top of the stack, so they resolve **before** the original:
    706.10 again, and it is the whole reason a storm copy can be countered
    separately from the spell that made it.

    ``new_targets`` is "you may choose new targets for the copy" (Jin-Gitaxias,
    Progress Tyrant), and it is **opt-in** for the reason this was left out
    until a card needed it: the choice is a decision *per copy*, and a storm
    count of nine would ask nine times. Storm, replicate, conspire, casualty,
    gravestorm and epic do not set it, so none of them gained a prompt -- the
    objection was to asking unconditionally, not to the capability.

    The question is only put when there is something to decide: a spell with no
    targets, or one whose targets cannot legally be moved, is not asked.

    ``this_spell`` is "copy **this** spell" said by the resolving spell itself
    (Sevinne's Reclamation). The copy is made as the original resolves, so a
    countered original makes none, and it is made from the original's item --
    the same targets, X, modes and additional costs -- but it was never cast,
    so it was not cast from a graveyard and does not copy itself again.

    ``spells`` is a pool instead of one spell -- "copy **each of** those
    spells twice" (Finale of Promise), over a `cast_from_hand` binding of the
    cards it cast. Each spell in it still on the stack is copied as above.

    ``controller`` is a **player spec** naming whose copy it is, and it is
    **demonstrate**: "choose an opponent to also copy it." Every copy this op
    could make used to be the resolving player's, because the controller was
    the one argument `put_copy_on_stack` was never given -- so the half of
    demonstrate that balances it was unsayable, and a card written with
    ``"controller"`` on it loaded clean and handed the copy to the wrong seat.
    It reads plurally, exactly as `copy_permanent`'s does: one copy per named
    player, per ``amount``. `choose_player` is what narrows it to the one
    opponent demonstrate means, via ``{"binding": …}``.

    Each copy's *own* controller answers ``new_targets`` for it -- 706.10 says
    "players may choose new targets for **their** copies", and asking the
    resolving player about a copy that is not theirs would be a different card
    in both directions: it would let you point an opponent's copy and would
    stop them pointing it themselves.

    ``except_`` is "copy it, **except** the copy is a 1/1 Spirit in addition
    to its other types" (Donal, Herald of Wings): the copiable values the
    copy has instead of the original's (707.9b, 707.10), in `copy_permanent`'s
    vocabulary and under its load-time checks. It is written onto the copy's
    token object as its ``copy_overrides``, so the copy is a 1/1 Spirit while
    it is a spell on the stack and the token it resolves into keeps the same
    values (707.10c, 608.3f) -- the exception travels with the object rather
    than being re-applied at resolution. A ``power``/``toughness`` value
    expression is evaluated once, as the op resolves.
    """

    state = ctx.state
    if "spells" in spec:
        # "Copy each of those spells twice" (Finale of Promise): every spell
        # still on the stack whose card is in the binding, each copied as one
        # `original` would be. A card that has already left the stack -- it
        # resolved, or was countered -- is not a spell to copy.
        named = set(resolve_pool(ctx, spec["spells"]))
        originals = [item for item in state.stack if item.is_spell and item.oid in named]
    else:
        original = _spell_named_by(ctx, spec)
        originals = [original] if original is not None else []
    for original in originals:
        yield from _copy_one_spell(ctx, spec, original)


def _copy_one_spell(ctx: EffectContext, spec: Mapping[str, Any], original):
    """`op_copy_spell` for one original: ``amount`` copies per named controller."""
    state = ctx.state
    times = evaluate_value(ctx, spec.get("amount", 1)) if "amount" in spec else 1
    if "controller" in spec:
        # A named seat that has already lost the game is not handed a copy, and
        # an unfilled binding names nobody -- which is how "choose an opponent"
        # makes no second copy at a table where there is no opponent left to
        # choose, rather than falling back to the resolving player's own.
        controllers = [
            pid for pid in select_players(ctx, spec["controller"]) if state.is_alive(pid)
        ]
    else:
        controllers = [ctx.controller]
    # Imported here: `ops_removal` reaches `turn`, which imports this module
    # for epic's `put_copy_on_stack`.
    from .ops_removal import _fixed_exception

    exception = _fixed_exception(ctx, spec.get("except_"))
    for _ in range(max(0, times)):
        for pid in controllers:
            chosen = None
            if spec.get("new_targets"):
                chosen = yield from _choose_new_targets(ctx, original, pid)
            put_copy_on_stack(state, pid, original, chosen, overrides=exception)


def _choose_new_targets(ctx: EffectContext, original, chooser: int | None = None):
    """ "You may choose new targets for the copy" (706.10, via 115.7b).

    Offered as one pick from every legal target tuple, which is exactly the set
    the caster chose from -- so "change any number of them" and "each new target
    must be legal" both fall out rather than being enforced separately, and the
    original tuple is on the list as the "change nothing" answer.

    No new `DecisionKind`: `ask_mode` already asks "pick one of these labels"
    and hands back an index, which is this question. The same argument
    `choose_type` makes.

    Returns ``None`` when there was nothing to ask -- no target specs, or only
    one legal tuple -- and the copy then keeps what the original had.

    ``chooser`` is the **copy's** controller, not the resolving player's: a
    demonstrate copy belongs to the chosen opponent, and 706.10's "their
    copies" is that word. It decides the legal set as well as the seat asked,
    because "target creature you control" means a different pool for each of
    them -- so an opponent's copy is offered the targets an opponent could have
    chosen, which is what stops a redirected copy being pointed somewhere its
    own controller never could.
    """

    if chooser is None:
        chooser = ctx.controller
    card = ctx.state.registry.get(original.def_id)
    specs = getattr(card, "targets", ()) or ()
    if original.gift_to is not None or original.cost_option is not None or original.spree_modes:
        # The copy keeps the promise, the tier and the spree modes (707.10), so
        # it re-chooses among the specs its stored refs were declared under.
        specs = card.targets_for(
            gift_promised=original.gift_to is not None,
            cost_option=original.cost_option,
            spree_modes=original.spree_modes,
        )
    if not specs:
        return None
    options = enumerate_target_tuples(
        ctx.state,
        chooser,
        specs,
        original.oid,
        exclude_sid=original.sid,
    )
    current = tuple(original.targets)
    if current not in options:
        # "You **may** choose new targets", and declining stays on the table
        # even when what the copy holds is no longer legal for its controller
        # -- a copy nobody retargets is simply countered on resolution
        # (608.2b), and for a spell the copy's controller does not *want*, that
        # is the answer they would give.
        #
        # Unreachable until a copy could belong to somebody else. It is the
        # ordinary case for demonstrate: "target creature you control" names
        # the copy's controller's creatures, so the tuple the original chose is
        # usually not among the ones offered to them, and without this the
        # option list would not contain "leave it".
        options = [*options, current]
    # One option means the only legal choice is what it already targets, so
    # there is no question -- and asking anyway would be a prompt that cannot
    # change anything, which is the cost this whole feature was held back over.
    if len(options) <= 1:
        return None
    labels = [
        ", ".join(describe_ref(ctx.state, ref) for ref in tup) or "no targets" for tup in options
    ]
    picked = yield from ask_mode(ctx, f"New targets for {card.name} (copy)?", labels, chooser)
    if not picked:
        return None
    return options[picked[0]]


def put_copy_on_stack(state, controller: int, original, targets=None, overrides=None):
    """Rule 706.10 -- one copy of a spell, on top of the stack.

    Split out of :func:`op_copy_spell` for **epic**, which makes a copy each
    upkeep from the turn structure rather than from an effect. The two must not
    drift: a copy is a token object (which is what makes it vanish correctly),
    it keeps the original's targets, and it announces them so ward and heroic
    see it -- and none of that is obvious enough to write twice.

    ``overrides`` is `copy_spell`'s ``except_`` (707.9b): the copy's token
    object takes them as its ``copy_overrides`` before anything can look at
    it, so the copy is the excepted spell on the stack, and the token it
    resolves into is the same object and keeps them (707.10c).
    """

    card = state.registry.get(original.def_id)
    obj = new_object(
        state,
        original.def_id,
        owner=controller,
        zone=Zone.STACK,
        controller=controller,
        is_token=True,
    )
    if overrides:
        obj.copy_overrides = dict(overrides)
        state.bump_chars()
    copy = StackItem(
        sid=state.alloc_sid(),
        kind="spell",
        controller=controller,
        def_id=original.def_id,
        oid=obj.oid,
        # `targets` overrides only when "you may choose new targets" was taken
        # and the player actually chose. `None` is not "no targets": it is "the
        # copy keeps the original's", which is 706.10's default and what storm,
        # replicate, conspire and epic all rely on.
        targets=original.targets if targets is None else tuple(targets),
        x=original.x,
        modes=original.modes,
        kicked=original.kicked,
        # 707.10: a copy copies "additional or alternative costs" paid for the
        # original. A copied Baleful Mastery cast for {1}{B} still hands an
        # opponent a card; without this the copy was the rider-free half.
        evoked=original.evoked,
        # A granted blitz, for the same 707.10 reason: the copy of a blitzed
        # creature spell becomes a token with haste that is sacrificed tonight.
        blitzed=original.blitzed,
        # A granted evoke, for the same 707.10 reason: the copy of an evoked
        # permanent spell becomes a token that is sacrificed as it enters.
        evoke_sacrifice=original.evoke_sacrifice,
        # Impending, for the same 707.10 reason: a copy of an Overlord spell
        # cast for its impending cost enters with the time counters too.
        impending=original.impending,
        # And the gift promise, which is a 601.2b choice like the kicker: a
        # copy of a promised spell was promised too, and its refs were
        # declared under the promised target list, so `stack._resolve_spell`
        # has to split them by that list rather than the unpromised one.
        gift_to=original.gift_to,
        # And the tier paid (702.183 makes it an additional cost, so 707.10
        # copies it): the copy's `{"cost_option": n}` branch and the target
        # list its refs are split by are the original's.
        cost_option=original.cost_option,
        # And the spree modes bought (702.172 makes each an additional cost,
        # so 707.10 copies them): every printed mode is an `if` on them, so a
        # copy without them resolves as none of its modes, and its refs were
        # declared under the bought modes' target list.
        spree_modes=original.spree_modes,
        # Everything but the convoking creatures: 702.51c's "convoked it" is a
        # creature tapped to *pay* for the spell, and a copy was never paid for
        # -- convoke is neither an additional nor an alternative cost, so
        # 707.10 does not carry it over.
        bindings={
            key: value
            for key, value in original.bindings.items()
            if key != CONVOKED_BINDING
        },
        description=f"{card.name} (copy)",
    )
    obj.stack_id = copy.sid
    state.stack.append(copy)
    # `fire` rather than `state.emit`: magecraft ("whenever you cast **or copy**
    # an instant or sorcery spell") listens for this, and `emit` only records
    # the event -- it never scans for triggered abilities, so the event was
    # written into the log and heard by nobody. Every other trigger-bearing
    # event in the engine goes through `fire`; this one was emitted before
    # anything could listen and was never moved over.
    fire(
        state,
        EventType.SPELL_COPIED,
        player=controller,
        source=original.oid,
        sid=copy.sid,
        of=original.sid,
        card=original.def_id,
    )
    # A copy targets what the original targeted, and "becomes the target
    # of a spell" does not ask whether that spell was cast -- so ward and
    # heroic see the copy too.
    announce_targets(state, copy)
    return copy


def _paid_with_uncounterable_mana(state, item) -> bool:
    """Was this spell paid for with mana carrying Cavern of Souls' rider?

    Answered off the spell's own object, where `costs.pay_mana` wrote it as the
    cost was paid. It cannot be asked any later: the rider travels on the pip
    (`mana.Pip.uncounterable`) and the pip is gone the instant it is spent.

    An ability on the stack has no such object and needs none -- no printed card
    makes an *ability* uncounterable by paying for it a particular way.
    """
    oid = getattr(item, "oid", None)
    if oid is None:
        return False
    obj = state.objects.get(oid)
    return bool(obj is not None and obj.uncounterable_mana_spent)


def _shielded_by_a_static(state, item) -> bool:
    """Is a `spells_cant_be_countered` static covering this spell?

    Lier, Disciple of the Drowned: "Spells can't be countered." Everyone's,
    including the opponents' -- the card is symmetrical and famously so, which is
    why this asks nothing about who controls the static or the spell unless the
    card's own `affects_spells` filter does.

    The card-level `uncounterable` flag beside this one is a *different claim*:
    it is one card saying it about itself, and could never cover a spell the
    static's controller does not own.
    """

    card = state.registry.get(item.def_id)
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "spells_cant_be_countered":
            continue
        filt = static.get("affects_spells")
        if filt:
            # "Creature spells **you control** can't be countered" -- Rhythm of
            # the Wild. Read here rather than left to `_matches_printed`, which
            # sees a printed card and no caster: the word is about who controls
            # the *spell*, measured against whoever controls the static, exactly
            # as `player_statics.cost_reduction` reads the same key.
            #
            # Absent, it means **any** controller, which is the opposite default
            # to `spell_cost_reduction`'s and is what this effect has always
            # said: Lier's unfiltered line covers the whole table, so a filter
            # that merely narrows the *type* must not quietly narrow the seat
            # too. The card writes the word when it means it.
            who = str(filt.get("controller", "any"))
            if who == "you" and source_obj.controller != item.controller:
                continue
            if who == "opponent" and source_obj.controller == item.controller:
                continue
            resolved = resolve_chosen_colors(
                resolve_chosen_subtypes(filt, source_obj), source_obj
            )
            if not _matches_printed(card, resolved):
                continue
        if source_obj is not None:
            return True
    return False


def _shielded_by_a_grant(state, item) -> bool:
    """Is a timed `uncounterable_this_turn` grant covering this spell?

    The resolved-effect twin of `_shielded_by_a_static`, read beside it. See
    `structs.UncounterableGrant` for why it is asked here, at the counter, and
    not when the grant was made.
    """
    return any(uncounterable_grant_covers(state, grant, item) for grant in state.uncounterable_grants)


@register("uncounterable_this_turn")
def op_uncounterable_this_turn(ctx: EffectContext, spec: Mapping[str, Any]):
    """"Creature spells you cast this turn can't be countered." -- Domri,
    Anarch of Bolas's +1. Rules 611.2a, 611.2c, 701.6a.

    The one-shot, timed form of the `spells_cant_be_countered` static, for
    `multiply_token_creation`'s reason: a loyalty ability or an instant leaves
    no permanent to carry a static, and the effect it creates must outlive its
    source and end with the turn. So it writes a `structs.UncounterableGrant`
    for the resolving controller, which the `counter` op reads beside the
    static and the cleanup step sweeps.

    ``affects_spells`` narrows *which* spells, with the static's printed-face
    vocabulary; absent, every spell of the player's ("spells you control can't
    be countered this turn" -- Veil of Summer). A chosen type or colour in it is
    substituted **now**, from the source as it resolves, so the grant keeps its
    meaning after the source has gone. ``controller`` is refused by the loader:
    the seat is always the resolving controller, because every printed
    sentence says "you".

    ``cast`` is the word "cast" in "spells you cast this turn": a copy the
    player controls was never cast (707.10) and is not covered. ``next_spell``
    is "the next creature spell you cast this turn can't be countered"
    (Insist, Overmaster, Mistrise Village): the first matching cast binds the
    grant to that spell, which it then covers for as long as the spell is on
    the stack.

    "Can't be countered **by blue or black spells**" (Autumn's Veil) is not
    this op: it would need the counterer in the question, and no key here
    names one.
    """

    duration = str(spec.get("duration", "this_turn"))
    if duration not in UNCOUNTERABLE_GRANT_DURATIONS:  # pragma: no cover - loader guards
        raise DslError(f"unknown uncounterable_this_turn duration {duration!r}")
    filt = spec.get("affects_spells")
    if filt:
        source = ctx.state.objects.get(ctx.source_oid) if ctx.source_oid is not None else None
        filt = resolve_chosen_colors(resolve_chosen_subtypes(filt, source), source)
    grant_uncounterable(
        ctx.state,
        ctx.controller,
        affects_spells=filt or None,
        cast=bool(spec.get("cast", False)),
        next_spell=bool(spec.get("next_spell", False)),
        duration=duration,
        source=ctx.source_oid,
    )


@register("next_spell_gains_cascade")
def op_next_spell_gains_cascade(ctx: EffectContext, spec: Mapping[str, Any]):
    """"The next creature spell you cast this turn has cascade." -- Sloppity
    Bilepiper. Rules 702.85a, 611.2a.

    The spell itself **has** cascade: the first matching cast binds a
    `structs.CascadeGrant` to that spell's stack item, and
    `triggers._candidate_abilities` yields the rules-supplied
    `carddef.CASCADE_TRIGGER` off the spell as its cast triggers are gathered.
    So the trigger's source is the spell, the ceiling is the spell's own mana
    value and the walk is down its caster's library -- none of which a
    `delayed_trigger` running the `cascade` op from the granting permanent
    gets right.

    ``affects_spells`` is the printed-face filter ("creature spell",
    "noncreature spell" -- Dark Apostle); absent, the next spell of any kind.
    A chosen type or colour in it is substituted **now**, from the source as it
    resolves. ``player`` is whose next spell (default ``"you"``): "The next
    spell **they** cast this turn has cascade" (Bigger on the Inside) names the
    target player. An unspent grant ends at cleanup.
    """

    filt = spec.get("affects_spells")
    if filt:
        source = ctx.state.objects.get(ctx.source_oid) if ctx.source_oid is not None else None
        filt = resolve_chosen_colors(resolve_chosen_subtypes(filt, source), source)
    for pid in select_players(ctx, spec.get("player", "you")):
        grant_next_spell_cascade(
            ctx.state, pid, affects_spells=filt or None, source=ctx.source_oid
        )


@register("grant_rebound")
def op_grant_rebound(ctx: EffectContext, spec: Mapping[str, Any]):
    """"It gains rebound." -- Ojer Pakpatiq, Deepest Epoch.

    Rebound itself was never missing. `CardDef.rebound` has had the full
    mechanic behind it for as long as the field has existed: the resolution
    rider in `_place_after_resolution` that exiles the spell instead of binning
    it, `rebound_by` recorded on the exiled card, and `suspend.rebound_tick`
    offering the free cast at its controller's next upkeep. What could not be
    said was somebody else granting it -- the flag is read off the **card**, so
    only a card that prints rebound could ever have it.

    So this op writes the same fact about a spell that does not print it, on
    the spell's object while it is still on the stack, and the rider reads the
    two together. Nothing else is needed and nothing else is added: a granted
    rebound and a printed one are the same rebound, and giving the grant its
    own exile-and-recast path would be a second mechanism for one behaviour.

    **Which spell** comes from `_spell_named_by` -- the trigger's own `sid` by
    default, which is what "whenever you cast an instant spell, **it** gains
    rebound" means, or a declared ``target``.

    The from-hand half of the printed line lives in the trigger's filter, not
    here, and 702.87a's own "if you cast this spell from your hand" is enforced
    by the rider regardless. A grant made to a spell cast from anywhere else is
    therefore inert rather than wrong -- which is also what stops the free cast
    at the next upkeep, itself made from exile, rebounding a second time.
    """
    item = _spell_named_by(ctx, spec)
    if item is None:
        return
    obj = ctx.state.objects.get(item.oid)
    if obj is None:
        return
    obj.granted_rebound = True


@register("spell_enters_with_counters")
def op_spell_enters_with_counters(ctx: EffectContext, spec: Mapping[str, Any]):
    """"…that creature enters with two additional +1/+1 counters on it." --
    Yuna, Grand Summoner.

    A replacement on the **spell's arrival** (614.1c), not counters put on a
    permanent afterwards: the creature is never on the battlefield without
    them, so they are one placement with everything else it enters with
    (122.6) -- Hardened Scales adds one to the total, and an "enters with
    counters" trigger sees them. So this writes the promise onto the spell's
    object while it is still on the stack (`GameObject.cast_enters_with`),
    `move_object` carries it across the reset only to the battlefield, and
    `zones._enter_battlefield` adds it to the arrival's placement. A countered
    spell keeps nothing, and a non-permanent spell never arrives to cash it.

    **Which spell** is `_spell_named_by`'s answer -- the trigger's own `sid` by
    default, which is "**that** creature" on a `spell_cast` delayed trigger.
    ``counters`` maps a counter kind to an amount, evaluated now, below zero
    read as zero.
    """
    item = _spell_named_by(ctx, spec)
    if item is None:
        return
    obj = ctx.state.objects.get(item.oid)
    if obj is None:
        return
    for kind, amount in (spec.get("counters") or {}).items():
        value = max(0, int(evaluate_value(ctx, amount)))
        if value:
            obj.cast_enters_with[str(kind)] = obj.cast_enters_with.get(str(kind), 0) + value


@register("grant_bloodthirst")
def op_grant_bloodthirst(ctx: EffectContext, spec: Mapping[str, Any]):
    """"Whenever you cast a Vampire creature spell, it gains bloodthirst 3." --
    Bloodlord of Vaasgoth.

    Bloodthirst N (702.54a) is "if an opponent was dealt damage this turn,
    this permanent enters with N +1/+1 counters on it" -- a replacement judged
    **as the permanent enters**, not when this trigger resolves. So this only
    stages the amount on the spell's object (`GameObject.cast_bloodthirst`),
    carried like `spell_enters_with_counters`' promise, and
    `zones._enter_battlefield` asks the question on the arrival. That op is
    the near miss: it evaluates its amount now and takes no condition, so it
    would miss damage dealt between this trigger and the spell resolving.
    Instances add (702.54c). **Which spell** is `_spell_named_by`'s answer.
    """
    item = _spell_named_by(ctx, spec)
    if item is None:
        return
    obj = ctx.state.objects.get(item.oid)
    if obj is None:
        return
    obj.cast_bloodthirst += int(spec["amount"])


@register("grant_plot")
def op_grant_plot(ctx: EffectContext, spec: Mapping[str, Any]):
    """"Exile that spell instead of putting it into your graveyard as it resolves.
    If you do, it becomes plotted." -- Lilah, Undefeated Slickshot.

    The same shape as `grant_rebound` and deliberately so: both are riders on
    where a resolving spell goes, both are written on the spell's object while
    it is still on the stack, and both are read by `_place_after_resolution`.
    Plot differs in what it leaves behind -- rebound owes one free cast at the
    next upkeep, plot leaves a standing permission with no end.

    "If you do" needs no separate expression. The exile and the plotting are one
    rider, so there is no state in which the first happened and the second did
    not -- which is exactly what the printed conditional says.

    Not an `exile` op written into the ability's effects: the stack list is
    already popped by the time those run, so it would reach nothing and the
    printed line would silently do nothing. The same argument `encode` and
    `exiles_itself` both make.
    """
    item = _spell_named_by(ctx, spec)
    if item is None:
        return
    obj = ctx.state.objects.get(item.oid)
    if obj is None:
        return
    obj.granted_plot = True


@register("exile_spell_on_resolution")
def op_exile_spell_on_resolution(ctx: EffectContext, spec: Mapping[str, Any]):
    """ "…you may exile that spell instead of putting it into its owner's
    graveyard as it resolves." -- Forger's Foundry.

    `grant_plot`'s rider with a link where plot leaves a permission: the
    spell's object is marked while it is on the stack, `_place_after_resolution`
    exiles it instead of binning it, and the card is then linked to this
    ability's source (`zones.link_exiled`), so the Foundry's "cards exiled with
    this artifact" finds it with `exiled_with: "self"`.

    **Which spell** is `_spell_named_by`'s answer, and one more: a spent-mana
    trigger binds the spell its mana paid for as ``subject``, an object id
    rather than a stack id, so with no ``sid`` or ``target`` the stack item of
    that object is the one. Not an `exile` op in the trigger's effects: the
    spell is still on the stack and has not resolved.
    """
    item = _spell_named_by(ctx, spec)
    if item is None and "sid" not in spec and "target" not in spec:
        subject = ctx.bindings.get("subject")
        item = next(
            (i for i in ctx.state.stack if i.is_spell and i.oid == subject), None
        )
    if item is None or ctx.source_oid is None:
        return
    obj = ctx.state.objects.get(item.oid)
    if obj is None:
        return
    obj.exile_on_resolution_by = ctx.source_oid


@register("return_self_to_hand_on_resolution")
def op_return_self_to_hand_on_resolution(ctx: EffectContext, spec: Mapping[str, Any]):
    """ "Return Haunting Imitation to its owner's hand." -- the resolving
    instant or sorcery's own instruction to put itself into its owner's hand.

    The card is still on the stack while its effects run, and the stack list is
    already popped, so a `return_to_hand` of it would reach nothing and
    `_place_after_resolution` would bin it a moment later. The op marks the
    spell's object instead, and `_place_after_resolution` carries the move out
    as the last step of the same resolution (608.2c, 608.2n). Written inside an
    `if` it is the printed condition, judged where the card prints it.

    Only the resolving spell is reached: with no ``ctx.resolving_spell`` -- an
    ability, or a spell copy's source gone -- the op does nothing. A spell
    countered on resolution (608.2b) never runs its effects, so it is never
    marked and goes to its graveyard.
    """
    item = ctx.resolving_spell
    if item is None:
        return
    obj = ctx.state.objects.get(item.oid)
    if obj is None or obj.zone is not Zone.STACK:
        return
    obj.returns_to_hand_on_resolution = True


@register("counter")
def op_counter(ctx: EffectContext, spec: Mapping[str, Any]):
    """Counter target spell.

    A countered spell is removed from the stack and put into its owner's
    graveyard; abilities on the stack simply cease to exist.

    ``sid`` names the victim by value rather than by target, which is what ward
    needs: "counter **it** unless that player pays" is not a targeted ability,
    and the spell it means is the one that just targeted this permanent. The
    `becomes_target` trigger carries that spell's `sid` in its bindings, so
    ``{"sid": {"binding": "sid"}}`` says it without inventing a target the
    printed card does not have -- which would also let the ward creature's
    controller point it somewhere else.

    ``exiles: true`` is "If that spell is countered this way, exile it instead
    of putting it into its owner's graveyard" -- Force of Negation, Transcendent
    Dragon. A replacement on this counter's own zone change (614.1a), so it
    touches only a spell this op actually countered: one that "can't be
    countered" stays on the stack and nothing moves (701.6a). It is the
    countering effect saying it, not the spell -- `StackItem.exiles_instead` is
    the spell's own rider, set by whoever cast it, and either one exiles. Not
    an `exile` op after the counter: by then the card is in a graveyard, has
    fired whatever watches graveyards, and is a new object nothing names
    (400.7).

    ``as`` binds the cards of the spells this op countered that reached the
    zone it sent them to -- "it" in "then you may cast it", read by
    `play_exiled`'s ``objects: {"binding": …}``. An uncounterable spell, an
    ability, a copy (which ceases to exist, 707.10a) and a commander its owner
    sent to the command zone (903.9a) are not in it.
    """
    state = ctx.state
    exiles = bool(spec.get("exiles", False))
    countered: list[int] = []
    target_id = str(spec.get("target", "t1"))
    if "sid" in spec:
        sids = [evaluate_value(ctx, spec["sid"])]
    else:
        sids = list(ctx.target_sids(target_id))
    for sid in sids:
        item = state.stack_item(sid)
        if item is None:
            continue
        # "This spell can't be countered." Three sources, and each is a
        # different thing said by a different card at a different moment:
        #
        # * the **printed** rider, read off the definition -- the spell saying it
        #   about itself, needing no static since the spell is on the stack where
        #   statics do not reach it anyway;
        # * a **static** on the battlefield, somebody else saying it about a
        #   class of spell -- or its timed twin, a resolved effect's grant on
        #   the table (`UncounterableGrant`), which is the same claim with a
        #   clock and no permanent;
        # * the **mana** it was paid with -- Cavern of Souls, Delighted Halfling.
        #   Recorded on the spell's object by `costs.pay_mana` at the instant it
        #   was paid for, because a pip's rider is unrecoverable the moment the
        #   pip is spent.
        #
        # The third cannot be either of the others. As a card-level flag it would
        # make every copy of the card uncounterable however it was cast; as a
        # static it would protect every creature spell of the chosen type on the
        # table, whoever cast it and whatever paid for it.
        if item.is_spell and (
            state.registry.get(item.def_id).uncounterable
            or _paid_with_uncounterable_mana(state, item)
            or _shielded_by_a_static(state, item)
            or _shielded_by_a_grant(state, item)
        ):
            state.emit(
                EventType.SPELL_COUNTERED,
                player=item.controller,
                source=ctx.source_oid,
                sid=sid,
                card=item.def_id,
                failed="cannot be countered",
            )
            continue
        state.stack = [it for it in state.stack if it.sid != sid]
        state.emit(
            EventType.SPELL_COUNTERED,
            player=item.controller,
            source=ctx.source_oid,
            sid=sid,
            card=item.def_id,
        )
        if item.is_spell and item.oid is not None:
            obj = state.objects.get(item.oid)
            if obj is not None:
                obj.stack_id = None
                # It has stopped being a spell, so it stops showing the face it
                # was cast as -- and a countered Adventure is a card in the
                # graveyard, since 715.3c exiles it only *as it resolves*.
                obj.showing_second_face = False
                # "If that spell would be put into your graveyard, exile it
                # instead" is a replacement on the spell, not a resolution
                # rider, so a countered one is exiled too (`cast_card`'s
                # ``exiles``).
                destination = Zone.EXILE if item.exiles_instead or exiles else Zone.GRAVEYARD
                moved = move_object(
                    state, item.oid, destination, to_player=obj.owner, cause="countered"
                )
                if moved.zone is destination:
                    countered.append(moved.oid)
    if name := spec.get("as"):
        ctx.bindings[str(name)] = countered


@register("reflexive_trigger")
def op_reflexive_trigger(ctx: EffectContext, spec: Mapping[str, Any]):
    """Fire a reflexive triggered ability (603.11) -- "**When you do**, …".

    Espers to Magicite: "Exile each opponent's graveyard. When you do, choose up
    to one target creature card exiled this way. Create a token that's a copy of
    that card…"

    The rest of that sentence is a real ability on the card
    (``kind: "reflexive"``) and this queues it, which is the whole of the op.
    Everything that matters about 603.11 then comes from the pipeline the card's
    other triggers already use: it goes on the stack when a player would next
    receive priority -- so **after** the spell that fired it has finished
    resolving -- it chooses its targets as it is put there (603.3d), and the
    other players get a window to respond before it resolves.

    **Not more effects inline.** Written that way the choice would be made
    mid-resolution and would not be a *target* at all: nothing would be
    announced, nothing could respond, and 608.2b would never re-check it. The
    difference is visible on this very card, whose reflexive half targets a card
    an opponent may still be able to reach.

    **Not `delayed_trigger`.** That watches an `EventType`, and "when you do"
    has none: what it means is "when the instruction immediately above this one
    is carried out", which is a fact about *this* resolution and not about
    anything the board could be watched for. It is also fired unconditionally
    here, because the effect above it did happen -- an exiled-nothing case is
    the reflexive ability's own business, not this op's.

    The bindings are copied at this instant, so "…exiled **this way**" still
    names the cards the earlier op recorded once the ability is on the stack.
    """

    state = ctx.state
    source_oid = ctx.source_oid
    if source_oid is None:
        return
    obj = state.objects.get(source_oid)
    if obj is None:
        return
    card = state.card_of(obj)
    wanted = str(spec.get("ability", ""))
    ability = next((a for a in card.abilities if a.reflex_id and a.reflex_id == wanted), None)
    if ability is None:  # pragma: no cover -- the loader refuses this
        return
    state.pending_triggers.append(
        TriggerInstance(
            source_oid=source_oid,
            ability_index=ability.index,
            controller=ctx.controller,
            bindings=dict(ctx.bindings),
            description=f"{card.name}: {ability.text or wanted}",
            # The same snapshot every other trigger keeps, and it earns its keep
            # here: the source is usually a *spell*, which is in a graveyard by
            # the time this reaches the stack.
            def_id=obj.def_id,
        )
    )
    state.emit(
        EventType.ABILITY_TRIGGERED,
        player=ctx.controller,
        source=source_oid,
        card=card.id,
        ability=ability.index,
        trigger="reflexive",
    )


@register("copy_ability")
def op_copy_ability(ctx: EffectContext, spec: Mapping[str, Any]):
    """ "Copy target activated or triggered ability you control. You may choose
    new targets for the copy." -- Peter Parker's Camera, Lithoform Engine,
    Strionic Resonator.

    706.10 for an **ability**, and it is a different op from `copy_spell` rather
    than a flag on it, because the two copy different kinds of object.
    `_spell_named_by` returns None for an ability on purpose, and
    `put_copy_on_stack` builds `kind="spell"` around a `new_object` card token
    with an `oid` -- which an ability StackItem does not have. It is
    `source_oid` + `ability_index` + `granted_by` + `bindings`, and nothing else.
    A `copy_spell` written on this card would load clean and silently do nothing,
    which is why the gap record refused it.

    So the copy is `dataclasses.replace` with a fresh sid: every field of the
    original is kept, which is what 706.10's "copiable values" means here --
    including the ``bindings`` the trigger captured, so a copied "whenever a land
    enters" ability still knows which land, and the ``x`` that was announced.

    The copy goes **on top** of the stack (706.10) and so resolves first, which is
    the whole reason the card is worth playing.

    ``new_targets`` is offered from the **ability's** own specs, not the card's.
    `_choose_new_targets` reads `card.targets` and would hand an ability copy the
    wrong pool -- usually empty, since the card that grants an activated ability
    rarely targets at its own level -- so this asks `ability_of` for the specs the
    ability actually declared.

    ``sid`` names the ability by value instead of by target -- "Whenever you
    activate an ability …, you may copy **that ability**" (Ashnod the
    Uncaring). The trigger does not target, so nothing is announced and nothing
    can make it fizzle; ``{"binding": "sid"}`` reads the stack item the
    `ability_activated` event named, which `Game._activate` allocated before the
    cost was paid and pushed under that sid before any trigger reached the
    stack. The same answer as a `spell_cast` trigger's `copy_spell`: an ability
    that has already left the stack -- countered, or resolved -- is not there to
    copy, and the op does nothing.
    """

    if "sid" in spec:
        sids = [evaluate_value(ctx, spec["sid"])]
    else:
        refs = ctx.targets.get(str(spec.get("target", "t1")), ())
        sids = [ref.id for ref in refs if getattr(ref, "kind", None) == "stack"]
    for sid in sids:
        original = ctx.state.stack_item(sid)
        if original is None or original.is_spell:
            # Already resolved, or never an ability. 608.2b's fizzle, and the
            # printed behaviour: a Camera activation whose target resolved first
            # does nothing.
            continue
        copy = replace(original, sid=ctx.state.alloc_sid())
        if spec.get("new_targets"):
            ability = ability_of(ctx.state, original)
            specs = getattr(ability, "targets", ()) or ()
            if specs:
                chosen = yield from _choose_new_targets_for(
                    ctx, original, specs, original.controller
                )
                if chosen is not None:
                    copy = replace(copy, targets=tuple(chosen))
        ctx.state.stack.append(copy)
        announce_targets(ctx.state, copy)


def _choose_new_targets_for(ctx: EffectContext, original, specs, chooser: int):
    """`_choose_new_targets`, but for target specs handed in rather than read off
    a card.

    Split out instead of parameterising the original, because the original's whole
    contract is "the specs of the card this spell was cast from" and an ability's
    live somewhere else entirely -- on the `Ability`, reachable only through
    `ability_of`, which has to account for a *granted* ability living in the
    granter's list. One caller each, and the two cannot drift into disagreeing
    about which specs a copy is offered.
    """

    options = enumerate_target_tuples(
        ctx.state,
        chooser,
        specs,
        original.source_oid,
        exclude_sid=original.sid,
        bindings=dict(original.bindings or {}),
        x=original.x,
    )
    if len(options) <= 1:
        return None
    labels = [
        ", ".join(describe_ref(ctx.state, ref) for ref in tuple_) or "no targets"
        for tuple_ in options
    ]
    # `ask_mode` hands back a *list* of chosen indices even for one pick, which is
    # what lets it serve "choose two modes" as well; one pick is a list of one.
    picked = yield from ask_mode(ctx, "Choose new targets for the copy", labels, chooser)
    if not picked:
        return None
    return options[picked[0]]


@register("choose_new_targets")
def op_choose_new_targets(ctx: EffectContext, spec: Mapping[str, Any]):
    """ "You may choose new targets for target spell or ability" (115.7d) --
    Wild Ricochet, Deflecting Swat, Boltbender.

    The **original** object is retargeted where it sits on the stack, which is
    what neither copy op can say: `copy_spell`'s ``new_targets`` moves a copy
    and leaves the spell it copied aimed where it was.

    ``target`` (default ``"t1"``) names the object, a target of kind
    ``spell``, ``spell_or_ability`` or ``ability_on_stack``.
    ``all_on_stack: true`` replaces it with every object on the stack, top
    first -- "you may choose new targets for any number of other spells and/or
    abilities" (Boltbender), where leaving one object's targets as they are is
    not choosing it, and the resolving ability is already off the stack.

    The resolving effect's controller chooses, but legality is the
    retargeted object's: "target creature you control" on an opponent's spell
    still means *their* creatures, so the offered tuples are enumerated for the
    object's controller, against the specs it declared under
    (`stack.spell_target_specs`, or the ability's for its modes). The number of
    targets never changes.

    115.7d, the default: any number of targets may be left as they are, **even
    an illegal one**, and every new one must be legal. So the options are the
    current tuple ("keep"), every legal tuple, and every legal tuple with some
    of the currently illegal targets put back -- a new target never makes a
    kept one illegal, because a kept legal target is only ever offered inside a
    legal tuple.

    ``must_change: true`` is 115.7a's "change the target(s)" (Misdirection):
    every target moves to another legal one, or none does -- so only tuples
    that differ in every position are offered, there is no "keep", and with no
    such tuple nothing changes.

    No new `DecisionKind`: one `ask_mode` pick among labelled tuples, the
    question `_choose_new_targets` already asks for a copy. Nothing is asked
    when there is only one answer. Each object a change newly targets fires
    `BECAME_TARGET` (ward sees a redirected spell); a kept one does not.
    """

    state = ctx.state
    if spec.get("all_on_stack"):
        sids = [item.sid for item in reversed(state.stack)]
    else:
        sids = ctx.target_sids(str(spec.get("target", "t1")))
    must_change = bool(spec.get("must_change", False))
    for sid in sids:
        item = state.stack_item(sid)
        if item is not None and item.targets:
            yield from _retarget(ctx, item, must_change=must_change)


def _retarget(ctx: EffectContext, item, *, must_change: bool):
    """`op_choose_new_targets` for one stack object."""

    state = ctx.state
    if item.is_spell:
        obj = state.objects.get(item.oid) if item.oid is not None else None
        if obj is None:
            return
        card = state.card_of(obj)
        specs = spell_target_specs(state, item, card)
        source, bindings, name = item.oid, {}, card.name
    else:
        ability = ability_of(state, item)
        if ability is None:
            return
        specs = ability.specs_for_modes(item.modes)
        source, bindings = item.source_oid, dict(item.bindings or {})
        name = item.description or "that ability"
    if not specs:
        return
    current = tuple(item.targets)
    legal = [
        tup
        for tup in enumerate_target_tuples(
            state,
            item.controller,
            specs,
            source,
            exclude_sid=item.sid,
            bindings=bindings,
            x=item.x,
        )
        # 115.7 changes targets; it never adds or removes one.
        if len(tup) == len(current)
    ]
    if must_change:
        options = [tup for tup in legal if all(a != b for a, b in zip(tup, current, strict=True))]
    else:
        kept, _ = filter_legal(
            state, item.controller, specs, current, source, bindings=bindings, x=item.x
        )
        legal_now = {ref for refs in kept.values() for ref in refs}
        illegal = [i for i, ref in enumerate(current) if ref not in legal_now]
        options = [current]
        for tup in legal:
            for size in range(len(illegal) + 1):
                for keep in combinations(illegal, size):
                    options.append(
                        tuple(current[i] if i in keep else ref for i, ref in enumerate(tup))
                    )
        options = list(dict.fromkeys(options))
    if not options or (not must_change and len(options) <= 1):
        return
    chooser = ctx.controller
    if len(options) == 1:
        chosen = options[0]
    else:
        labels = [
            ", ".join(describe_ref(state, ref) for ref in tup) or "no targets" for tup in options
        ]
        if not must_change:
            labels[0] = f"Keep: {labels[0]}"
        picked = yield from ask_mode(ctx, f"New targets for {name}?", labels, chooser)
        if not picked:
            return
        chosen = options[picked[0]]
    if chosen == current:
        return
    changed = [new for new, old in zip(chosen, current, strict=True) if new != old]
    item.targets = chosen
    announce_targets(state, item, changed)
