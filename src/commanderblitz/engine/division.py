"""Damage divided among targets (601.2d) -- the amount, and the cap it puts on them.

    "Pyrokinesis deals 4 damage divided as you choose among any number of
     target creatures."
    "When this creature enters, it deals 4 damage divided as you choose among
     any number of target creatures and/or planeswalkers." (Fury)

A spell's ``damage`` effect with ``divided`` names one target spec, and the
spell's controller announces how the amount is split among that spec's objects
**as the spell is cast**, after the targets and before the cost (601.2d). A
triggered ability's makes the same announcement **as it is put on the stack**,
after its targets (603.3d applies 601.2d): `stack.push_triggered_ability` caps
its "any number" pick with `ability_division_caps` and asks the split with
`ask_damage_division`, the walk the cast line asks too. Three places on the
cast line need the same two readings, so they live here:

- legality, which may not offer a line with more targets than there is damage
  to give them -- "each target must receive at least one" -- through
  `casting._cast_variant`;
- the deferred "any number of targets" pick, `Game._ask_deferred_targets`,
  whose ceiling the amount lowers;
- the announcement itself, `Game._ask_damage_division`.

The amount is read **once, at announcement**, with the spell's controller and
the spell as the source, and the shares ride on the stack item as
``bindings["distribution"]`` -- the key `distribute_counters` already uses, in
the same shape. 601.2d needs the number before it can be divided, so a divided
amount is always the number as the spell was cast: Monstrous Onslaught's
"greatest power among creatures you control **as you cast this spell**" is the
printed form of what every divided amount is. Nothing is re-read on
resolution, and a target that became illegal loses its share (608.2b).

**An announced X** reaches here as ``x``. Only the X of an additional
``pay_life_x`` cost (Fire Covenant) may be divided: `Game._cast` announces it
before the targets are declared (601.2b, then 601.2c), so the "any number" pick
is capped by it. Legality, which has no X yet, caps a line at the most X the
caster could announce. A mana {X} is announced after the targets on this
engine's cast line, and the loader refuses dividing it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .effects.context import EffectContext, ask_objects
from .effects.values import evaluate_value
from .targeting import declared_by_spec

if TYPE_CHECKING:  # pragma: no cover
    from .carddef import Ability, CardDef, TargetSpec
    from .state import GameState
    from .structs import TargetRef


def divided_effects(effects: Sequence[Any]) -> list[Mapping[str, Any]]:
    """The top-level divided damage effects of one effect list."""
    return [
        effect
        for effect in effects
        if isinstance(effect, Mapping) and effect.get("op") == "damage" and "divided" in effect
    ]


def divided_damage(card: CardDef) -> list[Mapping[str, Any]]:
    """The spell's top-level divided damage effects -- where the loader keeps them."""
    return divided_effects(card.spell_effects)


def division_amount(
    state: GameState,
    controller: int,
    source_oid: int,
    effect: Mapping[str, Any],
    *,
    x: int = 0,
    bindings: Mapping[str, Any] | None = None,
) -> int:
    """The damage to divide, read now -- as the spell is cast or the trigger
    is put on the stack. ``bindings`` are a trigger's, so an amount may read
    what triggered it."""
    ctx = EffectContext(
        state=state,
        controller=controller,
        source_oid=source_oid,
        x=x,
        bindings=dict(bindings or {}),
    )
    return max(0, evaluate_value(ctx, effect.get("amount", 1)))


def ability_division_caps(
    state: GameState,
    controller: int,
    source_oid: int,
    ability: Ability,
    *,
    x: int = 0,
    bindings: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """A triggered ability's caps: one target per point of its divided damage."""
    return {
        str(effect["divided"]): division_amount(
            state, controller, source_oid, effect, x=x, bindings=bindings
        )
        for effect in divided_effects(ability.effects)
    }


def ask_damage_division(
    state: GameState,
    pid: int,
    source_oid: int,
    name: str,
    effects: Sequence[Any],
    declared: Mapping[str, Sequence[TargetRef]],
    *,
    x: int = 0,
    bindings: Mapping[str, Any] | None = None,
):
    """Divide each divided damage effect's amount among its declared targets.

    601.2d: the walk `divide` makes -- every target dealt at least one, the
    rest placed one at a time, nothing asked when the split is forced -- over
    the amount read now. Tagged ``divide_damage`` rather than ``distribute``,
    because which target deserves another point of damage is the opposite
    question to which deserves another +1/+1 counter. One helper for the cast
    line (`Game._ask_damage_division`) and the trigger line
    (`stack.push_triggered_ability`).

    Returns ``{target_id: [[oid, n], ...]}``, JSON-shaped because it rides on
    the stack item's ``bindings["distribution"]``.
    """
    ctx = EffectContext(state=state, controller=pid, source_oid=source_oid, source_name=name)
    out: dict[str, list[list[int]]] = {}
    for effect in divided_effects(effects):
        target_id = str(effect["divided"])
        oids = [r.id for r in declared.get(target_id, ()) if r.kind == "object"]
        if not oids:
            continue
        total = division_amount(state, pid, source_oid, effect, x=x, bindings=bindings)
        out[target_id] = yield from divide(
            ctx,
            pid,
            oids,
            total,
            lambda left: f"Divide {name}: 1 more damage to which target? ({left} left)",
            "divide_damage",
        )
    return out


def divide(ctx: EffectContext, pid: int, oids, total: int, prompt, purpose: str):
    """601.2d's division: one each, then the rest one at a time.

    Reaches every legal division and asks nothing when the split is forced --
    as many targets as there is to divide, or a single target. ``prompt`` is
    given how many are left to place. Returns ``[[oid, n], ...]``.
    """
    shares = dict.fromkeys(oids, 1)
    for left in range(total - len(oids), 0, -1):
        picked = yield from ask_objects(ctx, prompt(left), list(oids), 1, 1, pid, purpose)
        shares[picked[0] if picked else oids[0]] += 1
    return [[oid, n] for oid, n in shares.items()]


def division_caps(
    state: GameState, controller: int, source_oid: int, card: CardDef, *, x: int = 0
) -> dict[str, int]:
    """The most targets each divided spec may take: one per point of damage."""
    return {
        str(effect["divided"]): division_amount(state, controller, source_oid, effect, x=x)
        for effect in divided_damage(card)
    }


def fits_division(
    state: GameState,
    controller: int,
    source_oid: int,
    card: CardDef,
    specs: Sequence[TargetSpec],
    targets: Sequence[TargetRef],
    *,
    x: int = 0,
) -> bool:
    """Can every divided spec's declared targets each be dealt at least one?"""
    caps = division_caps(state, controller, source_oid, card, x=x)
    if not caps:
        return True
    declared = declared_by_spec(specs, targets)
    return all(len(declared.get(spec_id, ())) <= cap for spec_id, cap in caps.items())
