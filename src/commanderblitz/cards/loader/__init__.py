"""Compile validated card JSON into immutable engine objects.

Validation happens in three passes:

1. **Shape** -- pydantic models in :mod:`commanderblitz.cards.schema`.
2. **Vocabulary** -- every effect op, selector key, value form, trigger event,
   keyword and type name must be one the engine actually implements.
3. **Constraints** -- static ability filters may only read printed
   characteristics (see :mod:`commanderblitz.engine.characteristics`), and abilities
   flagged as mana abilities must really be mana abilities.

Anything that fails raises :class:`~commanderblitz.engine.errors.DslError` at load time.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from commanderblitz.engine.battles import DEFENSE as BATTLE_DEFENSE
from commanderblitz.engine.carddef import (
    Ability,
    CardDef,
    CastWindow,
    Cost,
    TargetSpec,
    TriggerSpec,
    build_type_line,
    count_mode_specs,
    prune_cost,
    top_level_mode_spec,
)
from commanderblitz.engine.characteristics import (
    AFFECTED_CONTROLLER,
    OFF_BATTLEFIELD,
    OFF_BATTLEFIELD_AFFECTS_KEYS,
    static_condition_names_affected,
    static_condition_reads_derived,
)
from commanderblitz.engine.effects.conditions import validate_condition
from commanderblitz.engine.effects.ops_player import shut_cast_zones
from commanderblitz.engine.effects.selectors import (
    ATTACKING_PLAYER_WORDS,
    ZONE_NAMES,
    validate_colorless_key,
    validate_enchanted_by_key,
    validate_graveyard_arrival_ways,
    validate_has_counters_key,
    validate_selector,
)
from commanderblitz.engine.effects.values import (
    validate_counter_kind,
    validate_value,
)
from commanderblitz.engine.enums import (
    NUMBERED_KEYWORDS,
    PERMANENT_TYPES,
    STEP_PHASE,
    SUBTYPE_CLASS,
    AbilityKind,
    CardType,
    Keyword,
    Phase,
    Step,
    Zone,
)
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.mana import SYMBOLS as MANA_SYMBOLS
from commanderblitz.engine.mana import (
    ManaCost,
    ManaRestriction,
    compile_restriction,
    parse_mana_production,
)
from commanderblitz.engine.objects import TIME_COUNTER
from commanderblitz.engine.player_statics import DAMAGE_SOURCE_FACE_KEYS
from commanderblitz.engine.sagas import LORE, SAGA
from commanderblitz.engine.structs import CONVOKED_BINDING
from commanderblitz.engine.triggers import (
    BATCHED_EVENTS,
    ORDINAL_FILTER_KEYS,
    STATE_TRIGGER,
    TRIGGER_EVENTS,
    validate_face_down_trigger,
    validate_host_filter,
    validate_trigger_filter,
)

from ..schema import AbilityModel, CardModel, CostModel, DeckModel
from .effects import (
    _check_protection_mana_value,
    _reads_announced_x,
    _refuse_protection_sentinels,
    _refuse_seats_read_as_objects,
    _refuse_unbound_counter_kinds,
    _validate_attach_to_player,
    _validate_cast_lock_zones,
    _validate_effect,
    _validate_enchanted_player,
    _validate_was_cast_placement,
    validate_escape_rider,
)
from .linking import _derive_color_identity, _walk_effects
from .mana import (
    _ANY_COLOR_OPTIONS,
    _ANY_TYPE_OPTIONS,
    _chosen_color_or_fixed,
    _compile_cost,
    _mana_amount,
    _mana_grant,
    _mana_options,
    _split_mana_rider,
    _validate_mana_amount,
    check_mana_amount_bindings,
)
from .statics import (
    _validate_cast_zone_keys,
    _validate_cost_reduction,
    _validate_reduction_targeting,
    _validate_static_condition,
    _validate_static_count_filter,
    _validate_static_value,
)
from .targets import (
    _check_reflexive_wiring,
    _compile_targets,
    _names_target,
)

# The noqa is for the vocabulary constants this module does not read itself
# (ATTACKING_OPS, the COST_REDUCTION_* keys, the STATIC_* condition, count, life
# and value keys, ...). They are imported only to stay in this namespace:
# tests/cards/test_golden_pool.py pins the DSL's vocabulary by scanning
# `vars(commanderblitz.cards.loader)`. Code should import them from `.vocabulary`.
from .vocabulary import (  # noqa: F401
    _CHOSEN_QUALITY_KEYS,
    _FILTER_PLAYERS,
    ABILITY_CLASS_KEYS,
    ATTACKING_OPS,
    BLITZ_GRANT_FILTER_KEYS,
    BOAST_CONDITION,
    CAST_LOCK_FILTER_KEYS,
    CAST_ORIGIN_ZONES,
    CONTROLLED_TARGET_KINDS,
    COST_CONDITION_HEADS,
    COST_REDUCTION_FILTER_KEYS,
    COST_REDUCTION_KEYS,
    COST_REDUCTION_REFUSED_FILTER_KEYS,
    COST_REDUCTION_ZONES,
    COUNTERS_ON_ARRIVAL_OPS,
    DEFENDING_TRIGGERS,
    DEFENDING_WORDS,
    DELAYED_TRIGGER_KEYS,
    DERIVED_TYPE_CLAUSES,
    FIRST_ACTIVATION_TARGETING_KEYS,
    FREE_CAST_FILTER_KEYS,
    GRANTABLE_STATIC_EFFECTS,
    GRAVEYARD_ORIGIN_ZONES,
    KEYWORD_ALIASES,
    KNOWN_COLORS,
    KNOWN_KEYWORDS,
    KNOWN_SUPERTYPES,
    KNOWN_TYPES,
    LIBRARY_TOP_CAST_BRANCH_KEYS,
    LIBRARY_TOP_CAST_FILTER_KEYS,
    MANA_AMOUNT_FORBIDDEN,
    MANA_RIDER_OPS,
    NOT_A_CAST_TIME_COST,
    NUMBER_CARRYING_GRANT_KEYWORDS,
    PLAYER_TARGET_KINDS,
    PLAYER_WIDE_STATIC_EFFECTS,
    PLURAL_PLAYER_SPEC_NAMES,
    REPLACE_LOSE_GAME_OPS,
    SOURCE_MOVING_OPS,
    SPELL_COST_REDUCTION_FILTER_KEYS,
    SPELL_FILTER_KEYS,
    STATIC_AFFECTED_CONDITION_EFFECTS,
    STATIC_AFFECTS_FILTER_KEYS,
    STATIC_CONDITION_HEADS,
    STATIC_CONDITION_OPS,
    STATIC_CONTROL_PLAYERS,
    STATIC_COUNT_FILTER_KEYS,
    STATIC_COUNT_ZONES,
    STATIC_DEATHS_KEYS,
    STATIC_DERIVED_CONDITION_EFFECTS,
    STATIC_EFFECTS,
    STATIC_FILTER_KEYS,
    STATIC_LIFE_KEYS,
    STATIC_LIFE_PLAYERS,
    STATIC_VALUE_COUNT_FILTER_KEYS,
    STATIC_VALUE_KEYS,
    STATIC_ZONE_FILTER_KEYS,
    TAPPED_PERMANENT_KEYS,
    TOKEN_FILTER_KEYS,
    UNGRANTABLE_STATIC_EFFECTS,
    WARP_GRANT_FILTER_KEYS,
    WAS_CAST_TRIGGERS,
    refuse_numbered_grant,
)
from .walk import (
    _check_attached_to_key,
    _check_counter_kind,
    _check_mana_cost_key,
    _check_owner_key,
    _check_pt_keys,
    _effects_move_source,
    _mentions,
    _mentions_condition,
    _mentions_gift,
    _mentions_key_anywhere,
    _mentions_kicked,
    _mentions_pair,
    _reads_gift_recipient,
    _refuse_granted_chosen_qualities,
    _walk_effect_specs,
    check_literal_mana_value_key,
    reads_placed_kind,
    uses_source_bound_duration,
)


def _check_grant_targets(
    model: CardModel, abilities: tuple[Ability, ...], grantable: tuple[Ability, ...], where: str
) -> None:
    """Every ``grant_ability`` on this card points at a grantable that can work.

    Two failures, both silent, and the second only became possible when a static
    was allowed into `grantable_abilities` at all:

    * **Out of range.** `characteristics.abilities_of` and the `grant_ability`
      op both index the list and both skip a miss, so an off-by-one is a card
      that prints "gains flying and …" and hands over nothing.
    The op pointing at a **static** was refused here too, on the grounds that
    such a grant never reached `_battlefield_statics`. It does now:
    `characteristics._op_granted_abilities` puts it on the derived list and that
    walk reads the derived list, so the premise of the refusal is gone. The
    Irencrag is the card that needed it -- "it gains equip {3} and "Equipped
    creature gets +3/+3"" is a static handed over *once*, and the
    `grant_ability` **static** cannot say it, because a static on The Irencrag
    applies from the moment it enters.

    What keeps an op-granted *triggered* ability from firing twice is not a
    refusal here -- Clavileno grants one and has since it shipped -- but
    `_op_granted_abilities` leaving it off the derived list, since
    `triggers.collect` already yields it off the grant record itself.
    """
    for i, ability in enumerate(grantable):
        if not ability.is_static:
            continue
        if not (ability.static or {}).get("effect"):
            raise DslError(f"{where}.grantable[{i}]: a static needs an 'effect'")

    def check(index: Any, what: str) -> None:
        try:
            pos = int(index)
        except (TypeError, ValueError):
            raise DslError(f"{where}: {what} index {index!r} is not a number") from None
        if not 0 <= pos < len(grantable):
            raise DslError(
                f"{where}: {what} names 'grantable_abilities[{pos}]' and this card "
                f"has {len(grantable)} -- a grant nothing answers hands over nothing"
            )


    def from_graveyard(index: Any) -> bool:
        granted = grantable[int(index)]
        return granted.is_activated and Zone.GRAVEYARD in granted.active_zones

    for ability in abilities:
        static = ability.static or {}
        if ability.is_static and static.get("effect") == "grant_ability":
            check(static.get("ability", 0), "grant_ability static")
            if from_graveyard(static.get("ability", 0)):
                raise DslError(
                    f"{where}: a grant_ability static hands its ability to "
                    f"permanents, where one that works from a graveyard never runs"
                )

    for replacement in model.replacements:
        # "…and it has "{T}: Add {U}."" (Machine God's Effigy): `card_of`
        # skips a position out of range, which is a copy without the ability.
        if replacement.event == "self_enters_as_copy":
            for index in (replacement.except_ or {}).get("add_abilities") or ():
                check(index, "self_enters_as_copy except_.add_abilities")

    trees: list[Any] = [model.spell_effects]
    trees.extend(a.effects for a in abilities)
    trees.extend(a.effects for a in grantable)
    for tree in trees:
        for effect in _walk_effect_specs(tree):
            for index in (effect.get("creature_cast_gains") or {}).get("abilities") or ():
                check(index, f"{effect.get('op')} creature_cast_gains")
            if effect.get("op") == "become_copy":
                # "…and it has this ability": a position in this card's own
                # printed abilities, which `card_of` skips when out of range --
                # a copy that silently keeps nothing.
                for pos in (effect.get("except_") or {}).get("keep_abilities") or ():
                    if not 0 <= int(pos) < len(abilities):
                        raise DslError(
                            f"{where}: become_copy except_.keep_abilities names "
                            f"'abilities[{pos}]' and this card has {len(abilities)}"
                        )
            if effect.get("op") != "grant_ability":
                continue
            index = effect.get("ability", effect.get("ability_index"))
            check(index, "grant_ability op")
            objects = effect.get("objects")
            onto_graveyard = isinstance(objects, Mapping) and objects.get("zone") == "graveyard"
            # "…each artifact creature card in your graveyard gains unearth {3}"
            # (Ghost Ark). The two halves must agree: `abilities_of` offers a
            # graveyard card its activated grants alone and legality offers one
            # only from a zone it names, so either mismatch is a grant held on
            # the card and never offered.
            if onto_graveyard != from_graveyard(index):
                raise DslError(
                    f"{where}: grant_ability onto cards in a graveyard needs an "
                    f"activated grantable with active_zones [\"graveyard\"], and "
                    f"that grantable may be granted only onto cards in a graveyard "
                    f"-- anything else would sit on the card and never work"
                )


def _compile_emblems(model: CardModel, where: str) -> tuple[CardDef, ...]:
    """Each quoted emblem as a ``CardDef`` of its own (114).

    An emblem has abilities and nothing else (114.3), so the definition is its
    abilities plus the three things a display needs: a name in Scryfall's
    "<card> Emblem" form, the type line ``Emblem`` and the quoted text. It
    carries no card types, so no selector, filter or count that asks about
    permanents or cards can ever match one.

    Every ability works **from the command zone** (114.4), and that is written
    by the loader rather than by the author: the default ``active_zones`` is the
    battlefield, where an emblem never is, so an emblem that took the default
    would load clean and never trigger.

    **Triggered and static abilities.** Both are read from the command zone:
    triggers by `triggers._candidate_abilities` (Edgar Markov's eminence), and
    statics by `characteristics._command_zone_statics` -- which
    `_battlefield_statics` appends, so the characteristic layers and the cost
    reductions get them together -- plus the one line
    `player_statics._active_player_statics` needed for its own separate walk.
    Statics were refused here while those walks did not exist, because a
    "creatures you control get +1/+1" emblem would have loaded clean and done
    nothing; that refusal came down with eminence, since it is the same walk.

    An **activated** ability is still refused: nothing offers one from the
    command zone, so it would load and do nothing, which is the failure this
    pass exists to catch.
    """
    out: list[CardDef] = []
    for i, emblem in enumerate(model.emblems):
        here = f"{where}.emblems[{i}]"
        if not emblem.abilities:
            raise DslError(f"{here}: an emblem with no abilities is nothing (114.3)")
        abilities: list[Ability] = []
        for j, ability in enumerate(emblem.abilities):
            if ability.kind not in ("triggered", "static"):
                raise DslError(
                    f"{here}.abilities[{j}]: only triggered and static abilities work "
                    f"from the command zone so far, not {ability.kind!r} -- nothing "
                    f"offers an activated emblem ability, so it would load and never "
                    f"apply"
                )
            if list(ability.active_zones) not in (["battlefield"], ["command"]):
                raise DslError(
                    f"{here}.abilities[{j}]: an emblem is only ever in the command "
                    f"zone (114.1), so its abilities work there and nowhere else, "
                    f"not in {ability.active_zones}"
                )
            if ability.trigger is not None and ability.trigger.source == "self":
                # "this emblem" is never the subject of an event: nothing moves,
                # taps, damages or targets it.
                raise DslError(
                    f"{here}.abilities[{j}]: an emblem is never the subject of a "
                    f"trigger event, so 'source: self' could never fire"
                )
            commanded = ability.model_copy(update={"active_zones": ["command"]})
            abilities.append(_compile_ability(commanded, j, here))
        out.append(
            CardDef(
                id=f"{model.id}_emblem_{i}",
                name=f"{model.name} Emblem",
                oracle_text="\n".join(a.text for a in abilities),
                abilities=tuple(abilities),
                type_line="Emblem",
            )
        )
    return tuple(out)


def _check_emblem_references(
    model: CardModel,
    abilities: tuple[Ability, ...],
    grantable: tuple[Ability, ...],
    emblems: tuple[CardDef, ...],
    where: str,
) -> None:
    """Every ``emblem`` op names an emblem this card writes, and every emblem
    this card writes is given by something.

    Out of range is silent at runtime -- the op would have nothing to hand over
    -- and an emblem no op names is a quoted ability the card prints and never
    delivers.
    """
    trees: list[Any] = [model.spell_effects]
    trees.extend(a.effects for a in abilities)
    trees.extend(a.effects for a in grantable)
    for emblem in emblems:
        trees.extend(a.effects for a in emblem.abilities)
    named: set[int] = set()
    for tree in trees:
        for effect in _walk_effect_specs(tree):
            if effect.get("op") != "emblem":
                continue
            index = effect.get("emblem")
            try:
                pos = int(index)
            except (TypeError, ValueError):
                raise DslError(
                    f"{where}: emblem op needs 'emblem', an index into the card's "
                    f"'emblems', got {index!r}"
                ) from None
            if not 0 <= pos < len(emblems):
                raise DslError(
                    f"{where}: emblem op names 'emblems[{pos}]' and this card has "
                    f"{len(emblems)}"
                )
            named.add(pos)
    for pos in range(len(emblems)):
        if pos not in named:
            raise DslError(
                f"{where}: 'emblems[{pos}]' is written and no emblem op gives it to anybody"
            )


# ----------------------------------------------------------------------
# public API
# ----------------------------------------------------------------------


def load_cards(paths: Iterable[Path]) -> dict[str, CardDef]:
    """Load every card file into a ``{card_id: CardDef}`` mapping."""
    cards: dict[str, CardDef] = {}
    for path in paths:
        for card in load_card_file(path):
            if card.id in cards:
                raise DslError(f"duplicate card id {card.id!r} (second definition in {path})")
            cards[card.id] = card
    return cards


def load_card_file(path: Path) -> list[CardDef]:
    """Load one ``*.cards.json`` file."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = raw["cards"] if isinstance(raw, dict) else raw
    out: list[CardDef] = []
    for entry in entries:
        try:
            model = CardModel.model_validate(entry)
        except Exception as exc:  # pydantic ValidationError
            name = (
                entry.get("id", entry.get("name", "<unknown>")) if isinstance(entry, dict) else "?"
            )
            raise DslError(f"{path.name}: card {name!r} failed validation: {exc}") from exc
        out.append(compile_card(model, source=path.name))
    return out


def load_deck_file(path: Path) -> DeckModel:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    try:
        return DeckModel.model_validate(raw)
    except Exception as exc:
        raise DslError(f"{Path(path).name}: deck failed validation: {exc}") from exc


# ----------------------------------------------------------------------
# compilation
# ----------------------------------------------------------------------


#: The keys a `self_enters_as_copy` replacement's ``except_`` (707.9b) reads.
#: ``add_keywords`` and ``remove_supertypes`` say what `copy_permanent`'s keys
#: of the same names say; ``name`` is `become_copy`'s ``except_name``; and
#: ``enters_with`` is the one clause no token copy prints, because a token is
#: never "entering" as anything but itself. ``add_types`` is `copy_permanent`'s
#: key of the same name: Phyrexian Metamorph's "…except it's an artifact in
#: addition to its other types". ``add_subtypes``, ``colors`` and
#: ``no_mana_cost`` are `copy_permanent`'s keys of the same names: Vizier of
#: Many Faces' "…the token has no mana cost, it's white, and it's a Zombie in
#: addition to its other types". ``condition`` makes the whole exception
#: conditional -- Vizier's "except **if this creature was embalmed**".
#: ``set_types`` is the replacement beside ``add_types``' addition: Machine
#: God's Effigy's "…except it's an artifact" with no "in addition", so the copy
#: of a creature is an Artifact and nothing else, and its creature types go
#: with the Creature it no longer is (205.1b). ``add_abilities`` is "…and it
#: has "{T}: Add {U}."" (Machine God's Effigy): positions in the card's
#: ``grantable_abilities``, each quoted ability written there once and put on
#: the copied face, range-checked by `_check_grant_targets`.
#: ``add_supertypes`` is `become_copy`'s key of the same name: Ezri Dax, Newly
#: Joined's "…and she's a legendary Trill in addition to her other types".
ENTERS_COPY_EXCEPT_KEYS = frozenset(
    {
        "add_keywords",
        "add_supertypes",
        "add_abilities",
        "add_types",
        "set_types",
        "add_subtypes",
        "colors",
        "no_mana_cost",
        "remove_supertypes",
        "name",
        "enters_with",
        "condition",
    }
)


def _check_enters_copy_except(spec: Mapping[str, Any], where: str) -> None:
    """The copy exception an as-enters copy writes into its copiable values.

    Checked whole at load, because every key is read only when a permanent
    actually enters as a copy: a misspelt keyword, supertype or counter would
    arrive as a plain copy -- a different card from the printed one, and
    nothing would say so.
    """
    unknown = set(spec) - ENTERS_COPY_EXCEPT_KEYS
    if unknown:
        raise DslError(
            f"{where}: unsupported keys {sorted(unknown)} "
            f"(known: {sorted(ENTERS_COPY_EXCEPT_KEYS)})"
        )
    if not set(spec) - {"condition"}:
        raise DslError(f"{where}: an empty exception -- omit 'except_' instead")
    if "condition" in spec:
        # "…except if this creature was embalmed, …" (Vizier of Many Faces).
        # Judged as the permanent arrives; failing, the copy has no exception.
        validate_condition(spec["condition"], f"{where}.condition")
    if "add_subtypes" in spec:
        # "…it's a Zombie in addition to its other types." Dropped, the copy
        # is no Zombie and every Zombie lord and count misses it.
        added = spec["add_subtypes"]
        if not isinstance(added, list) or not added or not all(
            isinstance(name, str) and name for name in added
        ):
            raise DslError(f"{where}.add_subtypes: needs a non-empty list of subtype names")
    if "colors" in spec:
        # "…it's white": the copy's colours *instead of* the copied ones, so an
        # empty list is a colourless copy no printed clause asks for.
        colors = spec["colors"]
        if not isinstance(colors, list) or not colors:
            raise DslError(f"{where}.colors: must be a non-empty list of colours")
        for color in colors:
            if color not in KNOWN_COLORS:
                raise DslError(f"{where}.colors: unknown colour {color!r}")
    if "no_mana_cost" in spec and spec["no_mana_cost"] is not True:
        # A present-and-false key is a clause that says nothing.
        raise DslError(f"{where}.no_mana_cost: must be true -- omit it otherwise")
    if "add_keywords" in spec:
        # "…except it has haste and dethrone" (Dack's Duplicate).
        added = spec["add_keywords"]
        if not isinstance(added, list) or not added:
            raise DslError(f"{where}.add_keywords: needs a non-empty list of keywords")
        for k in added:
            if k not in KNOWN_KEYWORDS:
                raise DslError(f"{where}.add_keywords: unknown keyword {k!r}")
        refuse_numbered_grant(added, f"{where}.add_keywords")
    if "add_types" in spec:
        # "…except it's an artifact in addition to its other types" (Phyrexian
        # Metamorph). Dropped, a copy of a creature is no artifact, and every
        # artifact count and artifact removal misses it.
        added = spec["add_types"]
        if not isinstance(added, list) or not added:
            raise DslError(f"{where}.add_types: must be a non-empty list")
        for t in added:
            if t not in KNOWN_TYPES:
                raise DslError(f"{where}.add_types: unknown card type {t!r}")
    if "set_types" in spec:
        # "…except it's an artifact" (Machine God's Effigy): the copy's card
        # types *instead of* the copied ones. Dropped, a copy of a creature is
        # an artifact creature that attacks, blocks and dies to a wrath -- a
        # different card from the printed one.
        retyped = spec["set_types"]
        if not isinstance(retyped, list) or not retyped:
            raise DslError(f"{where}.set_types: must be a non-empty list")
        for t in retyped:
            if t not in KNOWN_TYPES:
                raise DslError(f"{where}.set_types: unknown card type {t!r}")
        if "add_types" in spec:
            # One printed clause says either "in addition to its other types"
            # or not; both keys at once is a type line nobody prints.
            raise DslError(
                f"{where}: 'set_types' replaces the card types and 'add_types' adds to "
                f"them -- write the whole type line in 'set_types'"
            )
    if "remove_supertypes" in spec:
        # "…and it isn't legendary" (Spark Double). Dropped, the copy of a
        # legendary permanent is binned by the legend rule beside its original.
        removed = spec["remove_supertypes"]
        if not isinstance(removed, list) or not removed:
            raise DslError(f"{where}.remove_supertypes: must be a non-empty list")
        for s in removed:
            if s not in KNOWN_SUPERTYPES:
                raise DslError(f"{where}.remove_supertypes: unknown supertype {s!r}")
    if "add_supertypes" in spec:
        # "…and she's a legendary Trill in addition to her other types" (Ezri
        # Dax, Newly Joined). Dropped, the copy of a nonlegendary creature is
        # no legend: the legend rule and every legendary count miss it.
        added = spec["add_supertypes"]
        if not isinstance(added, list) or not added:
            raise DslError(f"{where}.add_supertypes: must be a non-empty list")
        for s in added:
            if s not in KNOWN_SUPERTYPES:
                raise DslError(f"{where}.add_supertypes: unknown supertype {s!r}")
        if both := set(added) & set(spec.get("remove_supertypes") or ()):
            raise DslError(
                f"{where}: {sorted(both)} both added and removed -- a clause "
                f"says one or the other"
            )
    if "add_abilities" in spec:
        # "…and it has "{T}: Add {U}."" (Machine God's Effigy). Positions in
        # this card's `grantable_abilities`; the range is checked against the
        # card by `_check_grant_targets`, since this sees the exception alone.
        positions = spec["add_abilities"]
        if (
            not isinstance(positions, list)
            or not positions
            or not all(isinstance(i, int) and not isinstance(i, bool) for i in positions)
        ):
            raise DslError(
                f"{where}.add_abilities: needs a non-empty list of positions in "
                f"the card's 'grantable_abilities'"
            )
        if len(set(positions)) != len(positions):
            raise DslError(f"{where}.add_abilities: names one ability twice")
    if "name" in spec:
        # "…except his name is Chameleon, Master of Disguise."
        name = spec["name"]
        if not isinstance(name, str) or not name.strip():
            raise DslError(f"{where}.name: must be a non-empty string")
    if "enters_with" in spec:
        # "…except it enters with an additional +1/+1 counter on it if it's a
        # creature" (Spark Double). Each entry is a `self_enters_with_counters`
        # replacement's own three fields, judged once the copy is applied.
        entries = spec["enters_with"]
        if not isinstance(entries, list) or not entries:
            raise DslError(f"{where}.enters_with: must be a non-empty list")
        for j, entry in enumerate(entries):
            at = f"{where}.enters_with[{j}]"
            if not isinstance(entry, Mapping) or "counter" not in entry:
                raise DslError(f"{at}: needs a 'counter'")
            extra = set(entry) - {"counter", "amount", "condition"}
            if extra:
                raise DslError(
                    f"{at}: unsupported keys {sorted(extra)} "
                    f"(known: amount, condition, counter)"
                )
            _check_counter_kind(entry["counter"], f"{at}.counter")
            validate_value(entry.get("amount", 1), f"{at}.amount")
            if entry.get("condition") is not None:
                validate_condition(entry["condition"], f"{at}.condition")


def _implied_replacements(model: CardModel) -> tuple[dict[str, Any], ...]:
    """A card's replacements, plus the ones the rules put on it.

    Three cards in the game arrive with counters nobody wrote a replacement for,
    and all three are the same shape: a number printed on the card that the
    *rules* turn into counters as the permanent enters.

    Loyalty **is** counters (306.5b), so a planeswalker's starting loyalty is an
    enters-with-counters replacement and nothing new runs when one arrives.
    Everything the engine already does with counters -- proliferate, the client's
    badge, `counters_on` -- reads loyalty for free because there is nothing else
    to read.

    A battle's **defense** is 310.3/310.4, the same sentence with a different
    number and a different counter kind, and it is a replacement for the extra
    reason that the zero-defense state-based action (704.5x) would otherwise
    defeat the battle the instant it resolved.

    A Saga is 714.2b: "as a Saga enters, its controller puts a lore counter on
    it". A **replacement** and not a `self_enters` trigger, and that distinction
    is the first of the four the gap record for Oath of Eorl asked for. Written
    as a trigger the counter lands after the Saga is already on the battlefield
    and after every other enters trigger has looked at a Saga with no counters on
    it -- so chapter I would be a round of priority late, an opponent could
    respond to the Saga before it had started, and anything counting lore
    counters on arrival would read zero.

    Both are written here rather than asked of the card's author for the same
    reason: a planeswalker that entered with no loyalty is binned by the
    zero-loyalty state-based action the instant it resolves, and a Saga that
    entered with no lore counter would simply never start.
    """
    out = [r.model_dump() for r in model.replacements]
    if model.loyalty is not None:
        out.append(
            {
                "event": "self_enters_with_counters",
                "counter": "loyalty",
                "amount": model.loyalty,
                "modify": {},
                "condition": None,
            }
        )
    if model.defense is not None:
        out.append(
            {
                "event": "self_enters_with_counters",
                "counter": BATTLE_DEFENSE,
                "amount": model.defense,
                "modify": {},
                "condition": None,
            }
        )
    if any(a.kind == "chapter" for a in model.abilities):
        out.append(
            {
                "event": "self_enters_with_counters",
                "counter": LORE,
                "amount": 1,
                "modify": {},
                "condition": None,
            }
        )
    if model.impending is not None:
        # Impending (702.176a): "if you chose to pay this permanent's impending
        # cost, it enters with N time counters on it". A replacement for the
        # Saga's reason -- the Overlord is never seen on the battlefield without
        # its counters, so it is never seen as a creature -- and gated on the
        # cast stamp, so the printed cast and a reanimation enter with none.
        out.append(
            {
                "event": "self_enters_with_counters",
                "counter": TIME_COUNTER,
                "amount": int(model.impending["counters"]),
                "modify": {},
                "condition": {"impending": True},
            }
        )
    if model.vanishing is not None:
        # Vanishing's first ability (702.63a), "this permanent enters with N
        # time counters on it": a replacement, so the permanent is never seen
        # on the battlefield without them. Unconditioned -- however it enters.
        out.append(
            {
                "event": "self_enters_with_counters",
                "counter": TIME_COUNTER,
                "amount": int(model.vanishing),
                "modify": {},
                "condition": None,
            }
        )
    return tuple(out)


def _same_symbols(a: ManaCost, b: ManaCost) -> bool:
    """Whether two mana costs ask for the same symbols, in whatever order printed.

    The loader's "one cast offered twice" test for an alternative cost. Mana
    value is the wrong question: {3}{U} and {2}{U}{U} share it, and a player
    with one Island can pay the first and not the second.
    """
    return (
        a.generic == b.generic
        and a.colored == b.colored
        and a.x_count == b.x_count
        and Counter(a.hybrid) == Counter(b.hybrid)
    )


def _compile_evoke(model: CardModel, where: str) -> tuple[ManaCost | None, Cost | None]:
    """A card's ``evoke`` as ``(mana, the rest of the node)``.

    A mana string is the mana alone. A full cost node -- the pitch elementals'
    "Evoke--Exile a green card from your hand" -- splits the way
    ``alternative_cost`` and flashback do: the mana replaces the printed cost,
    an empty `ManaCost` when the node has none, and everything else is a
    payment made after it (601.2g), ``None`` when there is nothing else.

    The refusals are ``alternative_cost``'s, for its reasons: a key that
    charges the source permanent names something a spell in hand does not
    have, a discount is read off no evoke branch, and a node charging nothing
    is a free cast.
    """
    if model.evoke is None or model.evoke == "":
        return None, None
    if isinstance(model.evoke, str):
        return ManaCost.parse(model.evoke), None
    misplaced = {key for key in NOT_A_CAST_TIME_COST if getattr(model.evoke, key, None)}
    if misplaced:
        raise DslError(
            f"{where}.evoke: {sorted(misplaced)} charge the source permanent, and "
            f"the source of a cast-time cost is the spell itself -- the line would "
            f"load and never be castable"
        )
    if model.evoke.mana_reduction is not None:
        raise DslError(
            f"{where}.evoke: 'mana_reduction' is the graveyard cost's rider; nothing "
            f"prices the evoke line through `variant_reduction`, so it would load "
            f"and be ignored"
        )
    cost = _compile_cost(model.evoke, f"{where}.evoke")
    if cost.charges_nothing():
        if not cost.mana.text:
            raise DslError(f"{where}.evoke: needs 'mana' or a non-mana payment")
        return cost.mana, None
    return cost.mana, cost.without_mana()


def _compile_impending(
    model: CardModel, mana_cost: ManaCost, where: str
) -> tuple[ManaCost, int] | None:
    """A card's ``impending`` field as ``(cost, time counters)``, or ``None``.

    The refusals are the silent failures. A non-creature has no creature type
    for "isn't a creature" to take away, so it would load and only cost less;
    zero counters is the same card entering as a creature at once; a price equal
    to the printed one is one cast offered twice (evoke's invariant). And the
    `impending` condition is the rule's to read: a card without the field that
    asks it asks about a cost nothing could have paid.
    """
    if model.impending is None:
        if _mentions_condition(model, "impending"):
            raise DslError(f"{where}: reads the 'impending' condition but has no 'impending' cost")
        return None
    unknown = set(model.impending) - {"cost", "counters"}
    if unknown:
        raise DslError(f"{where}.impending: unsupported keys {sorted(unknown)}")
    counters = model.impending.get("counters")
    if isinstance(counters, bool) or not isinstance(counters, int) or counters < 1:
        raise DslError(
            f"{where}.impending: 'counters' must be a whole number of at least 1 -- "
            f"with none the permanent enters a creature and the keyword does nothing"
        )
    if not model.impending.get("cost"):
        raise DslError(f"{where}.impending: needs a 'cost' -- impending is a price")
    cost = ManaCost.parse(model.impending["cost"])
    if cost.x_count:
        raise DslError(f"{where}: an impending cost with X is not implemented")
    if CardType.CREATURE.value not in model.types:
        raise DslError(
            f"{where}: 'impending' is only on creature cards (702.176a) -- 'it isn't "
            f"a creature' has nothing to take away from this one"
        )
    if cost.mana_value() == mana_cost.mana_value():
        raise DslError(
            f"{where}: impending {model.impending['cost']!r} costs the same as the printed "
            f"cost -- the same cast offered twice, and nobody would take the second"
        )
    return cost, counters


def _impending_tick(index: int, where: str) -> Ability:
    """Impending's fourth ability (702.176a), which no card prints as a line.

    "At the beginning of your end step, if this permanent's impending cost was
    paid and it has a time counter on it, remove a time counter from it." A real
    triggered ability rather than a turn-based tick like suspend's, because the
    keyword *is* these abilities on the permanent: it uses the stack, the
    intervening-if is asked as it triggers and again as it resolves, and a
    permanent that has lost its abilities stops counting down.

    Its ``text`` is the rule's sentence and no printed line's, so it claims
    nothing at gate 3; the printed "Impending N—cost" line is the field's to
    claim (`verify._covered`).
    """
    return _compile_ability(
        AbilityModel.model_validate(
            {
                "kind": "triggered",
                "text": (
                    "At the beginning of your end step, if this permanent's impending "
                    "cost was paid and it has a time counter on it, remove a time "
                    "counter from it."
                ),
                "trigger": {
                    "event": "end_step",
                    "controller": "you",
                    "condition": {
                        "all": [
                            {"impending": True},
                            {
                                "cmp": ">=",
                                "left": {
                                    "counters_on": {
                                        "counter": TIME_COUNTER,
                                        "objects": {"self_only": True},
                                    }
                                },
                                "right": {"const": 1},
                            },
                        ]
                    },
                },
                "effects": [
                    {
                        "op": "remove_counters",
                        "counter": TIME_COUNTER,
                        "amount": {"const": 1},
                        "objects": {"self_only": True},
                    }
                ],
            }
        ),
        index,
        where,
    )


def _compile_vanishing(model: CardModel, where: str) -> int:
    """A card's ``vanishing`` N, or 0 for a card without it.

    The refusals are the silent failures. Zero or fewer counters is a permanent
    that never counts down and is never sacrificed -- vanishing without its
    point; a non-whole number has no count of counters to mean; and an instant
    or sorcery never enters the battlefield, so its three abilities would load
    and do nothing.
    """
    n = model.vanishing
    if n is None:
        return 0
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise DslError(
            f"{where}: 'vanishing' is N, the time counters it enters with -- a whole "
            f"number of at least 1, got {n!r}"
        )
    if not set(model.types) - {CardType.INSTANT.value, CardType.SORCERY.value}:
        raise DslError(
            f"{where}: 'vanishing' is only on permanent cards (702.63a) -- an "
            f"instant or sorcery never enters with its counters"
        )
    return n


def _compile_companion(model: CardModel, where: str) -> str | None:
    """A card's ``companion`` condition, or None for a card without it.

    The text is what gate 3 compares the printed line against, so the
    refusals are the ways it could be written and never match: the keyword
    or the dash written into it, the reminder text (that is the rule's, not
    the card's), or nothing at all.
    """
    text = model.companion
    if text is None:
        return None
    if not isinstance(text, str) or not text.strip():
        raise DslError(
            f"{where}: 'companion' is the printed deckbuilding condition after "
            f"\"Companion —\", got {text!r}"
        )
    if "\n" in text or "(" in text or ")" in text:
        raise DslError(
            f"{where}: 'companion' is the condition alone, on one line -- the "
            f"reminder text in parentheses is the rule's, not the card's"
        )
    head = text.lstrip()
    if head.casefold().startswith("companion") or head.startswith(("—", "-")):
        raise DslError(
            f"{where}: 'companion' is the condition after \"Companion —\", "
            f"without the keyword or the dash"
        )
    return " ".join(text.split())


def _vanishing_abilities(index: int, where: str) -> tuple[Ability, Ability]:
    """Vanishing's second and third abilities (702.63a), which no card prints as lines.

    "At the beginning of your upkeep, if there is a time counter on this
    permanent, remove a time counter from it" and "When the last time counter
    is removed from this permanent, sacrifice it." Real triggered abilities,
    impending's tick's reason: the keyword *is* these abilities on the
    permanent, so they use the stack and are lost with its other abilities.
    The sacrifice is a trigger of its own (`last_counter_removed`) rather than
    an `if` inside the tick, so the last counter removed by anything -- a cost,
    another card's effect -- sacrifices it too, and a permanent that never had
    a counter is never sacrificed.

    Their ``text`` is the rule's sentences and no printed line's, so they claim
    nothing at gate 3; the printed "Vanishing N" line is the field's to claim
    (`verify._covered`).
    """
    tick = _compile_ability(
        AbilityModel.model_validate(
            {
                "kind": "triggered",
                "text": (
                    "At the beginning of your upkeep, if there is a time counter on "
                    "this permanent, remove a time counter from it."
                ),
                "trigger": {
                    "event": "upkeep",
                    "controller": "you",
                    "condition": {
                        "cmp": ">=",
                        "left": {
                            "counters_on": {
                                "counter": TIME_COUNTER,
                                "objects": {"self_only": True},
                            }
                        },
                        "right": {"const": 1},
                    },
                },
                "effects": [
                    {
                        "op": "remove_counters",
                        "counter": TIME_COUNTER,
                        "amount": {"const": 1},
                        "objects": {"self_only": True},
                    }
                ],
            }
        ),
        index,
        where,
    )
    sacrifice = _compile_ability(
        AbilityModel.model_validate(
            {
                "kind": "triggered",
                "text": (
                    "When the last time counter is removed from this permanent, "
                    "sacrifice it."
                ),
                "trigger": {
                    "event": "last_counter_removed",
                    "source": "self",
                    "counter": TIME_COUNTER,
                },
                "effects": [{"op": "sacrifice", "objects": {"self_only": True}}],
            }
        ),
        index + 1,
        where,
    )
    return tick, sacrifice


def _final_chapter(model: CardModel, abilities: tuple[Ability, ...], where: str) -> int | None:
    """A Saga's final chapter number (714.4), or ``None`` for a card that is not one.

    Derived from the chapters the card prints unless the author names it, and the
    override is the whole reason the field exists: 704.5s sacrifices a Saga once
    its lore counters *reach* this number, so a Saga whose last chapter the DSL
    could not say would, derived, be sacrificed one chapter early -- quietly a
    better card than the printed one. Named, it sits out its final chapter doing
    nothing, which is the printed card minus a line and is visible.

    The two refusals here are both the "looks implemented, does nothing" shape
    the authoring gates exist to catch, so each fails at load time:

    - a chapter ability on a card with no ``Saga`` subtype. Nothing would ever
      put a lore counter on it, so every chapter would be dead text.
    - a declared ``final_chapter`` below the highest chapter written. The Saga
      would be sacrificed before its last chapter could ever trigger.

    **A ``Saga`` subtype with no chapters is allowed**, and that is not an
    oversight. It is what an inert proxy of a Saga is -- `data/generated/` prints
    the real name, cost, colours and type line with the rules text doing nothing,
    and seven Sagas in the catalog are proxied that way -- so refusing it would
    make those cards unrepresentable rather than unimplemented. Such a card gets
    ``final_chapter is None``, which is what every rule in :mod:`engine.sagas`
    tests: it is given no lore counter, advances nothing and is never sacrificed,
    exactly like the inert enchantment it is. 704.5s agrees, since it asks for "a
    Saga permanent **with one or more chapter abilities**".

    An *authored* Saga cannot slip through the same hole, because its printed
    chapter lines would be unclaimed and the residual gate rejects the card.
    """
    chapters = sorted(a.chapter for a in abilities if a.chapter is not None)

    if chapters and SAGA not in model.subtypes:
        raise DslError(
            f"{where}: chapter abilities need the {SAGA!r} subtype -- "
            f"only a Saga is given a lore counter, so these would never trigger"
        )
    if not chapters:
        return model.final_chapter

    if chapters[0] < 1:
        raise DslError(f"{where}: chapter numbers start at 1, not {chapters[0]}")

    declared = model.final_chapter
    if declared is None:
        return chapters[-1]
    if declared < chapters[-1]:
        raise DslError(
            f"{where}: 'final_chapter' is {declared} but the card prints chapter "
            f"{chapters[-1]}, which could never trigger before the Saga is sacrificed"
        )
    return declared


#: Binding names the engine itself writes onto a spell's stack item, which an
#: ``as_cast`` value would overwrite or be overwritten by.
_AS_CAST_RESERVED = frozenset({CONVOKED_BINDING, "distribution", "warped"})


def _reads_binding(tree: Any, name: str) -> bool:
    """Does anything in an effect tree read ``{"binding": name}``?"""
    if isinstance(tree, Mapping):
        if tree.get("binding") == name:
            return True
        return any(_reads_binding(v, name) for v in tree.values())
    if isinstance(tree, (list, tuple)):
        return any(_reads_binding(v, name) for v in tree)
    return False


def _mentions_target(tree: Any) -> bool:
    if isinstance(tree, Mapping):
        return "target" in tree or any(_mentions_target(v) for v in tree.values())
    if isinstance(tree, (list, tuple)):
        return any(_mentions_target(v) for v in tree)
    return False


def _check_as_cast(model: CardModel, where: str) -> None:
    """``as_cast`` values: well-formed, read, and askable as the spell is cast.

    Each is evaluated by `stack.push_spell` with no targets in reach (the
    spell's targets are split into their specs only at resolution), so a value
    naming a ``target`` is refused rather than reading 0. A name nothing in
    `spell_effects` reads is a typo or a dropped sentence, and a card with no
    `spell_effects` has nothing to read it with: a permanent's triggers never
    see its spell's stack item.
    """
    if not model.as_cast:
        return
    at = f"{where}.as_cast"
    if not model.spell_effects:
        raise DslError(
            f"{at}: a cast-time value is read back by the spell's own "
            f"spell_effects, and this card has none"
        )
    for name, expr in model.as_cast.items():
        if not name or name in _AS_CAST_RESERVED:
            raise DslError(
                f"{at}: {name!r} is not a usable binding name (reserved: "
                f"{sorted(_AS_CAST_RESERVED)})"
            )
        validate_value(expr, f"{at}.{name}")
        if isinstance(expr, (bool, int, str)):
            raise DslError(
                f"{at}.{name}: a constant is the same at cast and at resolution "
                f"-- write it where it is read"
            )
        if _mentions_target(expr):
            raise DslError(
                f"{at}.{name}: a cast-time value cannot read a target -- "
                f"targets are split into their specs only as the spell resolves"
            )
        if not _reads_binding(model.spell_effects, name):
            raise DslError(
                f"{at}.{name}: nothing in spell_effects reads "
                f"{{'binding': {name!r}}}"
            )


def _reads_granter(tree: Any) -> bool:
    """Does anything in this tree carry the ``granter`` selector key?"""
    if isinstance(tree, Mapping):
        return "granter" in tree or any(_reads_granter(v) for v in tree.values())
    if isinstance(tree, (list, tuple)):
        return any(_reads_granter(v) for v in tree)
    return False


def _check_granter_homes(model: CardModel, where: str) -> None:
    """``{"granter": true}`` only in the effects of a granted trigger or
    activated ability.

    The granter is `StackItem.granted_by`, which only an ability resolving
    out of some permanent's ``grantable_abilities`` has. Anywhere else the key
    loads and matches nothing: on a printed ability or a spell there is no
    granter; in a target spec, a trigger condition or a cost the ability is
    not resolving yet, so the context that knows the granter does not exist;
    a granted mana ability resolves at once off its activation (605.3a), and a
    granted static is not resolving at all. Each is a card whose "fight
    Grothama" silently fights nobody, so each is refused.
    """
    dump = model.model_dump(exclude_none=True)
    grantable = dump.pop("grantable_abilities", None) or []
    if _reads_granter(dump):
        raise DslError(
            f"{where}: 'granter' names the permanent that granted an ability, and "
            f"only the effects of one of this card's grantable_abilities have one"
        )
    for i, ability in enumerate(grantable):
        if ability.get("kind") in ("triggered", "activated") and not ability.get(
            "is_mana_ability"
        ):
            ability.pop("effects", None)
        if _reads_granter(ability):
            raise DslError(
                f"{where}.grantable_abilities[{i}]: 'granter' is read as the "
                f"ability resolves, so only the effects of a granted triggered or "
                f"non-mana activated ability may name it -- not its targets, "
                f"trigger, cost or a static"
            )


def _check_distribution_homes(model: CardModel, where: str) -> None:
    """``distribute_counters`` only where its division can be announced.

    601.2d/602.2b announce the division as a spell is cast or an ability is
    activated, over the targets just declared, and `game.Game._activate` is
    where this engine asks it -- so the op is accepted as a **top-level** effect
    of an **activated** ability, and refused on a spell, a trigger or nested in
    a branch, where there is no announcement to read and asking at resolution
    would let the division follow the responses (a strictly better card).

    Each target must get at least one counter, so a target spec whose
    ceiling is larger than the total could be declared in a way no division
    satisfies; that is refused too.
    """

    def refuse_in(tree: Any, at: str) -> None:
        for spec in _walk_effect_specs(tree):
            if spec.get("op") == "distribute_counters":
                raise DslError(
                    f"{at}: distribute_counters is only supported as a top-level "
                    f"effect of an activated ability, where its division is "
                    f"announced on activation (602.2b)"
                )

    refuse_in(model.spell_effects, f"{where}.spell_effects")
    for i, ability in enumerate(model.abilities):
        at = f"{where}.abilities[{i}]"
        if ability.kind != "activated":
            refuse_in(ability.effects, at)
            continue
        for effect in ability.effects:
            if not isinstance(effect, Mapping):
                continue
            refuse_in(
                [e for key in ("then", "else", "effects") for e in effect.get(key) or ()]
                + [
                    e
                    for mode in effect.get("modes") or ()
                    if isinstance(mode, Mapping)
                    for e in mode.get("effects") or ()
                ],
                at,
            )
            if effect.get("op") != "distribute_counters":
                continue
            target_id = (effect.get("objects") or {}).get("target")
            amount = effect.get("amount")
            if isinstance(amount, Mapping):
                amount = amount.get("const")
            if not isinstance(amount, int):
                continue  # `_validate_effect` refuses a computed amount
            for target in ability.targets:
                if target.id != target_id:
                    continue
                if not isinstance(target.count, int) or target.count > amount:
                    raise DslError(
                        f"{at}: distribute_counters divides {amount} counters, so its "
                        f"target {target_id!r} may name at most {amount} objects "
                        f"(601.2d: each gets at least one); got count {target.count!r}"
                    )
                break
            else:
                raise DslError(
                    f"{at}: distribute_counters names target {target_id!r}, which this "
                    f"ability does not declare"
                )


def _check_division_homes(model: CardModel, where: str) -> None:
    """``damage`` with ``divided`` only where its division can be announced.

    601.2d announces the division as the spell is cast, over the targets just
    declared, and `game.Game._cast` is where this engine asks it; 603.3d applies
    the same announcement to a triggered ability as it is put on the stack,
    which `stack.push_triggered_ability` asks. So divided damage is accepted as
    a **top-level** effect of a **spell** or of a **triggered ability**, and
    refused on an activated or static ability or nested in a branch, where
    there is no announcement to read and dividing at resolution would let the
    split follow the responses.

    The spec it names must be one the spell or ability declares, and must
    target objects: the division is asked one object at a time. Each target is
    dealt at least one, so a fixed target count larger than a printed amount
    could be declared in a way no division satisfies; "any number" is capped by
    the amount where the targets are chosen (`engine.division`).
    """

    def divided(effect: Any) -> bool:
        return (
            isinstance(effect, Mapping)
            and effect.get("op") == "damage"
            and "divided" in effect
        )

    def refuse_in(tree: Any, at: str) -> None:
        for spec in _walk_effect_specs(tree):
            if divided(spec):
                raise DslError(
                    f"{at}: divided damage is only supported as a top-level effect of "
                    f"a spell or a triggered ability, where its division is announced "
                    f"as it is cast or put on the stack (601.2d, 603.3d)"
                )

    def check_top_level(effects: Any, targets: Any, at: str, *, trigger: bool) -> None:
        whose = "ability" if trigger else "spell"
        for effect in effects:
            if not isinstance(effect, Mapping):
                continue
            refuse_in(
                [e for key in ("then", "else", "effects") for e in effect.get(key) or ()]
                + [
                    e
                    for mode in effect.get("modes") or ()
                    if isinstance(mode, Mapping)
                    for e in mode.get("effects") or ()
                ],
                at,
            )
            if not divided(effect):
                continue
            target_id = effect["divided"]
            target = next((t for t in targets if t.id == target_id), None)
            if target is None:
                raise DslError(
                    f"{at}: divided damage names target {target_id!r}, which this {whose} "
                    f"does not declare"
                )
            if target.kind != "permanent":
                raise DslError(
                    f"{at}: divided damage is divided among permanents; target "
                    f"{target_id!r} is {target.kind!r}"
                )
            amount = effect.get("amount")
            if trigger and _reads_announced_x(amount):
                # A trigger's X is whatever its event bound, and no printed
                # divided trigger reads one: refused rather than guessed at.
                raise DslError(
                    f"{at}: a triggered ability's divided amount may not read an "
                    f"announced X"
                )
            life_x = model.additional_cost is not None and model.additional_cost.pay_life_x
            if not trigger and _reads_announced_x(amount) and not life_x:
                # A mana {X} is announced after the "any number" targets on this
                # engine's cast line -- its ceiling reads cost reductions that read
                # the targets -- so a division of it could be asked over more
                # targets than X: refused rather than half-honoured. The X of a
                # `pay_life_x` additional cost is announced before the targets
                # (601.2b, then 601.2c) and caps them, so Fire Covenant loads.
                raise DslError(
                    f"{at}: a divided amount may read the announced X only when an "
                    f"additional 'pay_life_x' cost announces it -- a mana {{X}} is "
                    f"announced after the targets are declared"
                )
            if isinstance(amount, Mapping) and set(amount) == {"const"}:
                amount = amount["const"]
            if isinstance(amount, int) and isinstance(target.count, int) and target.count > amount:
                raise DslError(
                    f"{at}: divided damage deals {amount}, so its target {target_id!r} may "
                    f"name at most {amount} objects (601.2d: each is dealt at least one); "
                    f"got count {target.count!r}"
                )

    for i, ability in enumerate(model.abilities):
        at = f"{where}.abilities[{i}]"
        if ability.kind == "triggered":
            check_top_level(ability.effects, ability.targets, at, trigger=True)
        else:
            refuse_in(ability.effects, at)
    check_top_level(model.spell_effects, model.targets, f"{where}.spell_effects", trigger=False)


def _compile_cast_window(model: CardModel) -> CastWindow | None:
    """ "Cast this spell only during …" -- the card's `cast_only_during`.

    Every refusal here is a card that would otherwise load as a strictly better
    one: a misspelled step or phase would match nothing and read as no window
    at all, and a window naming nothing restricts nothing. ``steps`` and
    ``phase`` are refused together because one of them would be ignored. A
    land is played, never cast, so the window on one would never be asked.
    """
    window = model.cast_only_during
    if window is None:
        return None
    where = f"{model.id}.cast_only_during"
    if "Land" in model.types:
        raise DslError(f"{where}: a land is played, not cast, so a casting window never applies")
    if window.steps is not None and window.phase is not None:
        raise DslError(f"{where}: takes 'steps' or 'phase', not both")
    steps: frozenset[Step] | None = None
    if window.steps is not None:
        if not window.steps:
            raise DslError(f"{where}.steps: names no step; leave it out for any step")
        names = {s.name.lower(): s for s in Step}
        for name in window.steps:
            if name not in names:
                raise DslError(f"{where}.steps: unknown step {name!r} (one of {sorted(names)})")
        steps = frozenset(names[name] for name in window.steps)
    elif window.phase is not None:
        phases = {p.value: p for p in Phase}
        if window.phase not in phases:
            raise DslError(f"{where}.phase: unknown phase {window.phase!r} (one of {sorted(phases)})")
        steps = frozenset(s for s, p in STEP_PHASE.items() if p is phases[window.phase])
    if window.turn is None and steps is None:
        raise DslError(f"{where}: names neither a turn nor a step or phase, so it restricts nothing")
    return CastWindow(turn=window.turn, steps=steps)


def _compile_flash_cost(model: CardModel, where: str) -> Cost | None:
    """The price of the card's own flash permission, or ``None``.

    Every refusal is a card that would load and play differently from the
    printed one: a cost that is never owed (the card may already be cast at
    instant speed), a cost nobody can pay (a spell in hand has no {T}), or a
    permission that costs nothing (`as_though_flash` under another name).
    """
    spec = model.flash_cost
    if spec is None:
        return None
    if model.as_though_flash:
        raise DslError(
            f"{where}: 'as_though_flash' is the free permission and 'flash_cost' "
            f"its priced twin -- with both, the price is never owed"
        )
    if CardType.INSTANT.value in model.types or Keyword.FLASH.value in model.keywords:
        raise DslError(
            f"{where}.flash_cost: an instant or a card with flash is castable at "
            f"instant speed already, so this price would never be owed"
        )
    if CardType.LAND.value in model.types:
        raise DslError(f"{where}.flash_cost: a land is played, not cast")
    if spec.mana_reduction or spec.x_value or spec.tap or spec.untap or spec.exert:
        # Nothing prices a reduction or an X here, and a spell being cast has
        # no {T}, {Q} or exert to pay: each would load and be ignored.
        raise DslError(
            f"{where}.flash_cost: 'mana_reduction', 'x_value', 'tap', 'untap' and "
            f"'exert' mean nothing on the price of casting a spell"
        )
    cost = _compile_cost(spec, f"{where}.flash_cost")
    if cost.mana.x_count or cost.takes_x or cost.pay_life_x:
        # The spell's own X is announced at 601.2b; a second one on this price
        # would have nobody to announce it.
        raise DslError(f"{where}.flash_cost: must be a fixed cost, with no X")
    if cost.charges_nothing() and cost.mana.mana_value() == 0:
        raise DslError(
            f"{where}.flash_cost: charges nothing -- a free permission is "
            f"'as_though_flash': true"
        )
    return cost


def _compile_flash_if_targets(model: CardModel, where: str) -> dict[str, Any] | None:
    """The filter the card's own conditional flash permission asks of its
    targets, or ``None``.

    "You may cast this spell as though it had flash if it targets a commander"
    (Timely Ward). Every refusal is a card that would load and play differently
    from the printed one: a permission that is never needed (the card may
    already be cast at instant speed), one beside a second card-level flash
    permission that would always answer first, or one with no targets to read.
    """
    filt = model.flash_if_targets
    if filt is None:
        return None
    field = f"{where}.flash_if_targets"
    if model.as_though_flash or model.flash_cost is not None:
        raise DslError(
            f"{field}: not beside 'as_though_flash' or 'flash_cost' -- the card's "
            f"own flash permission is one of the three"
        )
    if CardType.INSTANT.value in model.types or Keyword.FLASH.value in model.keywords:
        raise DslError(
            f"{field}: an instant or a card with flash is castable at instant "
            f"speed already, so this condition would never be asked"
        )
    if CardType.LAND.value in model.types:
        raise DslError(f"{field}: a land is played, not cast")
    if not model.targets:
        # The condition is read against the targets the cast chose (601.2c); a
        # card with none would load and never once be castable at instant speed.
        raise DslError(f"{field}: the card declares no targets for the condition to read")
    if model.strive is not None:
        # `casting._priced_tuples` re-enumerates a strive card's targets per
        # count rather than pricing the tuples it is handed, so the condition's
        # filtering would be undone on every line.
        raise DslError(
            f"{field}: not beside strive, which is priced per target count "
            f"rather than per tuple"
        )
    _validate_reduction_targeting(filt, field)
    return dict(filt)


def _mentions_key(value: Any, key: str) -> bool:
    if isinstance(value, Mapping):
        return key in value or any(_mentions_key(v, key) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_mentions_key(v, key) for v in value)
    return False


def _check_exile_notes(abilities: tuple[Ability, ...], where: str) -> None:
    """A `greatest_noted_exile_mana_value` reads the notes of this card's own
    `note_exiled_mana_value` static. Without one nothing is ever noted for it,
    and the size would load clean and read 0 for ever."""
    reads = any(
        ability.is_static and ability.static and _mentions_key(ability.static, "greatest_noted_exile_mana_value")
        for ability in abilities
    )
    notes = any(
        ability.is_static and ability.static and ability.static.get("effect") == "note_exiled_mana_value"
        for ability in abilities
    )
    if reads and not notes:
        raise DslError(
            f"{where}: greatest_noted_exile_mana_value reads the numbers this card's "
            f"own 'note_exiled_mana_value' static notes, and the card has none"
        )


def compile_card(model: CardModel, *, source: str = "") -> CardDef:
    where = f"{source}:{model.id}" if source else model.id

    for t in model.types:
        if t == "Tribal":
            # Kindred's old name (308). One spelling in the DSL, so a filter
            # reading `types: ["Kindred"]` cannot miss a card written the old way.
            raise DslError(f"{where}: 'Tribal' is written 'Kindred' (rule 308)")
        if t not in KNOWN_TYPES:
            raise DslError(f"{where}: unknown card type {t!r}")
    if CardType.KINDRED.value in model.types and len(set(model.types)) == 1:
        # 308.1: every Kindred card has another card type, and is cast and
        # resolves as that type. Alone it would be neither a permanent spell
        # nor an instant or sorcery, and `is_permanent` would guess.
        raise DslError(
            f"{where}: a Kindred card has another card type as well (308.1), "
            f"got only {list(model.types)!r}"
        )
    for s in model.supertypes:
        if s not in KNOWN_SUPERTYPES:
            raise DslError(f"{where}: unknown supertype {s!r}")
    for k in model.keywords:
        if k not in KNOWN_KEYWORDS:
            raise DslError(
                f"{where}: unknown keyword {k!r} (implemented: {sorted(KNOWN_KEYWORDS)})"
            )

    mana_cost = ManaCost.parse(model.mana_cost)
    kicker = ManaCost.parse(model.kicker) if model.kicker else None
    # "Kicker {X}" (Thieving Skydiver) is announced with the rest of the cast
    # (601.2b): `ManaCost.plus` folds its X into the kicked line's price,
    # `game._cast` asks it, and the permanent keeps it as `cast_x` for its
    # enters trigger. Its mana value is 0 and it still costs X.
    if kicker is not None and kicker.mana_value() == 0 and not kicker.x_count:
        raise DslError(f"{where}: kicker {model.kicker!r} costs nothing")
    if model.x_minimum:
        # "X can't be 0." A floor on an X the caster announces, so it needs an
        # X to announce -- in the mana cost or the kicker -- or it loads and
        # bounds nothing.
        if model.x_minimum < 0:
            raise DslError(f"{where}: 'x_minimum' cannot be negative (got {model.x_minimum})")
        if not mana_cost.x_count and not (kicker is not None and kicker.x_count):
            raise DslError(
                f"{where}: 'x_minimum' bounds the X announced as the spell is cast, "
                f"and neither its mana cost nor its kicker has an '{{X}}'"
            )

    if CardType.CREATURE.value in model.types and (model.power is None or model.toughness is None):
        raise DslError(f"{where}: creatures need power and toughness")
    if model.variable_pt and not (
        model.is_token
        and (CardType.CREATURE.value in model.types or "Vehicle" in model.subtypes)
        and (model.power, model.toughness) == (0, 0)
    ):
        # The X/X token's size is the creating effect's, so its definition says
        # nothing about it: written 0/0, the base `create_token`'s ``power`` and
        # ``toughness`` replace. A Vehicle has a size without being a creature
        # (301.7) -- Pia Nalaar's X/X Nalaar Aetherjet. Anywhere else the flag
        # would mark a size that nothing ever sets.
        raise DslError(
            f"{where}: 'variable_pt' marks an X/X creature or Vehicle token, written 0/0"
        )

    # The same sentence for a battle (310.3), and refused rather than defaulted
    # for a sharper reason: a battle that enters with no defense counters is
    # defeated by 704.5x the instant it resolves, so the omission is not a
    # weaker card but a card that never reaches the battlefield -- and it would
    # do it silently. Loyalty is not guarded this way because a planeswalker
    # missing it is caught by the proxy tier before a card file is ever
    # written; a battle has no such tier yet.
    if CardType.BATTLE.value in model.types and model.defense is None:
        raise DslError(
            f"{where}: battles need 'defense' -- a battle entering with no defense "
            f"counters is defeated by the zero-defense state-based action (704.5x) "
            f"as it resolves"
        )
    if model.defense is not None and CardType.BATTLE.value not in model.types:
        raise DslError(
            f"{where}: 'defense' is a battle's characteristic (310.3); this card is "
            f"{'/'.join(model.types)}"
        )

    # How many modes a mode-owned target may point at, and `None` when there is
    # no single cast-time modal question -- the same test `CardDef` makes for
    # `cast_time_modes`, asked here because the loader has to refuse a `mode`
    # the engine would never get to ask about.
    cast_modes = (
        top_level_mode_spec(model.spell_effects)
        if count_mode_specs(model.spell_effects) == 1
        else None
    )
    mode_count = len(cast_modes.get("modes") or ()) if cast_modes else None
    all_targets = _compile_targets(
        model.targets,
        where,
        on_spell=True,
        mode_count=mode_count,
        # For the one computed count a spell may carry: "each of X targets"
        # needs an {X} to be sized by.
        mana_cost=model.mana_cost,
        # `count_if_kicked` and `selector_if_kicked` name a choice made at
        # 601.2b, so there has to be one.
        has_kicker=model.kicker is not None or model.multikicker is not None,
        # `gift_promised` names the 601.2b promise, so there has to be one.
        has_gift=model.gift is not None,
        # `cost_option` names a tier, chosen at 601.2b, so it has to exist.
        cost_options=len(model.additional_cost_options),
        # `spree_mode` names a spree mode, bought at 601.2b, so it has to exist.
        spree_modes=len(model.spree),
    )
    card_level = tuple(spec for spec in all_targets if spec.mode is None)
    _check_repeatable_modes(model, cast_modes, all_targets, where)
    # The two sides of the gift promise, when a spec names one. The unpromised
    # list is `targets`, so every cast line that cannot promise -- flashback, a
    # free cast, a copy's default -- reads the right specs without knowing gift
    # exists; only the promised lines ask for `gift_targets`.
    targets = tuple(spec for spec in card_level if spec.gift_promised is not True)
    gift_targets = (
        tuple(spec for spec in card_level if spec.gift_promised is not False)
        if any(spec.gift_promised is not None for spec in card_level)
        else None
    )
    # Each tier's list, when a spec names a tier (702.183): `targets` keeps
    # only the specs every tier shares, and a tiered card's cost is mandatory,
    # so every cast line reads its own tier's list through `targets_for`.
    cost_option_targets: dict[int, tuple[TargetSpec, ...]] = {}
    if any(spec.cost_option is not None for spec in targets):
        cost_option_targets = {
            n: tuple(spec for spec in targets if spec.cost_option in (None, n))
            for n in range(len(model.additional_cost_options))
        }
        targets = tuple(spec for spec in targets if spec.cost_option is None)
    # Each spree mode's own targets (702.172): `targets` keeps the shared
    # specs, which is what a cast that bought none of those modes declares,
    # and `spree_targets` the whole printed list for `targets_for` to filter
    # by the bought subset.
    spree_targets: tuple[TargetSpec, ...] = ()
    if any(spec.spree_mode is not None for spec in targets):
        if gift_targets is not None:
            raise DslError(
                f"{where}: a spree mode's target and a gift-gated target on one "
                f"card are two cast-time target lists -- no printing does it"
            )
        spree_targets = targets
        targets = tuple(spec for spec in targets if spec.spree_mode is None)
    mode_targets: dict[int, tuple[TargetSpec, ...]] = {}
    for spec in all_targets:
        if spec.mode is not None:
            mode_targets[spec.mode] = (*mode_targets.get(spec.mode, ()), spec)
    # Effects still name every spec, mode-owned or not: which bucket a target
    # lives in is about *when it is declared*, not about who may read it.
    target_kinds = {t.id: t.kind for t in all_targets}
    for i, effect in enumerate(model.spell_effects):
        _validate_effect(effect, f"{where}.spell_effects[{i}]", target_kinds)
    if uses_source_bound_duration(model.spell_effects):
        raise DslError(
            f"{where}.spell_effects: 'as_long_as_you_control_source' lasts while "
            f"you control the source, and a spell is not a permanent anyone "
            f"controls as it resolves (611.2b) -- it would do nothing"
        )
    if uses_source_bound_duration(model.spell_effects, "while_source_on_battlefield"):
        raise DslError(
            f"{where}.spell_effects: 'while_source_on_battlefield' lasts while the "
            f"source remains on the battlefield, and a spell is on the stack as it "
            f"resolves (611.2b) -- it would do nothing"
        )
    if reads_placed_kind(model.spell_effects):
        raise DslError(
            f"{where}.spell_effects: {{'binding': 'counter'}} is the kind a "
            f"counter_placed trigger's placement put, and a spell has no trigger "
            f"to read it from -- name the counter"
        )
    _check_distribution_homes(model, where)
    _check_division_homes(model, where)
    _check_as_cast(model, where)
    _check_granter_homes(model, where)

    for i, replacement in enumerate(model.replacements):
        if replacement.event == "self_enters_prepared" and model.prepared_face is None:
            # The state is a permission to cast one particular spell, so a
            # permanent that enters prepared with no spell to cast has entered
            # with nothing -- a printed line, a reminder paragraph, and no
            # difference to any game.
            raise DslError(
                f"{where}.replacements[{i}]: 'self_enters_prepared' needs a "
                f"'prepared_face' -- there is no spell to cast a copy of"
            )
        if replacement.event == "self_enters_as_copy":
            # The pool, which is the whole clause: "a copy of **any Equipment on
            # the battlefield**". Required, because a copy replacement with no
            # pool asks about nothing and the card enters as itself -- a line of
            # text it never performs, which is what this pass exists to refuse.
            if replacement.copying is None:
                raise DslError(
                    f"{where}.replacements[{i}]: 'self_enters_as_copy' needs "
                    f"'copying' -- the permanents this one may enter as a copy of"
                )
            validate_selector(
                replacement.copying, f"{where}.replacements[{i}].copying"
            )
            # With ``as_enters`` the copy is not offered on its own: the "you
            # may" is the effects', and "if you do, it enters as a copy of one
            # of **those** cards" is a pool they bound. Any other pool would
            # be a forced copy of something nobody chose to exile.
            if replacement.as_enters is not None and "binding" not in replacement.copying:
                raise DslError(
                    f"{where}.replacements[{i}].copying: an as-enters copy with "
                    f"'as_enters' copies what those effects bound -- name it "
                    f"with {{'binding': ...}}"
                )
            if replacement.except_ is not None:
                _check_enters_copy_except(
                    replacement.except_, f"{where}.replacements[{i}].except_"
                )
        else:
            for key in ("copying", "except_"):
                if getattr(replacement, key) is not None:
                    raise DslError(
                        f"{where}.replacements[{i}]: {key!r} is read only by "
                        f"'self_enters_as_copy', not by {replacement.event!r}"
                    )
            if replacement.duration != "permanent":
                raise DslError(
                    f"{where}.replacements[{i}]: 'duration' is read only by "
                    f"'self_enters_as_copy', not by {replacement.event!r}"
                )
        if replacement.event == "self_enters_replaced":
            # The price, which is the whole clause: "you may **discard a land
            # card** instead". Required, because this replacement's declined
            # branch sends the card to `instead_zone` -- so with no price to
            # pay the permanent could never enter, and the card would be a
            # four-mana way of putting itself in a graveyard.
            if replacement.instead_cost is None:
                raise DslError(
                    f"{where}.replacements[{i}]: 'self_enters_replaced' needs "
                    f"'instead_cost' -- with no price it could never enter"
                )
            # The keys, against the same `CostModel` an activated ability's cost
            # uses, so a typo is a load error rather than a price silently
            # dropped into a free arrival. `zones.offer_enters_replacement`
            # builds the real `Cost` with `Cost.from_spec` at game time.
            try:
                CostModel.model_validate(replacement.instead_cost)
            except Exception as exc:  # pydantic ValidationError
                raise DslError(f"{where}.replacements[{i}].instead_cost: {exc}") from exc
        elif replacement.instead_cost is not None:
            # `unless_cost`'s opposite number, and the two are one typo apart:
            # paying an `unless_cost` avoids a modification and the permanent
            # enters regardless, where paying this one is what buys the entry.
            # Read by the wrong event either key would be silently inert.
            raise DslError(
                f"{where}.replacements[{i}]: 'instead_cost' is read only by "
                f"'self_enters_replaced', not by {replacement.event!r}"
            )
        if replacement.as_enters is not None:
            # "As Sin enters, remove all counters from…" The effects are run by
            # `zones.offer_as_enters_effects` a moment before the arrival, and
            # only the counters this replacement puts on read what they bind --
            # on any other event they would run and change nothing about it.
            # The one other reader is an as-enters copy whose pool they bind:
            # "As The Mimeoplasm enters, you may exile two creature cards from
            # graveyards. If you do, it enters as a copy of one of those cards".
            if replacement.event not in ("self_enters_with_counters", "self_enters_as_copy"):
                raise DslError(
                    f"{where}.replacements[{i}]: 'as_enters' is read only by "
                    f"'self_enters_with_counters' and 'self_enters_as_copy', not "
                    f"by {replacement.event!r}"
                )
            if not replacement.as_enters:
                raise DslError(
                    f"{where}.replacements[{i}]: 'as_enters' is empty -- leave it out"
                )
            for j, effect in enumerate(replacement.as_enters):
                # No targets: the clause chooses as the permanent enters and is
                # never put on the stack, so there is nothing to target with.
                _validate_effect(effect, f"{where}.replacements[{i}].as_enters[{j}]", {})
        if replacement.counter is not None:
            # "…enters with a vigilance counter on it", "…enters with a shield
            # counter on it." Checked here for the reason the condition below
            # is: the kind is only looked at when a permanent actually enters,
            # so a near-miss spelling of a keyword or shield counter would
            # arrive as an inert tally mid-game rather than being refused at
            # load. Diamond City is the case that makes it matter most, because
            # a mis-spelled shield counter is *visible on the board* and the
            # land still dies to the removal it is printed to survive.
            _check_counter_kind(replacement.counter, f"{where}.replacements[{i}].counter")
        # How many, which may be a value expression -- "a +1/+1 counter on it
        # for each other Human you control". Checked for the same reason the
        # condition below is: `zones._enter_battlefield` only evaluates it when
        # a permanent actually enters, so an unknown value key would be a
        # mid-game crash rather than a card that refuses to load.
        validate_value(replacement.amount, f"{where}.replacements[{i}].amount")
        for kind, amount in ((replacement.modify or {}).get("counters") or {}).items():
            # The other spelling of the same clause: `modify: {"counters": {...}}`
            # keyed by kind. `zones._enter_battlefield` reads whichever is there,
            # and evaluates either as a value -- so both are checked as one.
            _check_counter_kind(kind, f"{where}.replacements[{i}].modify.counters")
            validate_value(amount, f"{where}.replacements[{i}].modify.counters.{kind}")
        if replacement.condition is None:
            continue
        # Without this the tree is only checked when a permanent actually
        # enters, which turns a typo in a land into a mid-game crash instead of
        # a card that refuses to load.
        validate_condition(replacement.condition, f"{where}.replacements[{i}].condition")

    impending = _compile_impending(model, mana_cost, where)
    vanishing = _compile_vanishing(model, where)
    companion = _compile_companion(model, where)
    abilities = tuple(_compile_ability(a, i, where) for i, a in enumerate(model.abilities))
    _check_threshold_order(abilities, where)
    if impending is not None:
        # The end-step tick, after every printed ability so their indices are
        # the printed order's and a threshold striation stays a suffix of the
        # printed lines -- see `_impending_tick`.
        abilities = (*abilities, _impending_tick(len(abilities), where))
    if vanishing:
        # The upkeep tick and the sacrifice, after the printed abilities for
        # the same reason -- see `_vanishing_abilities`.
        abilities = (*abilities, *_vanishing_abilities(len(abilities), where))
    grantable = tuple(
        _compile_ability(a, i, f"{where}.grantable")
        for i, a in enumerate(model.grantable_abilities)
    )
    if any(ability.threshold is not None for ability in grantable):
        # A granted ability sits after the recipient's printed ones and is
        # addressed through its granter's pool, so neither the suffix argument
        # in `_check_threshold_order` nor `abilities_of`'s filter covers it.
        raise DslError(f"{where}.grantable_abilities: a threshold is a printed striation")
    final_chapter = _final_chapter(model, abilities, where)
    _check_class_levels(model, abilities, where)
    _check_case(model, abilities, where)
    _check_reveal_first_draw(abilities, where)
    _check_reflexive_wiring(model, abilities, where)
    _check_exile_notes(abilities, where)

    for ability in grantable:
        if ability.solved or _is_to_solve_line(ability):
            # The Class refusal below, for a Case: "solved" is a designation of
            # the card that prints the line (719.3d), and the permanent a
            # granted ability sits on is never that Case.
            raise DslError(
                f"{where}.grantable[{ability.index}]: a Case's solved designation "
                f"belongs to the card that prints it, so a granted ability cannot "
                f"carry 'solved' or be a 'to_solve' line"
            )
        if ability.level is not None or ability.becomes_level is not None:
            # A level is a fact about the permanent that *prints* the line (716),
            # and a granted ability sits on some other permanent -- whose level
            # is 1 for ever unless it is a Class, and then it is that Class's
            # own ladder. Either way the line would mean something the granting
            # card never said.
            raise DslError(
                f"{where}.grantable[{ability.index}]: a Class level belongs to the "
                f"card that prints it, so a granted ability cannot carry 'level' "
                f"or be a 'level' line"
            )
        if ability.kind is AbilityKind.TRIGGERED:
            # Tested against `AbilityKind.TRIGGERED` rather than `is_triggered`,
            # which is True for a *chapter* as well (714.1b). A granted chapter
            # ability is not a thing any card prints and would be nonsense
            # anyway: its trigger is a comparison against the lore counters on
            # its own source, so granted to a creature it would wait for a number
            # nothing can ever reach.
            continue
        if ability.is_activated:
            # A granted **activated** ability, mana or not. Urza's Saga: "I —
            # This Saga gains "{T}: Add {C}."" and "II — This Saga gains "{2},
            # {T}: Create a … Construct …"".
            #
            # Offered, indexed and paid for because legality, the payment solver
            # and `game._activate` all read `characteristics.abilities_of`, which
            # appends a grant -- the static's and, since this line opened, the
            # one-shot op's -- to the printed list.
            #
            # This stopped at mana abilities for as long as 605.3a was the only
            # thing keeping a granted ability off `stack.ability_of`, which
            # resolved off the source's *printed* list: a granted ability that
            # used the stack reached it with an index into a list that did not
            # hold it, and resolved as some other ability of the permanent -- on
            # Urza's Saga, chapter II. `stack.push_activated_ability` now records
            # where a granted ability lives (granter, index into its
            # `grantable_abilities`) as it goes on the stack, the pair a granted
            # trigger already carried, so it resolves after the grant has gone
            # with its source (608.2).
            zones = tuple(ability.active_zones or ())
            if zones and zones not in ((Zone.BATTLEFIELD,), (Zone.GRAVEYARD,)):
                # A grant lives on a permanent or on a graveyard card, and
                # `abilities_of` derives one nowhere else. Granted cycling would
                # load clean and never be offered from the hand it is printed to
                # work in. A graveyard one (Ghost Ark's unearth) is held to the
                # grant that hands it over by `_check_grant_targets`.
                raise DslError(
                    f"{where}.grantable[{ability.index}]: a granted activated "
                    f"ability works on the battlefield only (or, granted onto a "
                    f"graveyard card, from the graveyard), not from "
                    f"{[z.value for z in zones]}"
                )
            continue
        if ability.is_static and ability.static:
            # A granted **static**. Inspiring Leader: "Commander creatures you
            # own have "Creature tokens you control get +2/+2."" -- and the
            # thing that makes it work is that a granted static needs no code of
            # its own. `abilities_of` appends it to the recipient's list and
            # `characteristics._battlefield_statics` walks that list, so the
            # copy arrives already sourced on the recipient: the quoted anthem's
            # "you" is the commander creature's controller, and two commander
            # creatures are two entries, so the tokens get +4/+4 without
            # anything counting them.
            #
            # The near miss -- a `buff` on the Background itself under an
            # `{"exists": {"is_commander": true}}` condition -- is a different
            # card three ways: it does not stack per commander creature, it
            # pumps the *Background controller's* tokens rather than each
            # granted commander's controller's, and it does not travel with a
            # commander that changes hands.
            effect = str(ability.static.get("effect"))
            if effect not in GRANTABLE_STATIC_EFFECTS:
                raise DslError(
                    f"{where}: {effect!r} is read off printed faces "
                    f"(`_ability_statics` or `_active_player_statics`), so a "
                    f"granted one would load clean and never apply; grantable "
                    f"statics are {sorted(GRANTABLE_STATIC_EFFECTS)}"
                )
            if ability.static.get(OFF_BATTLEFIELD):
                # The off-battlefield half is collected off printed faces
                # (`_off_battlefield_type_statics`), so a granted copy would
                # reach creatures and silently stop at the battlefield's edge.
                raise DslError(
                    f"{where}: an off_battlefield add_subtype is read off printed "
                    f"faces, so a granted one would never reach a card off the "
                    f"battlefield"
                )
            for key in ("affects", "blockers", "attackers"):
                _refuse_granted_chosen_qualities(
                    ability.static.get(key), f"{where}.grantable[{ability.index}].{key}"
                )
            # And the static's own `subtypes`, which is the *grant* side of an
            # `add_subtype` rather than a filter -- "this creature is the chosen
            # type in addition to its other types". The same word moved to the
            # same wrong permanent, so it is refused in the same place.
            _refuse_granted_chosen_qualities(
                ability.static, f"{where}.grantable[{ability.index}]"
            )
            continue
        # A chapter, which is all that is left: its trigger compares the lore
        # counters on its own source, so granted to anything else it would wait
        # for a number nothing reaches. Granting a keyword is what
        # `grant_keyword` is for; `docs/rules-coverage.md` records the rest.
        raise DslError(
            f"{where}: only triggered, activated and static abilities can be granted, "
            f"not {ability.kind.value}"
        )

    _check_grant_targets(model, abilities, grantable, where)
    emblems = _compile_emblems(model, where)
    _check_emblem_references(model, abilities, grantable, emblems, where)

    if model.cost_reduction is not None:
        _validate_cost_reduction(model.cost_reduction, f"{where}.cost_reduction", spell=True)
        if "targeting" in model.cost_reduction and not model.targets:
            # "…if it targets an attacking creature" on a card that declares no
            # target would be read against an empty tuple on every cast: a
            # discount that loads clean and never fires.
            raise DslError(
                f"{where}.cost_reduction.targeting: the card declares no targets "
                f"for the clause to read"
            )
        if "targeting" in model.cost_reduction and model.strive is not None:
            # `casting._priced_tuples` prices strive per target count, not per
            # tuple, so the discount would be read generously on every line.
            raise DslError(
                f"{where}.cost_reduction.targeting: not beside strive, which is "
                f"priced per target count rather than per tuple"
            )

    suspend = None
    if model.suspend is not None:
        unknown = set(model.suspend) - {"cost", "counters"}
        if unknown:
            raise DslError(f"{where}.suspend: unsupported keys {sorted(unknown)}")
        counters = int(model.suspend.get("counters", 0))
        if counters < 1:
            # Suspend 0 would resolve on the upkeep it was suspended, which is
            # not what any printed card says and would hide a typo.
            raise DslError(f"{where}.suspend: 'counters' must be at least 1")
        suspend = (ManaCost.parse(model.suspend.get("cost")), counters)

    # Kicker is two halves that only mean anything together: the extra cost, and
    # an `if` that reads it.  Half a kicker is the failure this pass exists to
    # catch -- a spell that charges more and does the same thing, or one whose
    # kicked clause can never fire, and nothing on the board would say so.
    # `buyback` reads it too, and not through an effect: the rider in
    # `_place_after_resolution` is what the extra mana buys, so a buyback card
    # has no `kicked` clause anywhere in its effects and is not half a kicker.
    # `count_if_kicked` is the third way to read the choice, and it reads it
    # without an `if` anywhere in the effects: The Eagles Are Coming!'s whole
    # kicked half is *how many targets it takes*. Counted here for `buyback`'s
    # reason -- the rider is what the extra mana buys -- or the card would be
    # refused as half a kicker while being the printed card.
    # `selector_if_kicked` reads it the same way: Tear Asunder's kicked half
    # is *what* its one target may be.
    targets_read_kicked = any(
        t.count_if_kicked is not None or t.selector_if_kicked is not None
        for t in model.targets
    )
    reads_kicked = _mentions_kicked(model) or model.buyback or targets_read_kicked
    if _mentions_kicked(model) and kicker is None:
        raise DslError(f"{where}: reads the 'kicked' condition but has no 'kicker' cost")
    if kicker is not None and not reads_kicked:
        raise DslError(f"{where}: has a 'kicker' cost that no effect reads via 'kicked'")

    # Gift is two halves the same way kicker is, and half of it fails just as
    # quietly -- more quietly, in fact, because a gift costs nothing, so a card
    # declaring one and reading it nowhere is not even more expensive than the
    # card it pretends to be. It is simply a cast line the player is offered
    # that does exactly what the other line does.
    #
    # Either spelling counts as reading it, because the two halves of the
    # printed mechanic are read by different vocabulary: "if the gift wasn't
    # promised" is the `{"gift_promised": …}` condition, and "**they** create a
    # tapped 1/1 blue Fish" is the `"gift_recipient"` player spec. Parting Gust
    # writes both; a card whose whole gift line is "gift a card (they draw a
    # card)" writes only the second, and refusing it would be refusing the
    # simplest printed shape the mechanic has.
    reads_gift = _mentions_gift(model)
    if reads_gift and model.gift is None:
        raise DslError(
            f"{where}: reads the gift ('gift_promised' or the 'gift_recipient' "
            f"player spec) but has no 'gift' declaration"
        )
    if model.gift is not None:
        if not model.gift.strip():
            # The string is what is promised, and the residual gate compares it
            # against the printed line -- so an empty one cannot claim anything
            # and would put "(gift  to Bob)" on the action.
            raise DslError(f"{where}: 'gift' must name what is promised, e.g. 'a tapped Fish'")
        if not reads_gift:
            raise DslError(
                f"{where}: has a 'gift' promise that nothing reads via "
                f"'gift_promised' or the 'gift_recipient' player spec"
            )
    gift_ability = _gift_ability(model, where)

    # Evoke is two halves the same way, and half of it is the same silent
    # failure: a cheaper cast that never dies, or a sacrifice clause that can
    # never fire.  Both would load cleanly.
    evoke, evoke_payment = _compile_evoke(model, where)
    emerge = ManaCost.parse(model.emerge) if model.emerge else None
    if emerge is not None and evoke is not None:
        # Checked before either half-a-cost guard below, because a card
        # carrying both trips those first and the message would name the
        # wrong problem.
        raise DslError(f"{where}: a card may not have both 'evoke' and 'emerge'")
    if evoke is not None and evoke.x_count:
        raise DslError(f"{where}: an evoke cost with X is not implemented")
    # Bestow (702.103a). An alternative cost like evoke, and the two guards it
    # needs are both about the *type line*: a non-creature with bestow has
    # nothing to "become a creature again" as, and a card that is already an
    # Aura would be one twice over -- the second Aura-ness silently doing
    # nothing while the card looks implemented.
    bestow = ManaCost.parse(model.bestow) if model.bestow else None
    if bestow is not None:
        if "Creature" not in model.types:
            raise DslError(
                f"{where}: 'bestow' is only on creature cards (702.103a) -- there is "
                f"nothing for it to become a creature again as"
            )
        if "Aura" in model.subtypes:
            raise DslError(
                f"{where}: 'bestow' on a card that is already an Aura -- bestow is "
                f"what makes it one, and this card would be an Aura twice"
            )
    # Meld needs both halves of its own sentence: a partner with nothing to
    # become, or a result with no partner to meld with, is a trigger that can
    # never fire and a card that looks implemented.
    if (model.melds_with is None) != (model.melds_into is None):
        raise DslError(
            f"{where}: 'melds_with' and 'melds_into' come as a pair -- one alone is "
            f"a meld that can never happen"
        )
    # Mutate (702.140a). A creature card, for bestow's reason and one more: the
    # merged permanent *is* the top card, so a non-creature on top would make a
    # creature stop being one -- which is a different keyword.
    mutate = ManaCost.parse(model.mutate) if model.mutate else None
    if mutate is not None and "Creature" not in model.types:
        raise DslError(
            f"{where}: 'mutate' is only on creature cards (702.140a) -- the merged "
            f"permanent is the card on top, and this one is not a creature"
        )
    if mutate is not None and bestow is not None:
        # Both are alternative costs that land somewhere other than the
        # battlefield on their own, and no printing has both. Offered together
        # they would be two lines whose targets mean different things.
        raise DslError(f"{where}: a card may not have both 'bestow' and 'mutate'")
    reads_evoked = _mentions_condition(model, "evoked")
    if reads_evoked and evoke is None:
        raise DslError(f"{where}: reads the 'evoked' condition but has no 'evoke' cost")
    if evoke is not None and not reads_evoked:
        raise DslError(f"{where}: has an 'evoke' cost that no effect reads via 'evoked'")
    if emerge is not None and emerge.x_count:
        raise DslError(f"{where}: an emerge cost with X is not implemented")
    if evoke is not None:
        # What no alternative may ever be is *the same price as the printed
        # one*: that is one cast offered twice, and the second line is dead
        # weight nobody would notice however the card labels it. The same
        # *symbols*, not the same mana value: Slithermuse is printed
        # {2}{U}{U} and evokes for {3}{U}, which one Island and three other
        # lands can pay and the printed cost cannot -- a different cast with
        # the same mana value. A non-mana payment on the node makes it a
        # different price whatever its mana says.
        if evoke_payment is None and _same_symbols(evoke, mana_cost):
            raise DslError(
                f"{where}: evoke {evoke.text!r} costs the same as the printed cost -- "
                f"the same cast offered twice, and nobody would take the second"
            )
        # Costlier than printed is dead weight too, but only for evoke *proper*,
        # which buys nothing at all with the price: a Mulldrifter evoked is a
        # Mulldrifter that dies, so paying more for it is a line no player takes.
        # It is not dead weight for **dash**, which is this same mechanism under
        # a different word and where the extra mana buys haste plus the enters
        # trigger for a turn before the body goes back -- Riders of Rohan is
        # printed {3}{R}{W} with dash {4}{R}{W}, and that is a trade players
        # take. `evoke_label` is the card saying which of the two it is, in the
        # action list and on screen, so it is what this guard reads: the default
        # label keeps evoke's discount-only invariant, and a card that has
        # renamed the cost has already said out loud that it is not evoke.
        if evoke.mana_value() > mana_cost.mana_value() and model.evoke_label == "evoked":
            raise DslError(f"{where}: evoke {evoke.text!r} is not cheaper than the printed cost")

    # Warp: evoke's guards, one fewer and one more.
    #
    # Fewer, because nothing on the card reads a `warped` condition -- the
    # exile and the later cast are the rule's (`stack._place_after_resolution`),
    # so a warp card prints no sentence for `reads_evoked`'s twin to find, and
    # requiring one would refuse every real printing.
    #
    # More, because warp lands a **permanent** and then exiles it: a card that
    # never reaches the battlefield reaches neither rider, so it would load,
    # print the reminder text and do nothing but cost less.
    warp = ManaCost.parse(model.warp) if model.warp else None
    if warp is not None:
        if not set(model.types) & {"Creature", "Artifact", "Enchantment", "Land", "Battle"}:
            raise DslError(
                f"{where}: 'warp' is only on a permanent card -- "
                f"'exile that permanent at the beginning of the next end step' "
                f"has nothing to exile when the spell goes to a graveyard"
            )
        if warp.x_count:
            raise DslError(f"{where}: a warp cost with X is not implemented")
        # Evoke's invariant, for evoke's reason: a warp cost equal to the
        # printed one is one cast offered twice. Dearer than printed is *not*
        # refused here, unlike evoke proper -- warp buys a turn on the
        # battlefield now and the card back later, which is a trade a player
        # takes at a premium, and `evoke_label`'s escape hatch exists because
        # of exactly that distinction.
        if warp.mana_value() == mana_cost.mana_value():
            raise DslError(
                f"{where}: warp {model.warp!r} costs the same as the printed cost -- "
                f"the same cast offered twice, and nobody would take the second"
            )

    if model.rebound and set(model.types) & {"Creature", "Land", "Artifact", "Enchantment"}:
        # Rebound replaces the *graveyard* a spell would go to, so a permanent
        # spell never reaches the rider -- it enters the battlefield instead.
        # A permanent card carrying it would load, look implemented and never
        # rebound once. No printing has it, either: 702.87 is instants and
        # sorceries only.
        raise DslError(
            f"{where}: 'rebound' only means anything on an instant or sorcery -- "
            f"a permanent spell enters the battlefield and never reaches the rider"
        )
    if model.exiles_itself and set(model.types) & {
        "Creature",
        "Land",
        "Artifact",
        "Enchantment",
    }:
        # Rebound's guard, for rebound's reason: the rider replaces the
        # graveyard, and a permanent spell enters the battlefield instead. A
        # permanent carrying it would load, read as implemented, and never
        # exile itself once.
        raise DslError(
            f"{where}: 'exiles_itself' only means anything on an instant or "
            f"sorcery -- a permanent spell enters the battlefield instead"
        )
    if model.tucks_itself is not None:
        # The ordinal counts from 1, as `put_on_top`'s `from_top` does: a 0
        # would clamp silently to the top, a card drawn a turn early.
        if isinstance(model.tucks_itself, int) and model.tucks_itself < 1:
            raise DslError(
                f"{where}: 'tucks_itself' is a depth counted from 1 (first from "
                f"the top), 'bottom' or 'shuffle'"
            )
        # Rebound's guard, for its reason: the rider replaces the graveyard,
        # and a permanent spell enters the battlefield instead.
        if set(model.types) & {
            "Creature",
            "Land",
            "Artifact",
            "Enchantment",
            "Planeswalker",
            "Battle",
        }:
            raise DslError(
                f"{where}: 'tucks_itself' only means anything on an instant or "
                f"sorcery -- a permanent spell enters the battlefield instead"
            )
    if model.suspends_itself is not None:
        # A count of none would exile the card with no counters and suspend it
        # for an upkeep tick that has nothing to remove.
        if model.suspends_itself < 1:
            raise DslError(
                f"{where}: 'suspends_itself' is the number of time counters, at least 1"
            )
        # Rebound's guard, for its reason: a permanent spell enters the
        # battlefield and never reaches the rider.
        if set(model.types) & {
            "Creature",
            "Land",
            "Artifact",
            "Enchantment",
            "Planeswalker",
            "Battle",
        }:
            raise DslError(
                f"{where}: 'suspends_itself' only means anything on an instant or "
                f"sorcery -- a permanent spell enters the battlefield instead"
            )
        # Every one of these names another place for the card to go as it
        # resolves; written beside this one, whichever the code read last would
        # decide, and no printing says both.
        clashing = [
            key
            for key, present in (
                ("exiles_itself", model.exiles_itself),
                ("rebound", model.rebound),
                ("tucks_itself", model.tucks_itself is not None),
                ("buyback", model.buyback),
            )
            if present
        ]
        if clashing:
            raise DslError(
                f"{where}: 'suspends_itself' already says where the spell goes as "
                f"it resolves; drop {', '.join(repr(k) for k in clashing)}"
            )
    if model.exiles_itself and model.rebound:
        # Both replace the graveyard with exile, and rebound also promises the
        # card back at the next upkeep. Written together, whichever the code
        # read first would decide whether the spell is cast again for free --
        # and no printing says both.
        raise DslError(
            f"{where}: 'exiles_itself' and 'rebound' both send the spell to "
            f"exile, and only one of them hands it back"
        )
    # An additional cost paid at cast time -- casualty, replicate, Deadly
    # Dispute. Unlike kicker it is a full `Cost`, and unlike kicker it need not
    # be read by anything: "sacrifice an artifact" is the whole of Deadly
    # Dispute's cost and no clause reads it back. So there is no half-a-cost
    # guard here; what is guarded is the two modifiers, which mean nothing alone.
    if model.additional_cost is not None and model.additional_cost.mana_reduction:
        # `_cast_variant` folds an additional cost's mana *into* the spell's price
        # with `card.additional_cost.mana.scaled(...)`, so nothing ever prices
        # this node on its own and a reduction here is never read. Refused rather
        # than dropped: it would load clean and cost the player the full amount.
        raise DslError(
            f"{where}.additional_cost: 'mana_reduction' is not read here -- an "
            f"additional cost's mana is folded into the spell's price. Put the "
            f"reduction on the card's 'cost_reduction' instead"
        )
    additional_cost = (
        _compile_cost(
            model.additional_cost,
            where,
            # A permanent spell becomes the permanent its cost's exiled cards
            # are linked to; an instant or sorcery becomes nothing.
            may_link=bool(set(model.types) & PERMANENT_TYPES),
            # "Draw cards equal to **the sacrificed creature's** power" (Life's
            # Legacy): `Game._cast` hands the payment a place to write the
            # name and binds it on the stack item, so `spell_effects` read it.
            binds_spell=True,
        )
        if model.additional_cost
        else None
    )
    if (
        additional_cost is not None
        and model.additional_repeatable
        and (additional_cost.sacrifice or {}).get("as")
    ):
        # A cost paid any number of times sacrifices one creature per payment,
        # so no single creature is *the* sacrificed one.
        raise DslError(
            f"{where}.additional_cost.sacrifice.as: names *the* sacrificed "
            f"permanent, and a repeatable additional cost sacrifices one per payment"
        )
    if additional_cost is not None and model.additional_repeatable and additional_cost.choose_type:
        # One spell, one chosen type: a second payment would choose again and
        # overwrite the first, and no card prints "any number of times" here.
        raise DslError(
            f"{where}.additional_cost.choose_type: the spell keeps one chosen type, "
            f"and a repeatable additional cost would choose once per payment"
        )
    additional_cost_options: tuple = ()
    if model.additional_cost_options:
        if model.additional_cost is not None:
            # Two spellings of one slot; whichever won would be the card and the
            # other would load clean and never be charged.
            raise DslError(
                f"{where}: give 'additional_cost' or 'additional_cost_options', "
                f"not both -- the options list already holds every branch"
            )
        if len(model.additional_cost_options) < 2:
            # One branch is not a choice, and writing it this way hides an
            # ordinary additional cost behind machinery nobody needs to read.
            raise DslError(
                f"{where}: 'additional_cost_options' is a choice between prices, "
                f"so it needs at least two -- use 'additional_cost' for one"
            )
        if model.additional_repeatable:
            # "Discard a card or pay 3 life, any number of times" is not a
            # printed shape, and the two features disagree about what a cast
            # line means: one per branch against one per number of times paid.
            raise DslError(
                f"{where}: 'additional_repeatable' does not compose with 'additional_cost_options'"
            )
        additional_cost_options = tuple(
            _compile_cost(option, f"{where}.additional_cost_options[{i}]", binds_spell=True)
            for i, option in enumerate(model.additional_cost_options)
        )
    # Spree (702.166a): "Choose one or more additional costs." A *subset* of the
    # prices below is bought as the spell is cast, which is why it is its own
    # slot and not a flag on `additional_cost_options` -- that one is exclusive
    # by construction and would sell exactly one of these modes.
    spree: tuple = ()
    if model.spree:
        if len(model.spree) < 2:
            # "One or more" of one thing is one thing. A single priced mode is
            # an ordinary `additional_cost`, and writing it here hides it behind
            # machinery that exists only to offer a choice.
            raise DslError(
                f"{where}: 'spree' is a choice of one or more prices, so it needs "
                f"at least two -- use 'additional_cost' for one"
            )
        if model.additional_cost is not None or model.additional_cost_options:
            # Two slots that both mean "what else does this cast owe", and they
            # disagree about what a cast line is: one per subset against one per
            # branch or per number of times paid. Whichever won would be the
            # card and the other would load clean and never be charged.
            raise DslError(
                f"{where}: 'spree' does not compose with 'additional_cost' or "
                f"'additional_cost_options' -- the spree modes are the additional costs"
            )
        if model.additional_repeatable or model.additional_optional:
            # `additional_optional` would make the *whole* spree skippable,
            # which is precisely what 702.166a forbids, and `additional_repeatable`
            # would sell one mode twice. Neither is a printed shape.
            raise DslError(
                f"{where}: 'additional_optional' and 'additional_repeatable' do not "
                f"compose with 'spree' -- 702.166a already says 'one or more', once each"
            )
        spree_costs = []
        for i, option in enumerate(model.spree):
            at = f"{where}.spree[{i}]"
            if option.mana_reduction:
                # `_cast_variant` folds a chosen mode's mana *into* the spell's
                # price, so nothing ever prices this node on its own -- the same
                # reason `additional_cost` refuses it.
                raise DslError(
                    f"{at}: 'mana_reduction' is not read here -- a spree mode's mana is "
                    f"folded into the spell's price. Put the reduction on the card's "
                    f"'cost_reduction' instead"
                )
            compiled = _compile_cost(option, at)
            if not compiled.charges_nothing():
                # **Mana only**, which is what every printed spree mode is, and
                # the restriction is load-bearing rather than tidiness: the
                # subsets are priced by folding each chosen mode's mana into the
                # spell's cost and letting the solver decide what is affordable,
                # so a non-mana half would be offered per mode and never checked
                # *per subset* -- two modes each sacrificing a creature would be
                # offered together to a player with one.
                raise DslError(
                    f"{at}: a spree mode is a mana price -- a non-mana cost here would "
                    f"be offered in combinations nothing checks the player can pay"
                )
            if compiled.mana.is_free():
                # A mode that costs nothing is a mode nobody would ever decline,
                # so the choice it claims to offer is not one. Every printed
                # spree mode carries a price.
                raise DslError(f"{at}: a spree mode with no cost is not a choice")
            spree_costs.append(compiled)
        spree = tuple(spree_costs)

    additional_optional = model.additional_optional
    additional_repeatable = model.additional_repeatable

    # Multikicker (702.32b) is the *name* for the shape above, not a new one:
    # "you may pay an additional {1}{W} any number of times" is exactly
    # `additional_cost` + `additional_optional` + `additional_repeatable`, which
    # is replicate's slot, and `Action.additional_times` already carries how
    # many. So this desugars rather than adding machinery -- what it buys is the
    # word, which is what the residual gate and the fidelity audit need in order
    # to say the printed line has a claimant.
    multikicker = ManaCost.parse(model.multikicker) if model.multikicker else None
    if multikicker is not None:
        if multikicker.x_count:
            # Same refusal as kicker's: a repeatable cost with X would have to
            # ask for a number per payment, and no printing does that.
            raise DslError(f"{where}: a multikicker cost with X is not implemented")
        if multikicker.mana_value() == 0:
            # Free and repeatable is an infinite loop of cast lines, capped only
            # by MAX_ADDITIONAL_TIMES -- six free kicks, which is no card.
            raise DslError(f"{where}: multikicker {model.multikicker!r} costs nothing")
        if additional_cost is not None:
            # Two spellings of one slot. Whichever won would be the card, and
            # the other would load clean and never be charged.
            raise DslError(
                f"{where}: give 'multikicker' or 'additional_cost', not both -- "
                f"multikicker *is* a repeatable optional additional cost"
            )
        if model.additional_optional or model.additional_repeatable:
            raise DslError(
                f"{where}: 'multikicker' already implies 'additional_optional' and "
                f"'additional_repeatable' -- do not set them alongside it"
            )
        if not _mentions_condition(model, "additional_paid"):
            # Half a kicker, in the exact sense the guard above catches for
            # `kicker`: a spell that charges more and does the same thing.
            # `additional_cost` has no such guard because "sacrifice an artifact"
            # can be the whole of a cost, but multikicker never is -- "any number
            # of times" only means something to a card that counts the times.
            raise DslError(
                f"{where}: has a 'multikicker' cost that no effect reads via "
                f"'additional_paid' -- counting the kicks is what the mana buys"
            )
        additional_cost = _compile_cost(CostModel(mana=model.multikicker), f"{where}.multikicker")
        additional_optional = True
        additional_repeatable = True

    # Escalate's cost is a mana string ("Escalate {G}") or a full cost
    # ("Escalate--Tap an untapped creature you control"): either way one
    # payment per mode beyond the first, and the same desugaring below.
    escalate = None
    if model.escalate is not None:
        escalate_model = (
            CostModel(mana=model.escalate) if isinstance(model.escalate, str) else model.escalate
        )
        if escalate_model.mana_reduction or escalate_model.tap or escalate_model.untap:
            # A reduction is folded nowhere (additional_cost's refusal above),
            # and a spell on the stack has no {T} to pay -- either would load
            # clean and be ignored.
            raise DslError(
                f"{where}.escalate: 'mana_reduction', 'tap' and 'untap' mean "
                f"nothing on a spell's escalate cost"
            )
        escalate = _compile_cost(escalate_model, f"{where}.escalate")
        if escalate.mana.x_count or (
            escalate.charges_nothing() and escalate.mana.mana_value() == 0
        ):
            # Free and repeatable is every mode for nothing; X would have to
            # be announced once per payment.
            raise DslError(
                f"{where}: escalate {model.escalate!r} must be a fixed cost that "
                f"charges something"
            )
        if additional_cost is not None or model.additional_optional or model.additional_repeatable:
            # Escalate *is* the additional cost, desugared below; a second one
            # would be a different slot whose lines nothing ties to the modes.
            raise DslError(
                f"{where}: 'escalate' is the spell's additional cost -- do not give "
                f"'additional_cost', 'multikicker' or the additional_* flags beside it"
            )
        if model.spree:
            raise DslError(f"{where}: 'escalate' and 'spree' are two ways to price modes")
        if not cast_modes or not cast_modes.get("or_more"):
            # "For each mode chosen beyond the first" needs a cast-time choice
            # of one or more; anywhere else nothing counts the modes.
            raise DslError(
                f"{where}: 'escalate' needs the spell's effects to be one top-level "
                f"'choose_mode' with 'or_more'"
            )
        additional_cost = escalate
        additional_optional = True
        additional_repeatable = True

    if additional_cost is None and (model.additional_optional or model.additional_repeatable):
        raise DslError(
            f"{where}: 'additional_optional' and 'additional_repeatable' need an "
            f"'additional_cost' to modify"
        )
    if model.additional_repeatable and not model.additional_optional:
        # "Any number of times" includes zero. A mandatory repeatable cost would
        # be offered from one upwards, which is not a printing and would make
        # every replicate card unplayable without the extra mana.
        raise DslError(
            f"{where}: 'additional_repeatable' needs 'additional_optional' -- "
            f'"any number of times" includes none'
        )
    if _mentions_condition(model, "additional_paid") and additional_cost is None:
        raise DslError(
            f"{where}: reads 'additional_paid' but has no 'additional_cost', so it "
            f"would always read 0"
        )
    if (
        any(spec.additional_sized for spec in all_targets)
        and not additional_optional
        and not additional_repeatable
    ):
        # "Sacrifice X creatures. Destroy X target …" sizes the targets by a
        # count the caster chooses. A mandatory cost paid exactly once has no
        # count to choose: the spec is always one target, and 'count': 1 says so.
        raise DslError(
            f"{where}: a target sized by 'additional_paid' needs an additional cost "
            f"that is 'additional_optional' or 'additional_repeatable' -- one paid "
            f"exactly once is 'count': 1"
        )
    # Strive: "This spell costs {1}{W} more to cast for each target beyond the
    # first." A cost *increase* (601.2f) whose size is the number of targets
    # declared at 601.2c, so it only means something beside a target list whose
    # size the caster picks -- and every strive printing is exactly one "any
    # number of target …" spec. Anything else is refused rather than guessed:
    # with a fixed count the surcharge is a constant that belongs in the mana
    # cost, and with two specs "beyond the first" would have to decide which
    # spec's refs count.
    strive = ManaCost.parse(model.strive) if model.strive else None
    if strive is not None:
        if strive.x_count:
            raise DslError(f"{where}: a strive cost with X is not implemented")
        if strive.mana_value() == 0:
            raise DslError(f"{where}: strive {model.strive!r} costs nothing")
        if len(targets) != 1 or targets[0].count != "any" or mode_targets:
            raise DslError(
                f"{where}: 'strive' prices the targets of one 'any number of target' "
                f"spec -- give the card exactly one target spec with count 'any'"
            )
        if model.overload or model.morph or model.disguise or model.bestow or model.mutate:
            # Each of these casts the card with targets the rule supplies (none,
            # or "enchant creature"), so the surcharge would price a list the
            # card never declared. No strive printing has any of them.
            raise DslError(
                f"{where}: 'strive' does not compose with overload, morph, bestow or mutate"
            )
    if model.dredge < 0:
        raise DslError(f"{where}: 'dredge' is how many cards are milled, so it cannot be negative")
    # Toxic N (702.164): the word and the number, together or not at all. The
    # word alone filters as "with toxic" and poisons nobody; the number alone
    # poisons and is not "with toxic" -- each a different card from the printed
    # one, and each would load clean without this.
    if model.toxic < 0:
        raise DslError(f"{where}: 'toxic' is how many poison counters, so it cannot be negative")
    if (model.toxic > 0) != ("toxic" in model.keywords):
        raise DslError(
            f"{where}: toxic N is the keyword 'toxic' in 'keywords' *and* the "
            f"card-level 'toxic' field holding N -- write both or neither"
        )
    # Annihilator N (702.86): toxic's pairing, refused apart for toxic's
    # reason. The word alone attacks and annihilates nothing; the number alone
    # is a field `annihilator_instances` never reaches, because it is gated on
    # the word.
    if model.annihilator < 0:
        raise DslError(
            f"{where}: 'annihilator' is how many permanents are sacrificed, so it "
            f"cannot be negative"
        )
    if (model.annihilator > 0) != ("annihilator" in model.keywords):
        raise DslError(
            f"{where}: annihilator N is the keyword 'annihilator' in 'keywords' "
            f"*and* the card-level 'annihilator' field holding N -- write both or "
            f"neither; the trigger is the rules', so write no ability for it"
        )
    if model.morph_counter and model.morph is None:
        raise DslError(f"{where}: 'morph_counter' is megamorph's rider and needs a 'morph' cost")
    if model.disguise is not None and model.morph is not None:
        # 702.168a is morph with a ward, not a rider on it: one face-down cast,
        # one turn-up price. Both fields would name two prices for one action.
        raise DslError(
            f"{where}: 'disguise' is its own turn-face-up cost -- write it "
            f"instead of 'morph', never beside it"
        )
    if model.disguise is not None and ManaCost.parse(model.disguise).x_count:
        raise DslError(f"{where}: a disguise cost with X is not implemented")
    if model.morph is not None and "Creature" not in model.types:
        # 702.37a: only a creature card may be cast face down, because what it
        # becomes is a 2/2 *creature*. A non-creature carrying it would be
        # castable face down and unable to turn up into anything.
        raise DslError(f"{where}: 'morph' is only on creature cards")
    if model.splice is not None and model.targets:
        # A spliced card's effects run inside the *host* spell's context, so a
        # target id written here would either be missing or -- worse -- collide
        # with one of the host's and quietly point somewhere else. Refused
        # rather than resolved: the divergence is recorded in
        # rules-coverage.md, and a card that needs its own target is a card this
        # cannot express yet.
        raise DslError(
            f"{where}: a spliced card may not declare its own targets -- its "
            f"effects run in the host spell's context"
        )
    # Disturb needs both halves, and each is silent alone. Without a
    # `graveyard_cost` there is no cast to arrive transformed; without a
    # `back_face` there is nothing to transform *into*, so the card would be
    # cast for its disturb cost and arrive as its front face -- which is
    # flashback wearing the wrong word.
    if model.graveyard_cast_transformed:
        if model.graveyard_cost is None and model.flashback is None:
            raise DslError(
                f"{where}: 'graveyard_cast_transformed' needs a 'graveyard_cost' -- "
                f"there is no cast for it to transform"
            )
        if model.back_face is None:
            raise DslError(
                f"{where}: 'graveyard_cast_transformed' needs a 'back_face' to "
                f"transform into; without one the card arrives as its front face"
            )
    # A second castable face, and the two ways to write half of one. `adventure`
    # with nothing to adventure *from* is a card that exiles itself on
    # resolution and is never seen again -- which is aftermath, silently, under
    # the wrong word. `second_face_zone` alone is a restriction on a cast nobody
    # offers.
    if model.second_face is None:
        if model.adventure:
            raise DslError(
                f"{where}: 'adventure' needs a 'second_face' -- the Adventure is "
                f"the half that gets cast, and there is nothing here to cast"
            )
        if model.second_face_zone != "hand":
            raise DslError(
                f"{where}: 'second_face_zone' needs a 'second_face' -- there is no "
                f"second cast for it to restrict"
            )
    # "When this dies, you may cast it from your graveyard as an Adventure."
    # A permission over the card's *own* object that reaches only its Adventure
    # half, so the card has to have one: on any other card the grant would load
    # and offer nothing at all.
    if not model.adventure:
        trees: list[Any] = [model.spell_effects]
        trees.extend(a.effects for a in model.abilities)
        for tree in trees:
            for effect in _walk_effect_specs(tree):
                objects = effect.get("objects")
                if (
                    effect.get("as_adventure")
                    and isinstance(objects, Mapping)
                    and objects.get("self_only")
                ):
                    raise DslError(
                        f"{where}: 'as_adventure' over this card needs it to be an "
                        f"adventurer card ('adventure' with a 'second_face')"
                    )
    # Fuse is a *third* line on a split card, so it needs the other two: a card
    # with nothing to fuse to is an ordinary spell that says a word, and fusing
    # onto a graveyard-only half would offer from hand a line that half may not
    # be cast from.
    if model.fuse:
        if model.second_face is None:
            raise DslError(f"{where}: 'fuse' needs a 'second_face' -- there is only one half here")
        if model.second_face_zone != "hand":
            raise DslError(
                f"{where}: 'fuse' is cast from hand (702.102a), and this card's second "
                f"half may only be cast from the {model.second_face_zone}"
            )
        if model.adventure:
            raise DslError(f"{where}: a card may not have both 'adventure' and 'fuse'")
    # 715.1: an adventurer card is a creature card, and the Adventure is an
    # instant or sorcery. Without the first half the front face would resolve
    # straight back to the graveyard from exile and the "cast it later" half of
    # the keyword would be unreachable; both are checked once the pool is known,
    # where the second face can actually be looked up.
    # Overload is two halves like kicker, and half of it fails the same silent
    # way: a cost nobody reads is a more expensive cast that does the same
    # thing, and an `{"overloaded": true}` clause with no cost can never fire.
    overload = ManaCost.parse(model.overload) if model.overload else None
    reads_overloaded = _mentions_condition(model, "overloaded")
    if reads_overloaded and overload is None:
        raise DslError(f"{where}: reads the 'overloaded' condition but has no 'overload' cost")
    if overload is not None and not reads_overloaded:
        raise DslError(
            f"{where}: has an 'overload' cost that no effect reads via 'overloaded' -- "
            f"the text change is what the extra mana buys"
        )
    if overload is not None and any(not t.optional for t in model.targets):
        # An overloaded spell is cast with **no** targets (702.96a replaces every
        # "target" with "each"), so a required target would make the overload
        # line uncastable -- silently, since the printed line is still offered.
        raise DslError(
            f"{where}: an overload card's targets must all be 'optional' -- an "
            f"overloaded spell is cast with no targets at all"
        )
    if model.buyback and model.kicker is None:
        # Buyback *is* a kicker with a rider. Without the cost there is nothing
        # to pay and the rider never fires, so the card reads "buyback" and
        # goes to the graveyard like anything else.
        raise DslError(f"{where}: 'buyback' needs a 'kicker' cost to attach to")
    if model.offering is not None:
        # "<Quality> offering": the selector names the quality, so an empty
        # one is "sacrifice any permanent", which no card prints.
        if not model.offering:
            raise DslError(f"{where}: 'offering' needs a selector naming what is sacrificed")
        validate_selector(model.offering, f"{where}.offering")
        if model.emerge is not None:
            # Both are one cast line per sacrificed permanent, told apart by
            # nothing on the action, and no card prints both.
            raise DslError(f"{where}: a card may not have both 'emerge' and 'offering'")
    alternative_cost = None
    alternative_condition = None
    if model.alternative_cost is not None:
        spec = dict(model.alternative_cost)
        # A full cost node plus the gate. `CostModel` is the same vocabulary an
        # activated ability's `cost` uses, so "pay 1 life and exile a blue card
        # from your hand" needs no second spelling and a typo here fails at
        # load exactly where it fails there.
        unknown = set(spec) - {"condition"} - set(CostModel.model_fields)
        if unknown:
            raise DslError(f"{where}.alternative_cost: unsupported keys {sorted(unknown)}")
        # …minus the keys that charge the **source permanent**. The source a
        # cast-time cost is paid with is the *spell*, sitting in hand on its way
        # to the stack -- so these each name something that is not there.
        # `costs.can_pay` fails closed on every one of them, which means a card
        # written this way would load clean and never once be offered the line:
        # exactly the silently inert card `exile_self` on an `active_zones:
        # ["hand"]` ability used to produce.
        misplaced = set(spec) & NOT_A_CAST_TIME_COST
        if misplaced:
            raise DslError(
                f"{where}.alternative_cost: {sorted(misplaced)} charge the source "
                f"permanent, and the source of a cast-time cost is the spell "
                f"itself -- the line would load and never be castable"
            )
        alternative_condition = spec.pop("condition", None)
        try:
            cost_model = CostModel.model_validate(spec)
        except Exception as exc:  # pydantic ValidationError
            raise DslError(f"{where}.alternative_cost: {exc}") from exc
        alternative_cost = _compile_cost(cost_model, f"{where}.alternative_cost")
        if alternative_cost.mana_reduction is not None:
            # "Costs {X} less to cast this way" is flashback's, and only
            # `costs.variant_reduction` reads it -- off the flashback branch
            # alone. Written here it would load clean and never be applied.
            raise DslError(
                f"{where}.alternative_cost: 'mana_reduction' is the graveyard "
                f"cost's rider; nothing prices this branch through "
                f"`variant_reduction`, so it would load and be ignored"
            )
        pays_something = not alternative_cost.charges_nothing()
        if not alternative_cost.mana.text and not pays_something:
            # It *replaces* the printed cost, so with nothing on the node the
            # card would be castable for free whenever the condition held.
            raise DslError(f"{where}.alternative_cost: needs 'mana' or a non-mana payment")
        if alternative_condition is None and not pays_something:
            # Unconditional is what `evoke` already is. A card spelling it this
            # way would be offered twice at two prices with nothing to choose
            # between them.
            #
            # A cost that charges something *other* than mana is exempt: Force
            # of Will's pitch is unconditional and printed, and it is not evoke
            # -- there is no mana price on it at all, and what it takes instead
            # is the reason it is a fair card.
            raise DslError(
                f"{where}.alternative_cost: needs a 'condition' -- an "
                f"unconditional alternative *mana* cost is 'evoke'"
            )
        if alternative_condition is not None:
            validate_condition(alternative_condition, f"{where}.alternative_cost.condition")

    # `flashback` and `graveyard_cost` are one slot under two names -- the
    # keyword that shipped first, and the mechanic it turned out to be. Escape
    # and jump-start are the same capability with a different price and a
    # different destination, and neither should have to say "flashback".
    if model.flashback is not None and model.graveyard_cost is not None:
        raise DslError(
            f"{where}: give 'graveyard_cost' or 'flashback', not both -- they are "
            f"the same field, and a card with two prices from the graveyard has "
            f"no answer to what it costs from there"
        )
    # Mayhem (702.187a) is the same slot once more: an alternative price from
    # the graveyard, with escape's destination (the card goes wherever it
    # normally would) and one condition the others lack -- legality offers it
    # only while `TurnLedger.discarded` holds this object. Everything mayhem
    # implies is the rule's, so a card naming any of the slot's other keys
    # beside it would be two answers to one question.
    if model.mayhem is not None:
        if model.flashback is not None or model.graveyard_cost is not None:
            raise DslError(
                f"{where}: give 'mayhem' or a graveyard cost, not both -- mayhem "
                f"is the graveyard cost, offered only after a discard"
            )
        if "graveyard_cast" in model.model_fields_set or model.graveyard_cast_transformed:
            raise DslError(
                f"{where}: 'mayhem' already says where the card goes -- wherever "
                f"it normally would -- so 'graveyard_cast' and "
                f"'graveyard_cast_transformed' have nothing to add"
            )
    graveyard_spec = model.graveyard_cost or model.flashback
    if graveyard_spec is not None:
        flashback = Cost.from_spec(graveyard_spec.model_dump())
    elif model.mayhem is not None:
        flashback = Cost.from_spec({"mana": model.mayhem})
    else:
        flashback = None
    if flashback is not None:
        if not flashback.mana.text and flashback.charges_nothing():
            # The cost *replaces* the printed one, so with nothing on it the
            # card would be castable from the graveyard for free. A non-mana
            # price is still a price: Battle Screech's flashback is "tap three
            # untapped white creatures you control" and no mana at all, the
            # same exemption `alternative_cost` gives Force of Will's pitch.
            raise DslError(f"{where}: a graveyard cost needs mana or a non-mana payment")
        if flashback.mana.x_count:
            raise DslError(f"{where}: a graveyard cost with X is not implemented")
        if flashback.x_value is not None:
            # The refusal above says X from the graveyard is not implemented, and
            # a defined X is still an X: `costs.ability_mana` -- the one reader of
            # `x_value` -- never sees a graveyard cost, which is priced by
            # `costs.variant_reduction` instead.
            raise DslError(
                f"{where}: 'x_value' is an activated ability's, and a graveyard "
                f"cost is not priced through `ability_mana`"
            )
        if flashback.mana_reduction is not None:
            # "…costs {X} less to cast **this way**". The one alternative cost
            # modelled as a full `Cost`, so the one that can carry a variant-
            # scoped rider; read by the flashback branch of
            # `legality._cast_variant` and `game._cast` via
            # `costs.variant_reduction`, and by nothing on the hand-cast path.
            _validate_cost_reduction(
                flashback.mana_reduction, f"{where}.graveyard_cost.mana_reduction"
            )
        if model.retrace or model.graveyard_additional_cost is not None:
            # Both widen legality to the graveyard and each replaces the other's
            # answer to "what does it cost from there".
            raise DslError(
                f"{where}: a card may not have both a graveyard cost and 'retrace' "
                f"or 'graveyard_additional_cost'"
            )
    # Retrace and its generalisation: the printed price from the graveyard plus
    # an additional cost. One engine slot (`CardDef.retrace` and its
    # `retrace_cost`), two spellings -- the keyword's land discard, or the
    # card's own cost.
    retrace_cost = None
    if model.graveyard_additional_cost is not None:
        extra_cost = model.graveyard_additional_cost
        if model.retrace:
            raise DslError(
                f"{where}: 'retrace' is 'graveyard_additional_cost' with a land "
                f"discard -- give one or the other"
            )
        if extra_cost.mana_reduction or extra_cost.x_value or extra_cost.tap or extra_cost.untap:
            # Nothing prices a reduction or an X here, and a card in a
            # graveyard has no {T} to pay: each would load and be ignored.
            raise DslError(
                f"{where}.graveyard_additional_cost: 'mana_reduction', 'x_value', "
                f"'tap' and 'untap' mean nothing on a cast from the graveyard"
            )
        retrace_cost = _compile_cost(extra_cost, f"{where}.graveyard_additional_cost")
        if retrace_cost.mana.x_count or (
            retrace_cost.charges_nothing() and retrace_cost.mana.mana_value() == 0
        ):
            # Free would be Gravecrawler's permission under a misleading name
            # (a `cast_from_graveyard` static), and X would have nobody to
            # announce it.
            raise DslError(
                f"{where}: 'graveyard_additional_cost' must be a fixed cost that "
                f"charges something"
            )
    flash_cost = _compile_flash_cost(model, where)
    flash_if_targets = _compile_flash_if_targets(model, where)
    if graveyard_spec is None and model.graveyard_cast != "exile":
        # A destination with nothing to send there. Silently ignoring it would
        # let a card claim to be an escape card and never be castable at all.
        raise DslError(f"{where}: 'graveyard_cast' needs a 'graveyard_cost' to describe")
    # Embalm (702.128a): only a card whose embalm ability stamps its token can
    # ask whether it was embalmed. A reader on any other card loads, prints
    # "if this creature was embalmed" and never fires.
    if _mentions_key_anywhere(model, "embalmed") and not _mentions(
        model, lambda node: node.get("op") == "copy_permanent" and node.get("embalm") is True
    ):
        raise DslError(
            f"{where}: reads the 'embalmed' condition but no 'copy_permanent' "
            f"with \"embalm\": true makes its embalmed token"
        )
    # Escape (702.138c-d): only a card with an escape cost can have escaped. A
    # reader on any other card loads, prints "escapes with" and never fires --
    # and on a flashback card it would fire for the wrong keyword.
    if _mentions_key_anywhere(model, "escaped") and (
        graveyard_spec is None or model.graveyard_cast != "graveyard"
    ):
        raise DslError(
            f"{where}: reads the 'escaped' condition but has no escape cost -- "
            f"give 'graveyard_cost' with \"graveyard_cast\": \"graveyard\""
        )
    # Clash is two halves the same way kicker is, and half of it fails just as
    # silently. Every printed clash card reads "Clash with an opponent. If you
    # win, …", so a `clash` nothing reads is a spell that reveals two cards and
    # does nothing, and a `clash_won` binding with no clash behind it is a
    # clause that reads 0 and can never fire. Both load cleanly.
    #
    # The one clash whose win is read elsewhere is a card that also says
    # "whenever you win a clash" (Marvo, Deep Operative): its `wins_clash`
    # trigger is what consumes the win, so the clash is not inert. Only a
    # trigger on the *same* card excuses it, which keeps a lone "clash with an
    # opponent." refused.
    clashes = _mentions_pair(model, "op", "clash")
    reads_clash = _mentions_pair(model, "binding", "clash_won")
    hears_clash = any(
        a.trigger is not None and a.trigger.event == "wins_clash" for a in model.abilities
    )
    if clashes and not reads_clash and not hears_clash:
        raise DslError(
            f"{where}: has a 'clash' that no effect reads via "
            f"{{'binding': 'clash_won'}} and no 'wins_clash' trigger hears -- "
            f"a clash nobody wins is not a card"
        )
    if reads_clash and not clashes:
        raise DslError(
            f"{where}: reads the 'clash_won' binding but never clashes, so it would always read 0"
        )

    # "Each creature that convoked this spell" is recorded by a convoke cast and
    # by nothing else, so on any other card the key loads and matches nothing.
    if _mentions_pair(model, "convoked", True) and model.pay_generic_with != "tap_creatures":
        raise DslError(
            f"{where}: reads {{'convoked': true}} but has no convoke "
            f"(pay_generic_with: 'tap_creatures'), so no creature ever convoked it"
        )

    # Dice are the same two halves, and fail the same way. A roll is never the
    # effect -- "roll X six-sided dice" on its own does nothing a player can
    # see -- and a `{"rolled": …}` with no roll behind it reads 0 for ever, so
    # Luck Bobblehead would make no Treasures and never win. Both load cleanly.
    rolls_dice = _mentions_pair(model, "op", "roll_dice")
    reads_roll = _mentions_condition(model, "rolled")
    if rolls_dice and not reads_roll:
        raise DslError(
            f"{where}: rolls dice that no effect reads via {{'rolled': …}} -- "
            f"a roll nothing reads changes nothing"
        )
    if reads_roll and not rolls_dice:
        raise DslError(
            f"{where}: reads a roll with {{'rolled': …}} but never rolls any "
            f"dice, so it would always read 0"
        )

    _refuse_seats_read_as_objects(model, where)
    _refuse_unbound_counter_kinds(model, where)

    # `of` names a *different* permanent to ask about -- Celes, Rune Knight's
    # "…or was cast from a graveyard", which is about the creature that just
    # entered rather than about Celes. The guard below is about a card asking
    # after **itself**, so a mention carrying `of` is not one of those and does
    # not need a graveyard cost of its own.
    reads_from_graveyard = _mentions(
        model, lambda node: "cast_from_graveyard" in node and "of" not in node
    )
    if reads_from_graveyard and flashback is None:
        raise DslError(
            f"{where}: reads the 'cast_from_graveyard' condition but has no "
            f"'graveyard_cost', so it could never be true"
        )

    _validate_was_cast_placement(model, where)
    _validate_enchanted_player(model, where)
    _validate_attach_to_player(model, where)

    colors = (
        frozenset(model.colors)
        if model.colors is not None
        else frozenset(c.value for c in mana_cost.colors)
    )
    for c in colors:
        if c not in KNOWN_COLORS:
            raise DslError(f"{where}: unknown color {c!r}")

    identity = (
        frozenset(model.color_identity)
        if model.color_identity is not None
        else _derive_color_identity(colors, mana_cost, abilities)
    )

    supertypes = frozenset(model.supertypes)
    types = frozenset(model.types)
    subtypes = frozenset(model.subtypes)

    if "compleated" in model.keywords and (model.loyalty is None or not mana_cost.phyrexian_count):
        # 702.150a reads the loyalty the card enters with and the Phyrexian
        # symbols of its cost. Without either it would load and never once
        # apply -- the keyword as a label on a card that does not have it.
        raise DslError(
            f"{where}: 'compleated' needs a printed 'loyalty' and a Phyrexian "
            f"symbol in the mana cost -- it takes loyalty away per symbol paid "
            f"with life"
        )

    # "Cast this spell only before the combat damage step" (Berserk). Resolved
    # here rather than at the check, so a misspelled step is a load error: left
    # to the engine it would read as "no restriction" and the card would be a
    # strictly better Berserk, castable after blockers with the damage already
    # dealt.
    cast_before_step = None
    if model.cast_before_step is not None:
        try:
            cast_before_step = Step[str(model.cast_before_step).upper()]
        except KeyError:
            raise DslError(
                f"{model.id}: unknown cast_before_step "
                f"{model.cast_before_step!r} (one of "
                f"{[s.name.lower() for s in Step]})"
            ) from None

    cast_only_during = _compile_cast_window(model)

    if model.cant_cast_first_turns is not None and model.cant_cast_first_turns < 1:
        # "Your first zero turns" restricts nothing: the card would print the
        # line and cast as if it did not.
        raise DslError(
            f"{model.id}: 'cant_cast_first_turns' counts turns from 1, "
            f"got {model.cant_cast_first_turns!r}"
        )

    card = CardDef(
        id=model.id,
        name=model.name,
        oracle_text=model.oracle_text,
        mana_cost=mana_cost,
        supertypes=supertypes,
        types=types,
        subtypes=subtypes,
        power=model.power,
        toughness=model.toughness,
        loyalty=model.loyalty,
        defense=model.defense,
        final_chapter=final_chapter,
        prepared_face=model.prepared_face,
        keywords=frozenset(model.keywords),
        colors=colors,
        color_identity=identity,
        targets=targets,
        mode_targets=mode_targets,
        gift_targets=gift_targets,
        cost_option_targets=cost_option_targets,
        spree_targets=spree_targets,
        spell_effects=tuple(model.spell_effects),
        as_cast=dict(model.as_cast),
        replacements=_implied_replacements(model),
        abilities=abilities,
        grantable_abilities=grantable,
        emblems=emblems,
        type_line=build_type_line(supertypes, types, subtypes),
        is_token=model.is_token,
        variable_pt=model.variable_pt,
        back_face=model.back_face,
        second_face=model.second_face,
        second_face_zone=model.second_face_zone,
        adventure=model.adventure,
        fuse=model.fuse,
        uncounterable=model.uncounterable,
        split_second=model.split_second,
        as_though_flash=model.as_though_flash,
        flash_cost=flash_cost,
        flash_if_targets=flash_if_targets,
        cast_before_step=cast_before_step,
        cant_cast_first_turns=model.cant_cast_first_turns,
        cast_only_during=cast_only_during,
        buyback=model.buyback,
        rebound=model.rebound,
        exiles_itself=model.exiles_itself,
        tucks_itself=model.tucks_itself,
        suspends_itself=model.suspends_itself,
        overload=overload,
        graveyard_cast_transformed=model.graveyard_cast_transformed,
        dredge=model.dredge,
        toxic=model.toxic,
        annihilator=model.annihilator,
        vanishing=vanishing,
        companion=companion,
        madness=ManaCost.parse(model.madness) if model.madness else None,
        miracle=ManaCost.parse(model.miracle) if model.miracle else None,
        foretell=ManaCost.parse(model.foretell) if model.foretell else None,
        plot=ManaCost.parse(model.plot) if model.plot else None,
        epic=model.epic,
        # Disguise is morph's machinery under another word (702.168a), so its
        # cost is the turn-up price `morph` carries; `disguise` adds the ward.
        morph=(
            ManaCost.parse(model.morph)
            if model.morph
            else ManaCost.parse(model.disguise)
            if model.disguise
            else None
        ),
        morph_counter=model.morph_counter,
        disguise=model.disguise is not None,
        splice=ManaCost.parse(model.splice) if model.splice else None,
        splice_onto=model.splice_onto,
        additional_cost=additional_cost,
        additional_cost_options=additional_cost_options,
        spree=spree,
        additional_optional=additional_optional,
        additional_repeatable=additional_repeatable,
        kicker_label=model.kicker_label,
        kicker=kicker,
        x_minimum=model.x_minimum,
        gift=model.gift,
        gift_ability=gift_ability,
        multikicker=multikicker,
        escalate=escalate,
        strive=strive,
        evoke=evoke,
        evoke_payment=evoke_payment,
        bestow=bestow,
        mutate=mutate,
        melds_with=model.melds_with,
        melds_into=model.melds_into,
        emerge=emerge,
        cost_reduction=dict(model.cost_reduction) if model.cost_reduction else None,
        retrace=model.retrace or retrace_cost is not None,
        **({"retrace_cost": retrace_cost} if retrace_cost is not None else {}),
        flashback=flashback,
        evoke_label=model.evoke_label,
        warp=warp,
        pay_generic_with=model.pay_generic_with,
        offering=dict(model.offering) if model.offering is not None else None,
        alternative_cost=alternative_cost,
        alternative_condition=alternative_condition,
        graveyard_cast_exiles=model.graveyard_cast == "exile" and model.mayhem is None,
        mayhem=model.mayhem is not None,
        ascend=model.ascend,
        suspend=suspend,
        impending=impending,
    )
    # 205.3d: Aura is an enchantment type, so "it becomes an Aura" (Necromancy)
    # means something only on an enchantment -- and on a printed Aura it is
    # nothing.
    if (not card.is_enchantment or card.is_aura) and any(
        effect.get("op") == "become_aura" for effect in _walk_effects(card)
    ):
        raise DslError(
            f"{where}: become_aura makes a non-Aura enchantment an Aura, and "
            f"this card is " + ("already one" if card.is_aura else "not an enchantment")
        )
    return card


def _compile_threshold(
    model: AbilityModel, kind: AbilityKind, where: str
) -> tuple[str, int] | None:
    """A station symbol's ``{"counter": "charge", "at_least": 12}``, or ``None``.

    Activated abilities only. That is what the two Planets print, and it is
    where the gate is honoured: `abilities_of` leaves the ability out, and
    `legality`, the mana solver and the AI all read that list. A gated static or
    trigger would also have to reach `_ability_statics`, the player statics and
    the trigger collectors, which read printed faces -- so one is refused here
    rather than loading as an ability that is always on.
    """
    spec = model.threshold
    if spec is None:
        return None
    if kind is not AbilityKind.ACTIVATED:
        raise DslError(
            f"{where}.threshold: only an activated ability may be gated on a counter "
            f"count so far, not a {kind.value} one"
        )
    unknown = set(spec) - {"counter", "at_least"}
    if unknown:
        raise DslError(f"{where}.threshold: unsupported keys {sorted(unknown)}")
    counter = spec.get("counter")
    at_least = spec.get("at_least")
    if not isinstance(counter, str) or not counter:
        raise DslError(f"{where}.threshold.counter: a counter kind, got {counter!r}")
    _check_counter_kind(counter, f"{where}.threshold.counter")
    if isinstance(at_least, bool) or not isinstance(at_least, int) or at_least < 1:
        # "0+" would be an ability the permanent always has, which is no gate.
        raise DslError(
            f"{where}.threshold.at_least: a positive number of counters, got {at_least!r}"
        )
    return (counter, at_least)


def _check_threshold_order(abilities: tuple[Ability, ...], where: str) -> None:
    """Gated abilities come last, in rising order, on one counter.

    Not tidiness: `Action.ability_index`, `StackItem.ability_index` and the
    ledger address an ability by position in `abilities_of`, and resolution reads
    the printed list at that position. Leaving out a gated ability from the
    *middle* would shift every ability after it, so a resolving "{T}: Add {W}"
    could run the Planet's 12+ line instead. Kept as a suffix, and rising, an
    ability that is missing only ever takes the ones after it with it, and every
    index that is still offered means what it printed. Station cards print their
    striations exactly this way.
    """
    gated_seen = False
    last: tuple[str, int] | None = None
    for i, ability in enumerate(abilities):
        if ability.threshold is None:
            if gated_seen:
                raise DslError(
                    f"{where}.abilities[{i}]: an ungated ability after a threshold "
                    f"ability; gated abilities come last"
                )
            continue
        gated_seen = True
        if last is not None and (
            ability.threshold[0] != last[0] or ability.threshold[1] < last[1]
        ):
            raise DslError(
                f"{where}.abilities[{i}].threshold: gated abilities count one counter "
                f"in rising order, got {ability.threshold} after {last}"
            )
        last = ability.threshold


#: The only keys a Class's level line may set. 716.2a says everything else the
#: ability is -- its timing, its restriction and its effect -- so a line that
#: writes any of those is a line the loader would have to either ignore or
#: believe over the rule.
_LEVEL_LINE_KEYS = frozenset({"kind", "text", "level", "cost", "sorcery_speed_only"})


def _same_as_names(node: Any) -> set[str]:
    """Every name an ``attacking: {"same_as": …}`` clause under ``node`` reads."""
    names: set[str] = set()
    if isinstance(node, Mapping):
        who = node.get("attacking")
        if isinstance(who, Mapping) and isinstance(who.get("same_as"), str):
            names.add(who["same_as"])
        for value in node.values():
            names |= _same_as_names(value)
    elif isinstance(node, list | tuple):
        for value in node:
            names |= _same_as_names(value)
    return names


def _check_same_as(effects: Any, cost: Cost | None, where: str) -> None:
    """``attacking: {"same_as": <name>}`` must name this ability's returned creature.

    The record it reads is written by this ability's own `return_to_hand` cost
    (``as``) and nothing else. A name nothing writes would leave the binding
    empty and the ninja arriving tapped and attacking nobody, while the card
    looked implemented.
    """
    names = _same_as_names(effects)
    if not names:
        return
    returned = (cost.return_to_hand or {}).get("as") if cost is not None else None
    if names != {returned}:
        raise DslError(
            f"{where}: attacking 'same_as' {sorted(names)} must name the creature this "
            f"ability's return_to_hand cost binds with 'as' (got {returned!r})"
        )


def _sacrificed_names(node: Any) -> set[str]:
    """Every name a ``was_attached_to`` selector key or a ``from_had_counters``
    name under ``node`` reads."""
    names: set[str] = set()
    if isinstance(node, Mapping):
        for key in ("was_attached_to", "from_had_counters"):
            if isinstance(node.get(key), str):
                names.add(node[key])
        for value in node.values():
            names |= _sacrificed_names(value)
    elif isinstance(node, list | tuple):
        for value in node:
            names |= _sacrificed_names(value)
    return names


def _check_sacrificed_names(model: AbilityModel, cost: Cost | None, where: str) -> None:
    """``was_attached_to`` and ``from_had_counters: <name>`` must name the
    permanent this ability's own `sacrifice` cost binds with ``as``.

    Only that cost writes the record they read (`costs.sacrificed_snapshot`). A
    name nothing writes would leave the Equipment where it is and put no
    counters while the card looked implemented. A target selector is refused
    outright: targets are chosen before costs are paid (601.2c, 601.2h), so
    the record does not exist yet.
    """
    for target in model.targets:
        if _sacrificed_names(target.model_dump()):
            raise DslError(
                f"{where}.targets: 'was_attached_to' reads what the sacrifice cost "
                f"recorded, and targets are chosen before costs are paid"
            )
    names = _sacrificed_names(model.effects)
    if not names:
        return
    sacrificed = (cost.sacrifice or {}).get("as") if cost is not None else None
    if names != {sacrificed}:
        raise DslError(
            f"{where}: 'was_attached_to'/'from_had_counters' {sorted(names)} must name "
            f"the permanent this ability's sacrifice cost binds with 'as' "
            f"(got {sacrificed!r})"
        )


def _gift_ability(model: CardModel, where: str) -> int | None:
    """Which triggered ability gives this card's gift, or None for the spell.

    702.174: an instant or sorcery gives its gift as it resolves, and a
    permanent's gift is its enters trigger. The DSL writes the reward wherever
    the card does -- in `spell_effects` or in one triggered ability -- and the
    reward is the part aimed at ``"gift_recipient"``, so that is where the gift
    is given and where `EventType.GIFT_GIVEN` fires. Scrapshooter's second
    enters trigger also reads ``gift_promised`` and is not the gift: it aims at
    no recipient.

    The spell's own effects win, because they resolve first. Two triggered
    abilities both aiming at the recipient are refused: one promise is one
    gift, and either reading would make "whenever you give a gift" fire on the
    wrong one or twice.
    """
    if model.gift is None or _reads_gift_recipient(model.spell_effects):
        return None
    givers = [
        i
        for i, ability in enumerate(model.abilities)
        if ability.kind == "triggered" and _reads_gift_recipient(ability.effects)
    ]
    if len(givers) > 1:
        raise DslError(
            f"{where}: abilities {givers} all aim at 'gift_recipient' -- one "
            f"promise gives one gift, so only one ability may give it"
        )
    return givers[0] if givers else None


def _compile_ability(model: AbilityModel, index: int, card_where: str) -> Ability:
    """One printed ability, with a Class's level read off it (716).

    ``kind: "level"`` is compiled as the activated ability 716.2a says it is.
    ``level`` on anything else is checked here and stamped on the ability the
    ordinary compiler builds, so no branch below has to know Classes exist.
    """

    where = f"{card_where}.abilities[{index}]"
    if model.kind == "to_solve":
        return _compile_to_solve_line(model, index, card_where, where)
    if model.solved:
        return _compile_solved_ability(model, index, card_where, where)
    if model.kind == "level":
        return _compile_level_line(model, index, card_where, where)
    if model.level is None:
        return _compile_printed_ability(model, index, card_where)
    if model.level < 2:
        # Level 1 is 716.2c's "always there", which is what omitting the key
        # says. Written out it reads as a gate and gates nothing; below 1 there
        # is no level a Class can be.
        raise DslError(
            f"{where}: 'level' is the level band an ability is printed under, from 2 "
            f"up; a level-1 ability is always present and omits the key (got {model.level})"
        )
    if model.kind in ("chapter", "reflexive"):
        # A chapter is a Saga's, and a Saga is not a Class. A reflexive ability
        # is fired by the op above it, which is the thing to gate.
        raise DslError(f"{where}: 'level' does not mean anything on a {model.kind} ability")
    if list(model.active_zones) != ["battlefield"]:
        # A level is a property of a permanent. A card in a graveyard has none
        # to be at, so a gate there is either always shut or always open, and
        # neither is what "Level 2" printed on the card means.
        raise DslError(
            f"{where}: a level-gated ability only exists on the battlefield, "
            f"not in {model.active_zones}"
        )
    ability = _compile_printed_ability(model, index, card_where)
    return dataclasses.replace(ability, level=model.level)


def _compile_level_line(
    model: AbilityModel, index: int, card_where: str, where: str
) -> Ability:
    """ "{W}: Level 2" -- 716.2a, which is a whole activated ability in four words.

    "[Cost]: This Class's level becomes N. Activate only if this Class is level
    N-1 and only as a sorcery." The card prints only the cost and the N, so
    those are all a card writes; the loader supplies the timing, the
    `become_level` effect, and `Ability.becomes_level` for legality's
    restriction. The same reasoning a chapter's trigger is supplied on: every
    Class in print would otherwise write the same three things, and any one of
    them could write one wrong.
    """

    if model.level is None or model.level < 2:
        raise DslError(
            f"{where}: a level line needs the 'level' it gains, 2 or more "
            f"(\"{{W}}: Level 2\" is level 2; every Class starts at 1)"
        )
    if model.cost is None:
        raise DslError(f"{where}: a level line needs the 'cost' printed before \"Level\"")
    extra = set(model.model_fields_set) - _LEVEL_LINE_KEYS
    if extra or (model.sorcery_speed_only is False and "sorcery_speed_only" in model.model_fields_set):
        raise DslError(
            f"{where}: a level line is its cost and its level; rule 716.2a supplies "
            f"the rest, so it cannot also set {sorted(extra) or ['sorcery_speed_only: false']}"
        )
    activated = model.model_copy(
        update={"kind": "activated", "level": None, "sorcery_speed_only": True}
    )
    ability = _compile_printed_ability(activated, index, card_where)
    return dataclasses.replace(
        ability,
        effects=({"op": "become_level", "level": model.level},),
        becomes_level=model.level,
    )


#: The only keys a Case's "To solve —" line may set: its printed words and the
#: condition after the dash. 719.3b says the rest -- when it is checked, the
#: "if this Case is not solved" and the effect.
_TO_SOLVE_LINE_KEYS = frozenset({"kind", "text", "condition"})

#: The intervening-if a "To solve —" line's trigger carries ahead of its
#: printed condition (719.3b): the trigger neither goes on the stack nor
#: resolves for a Case already solved.
_NOT_SOLVED = {"solved": False}


def _is_to_solve_line(ability: Ability) -> bool:
    """Is this the compiled "To solve —" line, by the effect the loader gave it?"""
    return any(effect.get("op") == "solve" for effect in ability.effects)


def _compile_to_solve_line(
    model: AbilityModel, index: int, card_where: str, where: str
) -> Ability:
    """ "To solve — [condition]" -- 719.3b, a whole triggered ability in a dash.

    "At the beginning of your end step, if this Case is not solved and
    [condition], it becomes solved." The card prints only the condition, so that
    is all a card writes; the loader supplies the end-step trigger, the "not
    solved" half of the intervening-if (checked as the trigger would go on the
    stack and again as it resolves, 603.4) and the `solve` effect. A level
    line's reasoning: every Case in print would otherwise write the same three
    things, and any one of them could write one wrong.
    """
    if model.condition is None:
        raise DslError(
            f"{where}: a to_solve line needs the 'condition' printed after "
            f"\"To solve —\""
        )
    extra = set(model.model_fields_set) - _TO_SOLVE_LINE_KEYS
    if extra:
        raise DslError(
            f"{where}: a to_solve line is its condition; rule 719.3b supplies the "
            f"rest, so it cannot also set {sorted(extra)}"
        )
    validate_condition(model.condition, f"{where}.condition")
    triggered = AbilityModel.model_validate(
        {
            "kind": "triggered",
            "text": model.text,
            "trigger": {
                "event": "end_step",
                "controller": "you",
                "condition": {"all": [_NOT_SOLVED, model.condition]},
            },
        }
    )
    ability = _compile_printed_ability(triggered, index, card_where)
    return dataclasses.replace(ability, effects=({"op": "solve"},))


def _compile_solved_ability(
    model: AbilityModel, index: int, card_where: str, where: str
) -> Ability:
    """ "Solved — [ability]" -- 719.3c: there only while the Case is solved.

    The `level` gate's shape: compiled as the ability it is and stamped, so no
    branch of the ordinary compiler has to know Cases exist.
    """
    if model.kind in ("chapter", "reflexive", "level"):
        # A chapter is a Saga's and a level line a Class's; a reflexive ability
        # is fired by the op above it, which is the thing to gate.
        raise DslError(f"{where}: 'solved' does not mean anything on a {model.kind} ability")
    if model.level is not None:
        raise DslError(f"{where}: an ability is gated on a Class level or on a Case, not both")
    if list(model.active_zones) != ["battlefield"]:
        # The designation is the permanent's (719.3d) and is lost as it leaves
        # (400.7), so off the battlefield the gate is always shut.
        raise DslError(
            f"{where}: a 'solved' ability only exists on the battlefield, "
            f"not in {model.active_zones}"
        )
    ability = _compile_ability(model.model_copy(update={"solved": False}), index, card_where)
    return dataclasses.replace(ability, solved=True)


def _check_reveal_first_draw(abilities: tuple[Ability, ...], where: str) -> None:
    """"Whenever you reveal an instant or sorcery card **this way**" needs a way.

    A `reveals_first_draw` trigger hears only the reveals its own permanent's
    `reveal_first_draw` static let its controller make (`triggers._matches`
    reads `granted_by`), so one printed without the static loads clean and
    never fires. Its subject is the revealed card in a hand and its revealer is
    the static's controller, so `source: "self"` and any `controller` but
    "you" are a trigger that could never match.
    """
    hears = [a for a in abilities if a.trigger is not None and a.trigger.event == "reveals_first_draw"]
    if not hears:
        return
    if not any(a.static is not None and a.static.get("effect") == "reveal_first_draw" for a in abilities):
        raise DslError(
            f"{where}: a reveals_first_draw trigger hears the card's own "
            f"reveal_first_draw static (\"this way\"), and the card prints none"
        )
    for ability in hears:
        spec = ability.trigger
        if spec.source is not None or spec.controller != "you":
            raise DslError(
                f"{where}: a reveals_first_draw trigger is about the card its "
                f"controller revealed; it takes no 'source' and 'controller' \"you\""
            )


def _check_case(model: CardModel, abilities: tuple[Ability, ...], where: str) -> None:
    """The card-level half of 719: a Case solves one way, and only a Case does.

    Refused, each because it loads clean and plays as a different card:

    - a "To solve —" line, a "Solved —" ability or a ``solved`` condition on a
      card with no ``Case`` subtype -- the Class refusal's reason;
    - two "To solve —" lines, which 719.3a never prints and which would solve
      the Case on either condition;
    - a "Solved —" ability or a ``solved`` condition on a card with no "To
      solve —" line: nothing could ever solve it, which is a printed line the
      card claims and never does.

    A ``Case`` with neither is accepted and inert, the Saga rule.
    """
    lines = sum(1 for ability in abilities if _is_to_solve_line(ability))
    gated = any(ability.solved for ability in abilities)
    reads = _mentions_condition(model, "solved")
    if not lines and not gated and not reads:
        return
    if "Case" not in model.subtypes:
        raise DslError(
            f"{where}: a to_solve line, a 'solved' ability or the 'solved' condition "
            f"needs the 'Case' subtype (719)"
        )
    if lines > 1:
        raise DslError(f"{where}: a Case has one to_solve line (719.3a), got {lines}")
    if not lines:
        raise DslError(
            f"{where}: 'solved' on a Case with no to_solve line -- nothing could ever "
            f"solve it"
        )


def _check_class_levels(model: CardModel, abilities: tuple[Ability, ...], where: str) -> None:
    """The card-level half of 716: the ladder has to be a ladder.

    Refused, each because it loads clean and plays as a different card:

    - level lines or level-gated abilities on a card with no ``Class`` subtype,
      the Saga refusal's reason: the words are the mechanic's, and a card that is
      not a Class is not one.
    - two lines for one level, or a gap in the ladder. 716.2a lets level N be
      bought only at level N-1, so a Class whose lines are 2 and 4 can never
      reach 4, and a second "Level 2" is a second price for one level.
    - an ability printed under a level no line reaches. It could never be
      present, which is a printed line the card claims and never does.

    A ``Class`` with no levels at all is accepted and inert, for the reason a
    ``Saga`` with no chapters is: it is what an unimplemented one looks like.
    """
    lines = sorted(a.becomes_level for a in abilities if a.becomes_level is not None)
    gated = sorted({a.level for a in abilities if a.level is not None})
    waits = any(a.trigger is not None and a.trigger.event == "becomes_level" for a in abilities)
    if not lines and not gated and not waits:
        return
    if "Class" not in model.subtypes:
        raise DslError(
            f"{where}: level lines and level-gated abilities need the 'Class' subtype (716)"
        )
    if lines != list(range(2, len(lines) + 2)):
        raise DslError(
            f"{where}: a Class's level lines must be one each for 2, 3, ... with no gap "
            f"(got {lines}); 716.2a only lets level N be gained from level N-1"
        )
    top = lines[-1] if lines else 1
    for ability in abilities:
        spec = ability.trigger
        if spec is None or spec.event != "becomes_level" or spec.level is None:
            continue
        # "When this Class becomes level 3" on a Class whose lines stop at 2
        # waits for a level nothing can reach; printed under level 3 on a
        # "becomes level 2" trigger, it is not on the Class at the moment it
        # would fire.
        if spec.level > top:
            raise DslError(
                f"{where}: abilities[{ability.index}] waits for level {spec.level} "
                f"but the level lines only reach {top}"
            )
        if ability.level is not None and ability.level > spec.level:
            raise DslError(
                f"{where}: abilities[{ability.index}] is printed under level "
                f"{ability.level}, so it is not there when the Class becomes level "
                f"{spec.level}"
            )
    if gated and gated[-1] > top:
        raise DslError(
            f"{where}: an ability is printed under level {gated[-1]} but the level "
            f"lines only reach {top}, so it could never be present"
        )


def _has_per_turn_modes(effects: Any) -> bool:
    """Does any ``choose_mode`` in this effect tree say ``once_each: "turn"``?"""
    if isinstance(effects, Mapping):
        if effects.get("op") == "choose_mode" and effects.get("once_each") == "turn":
            return True
        return any(_has_per_turn_modes(v) for v in effects.values())
    if isinstance(effects, (list, tuple)):
        return any(_has_per_turn_modes(v) for v in effects)
    return False


def _has_repeatable_modes(effects: Any) -> bool:
    """Does any ``choose_mode`` in this effect tree say ``repeatable: true``?"""
    if isinstance(effects, Mapping):
        if effects.get("op") == "choose_mode" and effects.get("repeatable") is True:
            return True
        return any(_has_repeatable_modes(v) for v in effects.values())
    if isinstance(effects, (list, tuple)):
        return any(_has_repeatable_modes(v) for v in effects)
    return False


def _check_repeatable_modes(
    model: CardModel,
    cast_modes: Mapping[str, Any] | None,
    specs: tuple[TargetSpec, ...],
    where: str,
) -> None:
    """A repeatable ``choose_mode`` is the spell's one cast-time modal question.

    700.2d's instances are asked at 601.2b by `Game._ask_modes` and each
    declares its own targets at 601.2c; a nested or second ``choose_mode`` is
    answered on resolution, where no instance could declare anything. Each
    instance's specs are stored as fixed-size slots (`carddef.mode_instances`),
    so a sizeless one -- whose refs can only be split off as "whatever is
    left" -- or one whose selector reads a sibling's answer by its printed id
    has no unambiguous instance to belong to. Escalate fixes the mode count
    from a cost, which "choose three" already fixes.
    """
    if not _has_repeatable_modes(model.spell_effects):
        return
    if cast_modes is None or cast_modes.get("repeatable") is not True:
        raise DslError(
            f"{where}.spell_effects: 'repeatable' needs the spell's effect tree to "
            f"be one top-level 'choose_mode' -- a nested or second one is "
            f"answered on resolution, where its instances cannot declare targets"
        )
    if model.escalate is not None:
        raise DslError(
            f"{where}: escalate fixes how many modes the cast pays for; a "
            f"'repeatable' choose_mode already fixes it with 'count'"
        )
    for spec in specs:
        if spec.mode is None:
            continue
        if spec.optional or spec.variable_size:
            raise DslError(
                f"{where}.target[{spec.id}]: a repeatable mode's target must be a "
                f"fixed size -- each instance stores its own, and a sizeless one "
                f"leaves no way to say where it ends"
            )
        linked = any(
            _names_target(other.selector, spec.id) or _names_target(spec.selector, other.id)
            for other in specs
            if other is not spec
        )
        if linked:
            raise DslError(
                f"{where}.target[{spec.id}]: a repeatable mode's target cannot be "
                f"linked to a sibling -- a second instance stores it under its "
                f"own name"
            )


def _has_optional_modes(effects: Any) -> bool:
    """Does any ``choose_mode`` in this effect tree say ``optional: true``?"""
    if isinstance(effects, Mapping):
        if effects.get("op") == "choose_mode" and effects.get("optional") is True:
            return True
        return any(_has_optional_modes(v) for v in effects.values())
    if isinstance(effects, (list, tuple)):
        return any(_has_optional_modes(v) for v in effects)
    return False


def _check_crew_shape(
    model: AbilityModel, kind: AbilityKind, cost: Cost | None, where: str
) -> None:
    """A ``total_power`` tap cost is crew's, so its ability must be crew (702.122a).

    `Ability.is_crew` reads the cost alone, and `stack._resolve_ability` fires
    `became_crewed` off it (702.122d), so the cost is the crew marker (ADR
    0032). Held to the printed shape -- an activated ability whose one effect
    is this permanent becoming a creature -- so that no other ability can carry
    the marker and make a Vehicle "become crewed" by resolving.
    """
    tap = cost.tap_permanents if cost is not None else None
    if tap is None or tap.get("total_power") is None:
        return
    effects = [e for e in (model.effects or []) if isinstance(e, Mapping)]
    animates_self = (
        len(effects) == 1
        and effects[0].get("op") == "animate"
        and (effects[0].get("objects") or {}).get("self_only") is True
    )
    if kind is not AbilityKind.ACTIVATED or not animates_self:
        raise DslError(
            f"{where}: a 'total_power' tap cost is crew's (702.122a), and a crew "
            f"ability is activated and does one thing, this permanent becoming a "
            f"creature -- one 'animate' with objects 'self_only'; got a "
            f"{kind.value} ability with {[e.get('op') for e in effects] or 'no effects'}"
        )


def _compile_printed_ability(model: AbilityModel, index: int, card_where: str) -> Ability:
    where = f"{card_where}.abilities[{index}]"
    kind = AbilityKind(model.kind)
    if (model.activate_steps or model.once_each_turn) and kind is not AbilityKind.ACTIVATED:
        # Both are activation restrictions. On a trigger or a static they would
        # load and be ignored, leaving a card that reads "only once each turn"
        # and fires every time. Checked before the static branch returns.
        raise DslError(
            f"{where}: 'activate_steps' and 'once_each_turn' restrict *activating*, "
            f"so they only mean anything on an activated ability"
        )
    if model.exhaust and (kind is not AbilityKind.ACTIVATED or model.is_mana_ability):
        # 702.177 is a limit on activating, so on a trigger or a static it would
        # load and be ignored. And not on a mana ability: the payment solver
        # activates those for itself through `costs.activate_mana_ability`,
        # which no limit recorded by `Game._activate` would ever see -- an
        # exhaust mana ability would tap for mana every time it was needed.
        raise DslError(
            f"{where}: 'exhaust' restricts *activating*, so it only means anything "
            f"on an activated ability that is not a mana ability"
        )
    if kind is AbilityKind.ACTIVATED and _has_per_turn_modes(model.effects):
        # An activated ability's modes are answered at 602.2b by
        # `Game._ask_modes`, which never sees the strike-off or spends a mode,
        # so Kargan Intimidator would offer every bullet on every activation.
        raise DslError(
            f"{where}: choose_mode's once_each \"turn\" is supported on triggered "
            f"abilities, whose modes are chosen as they go on the stack; an "
            f"activated ability chooses at activation, which does not strike "
            f"spent modes off"
        )

    if kind is AbilityKind.ACTIVATED and _has_optional_modes(model.effects):
        # The same reason: 602.2b's `Game._ask_modes` asks an exact or ranged
        # count and has no "none, or exactly N", so "you may choose two" would
        # be asked as "choose two".
        raise DslError(
            f"{where}: choose_mode's 'optional' (\"you may choose N\") is supported "
            f"on triggered abilities, whose modes are chosen as they go on the "
            f"stack; an activated ability chooses at activation, which has no "
            f"\"or none\""
        )

    threshold = _compile_threshold(model, kind, where)

    if model.chapter is not None and kind is not AbilityKind.CHAPTER:
        # Silently ignored it would produce a card that reads "II --" and fires
        # on whatever its own trigger says, which is the shape of every other
        # misplaced-key refusal in this function.
        raise DslError(
            f"{where}: 'chapter' only means anything on a chapter ability, "
            f"not on a {kind.value} one"
        )

    if model.id is not None and kind is not AbilityKind.REFLEXIVE:
        # The id exists so a `reflexive_trigger` op can name *which* "when you
        # do" it means. On any other kind nothing ever reads it, and a card that
        # writes one is a card whose author believed something was wired up.
        raise DslError(
            f"{where}: 'id' only means anything on a reflexive ability, not on a {kind.value} one"
        )

    if model.is_equip:
        # "Equip {2}" is 702.6a: an activated ability, sorcery-speed only, whose
        # whole effect is attaching this permanent to a creature you control.
        # The declaration is held to that shape rather than inferred from it --
        # see `schema.AbilityModel.is_equip` -- so the word cannot be written on
        # an ability that does not do what equip does, and a static naming equip
        # abilities as a class cannot be pointed at something else.
        if kind is not AbilityKind.ACTIVATED:
            raise DslError(
                f"{where}: 'is_equip' marks an *activated* ability (702.6a), "
                f"not a {kind.value} one"
            )
        if not model.sorcery_speed_only:
            raise DslError(
                f"{where}: an equip ability is sorcery-speed only (702.6b) -- "
                f"set 'sorcery_speed_only'"
            )
        ops = [e.get("op") for e in (model.effects or []) if isinstance(e, Mapping)]
        if ops != ["attach"]:
            raise DslError(
                f"{where}: an equip ability attaches this permanent and does "
                f"nothing else (702.6a); got {ops or 'no effects'}"
            )

    if model.is_boast:
        # "Boast — [cost]: [effect]. (Activate only if this creature attacked
        # this turn and only once each turn.)" is 702.142a. Held to that shape,
        # as `is_equip` is to 702.6a, so a static naming boast abilities as a
        # class reaches exactly the abilities that print the word.
        if kind is not AbilityKind.ACTIVATED:
            raise DslError(
                f"{where}: 'is_boast' marks an *activated* ability (702.142a), "
                f"not a {kind.value} one"
            )
        if not model.text.startswith("Boast"):
            raise DslError(f"{where}: 'is_boast' is on an ability that does not print 'Boast'")
        if not model.once_each_turn:
            raise DslError(
                f"{where}: a boast ability activates only once each turn (702.142a) -- "
                f"set 'once_each_turn'"
            )
        if model.condition != BOAST_CONDITION:
            raise DslError(
                f"{where}: a boast ability activates only if this creature attacked "
                f"this turn (702.142a) -- its 'condition' is {BOAST_CONDITION}"
            )

    if kind is AbilityKind.STATIC:
        return _compile_static(model, index, where)

    # An ability-level `condition` is compiled into `activation_condition`, and
    # only for an activated ability. On a triggered ability it used to load,
    # pass every authoring gate and be dropped -- The One Ring granted
    # protection however it arrived and Emeritus of Woe ignored "if two or more
    # creatures died this turn". An intervening "if" (603.4) is the trigger's.
    if model.condition and kind is not AbilityKind.ACTIVATED:
        raise DslError(
            f"{where}: 'condition' on a {kind.value} ability is never read -- an "
            f"intervening 'if' (603.4) belongs in 'trigger.condition'"
        )

    # How many modes a mode-owned target may point at, and `None` when there is
    # no single modal question to hang one on -- the same test
    # `Ability.cast_time_modes` makes, asked here because the loader has to
    # refuse a `mode` the engine would never get to ask about.
    ability_modes = (
        top_level_mode_spec(model.effects) if count_mode_specs(model.effects) == 1 else None
    )
    all_targets = _compile_targets(
        model.targets,
        where,
        # 603.3d puts a triggered ability's modes *and* its targets at the one
        # moment it is put on the stack, which is the moment a mode-owned target
        # needs. An activated ability has no such moment -- see
        # `_check_mode_targets`.
        on_trigger=kind in (AbilityKind.TRIGGERED, AbilityKind.CHAPTER),
        # A reflexive ability reaches the stack through the same 603.3d
        # moment, which is where a random target is drawn.
        on_reflexive=kind is AbilityKind.REFLEXIVE,
        mode_count=len(ability_modes.get("modes") or ()) if ability_modes else None,
    )
    targets = tuple(spec for spec in all_targets if spec.mode is None)
    mode_targets: dict[int, tuple[TargetSpec, ...]] = {}
    for spec in all_targets:
        if spec.mode is not None:
            mode_targets[spec.mode] = (*mode_targets.get(spec.mode, ()), spec)
    # Effects still name every spec, mode-owned or not: which bucket a target
    # lives in is about *when it is declared*, not about who may read it.
    target_kinds = {t.id: t.kind for t in all_targets}
    for i, effect in enumerate(model.effects):
        _validate_effect(effect, f"{where}.effects[{i}]", target_kinds)
    if reads_placed_kind(model.effects) and not (
        kind is AbilityKind.TRIGGERED
        and model.trigger is not None
        and model.trigger.event == "counter_placed"
    ):
        # "The same kind of counters" names the kind the triggering placement
        # put, and only COUNTER_PLACED carries one into the bindings. On any
        # other ability the binding is absent and the op puts nothing -- a card
        # that loads, reads as printed and silently does half of it.
        raise DslError(
            f"{where}: {{'binding': 'counter'}} is the kind a counter_placed "
            f"trigger's placement put, so it only means anything on a "
            f"counter_placed trigger"
        )

    cost = (
        _compile_cost(
            model.cost,
            where,
            defines_x=kind is AbilityKind.ACTIVATED,
            may_link=kind is AbilityKind.ACTIVATED,
        )
        if model.cost
        else None
    )
    _check_same_as(model.effects, cost, where)
    _check_sacrificed_names(model, cost, where)
    _check_crew_shape(model, kind, cost, where)
    trigger = None
    active_zones: tuple[Zone, ...] = (Zone.BATTLEFIELD,)

    if kind is AbilityKind.ACTIVATED:
        if cost is None:
            raise DslError(f"{where}: activated abilities need a cost")
        if model.condition is not None:
            # "Activate only if you control five or more Vampires." The full
            # condition language, not the static one: nothing is being computed
            # here that another condition could come to depend on, so the
            # narrowing that protects the characteristics pipeline buys nothing.
            validate_condition(model.condition, f"{where}.condition")
        active_zones = tuple(Zone(z) for z in model.active_zones)
        # Cycling is an ability you activate *from your hand*, so the zone list
        # has to be read here as well as on the triggered branch -- it was
        # pinned to the battlefield, which silently dropped the schema's own
        # "hand" value.
        #
        # Anywhere but the battlefield, the cost must also *remove the source
        # from that zone*, or the ability is an infinite engine: a card sitting
        # in hand whose ability only costs mana could be activated again and
        # again without ever leaving. Cycling pays for itself by discarding
        # itself, which is exactly the property that makes it safe and is why
        # the two arrived together.
        if model.is_cycling and not cost.discard_self:
            # Rule 702.29: cycling *is* "Discard this card:". Without the
            # discard the `cycle` event would fire for an ability that never
            # cycled anything, and Krosan Tusker would fetch a land every time.
            raise DslError(
                f"{where}: 'is_cycling' needs a cost that discards this card "
                f"(got {cost.describe()!r})"
            )
        # Three costs remove the source from a non-battlefield zone: cycling
        # discards this card from hand, Simian Spirit Guide exiles it from
        # hand, and embalm exiles it from the graveyard.
        # Unearth is the third shape and pays neither -- its *effect* is what
        # takes the card out ("return this card from your graveyard to the
        # battlefield"), so the property the guard is really after is that the
        # source cannot still be sitting there afterwards, however it left.
        # Forecast is the fourth satisfier and the only one that does not move
        # the card: "activate only during your upkeep, and only once each turn"
        # is not an infinite engine because it may be activated once. Both
        # halves are required -- `once_each_turn` alone would still be a card in
        # hand with a free ability every turn for the whole game, which is what
        # forecast's upkeep window is there to price.
        gated_once = model.once_each_turn and bool(model.activate_steps)
        removes_source = (
            cost.discard_self
            or cost.exile_self
            or cost.exile_self_from_hand
            or cost.exile_from_graveyard is not None
            or _effects_move_source(model.effects)
            or gated_once
        )
        if set(active_zones) - {Zone.BATTLEFIELD} and not removes_source:
            raise DslError(
                f"{where}: an activated ability outside the battlefield needs a cost "
                f"or an unconditional effect that removes its source from that zone "
                f"(got {cost.describe()!r}); "
                f"otherwise it can be activated repeatedly without ever leaving"
            )
    elif kind is AbilityKind.REFLEXIVE:
        # 603.11. The ability is printed on the card and lives in its abilities
        # list -- which is what gets it modes, targets chosen as it is put on
        # the stack, APNAP order and a window to respond in, all for free -- but
        # nothing may ever match it off an *event*. "When you do" names the
        # instruction above it, not something that happens on the board, so the
        # effect that carries out that instruction is the only thing entitled to
        # fire it. Hence no `TriggerSpec` at all: `_candidate_abilities` skips
        # an ability whose `trigger` is None, and `Ability.is_triggered` is
        # False for this kind, so the two independent gates both hold.
        if not model.id:
            raise DslError(
                f"{where}: a reflexive ability needs an 'id' -- "
                f"a 'reflexive_trigger' op has to be able to name it"
            )
        if model.trigger is not None:
            raise DslError(
                f"{where}: a reflexive ability is fired by a 'reflexive_trigger' op, "
                f"so it does not write a trigger of its own"
            )
        if model.cost is not None:
            raise DslError(f"{where}: a reflexive ability is triggered, so it has no cost")
        if not model.effects:
            raise DslError(f"{where}: a reflexive ability with no effects is a blank line")
    elif kind is AbilityKind.CHAPTER:
        # The trigger is **supplied**, not read. There is no word in "II --
        # Create two 2/2 red Human Knight creature tokens" saying when it
        # happens: the whole of the timing is 714.2c, so every Saga in print
        # would otherwise write out the same trigger and any one of them could
        # write it wrong. Same reason the loader supplies `source: "self"` for
        # `self_enters`, and a stronger one -- there is nothing to omit here.
        if model.chapter is None:
            raise DslError(f"{where}: a chapter ability needs a 'chapter' number")
        if model.trigger is not None:
            raise DslError(
                f"{where}: a chapter ability's trigger comes from rule 714.2c, "
                f"so it does not write one"
            )
        if model.cost is not None:
            raise DslError(f"{where}: a chapter ability is triggered, so it has no cost")
        if not model.effects:
            raise DslError(f"{where}: a chapter ability with no effects is a blank line")
        if list(model.active_zones) != ["battlefield"]:
            # 714.2c reads the lore counters on the Saga permanent, and a card in
            # a graveyard has none. The default is right and anything else is a
            # trigger that could never fire.
            raise DslError(
                f"{where}: a chapter ability only works on the battlefield, "
                f"not in {model.active_zones}"
            )
        trigger = TriggerSpec(event="chapter", source="self", chapter=model.chapter)
    else:
        if model.trigger is None:
            raise DslError(f"{where}: triggered abilities need a trigger")
        if model.trigger.event not in TRIGGER_EVENTS:
            raise DslError(
                f"{where}: unknown trigger event {model.trigger.event!r} "
                f"(implemented: {sorted(TRIGGER_EVENTS)})"
            )
        validate_selector(model.trigger.filter, f"{where}.trigger.filter")
        # "…becomes attached to **a creature you control**": the host filter,
        # refused off `HOST_FILTER_TRIGGERS` and otherwise held to the trigger
        # filter's list on its own, beside the attachment's filter.
        validate_host_filter(
            model.trigger.event, model.trigger.filter, f"{where}.trigger.filter"
        )
        validate_trigger_filter(
            {k: v for k, v in (model.trigger.filter or {}).items() if k != "attached_to"},
            f"{where}.trigger.filter",
        )
        validate_face_down_trigger(
            model.trigger.event, model.trigger.filter, f"{where}.trigger.filter"
        )
        if isinstance((model.trigger.filter or {}).get("attacking_player"), dict):
            # Nothing is bound when a trigger filter is asked, so "attacking
            # the player in binding X" would match nothing and the trigger
            # would never fire.
            raise DslError(
                f"{where}.trigger.filter: attacking_player takes a word here "
                f"(nothing is bound yet), not a binding"
            )
        shares =(model.trigger.filter or {}).get("shares_a_creature_type_with")
        if shares is not None and shares != "self":
            # Nothing is bound when a trigger filter is asked, so a binding name
            # here would resolve to no object and the trigger would never fire --
            # the card would load and read as printed and do nothing.
            raise DslError(
                f"{where}.trigger.filter: shares_a_creature_type_with must be "
                f"'self' (the object that has the ability), got {shares!r}"
            )
        validate_condition(model.trigger.condition, f"{where}.trigger.condition")
        if not model.trigger.recheck and not model.trigger.condition:
            # "While" qualifies a condition; with none there is nothing to not
            # re-check, and the key would load and say nothing.
            raise DslError(
                f"{where}.trigger: 'recheck' is only meaningful beside a 'condition'"
            )
        if model.trigger.defending is not None and model.trigger.event not in DEFENDING_TRIGGERS:
            # Silently ignoring it would produce a card that looks like it reads
            # "attacks you" and fires on everything. The other direction is just
            # as bad and is why the list is a list: `you_attack` carries no
            # defender, so accepting the clause there would load a card that
            # reads "attacks one of your opponents" and fires never.
            raise DslError(
                f"{where}: 'defending' only means anything on "
                f"{' or '.join(repr(e) for e in sorted(DEFENDING_TRIGGERS))}, "
                f"not on {model.trigger.event!r}"
            )
        if model.trigger.defending in ("most_life", "monarch") and model.trigger.event != "attacks":
            # Dethrone's "attacks the player with the most life" and "attacks
            # the monarch". Only the per-creature `attacks` event says whether
            # the attack was at a player or at a planeswalker or battle that
            # player controls; `creatures_attack_player` folds the two together
            # on purpose, and a damage event is not an attack.
            raise DslError(
                f"{where}: defending {model.trigger.defending!r} names a player "
                f"attacked as a player and only means anything on 'attacks', "
                f"not on {model.trigger.event!r}"
            )
        if model.trigger.defending == "enchanted_player_or_planeswalker" and (
            model.trigger.event not in ("attacks", "creatures_attack_player")
        ):
            # "Or a planeswalker they control" is about whom an attack is
            # aimed at. A damage event's defender is the seat that was dealt
            # the damage, so there the value would quietly read as plain
            # `enchanted_player` and say a sentence the card does not print.
            raise DslError(
                f"{where}: defending 'enchanted_player_or_planeswalker' names "
                f"whom an attack is aimed at and only means anything on "
                f"'attacks' or 'creatures_attack_player', not on "
                f"{model.trigger.event!r}"
            )
        if model.trigger.cause_controller is not None:
            # Only `discard` records a cause, so the clause on anything else
            # would load, read as "a spell or ability an opponent controls
            # caused this", and refuse to fire for ever -- the inert-card
            # failure, which is the quieter half of the pair `defending` guards
            # against above.
            if model.trigger.event != "discard":
                raise DslError(
                    f"{where}: 'cause_controller' only means anything on 'discard', "
                    f"not on {model.trigger.event!r} -- no other event records what "
                    f"caused it"
                )
            if model.trigger.cause_controller not in ("you", "opponent", "any"):
                raise DslError(
                    f"{where}: unknown cause_controller "
                    f"{model.trigger.cause_controller!r}"
                )

        # `self_enters` and `permanent_enters` are the same engine event, and
        # what separates them is `source: "self"`. Omitting it on `self_enters`
        # therefore produced a card that fired on *every* permanent entering --
        # silently, and only visibly wrong once a second permanent showed up.
        # The name can only mean one thing, so the loader makes it mean it.
        source = model.trigger.source
        if model.trigger.event == "self_enters":
            source = "self"
        if model.trigger.event == "lose_control":
            # "When you lose control of **this permanent**": the only printed
            # shape, so the name means it, as `self_enters` does. "You" is the
            # seat control left, which the engine makes the ability's
            # controller (603.3a, 603.10a) -- a `controller` clause or a filter
            # would be a second answer to a question the event already settled.
            if model.trigger.controller != "you" or model.trigger.filter:
                raise DslError(
                    f"{where}: 'lose_control' is \"when you lose control of this "
                    f"permanent\" and takes no 'controller' or 'filter'"
                )
            source = "self"

        if model.trigger.level is not None and model.trigger.event != "becomes_level":
            # Same reasoning as `counter` below: only BECAME_LEVEL carries a
            # level, so anywhere else this would be a filter that never applies.
            raise DslError(
                f"{where}: 'level' on a trigger only means anything on becomes_level, "
                f"not on {model.trigger.event!r}"
            )
        if model.trigger.event == "becomes_level":
            # "When this Class becomes level 2." Without the number the ability
            # fires at every level, which is the second token copy at level 3
            # the gap record warned about. And it is always *this* Class, so the
            # loader supplies `source: "self"` as it does for `self_enters`.
            if model.trigger.level is None or model.trigger.level < 2:
                raise DslError(
                    f"{where}: a becomes_level trigger needs the 'level' it waits for, "
                    f"2 or more -- every Class enters at 1 and never becomes it"
                )
            source = "self"

        if model.trigger.not_cause is not None and model.trigger.event not in (
            "self_enters",
            "permanent_enters",
        ):
            # Only zone changes carry a cause. Accepting it elsewhere would look
            # like a guard and be one that never fires.
            raise DslError(
                f"{where}: 'not_cause' only means anything on an enters trigger, "
                f"not on {model.trigger.event!r}"
            )

        if model.trigger.counter is not None and model.trigger.event not in (
            "counter_placed",
            "counter_removed",
            "last_counter_removed",
        ):
            # Same reasoning as `not_cause` above: only the counter events carry
            # a counter kind, so accepting it elsewhere would look like a filter
            # and be one that never applies.
            raise DslError(
                f"{where}: 'counter' only means anything on a counter_placed, "
                f"counter_removed or last_counter_removed trigger, not on "
                f"{model.trigger.event!r}"
            )
        if model.trigger.event == "last_counter_removed" and model.trigger.counter is None:
            # "The last" is the last of one kind: without it the trigger would
            # fire when a permanent's last +1/+1 counter came off a vanishing
            # creature still counting down.
            raise DslError(
                f"{where}: a last_counter_removed trigger needs 'counter' -- the kind "
                f"whose last counter it waits for (\"the last time counter\")"
            )
        if model.trigger.put_by is not None and model.trigger.event != "counter_placed":
            # Only COUNTER_PLACED records who put something somewhere; on any
            # other event the clause would read an absent putter and never fire.
            raise DslError(
                f"{where}: 'put_by' on a trigger only means anything on "
                f"counter_placed, not on {model.trigger.event!r}"
            )
        if model.trigger.removed_by is not None and model.trigger.event != "counter_removed":
            # Only an object's COUNTER_REMOVED records who removed something;
            # on any other event the clause would read an absent remover and
            # never fire.
            raise DslError(
                f"{where}: 'removed_by' on a trigger only means anything on "
                f"counter_removed, not on {model.trigger.event!r}"
            )
        if model.trigger.counter is not None:
            # "Whenever a vigilance counter is put on this creature." The filter
            # is compared to the kind the primitive was handed, so a near-miss
            # spelling matches nothing and the trigger never fires.
            _check_counter_kind(model.trigger.counter, f"{where}.trigger.counter")

        if model.trigger.mana_ability is not None and model.trigger.event != "ability_activated":
            # Same reasoning as `counter` and `defending` above: only
            # `ability_activated` carries the flag, so accepting it elsewhere
            # would look like the "if it isn't a mana ability" clause and be a
            # restriction that never applies.
            raise DslError(
                f"{where}: 'mana_ability' only means anything on an "
                f"ability_activated trigger, not on {model.trigger.event!r}"
            )

        if model.trigger.sacrificed_to_activate is not None and (
            model.trigger.event != "ability_activated" or model.trigger.mana_ability is not False
        ):
            # Only the non-mana activation path counts what its cost
            # sacrificed: a mana ability's X is announced after the event fires,
            # and the mana abilities the payment solver taps emit no event at
            # all. Accepting it anywhere else would be a restriction that never
            # applies, or one that silently misses every mana activation.
            raise DslError(
                f"{where}: 'sacrificed_to_activate' needs an ability_activated "
                "trigger with 'mana_ability': false"
            )

        if model.trigger.life_paid_to_activate is not None and (
            model.trigger.event != "ability_activated" or model.trigger.mana_ability is not False
        ):
            # `sacrificed_to_activate`'s rule and reason: only the non-mana
            # activation path puts `life_paid` on its event.
            raise DslError(
                f"{where}: 'life_paid_to_activate' needs an ability_activated "
                "trigger with 'mana_ability': false"
            )

        if model.trigger.targeted_by is not None and model.trigger.event != "becomes_target":
            # Same reasoning as `mana_ability` above: only BECAME_TARGET is
            # tagged with what did the targeting, so anywhere else this would
            # read as "of a spell" and be a restriction that never applies --
            # the inert-card failure, and the quiet one.
            raise DslError(
                f"{where}: 'targeted_by' only means anything on a becomes_target "
                f"trigger, not on {model.trigger.event!r}"
            )

        if model.trigger.nth is not None and model.trigger.event not in (
            "draw",
            "spell_cast",
            "you_gain_life",
            "life_lost",
            "attacks",
            "counter_placed",
            "expend",
            "put_into_graveyard",
            "investigates",
            "surveils",
        ):
            # Same reasoning as `counter` and `mana_ability` above: only `draw`,
            # `spell_cast`, `you_gain_life`, `life_lost`, `attacks`,
            # `investigates` and `surveils` carry an ordinal, and `counter_placed` and `expend` the count before the
            # placement or payment, so
            # accepting it elsewhere would look like "your second card each
            # turn" and be a restriction that never matches -- an ability that
            # silently never fires.
            raise DslError(
                f"{where}: 'nth' only means anything on a draw, spell_cast or "
                f"you_gain_life trigger, or a life_lost trigger, or an attacks "
                f"trigger, or a counter_placed or expend trigger, or a "
                f"put_into_graveyard, investigates or surveils trigger, not on "
                f"{model.trigger.event!r}"
            )
        if model.trigger.event == "expend":
            # "Whenever you expend 4": the N is the whole trigger. Without it
            # the ability would fire on no payment at all -- or, read the wide
            # way, on every one -- and neither is a printed card. A `filter` or
            # `source` would be matched against a subject a payment does not
            # have, so the ability would load and never fire.
            nth = model.trigger.nth
            if isinstance(nth, bool) or not isinstance(nth, int) or nth < 1:
                raise DslError(
                    f"{where}: an expend trigger needs 'nth', the N of \"whenever "
                    f"you expend N\", as a positive integer"
                )
            if model.trigger.filter or model.trigger.source is not None:
                raise DslError(
                    f"{where}: an expend trigger counts mana, which has no subject "
                    f"for 'filter' or 'source' to ask about"
                )
        if (
            model.trigger.nth is not None
            and model.trigger.event == "counter_placed"
            and model.trigger.counter is None
        ):
            # "When the tenth **+1/+1** counter is put on" counts one kind; the
            # event's `before` is the count of the kind it placed, so without
            # `counter` a tenth charge counter would fire it, and ten counters
            # of mixed kinds would never add up to the tenth of any.
            raise DslError(
                f"{where}: 'nth' on a counter_placed trigger counts counters of "
                f"one kind, so it needs 'counter' (\"the tenth +1/+1 counter\")"
            )
        if model.trigger.nth is not None and model.trigger.nth < 1:
            # Ordinals count from 1. A zeroth or negative card or spell is
            # nothing, so this would silently be an ability that never triggers.
            raise DslError(
                f"{where}: 'nth' is an ordinal from 1; "
                f"no {model.trigger.event} is the {model.trigger.nth}th of a turn"
            )
        if (
            model.trigger.nth is not None
            and model.trigger.event == "spell_cast"
            and model.trigger.filter
            and (unordinal := set(model.trigger.filter) - ORDINAL_FILTER_KEYS)
        ):
            # "Their first noncreature spell" counts the caster's earlier spells
            # this turn against the filter, and those have left the stack: only
            # their printed faces, and what the turn ledger kept of their
            # payment (`paid_by`), can be asked. A key that reads board state
            # would be checked on this spell and ignored on the ones before it,
            # so the run would be counted against a different filter than the
            # one that fires the ability.
            raise DslError(
                f"{where}: 'nth' on a spell_cast trigger counts earlier spells by "
                f"their printed faces and what paid for them, so its filter cannot "
                f"use {sorted(unordinal)} "
                f"(allowed: {sorted(ORDINAL_FILTER_KEYS)})"
            )
        if (
            model.trigger.nth is not None
            and model.trigger.event == "spell_cast"
            and model.trigger.filter
            and "paid_by" in model.trigger.filter
            and not isinstance(model.trigger.filter["paid_by"], Mapping)
        ):
            # "The first spell … that mana from a Treasure was spent to cast"
            # counts earlier spells by what the ledger kept of their payment:
            # the *kind* of each source (`TurnLedger.spells_cast_mana`). The oid
            # form ("self") names one object, which the ledger does not follow
            # across its zone changes, so it is refused rather than half-read.
            raise DslError(
                f"{where}: 'nth' on a spell_cast trigger counts earlier spells' "
                f"payments by the kind of source, so 'paid_by' must be a selector "
                f"(e.g. {{\"subtypes\": [\"Treasure\"]}}), not "
                f"{model.trigger.filter['paid_by']!r}"
            )

        if model.trigger.nth is not None and model.trigger.event == "put_into_graveyard":
            # "…for the first time each turn" counts simultaneous *groups*
            # (`triggers._graveyard_ordinal`), and only a batched trigger fires
            # once per group: unbatched, every card of the first group would
            # be "the first time" and fire it. The earlier groups' cards may
            # have left the graveyard, so only their printed faces can be asked.
            if not model.trigger.batched:
                raise DslError(
                    f"{where}: 'nth' on a put_into_graveyard trigger counts "
                    f"\"one or more\" groups, so it needs 'batched: true'"
                )
            unordinal = set(model.trigger.filter or ()) - (ORDINAL_FILTER_KEYS - {"paid_by"})
            if unordinal:
                raise DslError(
                    f"{where}: 'nth' on a put_into_graveyard trigger counts "
                    f"earlier arrivals by their printed faces, so its filter "
                    f"cannot use {sorted(unordinal)} "
                    f"(allowed: {sorted(ORDINAL_FILTER_KEYS - {'paid_by'})})"
                )
        if (
            model.trigger.batched
            and model.trigger.event != STATE_TRIGGER
            and model.trigger.event not in BATCHED_EVENTS
        ):
            # "One or more" groups events by the batch they carry, and only
            # these events carry one: anywhere else `_queue` queues per event,
            # so the card would load and count every object it was printed to
            # count once.
            raise DslError(
                f"{where}: 'batched' groups the events of one simultaneous "
                f"batch and only {sorted(BATCHED_EVENTS)} carry one, "
                f"not {model.trigger.event!r}"
            )
        if model.trigger.or_battle and model.trigger.event != "creatures_deal_combat_damage":
            # "…or battle" is a disjunction inside one printed sentence, and the
            # sentence is `creatures_deal_combat_damage`'s. On any other event
            # the flag has nothing to widen and `_matches` would ignore it, so
            # the card would load and the printed half about battles would
            # silently be missing. Refused here for the reason `nth` is refused
            # on the events that cannot count.
            raise DslError(
                f"{where}: 'or_battle' widens 'creatures_deal_combat_damage' to "
                f"506.2's battle half and means nothing on "
                f"{model.trigger.event!r}"
            )
        if model.trigger.per_subject and not (
            model.trigger.event == "dealt_damage" and model.trigger.batched
        ):
            # One firing per damaged permanent is a way of grouping a batch, and
            # only the batched `dealt_damage` groups by `subject`; anywhere else
            # `_queue` would never read the flag.
            raise DslError(
                f"{where}: 'per_subject' groups a batched 'dealt_damage' trigger "
                f"per damaged permanent, so it needs event 'dealt_damage' and "
                f"'batched: true'"
            )
        if model.trigger.per_player:
            # "…to a player" read once per seat. Only the batched combat-damage
            # event has seats to fan out over; anywhere else `collect` would
            # hand the trigger the whole event and the flag would say nothing.
            if model.trigger.event != "creatures_deal_combat_damage":
                raise DslError(
                    f"{where}: 'per_player' fires 'creatures_deal_combat_damage' "
                    f"once per damaged seat and means nothing on "
                    f"{model.trigger.event!r}"
                )
            if model.trigger.or_battle:
                # Each copy carries one seat and no battles, so the battle half
                # of the sentence would silently never fire.
                raise DslError(
                    f"{where}: 'per_player' fires once per damaged *player*, so "
                    f"it cannot also take 'or_battle'"
                )
        if (
            model.trigger.event == "creatures_deal_combat_damage"
            and model.trigger.defending is not None
            and not model.trigger.per_player
            and model.trigger.or_battle
        ):
            # Unsplit, `defending` narrows the batch to the seats it names
            # ("whenever your opponents are dealt combat damage") and drops the
            # battles, so the battle half of the sentence would never fire.
            raise DslError(
                f"{where}: 'defending' on 'creatures_deal_combat_damage' narrows "
                f"the batch to the players it names, so it cannot also take "
                f"'or_battle'"
            )
        if model.trigger.to_zones is not None:
            # "When this creature dies or is put into exile." Only a departure
            # carries a destination, so anywhere else this would be a filter
            # that never applies -- `not_cause`'s refusal, for its reason.
            if model.trigger.event != "leaves_battlefield":
                raise DslError(
                    f"{where}: 'to_zones' narrows a leaves_battlefield trigger to "
                    f"where the permanent went, and means nothing on "
                    f"{model.trigger.event!r}"
                )
            departures = {"library", "hand", "graveyard", "exile", "command"}
            bad = [z for z in model.trigger.to_zones if z not in departures]
            if bad or not model.trigger.to_zones:
                raise DslError(
                    f"{where}: 'to_zones' names zones a permanent can leave to, "
                    f"from {sorted(departures)}, got {model.trigger.to_zones!r}"
                )
        if model.trigger.from_zones is not None:
            # "Whenever you play a card from exile." Only a cast, a land drop
            # and a card put into a graveyard record where the card came from,
            # so anywhere else this would be a filter that never applies.
            if model.trigger.event not in ("spell_cast", "land_played", "put_into_graveyard"):
                raise DslError(
                    f"{where}: 'from_zones' narrows a spell_cast or land_played "
                    f"trigger to where the card was played from, or a "
                    f"put_into_graveyard trigger to where it came from, and "
                    f"means nothing on {model.trigger.event!r}"
                )
            # "…from anywhere other than the battlefield" is every zone but
            # one, and a graveyard is never where a card is put into one from.
            origins = (
                GRAVEYARD_ORIGIN_ZONES
                if model.trigger.event == "put_into_graveyard"
                else CAST_ORIGIN_ZONES
            )
            bad = [z for z in model.trigger.from_zones if z not in origins]
            if bad or not model.trigger.from_zones:
                raise DslError(
                    f"{where}: 'from_zones' names zones a card can be played "
                    f"from, from {sorted(origins)}, got {model.trigger.from_zones!r}"
                )
        if (
            model.trigger.attack_declaration is not None
            and model.trigger.event != "becomes_tapped"
        ):
            # Same reasoning as `mana_ability` above: only TAPPED says whether
            # the tap was an attack declaration's, so anywhere else this would
            # read as "if it isn't being declared as an attacker" and be a
            # restriction that never applies.
            raise DslError(
                f"{where}: 'attack_declaration' only means anything on a "
                f"becomes_tapped trigger, not on {model.trigger.event!r}"
            )

        _validate_state_trigger(model, where)
        trigger = TriggerSpec(
            event=model.trigger.event,
            controller=model.trigger.controller,
            source=source,
            filter=dict(model.trigger.filter) if model.trigger.filter else None,
            condition=dict(model.trigger.condition) if model.trigger.condition else None,
            recheck=model.trigger.recheck,
            defending=model.trigger.defending,
            not_cause=model.trigger.not_cause,
            cause_controller=model.trigger.cause_controller,
            counter=model.trigger.counter,
            put_by=model.trigger.put_by,
            removed_by=model.trigger.removed_by,
            mana_ability=model.trigger.mana_ability,
            sacrificed_to_activate=model.trigger.sacrificed_to_activate,
            life_paid_to_activate=model.trigger.life_paid_to_activate,
            targeted_by=model.trigger.targeted_by,
            attack_declaration=model.trigger.attack_declaration,
            nth=model.trigger.nth,
            max_per_turn=model.trigger.max_per_turn,
            batched=model.trigger.batched,
            level=model.trigger.level,
            or_battle=model.trigger.or_battle,
            per_player=model.trigger.per_player,
            per_subject=model.trigger.per_subject,
            to_zones=tuple(model.trigger.to_zones) if model.trigger.to_zones else None,
            from_zones=tuple(model.trigger.from_zones) if model.trigger.from_zones else None,
            state=dict(model.trigger.state) if model.trigger.state else None,
        )
        if trigger.max_per_turn is not None and trigger.max_per_turn < 1:
            raise DslError(
                f"{where}: 'max_per_turn' is a cap of at least 1; "
                f"an ability that may never trigger is not a card"
            )
        active_zones = tuple(Zone(z) for z in model.active_zones)

    mana_options: tuple[tuple[int, ...], ...] = ()
    mana_amount: Mapping[str, Any] | None = None
    mana_rider: tuple[Mapping[str, Any], ...] = ()
    mana_reflects: Mapping[str, Any] | None = None
    mana_reflects_any_type = False
    mana_colors_of: Mapping[str, Any] | None = None
    mana_each_color_among: Mapping[str, Any] | None = None
    mana_identity = False
    mana_chosen_color = False
    mana_chosen_color_fixed: tuple[tuple[int, ...], ...] = ()
    mana_any_one_color = False
    mana_split: tuple[str, ...] = ()
    # "Tap X untapped tokens you control: Add X mana" -- the one X a mana
    # ability's amount may read, announced before the mana is made.
    takes_x = cost is not None and cost.takes_x
    if model.is_mana_ability:
        if kind is not AbilityKind.ACTIVATED:
            raise DslError(f"{where}: only activated abilities can be mana abilities")
        if targets:
            raise DslError(f"{where}: a mana ability cannot have targets")
        if any(
            isinstance(e, Mapping) and e.get("op") == "choose_mode" and e.get("chooser") is not None
            for e in model.effects or ()
        ):
            # 605.1a/605.3: a mana ability does not use the stack and resolves
            # inside somebody's payment. Stopping there to ask a *different*
            # player a question has no window to happen in, and the cards that
            # look like they want it -- The Warring Triad's "Target player adds
            # one mana of any color" -- target, so they are not mana abilities
            # in the first place.
            raise DslError(
                f"{where}: a mana ability cannot hand its 'choose_mode' to "
                f"another player; it resolves without the stack, inside a payment"
            )
        mana_effects, mana_rider = _split_mana_rider(model.effects, where)
        # "Add one mana of any color that a land an opponent controls could
        # produce." The colours are a question about the board, so the card
        # names the permanents to ask rather than the colours to make.
        reflect_effect = next(
            (
                e
                for e in mana_effects
                if isinstance(e, Mapping) and e.get("reflecting")
            ),
            None,
        )
        reflect = reflect_effect.get("reflecting") if reflect_effect is not None else None
        if reflect is not None:
            if len(mana_effects) != 1:
                raise DslError(
                    f"{where}: a reflecting mana ability is a single 'add_mana' -- "
                    f"there is no second thing for the board's colours to join"
                )
            validate_selector(reflect, f"{where}.reflecting")
            mana_reflects = dict(reflect)
            # "any **type**" rather than "any color": Reflecting Pool, Horizon of
            # Progress. Same question, one more answer -- 106.1b's sixth type of
            # mana. Without it the Pool loads as an Exotic Orchard and quietly
            # cannot tap off a Wastes, which is half of what it is played for.
            mana_reflects_any_type = bool(reflect_effect.get("any_type"))
            # The static superset. Load time cannot know which colours the board
            # will offer, and an empty tuple here would make `solver_taps` and
            # `offerable_mana_ability` both decide this is not a mana source at
            # all -- so the ability would never be offered or tapped, whatever
            # the opponent's lands did.
            mana_options = _ANY_TYPE_OPTIONS if mana_reflects_any_type else _ANY_COLOR_OPTIONS
            # "…add three mana of that type instead." Incubation Druid. The
            # board picks the type and `amount` says how many of it: the
            # narrowed options are one-symbol tuples, and `costs.mana_amount`
            # scales the chosen one through `mana_produced`, the one place the
            # offer and the payment both read.
            mana_amount = None
            if "amount" in reflect_effect:
                _validate_mana_amount(reflect_effect["amount"], f"{where}.amount", takes_x=takes_x)
                amount = reflect_effect["amount"]
                mana_amount = dict(amount) if isinstance(amount, Mapping) else amount
        elif (
            colors_of := next(
                (
                    e.get("colors_of")
                    for e in mana_effects
                    if isinstance(e, Mapping) and e.get("colors_of")
                ),
                None,
            )
        ) is not None:
            # "Add one mana of any of the exiled card's colors." Chrome Mox.
            # The same shape as `reflecting` and for the same reason -- the
            # colours are a question asked at activation -- but asked of a
            # *card's* printed colours rather than of another permanent's mana
            # abilities. That difference is the whole capability: the imprinted
            # card is a nonartifact, nonland card in exile, so `reflecting`
            # there polls a card with no mana abilities and answers nothing.
            if len(mana_effects) != 1:
                raise DslError(
                    f"{where}: a colors-of mana ability is a single 'add_mana' -- "
                    f"there is no second thing for the card's colours to join"
                )
            validate_selector(colors_of, f"{where}.colors_of")
            mana_colors_of = dict(colors_of)
            # The static superset, for the same reason `reflecting` needs one:
            # an empty tuple at load time makes `solver_taps` and
            # `offerable_mana_ability` decide this is not a mana source, so an
            # imprinted Mox would never be offered whatever it exiled.
            mana_options = _ANY_COLOR_OPTIONS
            mana_amount = None
        elif (
            each_color := next(
                (
                    e.get("each_color_among")
                    for e in mana_effects
                    if isinstance(e, Mapping) and e.get("each_color_among")
                ),
                None,
            )
        ) is not None:
            # "Vivid -- {T}: For each color among permanents you control, add
            # one mana of that color." Bloom Tender. The same question
            # `colors_of` asks -- which colours does this selector's matches
            # show -- and a different *answer shape*: every other member of this
            # family hands back one mana the payer picks a colour for, and this
            # one hands back one mana of each colour at once. A three-colour
            # board taps it for three mana.
            if len(mana_effects) != 1:
                raise DslError(
                    f"{where}: an each-colour mana ability is a single 'add_mana' -- "
                    f"there is no second thing for the board's colours to join"
                )
            validate_selector(each_color, f"{where}.each_color_among")
            mana_each_color_among = dict(each_color)
            # The static superset, for the same reason `reflecting` needs one:
            # an empty tuple at load time makes `solver_taps` and
            # `offerable_mana_ability` decide this is not a mana source, so the
            # ability would never be offered whatever the board showed. Unlike
            # the rest of the family this one is not *filtered* at activation --
            # `costs.mana_options_of` builds the bundle from scratch -- so it is
            # only a "this produces mana" marker here.
            mana_options = _ANY_COLOR_OPTIONS
            mana_amount = None
        elif any(isinstance(e, Mapping) and e.get("in_commander_identity") for e in mana_effects):
            # "Add one mana of any color in your commander's color identity."
            # Command Tower, Arcane Signet, Path of Ancestry. The same shape as
            # `reflecting` and for the same reason -- the colours are a question
            # about the game, not about the card -- but the question is asked of
            # the command zone rather than of the board.
            if len(mana_effects) != 1:
                raise DslError(
                    f"{where}: a commander-identity mana ability is a single 'add_mana' -- "
                    f"there is no second thing for the identity's colours to join"
                )
            mana_identity = True
            # The static superset, for the same reason `reflecting` needs one:
            # an empty tuple at load time makes `solver_taps` and
            # `offerable_mana_ability` decide this is not a mana source, so the
            # ability would never be offered whatever the commander's colours.
            mana_options = _ANY_COLOR_OPTIONS
            mana_amount = None
        elif any(isinstance(e, Mapping) and e.get("any_one_color") for e in mana_effects):
            # "{T}: Add X mana of **any one color**, where X is Helga's power."
            # Sixth of the same family, and the only one whose options really
            # are the five-colour superset: the payer picks one of them and
            # `mana_amount` scales it to X, so `costs.mana_options_of` needs no
            # branch at all. What makes it a family member rather than a plain
            # `choose_mode` is that X reads the board -- Helga is a 1/1 that
            # grows with every +1/+1 counter her own first ability puts on her,
            # so there is no literal size to fold in at load time.
            if len(mana_effects) != 1:
                raise DslError(
                    f"{where}: an any-one-colour mana ability is a single 'add_mana' "
                    f"-- there is no second thing for the one colour to join"
                )
            effect = mana_effects[0]
            if "amount" not in effect:
                # Guarded here as well as in `_validate_effect`, because this is
                # the branch that would silently swallow it: with `mana_amount`
                # left None the ability taps for exactly one mana for ever,
                # which is the worst of the failures available -- it loads, it
                # plays, and it is a different card.
                raise DslError(
                    f"{where}: an any-one-colour mana ability needs an 'amount' -- how "
                    f'many mana of that one colour. "Add one mana of any color" is a '
                    f"'choose_mode' of five 'add_mana's"
                )
            mana_any_one_color = True
            _validate_mana_amount(effect["amount"], f"{where}.amount", takes_x=takes_x)
            mana_amount = effect["amount"]
            # The five colours, one symbol each -- and unlike every other member
            # of the family this is not a placeholder superset to be narrowed at
            # activation. It is the answer: "any one color" offers all five, and
            # `mana_amount` turns the chosen one into X of that colour.
            mana_options = _ANY_COLOR_OPTIONS
        elif any(isinstance(e, Mapping) and e.get("split") for e in mana_effects):
            # "Add X mana in any combination of {U} and/or {R}." Vivi Ornitier.
            # Fourth of the same family: the options depend on X, which reads
            # the board, so load time can only record the colours and the
            # expression.
            if len(mana_effects) != 1:
                raise DslError(
                    f"{where}: a split mana ability is a single 'add_mana' -- there is "
                    f"no second thing for the combination to join"
                )
            effect = mana_effects[0]
            colors = [str(c) for c in effect.get("split") or ()]
            if len(colors) < 2:
                raise DslError(
                    f"{where}.split: a combination needs two or more colours; one colour "
                    f"is an ordinary 'mana' string with an 'amount'"
                )
            unknown = [c for c in colors if c not in MANA_SYMBOLS]
            if unknown:
                raise DslError(f"{where}.split: unknown mana symbols {unknown}")
            if "amount" not in effect:
                raise DslError(
                    f"{where}: a split mana ability needs an 'amount' -- how much mana is "
                    f"being divided. Without it the split has no size"
                )
            mana_split = tuple(colors)
            _validate_mana_amount(effect["amount"], f"{where}.amount", takes_x=takes_x)
            mana_amount = effect["amount"]
            # The static superset, for the reason `reflecting` needs one: an
            # empty tuple at load time makes `solver_taps` and
            # `offerable_mana_ability` decide this is not a mana source at all.
            mana_options = _ANY_COLOR_OPTIONS
        elif any(
            isinstance(e, Mapping) and isinstance(e.get("mana"), Mapping) for e in mana_effects
        ):
            # "{T}: Add one mana of **the chosen color**." Heraldic Banner. The
            # third member of the same family, and the question is asked of the
            # permanent's own `chosen_color`.
            if len(mana_effects) != 1:
                raise DslError(
                    f"{where}: a chosen-colour mana ability is a single 'add_mana' -- "
                    f"there is no second thing for the chosen colour to join"
                )
            mana_chosen_color = True
            # The static superset, for the same reason `reflecting` needs one:
            # an empty tuple at load time makes `solver_taps` and
            # `offerable_mana_ability` decide this is not a mana source, so the
            # ability would never be offered whatever colour was chosen.
            mana_options = _ANY_COLOR_OPTIONS
            mana_amount = None
        elif (fixed := _chosen_color_or_fixed(mana_effects, where)) is not None:
            # "{T}: Add {R} or one mana of the chosen color." The Thriving
            # lands: the chosen-colour question above as one mode beside fixed
            # symbols. The fixed modes are read now; the chosen one is asked of
            # the permanent by `costs.mana_options_of`, which offers the fixed
            # options and then the chosen colour -- and only the fixed ones
            # before a colour is named.
            mana_chosen_color = True
            mana_chosen_color_fixed = fixed
            # The superset, widened by any fixed symbol outside it ({C}), so
            # `solver_taps` and `offerable_mana_ability` see a mana source.
            mana_options = _ANY_COLOR_OPTIONS + tuple(
                option for option in fixed if option not in _ANY_COLOR_OPTIONS
            )
            mana_amount = None
        else:
            mana_options = _mana_options(mana_effects, where)
            mana_amount = _mana_amount(mana_effects, where, takes_x=takes_x)
    if model.is_mana_ability and mana_amount is not None:
        check_mana_amount_bindings(mana_amount, cost, where, split=bool(mana_split))
    mana_restriction: ManaRestriction | None = None
    if model.mana_restriction is not None:
        if not model.is_mana_ability:
            raise DslError(f"{where}: 'mana_restriction' needs 'is_mana_ability'")
        mana_restriction = compile_restriction(model.mana_restriction, where)
    if model.mana_uncounterable and not model.is_mana_ability:
        # It rides the mana, so on an ability that makes none it would load and
        # never be read -- a card printing "that spell can't be countered" that
        # does not.
        raise DslError(f"{where}: 'mana_uncounterable' needs 'is_mana_ability'")
    mana_grant = _mana_grant(model.mana_grant, model.is_mana_ability, where)
    mana_spent_trigger = _mana_spent_trigger(model, index, where)

    return Ability(
        kind=kind,
        index=index,
        text=model.text,
        reflex_id=model.id or "",
        cost=cost,
        is_mana_ability=model.is_mana_ability,
        is_equip=model.is_equip,
        is_boast=model.is_boast,
        mana_options=mana_options,
        mana_amount=mana_amount,
        mana_rider=mana_rider,
        mana_reflects=mana_reflects,
        mana_reflects_any_type=mana_reflects_any_type,
        mana_colors_of=mana_colors_of,
        mana_each_color_among=mana_each_color_among,
        mana_identity=mana_identity,
        mana_split=mana_split,
        mana_any_one_color=mana_any_one_color,
        mana_chosen_color=mana_chosen_color,
        mana_chosen_color_fixed=mana_chosen_color_fixed,
        mana_restriction=mana_restriction,
        mana_uncounterable=model.mana_uncounterable,
        mana_grant=mana_grant,
        mana_spent_trigger=mana_spent_trigger,
        # 606.3: a loyalty ability may be activated "any time they could cast a
        # sorcery". That is the rule speaking, not the card, so it is applied
        # here rather than left to an author to remember -- one omitted flag and
        # the planeswalker ticks up at instant speed on somebody else's turn.
        sorcery_speed_only=model.sorcery_speed_only
        or (cost is not None and cost.loyalty is not None),
        activation_condition=(
            dict(model.condition) if kind is AbilityKind.ACTIVATED and model.condition else None
        ),
        is_cycling=model.is_cycling,
        activate_steps=tuple(model.activate_steps),
        once_each_turn=model.once_each_turn,
        exhaust=model.exhaust,
        activated_by=_activated_by(model, kind, active_zones, cost, where),
        threshold=threshold,
        trigger=trigger,
        active_zones=active_zones,
        targets=targets,
        mode_targets=mode_targets,
        effects=tuple(model.effects),
        static=None,
    )


#: The `matches_card_filter` keys that ask about the ability's *source* rather
#: than the spell. A spent-mana trigger is matched when the mana is spent, which
#: may be after its source has left the battlefield (106.6: the trigger belongs
#: to the mana, not the permanent), and "this mana" already says which mana --
#: so each of these is a question with no permanent to answer it, or with the
#: answer fixed by construction.
_MANA_SPENT_SOURCE_KEYS = frozenset(
    {
        "self_only",
        "exclude_self",
        "attached",
        "haunted_by",
        "created_with",
        "damaged_by",
        "paid_by",
        "shares_a_creature_type_with",
    }
)


def _activated_by(model: AbilityModel, kind: AbilityKind, active_zones, cost, where: str) -> str:
    """Who may activate this ability: `Ability.activated_by`, validated.

    "Only your opponents may activate this ability" (Oft-Nabbed Goat) is
    ``"opponent"``, "Any player may activate this ability" is ``"any"``, and
    the default is the controller alone. Refused wherever it could not mean
    what it says: on anything but an activated ability, on one that works from
    a hand or graveyard (hidden or owner-only zones another player is never
    offered), on a loyalty ability (606.3 is the controller's), and on a mana
    ability, which the payment solver activates for its controller only.
    """
    who = model.activated_by
    if who is None:
        return "you"
    if who not in ("you", "opponent", "any"):
        raise DslError(
            f"{where}.activated_by: must be 'you', 'opponent' or 'any', got {who!r}"
        )
    if kind is not AbilityKind.ACTIVATED:
        raise DslError(
            f"{where}: 'activated_by' says who may activate an ability, so it only "
            f"means anything on an activated ability or an ability_cost_reduction static"
        )
    if tuple(active_zones) != (Zone.BATTLEFIELD,):
        raise DslError(
            f"{where}: 'activated_by' is for an ability of a permanent; another "
            f"player is never offered an ability from a hand or graveyard"
        )
    if cost is not None and cost.loyalty is not None:
        raise DslError(f"{where}: a loyalty ability is activated by its controller (606.3)")
    if model.is_mana_ability:
        raise DslError(
            f"{where}: 'activated_by' on a mana ability is not supported -- the "
            f"payment solver taps only its controller's sources"
        )
    return who


def _mana_spent_trigger(model: AbilityModel, index: int, where: str) -> Ability | None:
    """ "…When you spend this mana to cast <spell>, <effects>" compiled to a
    triggered `Ability` -- Study Hall, Gilanra, Scaled Nurturer.

    Built by the ordinary triggered-ability compiler from a synthetic
    `spell_cast` model, so the spell filter is validated exactly as a cast
    trigger's is and the effects and targets get every guard a printed trigger
    gets. The event is never listened for: the ability is not in the card's
    abilities list, and `costs.pay_mana` is what queues it.
    """
    spec = model.mana_spent_trigger
    if spec is None:
        return None
    if not model.is_mana_ability:
        # It rides the mana, so on an ability that makes none it would load and
        # never fire -- `mana_grant`'s refusal, for its reason.
        raise DslError(f"{where}: 'mana_spent_trigger' needs 'is_mana_ability'")
    unknown = set(spec) - {"spell", "effects", "targets"}
    if unknown:
        raise DslError(f"{where}: 'mana_spent_trigger' has unknown keys {sorted(unknown)}")
    effects = spec.get("effects")
    if not isinstance(effects, list) or not effects:
        raise DslError(
            f"{where}: 'mana_spent_trigger' needs a non-empty 'effects' list -- a "
            f"trigger that does nothing is a sentence the card does not print"
        )
    spell = spec.get("spell", {})
    if not isinstance(spell, Mapping):
        raise DslError(f"{where}: 'mana_spent_trigger.spell' is a trigger filter object")
    bad = sorted(set(spell) & _MANA_SPENT_SOURCE_KEYS)
    if bad:
        raise DslError(
            f"{where}: 'mana_spent_trigger.spell' may not use {bad}: they ask about "
            f"the ability's source, and this trigger belongs to the mana, which "
            f"can be spent after its source has gone"
        )
    try:
        synthetic = AbilityModel.model_validate(
            {
                "kind": "triggered",
                "text": model.text,
                "trigger": {"event": "spell_cast", "controller": "you", "filter": dict(spell)},
                "effects": effects,
                "targets": spec.get("targets") or [],
            }
        )
    except Exception as exc:  # pydantic ValidationError
        raise DslError(f"{where}.mana_spent_trigger: {exc}") from exc
    return _compile_printed_ability(synthetic, index, f"{where}.mana_spent_trigger")


def _check_static_affects(filt: Mapping[str, Any], where: str, path: str) -> None:
    """A static's ``affects``, and each branch of its ``any_of``, recursively.

    A branch is matched as the outer filter **plus** the branch's keys
    (`characteristics._matches_wherever`), so it is held to the same keys and
    the same value checks as the top level -- a malformed ``power`` or
    ``owner`` inside a branch would otherwise load and fail at match time, or
    match everything.

    Two refusals of shape. A union of one is the filter itself written the
    long way. And a branch may not repeat a key the outer filter already
    names: the branch's value would *replace* the outer one rather than narrow
    it, so ``{"types": ["Creature"], "any_of": [{"types": ["Artifact"]}, …]}``
    would quietly stop requiring a creature.
    """
    top = path == f"{where}.affects"
    unknown = set(filt) - STATIC_AFFECTS_FILTER_KEYS
    if unknown:
        raise DslError(
            f"{where if top else path}: static filters may only read printed "
            f"characteristics; unsupported keys {sorted(unknown)}"
        )
    _check_owner_key(filt, path)
    # "Modified" names no counter, Equipment or Aura, so the key is `true`
    # alone; `false` would read as no clause at all, and a dict as `true`.
    if "modified" in filt and filt["modified"] is not True:
        raise DslError(
            f"{path}.modified: true only -- a counter, an Equipment, or an Aura "
            f"you control on the permanent"
        )
    # "Creatures attacking **your opponents**": a word naming whom, relative to
    # the static's controller. `true` is the tempting spelling -- it is how
    # `attacking` is written -- and would name nobody; the effect selector's
    # `{"binding": name}` form names a seat a static never binds.
    # "…the chosen player": a static has no bindings, so the one seat it can
    # name is the one its source remembered with `choose_player`'s `remember`.
    # Any other dict -- a `{"binding": …}` borrowed from the effect selector --
    # would name nobody, or (as a `controller`) be an unrecognised word that
    # matches everything.
    for key in ("controller", "attacking_player"):
        if isinstance(filt.get(key), dict) and filt[key] != {"chosen_player_of": "self"}:
            raise DslError(
                f"{path}.{key}: a static names one seat only as "
                f'{{"chosen_player_of": "self"}}, not {filt[key]!r}'
            )
    if (
        "attacking_player" in filt
        and filt["attacking_player"] not in ATTACKING_PLAYER_WORDS
        and filt["attacking_player"] != {"chosen_player_of": "self"}
    ):
        raise DslError(
            f"{path}.attacking_player: one of {list(ATTACKING_PLAYER_WORDS)} or "
            f'{{"chosen_player_of": "self"}} -- '
            f"whom the creature attacks, a player and never a planeswalker or "
            f"battle; use 'attacking' for true/false"
        )
    # "Multicolored" is ``min_colors: 2``: a whole number of colours from one
    # to five. A bool would read as 1 (True) or 0 and match the wrong set, and
    # anything above five matches nothing.
    if "min_colors" in filt and (
        isinstance(filt["min_colors"], bool)
        or not isinstance(filt["min_colors"], int)
        or not 1 <= filt["min_colors"] <= 5
    ):
        raise DslError(
            f"{path}.min_colors: a whole number from 1 to 5 (two or more colors "
            f"is 2), not {filt['min_colors']!r}"
        )
    if not top and "derived_types" in filt:
        raise DslError(
            f"{path}.derived_types: write it on the outer filter, where it "
            f"applies to every branch"
        )
    if not top:
        # The top level is checked by the caller's loop over every filter key.
        _check_mana_cost_key(filt, path)
        check_literal_mana_value_key(filt, path)
        _check_pt_keys(filt, path)
        validate_colorless_key(filt, path)
        validate_enchanted_by_key(filt, path)
        validate_has_counters_key(filt, path)
        _check_attached_to_key(filt, path)
    branches = filt.get("any_of")
    if branches is None:
        return
    if not isinstance(branches, list) or len(branches) < 2:
        raise DslError(
            f"{path}.any_of: takes at least two filters -- a union of one is the "
            f"filter itself, written the long way"
        )
    outer = set(filt) - {"any_of"}
    for i, branch in enumerate(branches):
        here = f"{path}.any_of[{i}]"
        if not isinstance(branch, Mapping) or not branch:
            raise DslError(f"{here}: must be a non-empty filter object")
        if clash := sorted(outer & set(branch)):
            raise DslError(
                f"{here}: {clash} already appear on the outer filter, and a "
                f"branch's value would replace the outer one rather than narrow it"
            )
        _check_static_affects(branch, where, here)


def _check_derived_types(filt: Mapping[str, Any], effect: str, path: str) -> None:
    """``derived_types``: a `buff`'s type clauses read after layer 4 (ADR 0031).

    `true` only, on a `buff` only -- the anthem step of `_compute` is the one
    reader that holds the types layer 4 left, and any other static asking it
    would raise mid-game -- and beside at least one type clause, on the outer
    filter or a branch, since the key changes nothing else.
    """
    if "derived_types" not in filt:
        return
    if filt["derived_types"] is not True:
        raise DslError(f"{path}.derived_types: true only")
    if effect != "buff":
        raise DslError(
            f"{path}.derived_types: read only by a 'buff' static, whose layer "
            f"(7c) runs after the type changes; not {effect!r}"
        )
    branches = [b for b in filt.get("any_of") or () if isinstance(b, Mapping)]
    clauses = set(filt).union(*(set(b) for b in branches))
    if not clauses & DERIVED_TYPE_CLAUSES:
        raise DslError(
            f"{path}.derived_types: changes how {sorted(DERIVED_TYPE_CLAUSES)} "
            f"read, and the filter names none of them"
        )


def _check_warp_grant_filter(filt: Mapping[str, Any], where: str) -> None:
    """Every key of a ``grant_warp`` filter, and of each ``any_of`` branch.

    Recursive for the reason `_validate_reduction_any_of` is: a branch is the
    same filter language asked about the same card, so a key refused at the top
    must be refused inside a branch too -- otherwise "artifact cards **or**
    tapped cards" loads clean, and `_matches_printed` walks past the word it
    cannot answer and grants warp to everything in the branch.
    """
    unknown = set(filt) - WARP_GRANT_FILTER_KEYS
    if unknown:
        raise DslError(
            f"{where}: a card in hand has a printed face and an owner and no "
            f"board state; unsupported keys {sorted(unknown)}"
        )
    branches = filt.get("any_of")
    if branches is None:
        return
    if not isinstance(branches, list) or len(branches) < 2:
        raise DslError(
            f"{where}.any_of: takes at least two filters -- a disjunction of one "
            f"is the filter itself, written the long way"
        )
    for i, branch in enumerate(branches):
        if not isinstance(branch, Mapping):
            raise DslError(f"{where}.any_of[{i}]: must be a filter object")
        _check_warp_grant_filter(branch, f"{where}.any_of[{i}]")


def _check_library_top_cast_branches(filt: Mapping[str, Any], where: str) -> None:
    """``any_of`` in a `cast_from_library_top` filter: printed shapes, two or more.

    "You may cast artifact spells and colorless spells from the top of your
    library" -- Mystic Forge. Every other key is ANDed, so the two shapes in
    one filter would be "colorless artifact" and drop Kozilek's Return.

    A branch takes `LIBRARY_TOP_CAST_BRANCH_KEYS`: the reader measures a size
    only at the top level and gives the branches to `_matches_printed`, which
    ignores one. A chosen quality is refused in a branch too, because the
    reader resolves "the chosen color" on the top-level filter alone and a
    branch would be matched against the unresolved marker.
    """
    branches = filt.get("any_of")
    if branches is None:
        return
    if not isinstance(branches, list) or len(branches) < 2:
        raise DslError(
            f"{where}.any_of: takes at least two filters -- a disjunction of one "
            f"is the filter itself, written the long way"
        )
    for i, branch in enumerate(branches):
        at = f"{where}.any_of[{i}]"
        if not isinstance(branch, Mapping) or not branch:
            raise DslError(f"{at}: must be a non-empty filter object")
        unknown = set(branch) - LIBRARY_TOP_CAST_BRANCH_KEYS
        if unknown:
            raise DslError(
                f"{at}: a branch is matched against the printed face, so it "
                f"cannot measure power or toughness or name the caster; "
                f"unsupported keys {sorted(unknown)}"
            )
        for key in ("colors", "subtypes"):
            if any(isinstance(v, Mapping) for v in branch.get(key) or ()):
                raise DslError(
                    f"{at}.{key}: a chosen quality is resolved on the top-level "
                    f"filter only; write it outside any_of"
                )
        _check_mana_cost_key(branch, at)
        validate_colorless_key(branch, at)
        _check_library_top_cast_branches(branch, at)


def _validate_state_trigger(model: AbilityModel, where: str) -> None:
    """A state trigger (603.8) names its condition in ``state`` and nothing else.

    Every refusal is a key that would load and never be read. A state trigger
    has no event, so there is no subject for a ``filter``, no event to count
    for ``nth``, ``max_per_turn`` or ``batched``, and its ``condition`` would
    be an intervening "if" beside the trigger condition -- written as two
    halves of one sentence, the second re-asked on resolution where the printed
    card asks nothing. And it is checked over the battlefield only, where the
    permanent the condition reads is.
    """
    trig = model.trigger
    assert trig is not None
    if trig.event != STATE_TRIGGER:
        if trig.state is not None:
            raise DslError(
                f"{where}: 'state' is a state trigger's condition and means nothing "
                f"on {trig.event!r}; write event {STATE_TRIGGER!r}"
            )
        return
    if trig.state is None:
        raise DslError(
            f"{where}: a state trigger needs the 'state' condition it watches "
            f"(\"when there are four or more page counters on this artifact\")"
        )
    validate_condition(trig.state, f"{where}.trigger.state")
    stray = [
        key
        for key, present in (
            ("source", trig.source is not None),
            ("filter", trig.filter is not None),
            ("condition", trig.condition is not None),
            ("nth", trig.nth is not None),
            ("max_per_turn", trig.max_per_turn is not None),
            ("batched", trig.batched),
        )
        if present
    ]
    if stray:
        raise DslError(
            f"{where}: a state trigger has no event, so {stray} would never be "
            f"read; put the whole condition in 'state'"
        )
    if list(model.active_zones) != ["battlefield"]:
        raise DslError(
            f"{where}: a state trigger is checked over the battlefield only, "
            f"not {model.active_zones}"
        )


def _validate_add_mana_on_tap(model: AbilityModel, where: str) -> None:
    """ "Whenever you tap a Swamp for mana, add an additional {B}." Crypt Ghast.

    Both halves are required. Without `tapped_permanent` the static would fire
    off every permanent tapped for mana -- Mana Reflection's reach with Crypt
    Ghast's payload, a much bigger card. Without `add_mana` it adds nothing. And
    `affects`/`amount` are refused rather than ignored: the permanent is named
    by `tapped_permanent` and the amount is printed in `add_mana`.
    """

    if model.tapped_permanent is None or not model.add_mana:
        raise DslError(
            f"{where}: add_mana_on_tap needs 'tapped_permanent' (what was tapped, "
            f"e.g. {{'subtypes': ['Swamp']}}) and 'add_mana' (the mana added, e.g. '{{B}}')"
        )
    if model.affects is not None or model.amount is not None:
        raise DslError(
            f"{where}: add_mana_on_tap takes 'affects_player', 'tapped_permanent', "
            f"'add_mana' and an optional 'condition', and no 'affects' or 'amount'"
        )
    tapped = model.tapped_permanent
    unknown = set(tapped) - TAPPED_PERMANENT_KEYS
    if unknown or not tapped:
        raise DslError(
            f"{where}.tapped_permanent: may only name {sorted(TAPPED_PERMANENT_KEYS)} "
            f"and must name at least one, got {sorted(tapped)}"
        )
    for key, known in (("types", KNOWN_TYPES), ("supertypes", KNOWN_SUPERTYPES)):
        values = tapped.get(key, [])
        if not isinstance(values, list) or not all(v in known for v in values):
            raise DslError(f"{where}.tapped_permanent.{key}: unknown value in {values!r}")
    subtypes = tapped.get("subtypes", [])
    if not isinstance(subtypes, list) or not all(isinstance(v, str) and v for v in subtypes):
        raise DslError(f"{where}.tapped_permanent.subtypes: a list of subtype names")
    # A flag about the source, not a description of the tapped permanent, so it is
    # the one key here that is a bool. `false` is refused rather than read as "any
    # permanent": an author who writes it means something, and the spelling for
    # "any permanent" is to leave the key out.
    if "attached" in tapped and tapped["attached"] is not True:
        raise DslError(
            f"{where}.tapped_permanent.attached: must be true if present "
            f"(omit the key to match a class of permanent instead)"
        )
    # "Whenever you tap a permanent for {C}" -- one symbol the tap must make.
    # One, because "for {C}{C}" is not a printed condition and would read as
    # "made two" to nobody; a number ("{2}") is refused because a mana ability
    # makes {C}, never generic.
    # Or Caged Sun's "mana of the chosen color", the spelling `add_mana` uses.
    if "produced" in tapped:
        tapped_for = tapped["produced"]
        if tapped_for != {"chosen_color_of": "self"} and tapped_for not in (
            "{W}", "{U}", "{B}", "{R}", "{G}", "{C}"
        ):
            raise DslError(
                f"{where}.tapped_permanent.produced: one mana symbol the tap made, "
                f"such as '{{C}}' or '{{G}}', or {{'chosen_color_of': 'self'}}, "
                f"got {tapped_for!r}"
            )
    # "Whenever a land's ability causes you to add mana" (Caged Sun): every mana
    # ability of the permanent, not only one with {T} in its cost. A flag, so
    # `true` or absent, as `attached` is. Refused beside "one mana of any color":
    # that colour is asked for only when the ability taps (`Game._activate_mana`),
    # and an extra nobody picks would be a quietly smaller card.
    if "any_mana_ability" in tapped:
        if tapped["any_mana_ability"] is not True:
            raise DslError(
                f"{where}.tapped_permanent.any_mana_ability: must be true if present "
                f"(omit the key to mean only tapping for mana)"
            )
        if model.add_mana == {"any_color": 1}:
            raise DslError(
                f"{where}.tapped_permanent.any_mana_ability: not with "
                f"add_mana {{'any_color': 1}}, which is picked only on a tap"
            )
    if isinstance(model.add_mana, dict):
        # "one mana of the chosen color" (Utopia Sprawl). The symbol is a question
        # about the source and cannot be parsed now, so the shape is checked here
        # and the colour is read at the mana choke point. Deliberately the same
        # spelling the `add_mana` op accepts, so one card cannot mean two things
        # by it; a source that has chosen nothing yet adds nothing.
        #
        # ``{"any_color": 1}`` is "add an additional one mana of **any color**"
        # (Regal Behemoth): one pip whose colour the tapping player picks as
        # the triggered mana ability resolves. One, because no card prints more
        # from one trigger, and a count the reader ignored would be a quietly
        # smaller card.
        if model.add_mana == {"any_color": 1}:
            return
        if set(model.add_mana) != {"chosen_color_of"} or model.add_mana["chosen_color_of"] != "self":
            raise DslError(
                f'{where}.add_mana: the dynamic forms are {{"chosen_color_of": "self"}} '
                f'and {{"any_color": 1}}, not {model.add_mana!r}'
            )
        return
    try:
        produced = parse_mana_production(model.add_mana)
    except Exception as exc:
        raise DslError(f"{where}.add_mana: {exc}") from exc
    if not any(produced):
        raise DslError(f"{where}.add_mana: {model.add_mana!r} adds no mana")


def _validate_damage_source(dealer: Mapping[str, Any], where: str) -> None:
    """A damage static's ``damage_source``: a permanent's filter, or a source's.

    Without ``any_zone`` it is the static filter language and describes a
    permanent (109.2) -- "equipped creature", "a creature you control" --
    unless it names only ``controller`` and ``exclude_self``, which is "a
    source you control" in any zone (`player_statics._matches_damage_source`).

    ``any_zone: true`` is the printed word **source** beside a quality: "a
    **Giant** source you control" (Calamity Bearer), "a **red** source you
    control" (Torbran), "sources you control **of the chosen type**"
    (Collective Inferno). The quality is read off the source's current
    characteristics in whatever zone it deals damage from, so only the keys a
    card face has may stand beside it (`DAMAGE_SOURCE_FACE_KEYS`); "tapped",
    "attached" or "entered this turn" describe a permanent, and on a spell
    they would be a filter that silently matched nothing or everything.
    """
    unknown = set(dealer) - STATIC_FILTER_KEYS - {"any_zone"}
    if unknown:
        raise DslError(
            f"{where}.damage_source: static filters may only read printed "
            f"characteristics; unsupported keys {sorted(unknown)}"
        )
    if "any_zone" not in dealer:
        return
    if dealer["any_zone"] is not True:
        raise DslError(
            f"{where}.damage_source.any_zone: only true -- \"a source\" in any "
            f"zone; leave it out for a permanent"
        )
    permanent_only = set(dealer) - DAMAGE_SOURCE_FACE_KEYS - {
        "any_zone",
        "controller",
        "exclude_self",
    }
    if permanent_only:
        raise DslError(
            f"{where}.damage_source: 'any_zone' reads a source's face in any "
            f"zone, and {sorted(permanent_only)} describe only a permanent"
        )


def _validate_static_subtypes(model: AbilityModel, where: str) -> None:
    """A static's ``subtypes`` list: literal names, plus the one dynamic leaf.

    ``{"chosen_type_of": "self"}`` is "this creature is **the chosen type** in
    addition to its other types" -- Roaming Throne, Arcane Adaptation,
    Xenograft. It is substituted where the grant is applied
    (`characteristics._derived_characteristics`) rather than at load time, for
    the same reason a filter's copy of it is: the choice does not exist until
    the permanent is on the battlefield, and it can move afterwards.

    Two guards, because both near misses load clean and play as a card nobody
    printed:

    * a **near-miss spelling** (``{"chosen_type_of": "source"}``, say) would
      resolve to nothing and grant no type at all, for ever;
    * the entry on **any static but** ``add_subtype``. The mapping is resolved
      by exactly one static -- the others that read `subtypes`,
      `imprint_characteristics` and `set_creature_types`, take literal names --
      so a mapping written on another effect is a printed sentence with no
      reader, which is the quietest way a card can be wrong.
    """
    for index, entry in enumerate(model.subtypes):
        if not isinstance(entry, Mapping):
            continue
        if model.effect != "add_subtype":
            raise DslError(
                f"{where}.subtypes[{index}]: {dict(entry)!r} is read only by the "
                f"'add_subtype' static, not by {model.effect!r}"
            )
        if set(entry) != {"chosen_type_of"} or entry["chosen_type_of"] != "self":
            raise DslError(
                f"{where}.subtypes[{index}]: the only subtype that is not a literal "
                f'name is {{"chosen_type_of": "self"}}, not {dict(entry)!r}'
            )


def _validate_tax_x(model: AbilityModel, mana: str, where: str) -> None:
    """An ``{X}`` combat tax and its ``x_per_attacker``, together or not at all.

    Nils, Discipline Enforcer: "can't attack you ... unless its controller pays
    {X}, where X is the number of counters on that creature." X is read off each
    attacking creature as it is declared (508.1g-h), so the price is ``{X}``
    alone and ``x_per_attacker`` says what X is. Without it an ``{X}`` would be
    charged as 0 -- a tax that prices nothing, refused for ward {0}'s reason --
    and beside a fixed price it would load and size nothing.
    """
    tax = model.effect
    has_x = ManaCost.parse(mana).x_count > 0
    if model.x_per_attacker is None:
        if has_x:
            raise DslError(
                f"{where}: {tax}'s {{X}} needs an 'x_per_attacker' saying what X "
                f"is on each attacking creature"
                if tax == "attack_tax"
                else f"{where}: {tax}'s price is a fixed mana cost; {{X}} sizes nothing here"
            )
        return
    if tax != "attack_tax":
        return  # refused below, by the check every non-attack_tax static meets
    if mana.strip().upper() != "{X}":
        raise DslError(
            f"{where}: an attack_tax with 'x_per_attacker' costs {{X}} and nothing "
            f"else, got {mana!r}"
        )
    spec = model.x_per_attacker
    if set(spec) != {"counters"}:
        raise DslError(
            f"{where}.x_per_attacker: one leaf, 'counters' (a counter kind, or "
            f"'any' for every kind summed), got {sorted(spec)}"
        )
    if spec["counters"] != "any":
        validate_counter_kind(spec["counters"], f"{where}.x_per_attacker.counters")


def _validate_off_battlefield(model: AbilityModel, where: str) -> None:
    """An `add_subtype` grant carried past the battlefield (Maskwood Nexus).

    "The same is true for creature spells you control and creature cards you
    own that aren't on the battlefield." Only `add_subtype` reads the flag, so
    it is refused anywhere else rather than loaded as a line with no reader.
    The grant reaches cards by their printed face, so its `affects` may use
    only the keys a face answers (`OFF_BATTLEFIELD_AFFECTS_KEYS`): a tapped or
    attacking clause describes a permanent, and a card in a hand would fail or
    pass it silently. "You" is the whole sentence -- spells you control, cards
    you own -- so `controller` may only say it, and `self_only` is a
    changeling's own CDA, which works in every zone without the flag.
    """
    if model.effect != "add_subtype":
        raise DslError(
            f"{where}: 'off_battlefield' carries an add_subtype grant past the "
            f"battlefield; {model.effect!r} does not read it"
        )
    affects = model.affects
    if not affects:
        raise DslError(
            f"{where}: an off_battlefield add_subtype needs 'affects' -- the "
            f'creatures it describes ({{"types": ["Creature"]}})'
        )
    if affects.get("self_only"):
        raise DslError(
            f"{where}: an off_battlefield add_subtype describes other objects; a "
            f"card's own type line (changeling) is a self_only add_subtype, which "
            f"works in every zone without the flag"
        )
    branches = [affects, *(affects.get("any_of") or ())]
    for branch in branches:
        unknown = sorted(k for k in branch if k not in OFF_BATTLEFIELD_AFFECTS_KEYS)
        if unknown:
            raise DslError(
                f"{where}.affects: an off_battlefield add_subtype reaches cards by "
                f"their printed face, which cannot answer {unknown}"
            )
        if branch.get("controller", "you") != "you":
            raise DslError(
                f"{where}.affects: an off_battlefield add_subtype is about your own "
                f"spells and cards; 'controller' may only be \"you\""
            )


def _validate_control_static(model: AbilityModel, where: str) -> None:
    """ "You control enchanted creature." -- the `control` static's three refusals.

    - **`controller` is required** and is one of `STATIC_CONTROL_PLAYERS`: a
      static that names no seat would load, print "you control" and move
      nothing.
    - **`affects` is exactly ``{"attached": true}``**, the shape of every
      printed one. A filter that reads who controls a permanent ("creatures your
      opponents control") would stop matching the moment the static took the
      permanent, hand it back, match again and take it again: a state-based
      action loop. `_matches` reads ``attached`` before every other key, so
      anything written beside it would be ignored.
    - **No `condition`**, for the same loop: a condition that counts what its
      controller controls changes when the static moves a permanent.
    """
    if model.controller is None or model.controller not in STATIC_CONTROL_PLAYERS:
        raise DslError(
            f"{where}: control needs a 'controller' naming who controls what it "
            f"affects, one of {sorted(STATIC_CONTROL_PLAYERS)}, got {model.controller!r}"
        )
    if model.affects != {"attached": True}:
        raise DslError(
            f"{where}: control takes 'affects': {{\"attached\": true}} -- the "
            f"enchanted permanent -- and nothing else, got {model.affects!r}"
        )
    if model.condition:
        raise DslError(
            f"{where}: control takes no 'condition' -- a condition reading what "
            f"its controller controls would change as the static moved a permanent"
        )


def _validate_lose_game_replacement(model: AbilityModel, where: str) -> None:
    """The refusals for a `replace_lose_game` static (The Golden Throne).

    "If you would lose the game, instead exile The Golden Throne and your life
    total becomes 1." Its `effects` are the "instead", and each refusal here is
    a card that would load and play wrong:

    * **No effects** is a loss replaced by nothing -- `cant_lose_the_game`
      wearing a replacement's name.
    * **An op outside `REPLACE_LOSE_GAME_OPS`**, or an `exile` of anything but
      the source: the replacement runs inside the state-based actions, which
      cannot stop to ask a question.
    * **The source not leaving.** Every printed card removes the permanent
      that carries the line, and that is what ends it: a replacement that left
      its source on the battlefield would replace ten poison counters again at
      every check, for ever.
    * **"you" only.** "Your life total becomes 1" is the static's controller,
      the player whose loss it replaces; on an opponent the two would differ.
    """
    if not model.effects:
        raise DslError(
            f"{where}: replace_lose_game needs 'effects' -- what happens instead "
            f"of the loss (exile this permanent, set the life total)"
        )
    for i, effect in enumerate(model.effects):
        here = f"{where}.effects[{i}]"
        _validate_effect(effect, here, {})
        op = effect.get("op")
        if op not in REPLACE_LOSE_GAME_OPS:
            raise DslError(
                f"{here}: a replace_lose_game static runs inside the state-based "
                f"actions and may not ask a question, so its effects are "
                f"{sorted(REPLACE_LOSE_GAME_OPS)}, not {op!r}"
            )
        objects = effect.get("objects")
        if op == "exile" and not (isinstance(objects, Mapping) and objects.get("self_only")):
            raise DslError(
                f"{here}: a replace_lose_game static exiles only its own source "
                f"('objects': {{'zone': 'battlefield', 'self_only': true}})"
            )
    if not _effects_move_source(model.effects):
        raise DslError(
            f"{where}: replace_lose_game's effects must exile this permanent -- "
            f"a source left on the battlefield would replace the same loss again "
            f"at every state-based check"
        )
    if model.affects_player not in (None, "you"):
        raise DslError(
            f"{where}: replace_lose_game replaces its controller's loss; "
            f"'affects_player' is 'you', not {model.affects_player!r}"
        )
    if model.affects is not None or model.amount is not None:
        raise DslError(
            f"{where}: replace_lose_game takes 'effects', 'affects_player' and an "
            f"optional 'condition', and no 'affects' or 'amount'"
        )


def _compile_static(model: AbilityModel, index: int, where: str) -> Ability:
    if model.effect is None:
        raise DslError(f"{where}: static abilities need an 'effect' name")
    if model.effect == "prevent_damage":
        # Exactly one of the two, because absorb N and a total shield are
        # different rules rather than two sizes of one. Absorb 0 prevents
        # nothing and would load, print the line and never fire; a total shield
        # beside a number is two answers to one question, and nothing would say
        # which won.
        if model.prevent_all and model.amount is not None:
            raise DslError(
                f"{where}: 'prevent_damage' takes 'prevent_all' or an 'amount', not "
                f"both -- absorb N is a per-source cap (702.63a) and a total shield "
                f"is not a larger one"
            )
        if not model.prevent_all and model.amount is None:
            raise DslError(
                f"{where}: 'prevent_damage' needs an 'amount' -- absorb N -- or "
                f"'prevent_all' for 'prevent all damage'"
            )
        # `affects_player` is the seat-side recipient: "if a creature would
        # deal damage to **you**, prevent 1 of that damage" (Orbs of Warding).
        # Absorb only. "Prevent all damage that would be dealt to you" is a
        # different static no card here prints, and a flag nothing reads on the
        # player half would be a printed line that does nothing.
        if model.affects_player is not None and model.prevent_all:
            raise DslError(
                f"{where}: 'prevent_damage' over a player takes an 'amount' -- "
                f"'prevent N of that damage' -- not 'prevent_all'"
            )
        if model.affects is None and model.affects_player is None:
            raise DslError(
                f"{where}: 'prevent_damage' needs 'affects' (permanents) and/or "
                f"'affects_player' (a seat) -- whose damage is prevented"
            )
        # `damage_source` is the dealer -- "a source an opponent controls"
        # (Heart-Shaped Herb), "a creature" (Orbs). Read on the player half
        # alone, by `player_statics.prevented_player_damage`; beside `affects`
        # it would narrow one half of the static and silently not the other.
        if model.damage_source is not None:
            if model.affects is not None or model.affects_player is None:
                raise DslError(
                    f"{where}: 'prevent_damage' reads 'damage_source' only for "
                    f"damage to a player -- it needs 'affects_player' and no "
                    f"'affects'"
                )
            _validate_damage_source(model.damage_source, where)
        if model.counter is not None:
            # "Prevent that damage and put that many +1/+1 counters on it"
            # (Panther Habit). Only on the total shield: absorb N prevents part
            # of each instance, and "that many" of a partial prevention is a
            # sentence no card prints. Only +1/+1, because the engine applies
            # this replacement ahead of every other prevention and after any
            # doubling (616.1, `primitives.damage_permanent`) -- the order the
            # damaged creature's controller picks when the counters help them,
            # and the wrong order for a kind that hurts.
            if not model.prevent_all:
                raise DslError(
                    f"{where}: 'prevent_damage' turns damage into counters only "
                    f"with 'prevent_all' -- \"prevent that damage and put that "
                    f"many counters on it\" prevents all of it"
                )
            if model.counter != "+1/+1":
                raise DslError(
                    f"{where}: 'prevent_damage' puts only '+1/+1' counters for "
                    f"the damage it prevents, not {model.counter!r}"
                )
        if model.remove_counters is not None:
            # "Prevent that damage and remove a +1/+1 counter from it"
            # (Unbreathing Horde). The removing mirror of `counter`, and part
            # of the same prevention (615) rather than a trigger: a fixed
            # number however much damage is prevented. Only on the total
            # shield, which is what "prevent that damage" is; never beside
            # `counter`, two riders on one replacement no card prints. Only
            # +1/+1, because the engine applies this shield *after* every
            # other prevention (616.1, `primitives.damage_permanent`) -- the
            # order the damaged creature's controller picks when losing the
            # counter hurts them, and the wrong order for a kind whose loss
            # helps.
            spec = model.remove_counters
            if not model.prevent_all:
                raise DslError(
                    f"{where}: 'prevent_damage' removes counters only with "
                    f"'prevent_all' -- \"prevent that damage and remove a "
                    f"counter\" prevents all of it"
                )
            if model.counter is not None:
                raise DslError(
                    f"{where}: 'prevent_damage' takes 'counter' (put that many) "
                    f"or 'remove_counters', not both"
                )
            unknown = set(spec) - {"counter", "amount"}
            if unknown:
                raise DslError(
                    f"{where}.remove_counters: unsupported keys {sorted(unknown)} "
                    f"-- it takes 'counter' and 'amount'"
                )
            if spec.get("counter") != "+1/+1":
                raise DslError(
                    f"{where}.remove_counters: 'prevent_damage' removes only "
                    f"'+1/+1' counters, not {spec.get('counter')!r}"
                )
            amount = spec.get("amount", 1)
            if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
                raise DslError(
                    f"{where}.remove_counters.amount: a whole number of at least "
                    f"one, not {amount!r} -- the shield removes a fixed number, "
                    f"not 'that many'"
                )
        if model.effects:
            # "If damage would be dealt to Khârn the Betrayer, prevent that
            # damage and an opponent of your choice gains control of it." The
            # 615.5 rider, run off the stack right after each prevention by
            # `primitives.damage_permanent`. Only on a total shield over
            # permanents -- "prevent that damage" is all of it, and the player
            # half reads no rider -- and never beside `counter` or
            # `remove_counters`, two riders on one replacement no card prints.
            if not model.prevent_all or model.affects is None or model.affects_player:
                raise DslError(
                    f"{where}: 'prevent_damage' takes 'effects' only with "
                    f"'prevent_all' over 'affects' (permanents) -- \"prevent that "
                    f"damage and …\" prevents all of the damage to a permanent"
                )
            if model.counter is not None or model.remove_counters is not None:
                raise DslError(
                    f"{where}: 'prevent_damage' takes one of 'counter', "
                    f"'remove_counters' or 'effects', not two"
                )
            for i, effect in enumerate(model.effects):
                _validate_effect(effect, f"{where}.effects[{i}]", {})
    if model.remove_counters is not None and model.effect != "prevent_damage":
        raise DslError(
            f"{where}: 'remove_counters' is read only by the 'prevent_damage' static"
        )
    if model.noncombat_only:
        # "Prevent all **noncombat** damage that would be dealt to other
        # creatures you control" (Crystal Barricade): the mirror of
        # `combat_only`, read by every `prevent_damage` reader and by nothing
        # else, so anywhere else it is a printed line that does nothing.
        if model.effect != "prevent_damage":
            raise DslError(
                f"{where}: 'noncombat_only' is read only by the 'prevent_damage' "
                f"static, not by {model.effect!r}"
            )
        if model.combat_only:
            raise DslError(
                f"{where}: 'prevent_damage' takes 'combat_only' or "
                f"'noncombat_only', not both -- together they prevent nothing"
            )
    if model.prevent_all and model.effect != "prevent_damage":
        # A flag nothing reads is a printed line that does nothing.
        raise DslError(f"{where}: 'prevent_all' is read only by 'prevent_damage'")
    if model.effect == "crew_power_bonus" and model.amount is None:
        # "As though its power were 0 greater" is not a printed sentence, and a
        # bonus of nothing would load, print the Pilot's line, and crew exactly
        # as a vanilla 1/1 does -- the token wearing most of a card.
        raise DslError(
            f"{where}: 'crew_power_bonus' needs an 'amount' -- "
            f"crews Vehicles as though its power were N greater"
        )
    if model.effect not in STATIC_EFFECTS:
        raise DslError(
            f"{where}: unknown static effect {model.effect!r} (implemented: {sorted(STATIC_EFFECTS)})"
        )
    if model.effect == "replace_lose_game":
        _validate_lose_game_replacement(model, where)
    elif model.effect == "replace_empty_draw" and model.effects:
        # "If you would draw a card while your library has no cards in it,
        # instead return a creature card from your graveyard to the
        # battlefield. If you can't, you lose the game" (Out of the Tombs).
        # The effects run as the static's controller, so "you" in them is the
        # drawing player only when the static names its controller.
        if model.affects_player != "you":
            raise DslError(
                f"{where}: replace_empty_draw with 'effects' replaces its "
                f"controller's draw, whose 'you' the effects mean; "
                f"'affects_player' is 'you', not {model.affects_player!r}"
            )
        for i, effect in enumerate(model.effects):
            _validate_effect(effect, f"{where}.effects[{i}]", {})
    elif model.effects and model.effect != "prevent_damage":
        raise DslError(f"{where}: static abilities cannot have 'effects'")
    _validate_static_subtypes(model, where)

    for key in ("affects", "blockers", "attackers", "cause_filter", "affects_spells"):
        _check_mana_cost_key(getattr(model, key, None), f"{where}.{key}")
        if key == "affects":
            check_literal_mana_value_key(model.affects, f"{where}.affects")
        # `power`/`toughness` is a comparison wherever a static filter names
        # one, and `affects_spells` is in this list for the same reason it is
        # in the line above: a key its own set does not carry cannot appear, so
        # the check costs nothing and the loop stays one list. `blockers` alone
        # may compare against the source's power (Aura Gnarlid): it is read
        # outside the layer pipeline, and only on a `block_restriction`.
        _check_pt_keys(
            getattr(model, key, None), f"{where}.{key}", source_power=key == "blockers"
        )
        validate_colorless_key(getattr(model, key, None), f"{where}.{key}")
        validate_enchanted_by_key(getattr(model, key, None), f"{where}.{key}")
        validate_has_counters_key(getattr(model, key, None), f"{where}.{key}")
        _check_attached_to_key(getattr(model, key, None), f"{where}.{key}")
    if model.affects is not None:
        _check_static_affects(model.affects, where, f"{where}.affects")
        _check_derived_types(model.affects, model.effect, f"{where}.affects")
    if model.effect == "block_restriction":
        # Exactly one of the two forms, because they are evaluated at different
        # moments and a static carrying neither is an evasion ability that
        # evades nothing -- which loads clean and shows nothing on the board.
        forms = (
            (model.blockers is not None)
            + bool(model.require_all)
            + (model.max_blockers is not None)
            + (model.min_blockers is not None)
        )
        if forms != 1:
            raise DslError(
                f"{where}: block_restriction needs exactly one of 'blockers' "
                f"(a filter on the would-be blocker), 'require_all', 'max_blockers' "
                f"or 'min_blockers'"
            )
        # "More than one" is the printed floor; zero would be "can't be
        # blocked", which is a different static and a different card.
        if model.max_blockers is not None and (
            isinstance(model.max_blockers, bool) or model.max_blockers < 1
        ):
            raise DslError(
                f"{where}: block_restriction 'max_blockers' is a positive integer, "
                f"got {model.max_blockers!r}"
            )
        # "Except by two or more creatures" is menace, a keyword other cards
        # count ("creatures with menace"), so the static would be a near miss
        # of it; one would restrict nothing.
        if model.min_blockers is not None and (
            isinstance(model.min_blockers, bool) or model.min_blockers < 3
        ):
            raise DslError(
                f"{where}: block_restriction 'min_blockers' is an integer of at least 3 "
                f"(two is the menace keyword), got {model.min_blockers!r}"
            )
        if model.blockers is not None:
            unknown = set(model.blockers) - STATIC_FILTER_KEYS
            if unknown:
                raise DslError(
                    f"{where}: block_restriction 'blockers' may only read printed "
                    f"characteristics; unsupported keys {sorted(unknown)}"
                )
            _check_owner_key(model.blockers, f"{where}.blockers")
    elif model.effect == "lure":
        # "All Walls able to block this creature do so": `blockers` narrows who
        # owes the block, and is optional -- without it every creature does.
        # The counting forms restrict a declaration and require nothing.
        if model.require_all or model.max_blockers is not None or model.min_blockers is not None:
            raise DslError(
                f"{where}: lure takes only 'affects' and 'blockers'; "
                f"'require_all'/'max_blockers'/'min_blockers' are block_restriction's"
            )
        if model.blockers is not None:
            unknown = set(model.blockers) - STATIC_FILTER_KEYS
            if unknown:
                raise DslError(
                    f"{where}: lure 'blockers' may only read printed "
                    f"characteristics; unsupported keys {sorted(unknown)}"
                )
            _check_owner_key(model.blockers, f"{where}.blockers")
    elif (
        model.blockers is not None
        or model.require_all
        or model.max_blockers is not None
        or model.min_blockers is not None
    ):
        raise DslError(
            f"{where}: 'blockers'/'require_all'/'max_blockers'/'min_blockers' only mean "
            f"anything on a block_restriction static ('blockers' also on lure), "
            f"not on {model.effect!r}"
        )
    if model.effect == "can_block_only":
        # Without a filter the static says "can block only creatures", which
        # is no restriction at all -- a printed line that loads and does
        # nothing. An empty one is the same sentence.
        if not model.attackers:
            raise DslError(
                f"{where}: can_block_only needs a non-empty 'attackers' filter "
                f"-- the attackers the creature may block"
            )
        unknown = set(model.attackers) - STATIC_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}: can_block_only 'attackers' may only read printed "
                f"characteristics; unsupported keys {sorted(unknown)}"
            )
        # The filter's source is the blocker's side of the table, and a
        # creature never blocks itself: `self_only` would refuse every block,
        # which is `cant_block`, and `exclude_self` would exclude nothing.
        for key in ("self_only", "exclude_self"):
            if key in model.attackers:
                raise DslError(
                    f"{where}: can_block_only 'attackers' cannot use {key!r} -- "
                    f"the source is never the attacker it blocks"
                )
        _check_owner_key(model.attackers, f"{where}.attackers")
    elif model.attackers is not None:
        raise DslError(
            f"{where}: 'attackers' only means anything on a can_block_only "
            f"static, not on {model.effect!r}"
        )
    if model.effect == "double_triggers":
        # The cause clause is the half a card may omit, and omitting it means
        # "any cause" -- so a typo in an event name must not read as one.
        for name in model.cause_events or ():
            if name not in TRIGGER_EVENTS:
                raise DslError(
                    f"{where}.cause_events: unknown trigger event {name!r} "
                    f"(implemented: {sorted(TRIGGER_EVENTS)})"
                )
        if model.cause_combat_damage_to_player and (
            model.cause_events is not None or model.cause_filter is not None
        ):
            # The flag *is* the event clause -- four event shapes, each asked
            # whether a player was dealt combat damage -- and a `cause_filter`
            # has no single subject to read on a batch of damagers.
            raise DslError(
                f"{where}: 'cause_combat_damage_to_player' names the cause by "
                f"itself; it does not combine with 'cause_events' or 'cause_filter'"
            )
        if model.cause_filter is not None:
            unknown = set(model.cause_filter) - STATIC_FILTER_KEYS
            if unknown:
                raise DslError(
                    f"{where}.cause_filter: unknown keys {sorted(unknown)}; a cause "
                    f"is matched against the printed face of the event's subject"
                )
            # And it is matched by `matches_card_filter`, so the static keys
            # that function never reads (`owner` until Tome of Legends,
            # `attacking`, `not_keywords`, the count heads) would load here
            # and be ignored.
            validate_trigger_filter(model.cause_filter, f"{where}.cause_filter")
    elif (
        model.cause_events
        or model.cause_controller
        or model.cause_filter
        or model.cause_combat_damage_to_player
    ):
        raise DslError(
            f"{where}: a cause clause only means something to 'double_triggers', "
            f"not to {model.effect!r}"
        )

    if model.effect in ("cant_attack_alone", "cant_block_alone") and model.affects is None:
        # `characteristics._matches` reads a missing filter as "matches
        # nothing", so an "…alone" static without one is a printed restriction
        # that restricts nobody -- it loads clean, shows on the card and never
        # fires. Every printed one of these is self-referential, so what the
        # card wants is `{"self_only": true}`; saying it is the point.
        raise DslError(
            f"{where}: {model.effect} needs an 'affects' filter -- "
            f'{{"self_only": true}} for the creature that carries it'
        )
    if model.effect == "attack_despite_defender" and model.affects is None:
        # A missing filter matches nothing: the waiver would load and let no
        # wall attack. Weathered Sentinels' is `{"self_only": true}`, Felothar's
        # `{"types": ["Creature"]}`.
        raise DslError(
            f"{where}: attack_despite_defender needs an 'affects' filter -- "
            f'{{"self_only": true}}, or {{"types": ["Creature"]}} for creatures you control'
        )
    if model.effect == "combat_damage_by_toughness" and model.affects is None:
        # A missing filter matches nothing, so the substitution would load,
        # print and change no creature's damage. Every printed one names its
        # creatures: `{"types": ["Creature"]}` for "each creature you control",
        # with `controller: "any"` for Baldin's "each creature".
        raise DslError(
            f"{where}: combat_damage_by_toughness needs an 'affects' filter -- "
            f'e.g. {{"types": ["Creature"]}} for each creature you control'
        )
    if model.effect == "assign_damage_as_though_unblocked" and model.affects is None:
        # A missing filter matches nothing, so the option would load, print
        # and never be offered. Thorn Elemental's is `{"self_only": true}`,
        # Indomitable Might's `{"attached": true}`.
        raise DslError(
            f"{where}: assign_damage_as_though_unblocked needs an 'affects' filter -- "
            f'{{"self_only": true}} for the creature that carries it, '
            f'{{"attached": true}} for an Aura or Equipment'
        )
    if model.effect == "cant_attack_you" and model.affects is None:
        # Same refusal, one step further: a missing filter matches nothing, so a
        # filterless `cant_attack_you` is a wall nobody bounces off. And the
        # filter is the *whole* of what the sentence says -- "**Inklings** can't
        # attack you" -- where the seat it protects is never written down,
        # because it is always the permanent's own controller. Note the printed
        # line names those creatures wherever they are, so what these cards want
        # is `controller: "any"`, exactly as `cant_attack` and `attack_tax` do.
        raise DslError(
            f"{where}: cant_attack_you needs an 'affects' filter naming the "
            f"creatures it stops -- e.g. "
            f'{{"controller": "any", "subtypes": ["Inkling"]}}'
        )
    if model.effect == "cant_attack_attacked_players" and model.affects is None:
        # A missing filter matches nothing, so the prohibition would load and
        # stop nobody. Port Razer's line is about itself: `{"self_only": true}`.
        raise DslError(
            f"{where}: cant_attack_attacked_players needs an 'affects' filter naming "
            f'the creatures it stops -- e.g. {{"self_only": true}}'
        )
    if model.effect == "goaded" and model.affects is None:
        # A missing filter matches nothing, so a filterless goad goads nobody:
        # the Aura loads, prints "is goaded" and compels no attack. Every
        # printed one names the creature it is attached to.
        raise DslError(
            f"{where}: goaded needs an 'affects' filter naming the creatures it "
            f'goads -- e.g. {{"attached": true}} for the enchanted creature'
        )
    if model.effect == "control":
        _validate_control_static(model, where)
    elif model.controller is not None:
        # A seat nothing reads is a printed line that does nothing.
        raise DslError(
            f"{where}: 'controller' only means anything on a control static, "
            f"not on {model.effect!r}"
        )
    if model.effect == "cant_sacrifice" and model.affects is None:
        # A missing filter matches nothing, so a filterless prohibition protects
        # nobody -- the card loads, prints "can't be sacrificed" and does not.
        # Never the whole board: no printed card says that, and the wildcard
        # reading of an absent filter would turn a one-permanent clause into a
        # two-sided lock on every sacrifice outlet in the game.
        raise DslError(
            f"{where}: cant_sacrifice as a static needs an 'affects' filter "
            f'naming what it protects -- e.g. {{"attached": true}} for '
            f"Assault Suit's equipped creature"
        )
    if model.effect == "cast_from_library_top" and not (
        model.pay_life_instead or model.affects_spells is not None
    ):
        # Bolas's Citadel's price or Thundermane Dragon's filter. Neither is
        # every spell in the deck castable off the top at its printed cost: a
        # different and much stronger card, and one that would look entirely
        # normal with either half forgotten.
        raise DslError(
            f"{where}: cast_from_library_top needs 'pay_life_instead' or an "
            f"'affects_spells' filter -- the permission without its price or its "
            f"filter is a different card"
        )
    if model.pay_life_instead and model.effect not in (
        "cast_from_library_top",
        "cast_from_graveyard",
    ):
        # The price of the two casting permissions that print it, Bolas's
        # Citadel's and Eye of Duskmantle's, and read by nothing else.
        raise DslError(
            f"{where}: 'pay_life_instead' prices a cast_from_library_top or "
            f"cast_from_graveyard permission; nothing reads it on {model.effect!r}"
        )
    if model.escape is not None and model.effect != "cast_from_graveyard":
        raise DslError(
            f"{where}: 'escape' prices a cast_from_graveyard permission; nothing "
            f"reads it on {model.effect!r}"
        )
    if model.grants_retrace and model.effect != "cast_from_graveyard":
        raise DslError(
            f"{where}: 'grants_retrace' makes a cast_from_graveyard permission "
            f"retrace; nothing reads it on {model.effect!r}"
        )
    if model.per_permanent_type:
        # Muldrotha, the Gravetide. Read by the two graveyard permissions'
        # meters and by nothing else.
        if model.effect not in ("cast_from_graveyard", "play_lands_from_graveyard"):
            raise DslError(
                f"{where}: 'per_permanent_type' meters a cast_from_graveyard or "
                f"play_lands_from_graveyard permission; nothing reads it on "
                f"{model.effect!r}"
            )
        for key, present in (
            ("max_per_turn", model.static_max_per_turn is not None),
            ("grants_flashback", model.grants_flashback),
            ("escape", model.escape is not None),
            ("grants_retrace", model.grants_retrace),
            ("pay_life_instead", model.pay_life_instead),
        ):
            if present:
                raise DslError(
                    f"{where}: 'per_permanent_type' beside '{key}' -- the meter is "
                    f"one use of each permanent type a turn, at the printed price"
                )
    if model.max_mana_value is not None and model.effect != "spells_have_cascade":
        raise DslError(
            f"{where}: 'max_mana_value' is the ceiling on a spells_have_cascade "
            f"static; nothing reads it on {model.effect!r}"
        )
    if model.cast_gains_keywords and model.effect != "cast_from_library_top":
        raise DslError(
            f"{where}: 'cast_gains_keywords' is the rider on a spell cast through "
            f"a cast_from_library_top permission; nothing reads it on {model.effect!r}"
        )
    for k in model.cast_gains_keywords:
        if k not in KNOWN_KEYWORDS:
            raise DslError(f"{where}.cast_gains_keywords: unknown keyword {k!r}")
    refuse_numbered_grant(model.cast_gains_keywords, f"{where}.cast_gains_keywords")
    if model.effect == "cast_from_graveyard" and "graveyard" in model.active_zones:
        # "You may cast **this card** from your graveyard as long as you control
        # a Zombie" -- Gravecrawler. The card's own permission, read off it by
        # `player_statics.own_graveyard_cast_permission` while it sits in its
        # owner's graveyard. It covers the card carrying it and nothing else,
        # so a filter naming other spells would be a promise no reader keeps;
        # and it has nothing to meter, because each use takes the card -- and
        # the permission -- out of the graveyard.
        if list(model.active_zones) != ["graveyard"]:
            raise DslError(
                f"{where}: a cast_from_graveyard permission printed on the card it "
                f"frees is active in the graveyard alone, not in {model.active_zones}"
            )
        if model.affects_player != "you":
            raise DslError(
                f"{where}: a card's own graveyard permission is its owner's -- "
                f"'affects_player' must be 'you'"
            )
        stray = [
            key
            for key, present in (
                ("affects_spells", model.affects_spells is not None),
                ("affects", model.affects is not None),
                ("max_per_turn", model.static_max_per_turn is not None),
                ("grants_flashback", model.grants_flashback),
                ("enters_tapped", model.enters_tapped),
                ("arrived_this_turn_from", model.arrived_this_turn_from is not None),
                ("surveilled_this_turn", model.surveilled_this_turn),
                ("graveyard_arrival_this_turn", model.graveyard_arrival_this_turn is not None),
                ("pay_life_instead", model.pay_life_instead),
                ("escape", model.escape is not None),
                ("grants_retrace", model.grants_retrace),
                ("per_permanent_type", model.per_permanent_type),
            )
            if present
        ]
        if stray:
            raise DslError(
                f"{where}: a cast_from_graveyard static with active_zones "
                f"['graveyard'] is the card's own permission to cast itself; "
                f"nothing reads {stray} on it"
            )
    elif model.effect == "cast_from_graveyard":
        # Both halves required, for `spell_cost_reduction`'s reason: a
        # permission that named no card type would let every spell out of the
        # graveyard, and one with no `max_per_turn` would be an unbounded engine
        # rather than the printed "once during each of your turns".
        if model.affects_spells is None:
            raise DslError(
                f"{where}: cast_from_graveyard needs 'affects_spells' naming which "
                f"spells it lets out -- without one it frees the whole graveyard"
            )
        unknown = set(model.affects_spells) - SPELL_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a card in a graveyard has a printed face "
                f"and an owner and no board state; unsupported keys {sorted(unknown)}"
            )
        if model.affects is not None:
            raise DslError(
                f"{where}: cast_from_graveyard filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if model.pay_life_instead and model.grants_flashback:
            raise DslError(
                f"{where}: 'pay_life_instead' beside 'grants_flashback' is a second "
                f"price for the same cast -- flashback's cost is the mana cost"
            )
        if model.escape is not None:
            # Underworld Breach. Escape is its own price and its own brake:
            # each cast exiles other cards, so no per-turn cap is printed and
            # none is needed, and it is neither flashback (the card comes back)
            # nor a life price.
            validate_escape_rider(model.escape, f"{where}.escape")
            for key, present in (
                ("grants_flashback", model.grants_flashback),
                ("pay_life_instead", model.pay_life_instead),
                ("grants_retrace", model.grants_retrace),
            ):
                if present:
                    raise DslError(
                        f"{where}: '{key}' beside 'escape' is a second price for "
                        f"the same cast"
                    )
        elif model.grants_retrace:
            # Deeproot Historian. Retrace is its own price and its own brake:
            # each cast discards a land card, so no per-turn cap is printed and
            # none is needed, and it is neither flashback (the card comes back)
            # nor a life price.
            for key, present in (
                ("grants_flashback", model.grants_flashback),
                ("pay_life_instead", model.pay_life_instead),
            ):
                if present:
                    raise DslError(
                        f"{where}: '{key}' beside 'grants_retrace' is a second "
                        f"price for the same cast"
                    )
        elif (
            not model.static_max_per_turn
            and not model.grants_flashback
            and not model.surveilled_this_turn
            and not model.per_permanent_type
        ):
            # `grants_flashback` IS the rate limit, and a different one: each
            # card is exiled as it resolves, so the permission spends itself
            # card by card rather than being metered per turn. Lier prints no
            # per-turn cap and needs none -- your graveyard runs out.
            #
            # `surveilled_this_turn` is a third: each cast takes a surveilled
            # card out of the graveyard, and a card that comes back is a new
            # object nobody surveilled (400.7), so the turn's surveils are the
            # cap. Eye of Duskmantle prints none.
            raise DslError(
                f"{where}: cast_from_graveyard needs 'max_per_turn' or "
                f"'grants_flashback' -- "
                f"'once during each of your turns' is the whole rate limit, and "
                f"without it the permission is an unbounded engine"
            )
    elif model.effect == "play_lands_from_graveyard" and (
        model.affects_spells is not None or model.affects is not None
    ):
        # "You may play **Desert** lands from your graveyard" -- Hazezon,
        # Shaper of Sand. Optional, because Crucible of Worlds prints no
        # filter: omitted it frees every land, written it frees only a land
        # whose printed face matches, read per card by
        # `player_statics.graveyard_land_play_allows`. `controller` is refused
        # because `affects_player` already says whose land drop widens, and an
        # empty filter would read as the unfiltered Crucible.
        if model.affects is not None:
            raise DslError(
                f"{where}: play_lands_from_graveyard filters the graveyard's "
                f"lands with 'affects_spells', not 'affects' (which picks out "
                f"permanents)"
            )
        if not model.affects_spells:
            raise DslError(f"{where}.affects_spells: an empty filter would free every land")
        unknown = set(model.affects_spells) - (SPELL_FILTER_KEYS - {"controller"})
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a card in a graveyard has a printed face "
                f"and no board state, and `affects_player` already names the "
                f"player; unsupported keys {sorted(unknown)}"
            )
    elif model.effect == "cant_cast_spells" and model.affects_spells is not None:
        # "Your opponents can't cast **noncreature** spells" -- Narset
        # Transcendent's emblem. Optional, because Voice of Victory prints no
        # filter: an omitted one is the total lock, a written one narrows it.
        # `controller` is refused because `affects_player` already says whose
        # casts are stopped, and a second answer could only restate it or
        # contradict it.
        unknown = set(model.affects_spells) - CAST_LOCK_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell being cast has a printed face "
                f"and no board state, and `affects_player` already names the "
                f"caster; unsupported keys {sorted(unknown)}"
            )
        if "mana_value" in model.affects_spells:
            # Brisela. A literal number, because the face is matched with no
            # context to evaluate a value spec in -- and an unknown operator
            # here would otherwise surface mid-game as a crash on a cast.
            wanted = model.affects_spells["mana_value"]
            ok = isinstance(wanted, int) and not isinstance(wanted, bool)
            if isinstance(wanted, Mapping):
                value = wanted.get("value")
                ok = (
                    set(wanted) <= {"op", "value"}
                    and wanted.get("op", ">=") in ("<", "<=", ">", ">=", "=", "==", "!=")
                    and isinstance(value, int)
                    and not isinstance(value, bool)
                )
            if not ok:
                raise DslError(
                    f"{where}.affects_spells.mana_value: a number, or "
                    f"{{'op': '<=', 'value': 3}} with a literal number"
                )
    elif model.effect == "cast_as_though_flash" and model.affects_spells is not None:
        # "You may cast **artifact** spells as though they had flash" -- Shimmer
        # Myr. Optional, because Vedalken Orrery prints no filter: omitted it
        # reaches every spell, written it reaches only a matching one, read by
        # `casting._timing_ok` against the face being cast. `controller` is
        # refused because `affects_player` already names the caster, and an
        # empty filter would read as the unfiltered Orrery.
        if not model.affects_spells:
            raise DslError(f"{where}.affects_spells: an empty filter would reach every spell")
        unknown = set(model.affects_spells) - (SPELL_FILTER_KEYS - {"controller"})
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell being cast has a printed face "
                f"and no board state, and `affects_player` already names the "
                f"caster; unsupported keys {sorted(unknown)}"
            )
    elif model.effect == "spend_mana_as_any_color" and model.affects_spells is not None:
        # "…to cast **planeswalker** spells" -- Oath of Nissa. Optional, because
        # Chromatic Orrery prints no filter: omitted it loosens every cost the
        # player pays, written it loosens only the cast of a matching spell.
        # `controller` is refused for `cant_cast_spells`'s reason -- the payer
        # is `affects_player` -- and an empty filter would read as unfiltered.
        if not model.affects_spells:
            raise DslError(f"{where}.affects_spells: an empty filter would loosen every cost")
        unknown = set(model.affects_spells) - (SPELL_FILTER_KEYS - {"controller"})
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell being cast has a printed face "
                f"and no board state, and `affects_player` already names the "
                f"payer; unsupported keys {sorted(unknown)}"
            )
    elif model.effect == "free_cast_permission":
        # The same two guards `cast_from_graveyard` makes, and the stakes are
        # higher here than on any other `affects_spells` static: a permission
        # with no filter is Omniscience on every spell in the game rather than
        # the printed "Dragon spells", and it would load clean and print the
        # narrower line. There is no rate limit to require beside it -- the
        # printed sentence has none, and the cards in hand are the limit.
        if model.affects is not None:
            raise DslError(
                f"{where}: free_cast_permission filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if model.affects_spells is None:
            raise DslError(
                f"{where}: free_cast_permission needs 'affects_spells' naming which "
                f"spells it frees -- without one it is Omniscience"
            )
        unknown = set(model.affects_spells) - FREE_CAST_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a card in hand has a printed face "
                f"and a caster and no board state; unsupported keys {sorted(unknown)}"
            )
        if model.affects_spells.get("from_zone", "hand") != "hand":
            raise DslError(
                f"{where}.affects_spells.from_zone: only 'hand' is printed "
                f"(\"from your hand\"); got {model.affects_spells['from_zone']!r}"
            )
    elif model.effect == "grant_warp":
        # `free_cast_permission`'s two guards, and a third the price needs.
        # A grant with no filter is warp on every card in every hand rather
        # than the printed "artifact cards and red creature cards", and it
        # would load clean and print the narrower line.
        if model.affects is not None:
            raise DslError(
                f"{where}: grant_warp filters cards in hand with 'affects_spells', "
                f"not 'affects' (which picks out permanents)"
            )
        if model.affects_spells is None:
            raise DslError(
                f"{where}: grant_warp needs 'affects_spells' naming which cards in "
                f"hand gain warp -- without one every card in the game has it"
            )
        _check_warp_grant_filter(model.affects_spells, f"{where}.affects_spells")
        if not model.warp_cost:
            raise DslError(
                f"{where}: grant_warp needs a 'warp_cost' -- warp is a price, and a "
                f"grant with none is a free cast the card does not print"
            )
        if ManaCost.parse(model.warp_cost).x_count:
            raise DslError(f"{where}: a warp cost with X is not implemented")
    elif model.effect == "grant_evoke":
        # "Elemental permanent spells you cast from your hand gain evoke {4} as
        # you cast them." Ashling, the Limitless. `grant_warp`'s guards for its
        # reasons -- no filter is evoke on every spell rather than the printed
        # "Elemental permanent spells", and no price is a free cast nobody
        # printed. No zone key: the grant is offered from the hand alone, which
        # is the printed "from your hand".
        if model.affects is not None:
            raise DslError(
                f"{where}: grant_evoke filters spells with 'affects_spells', "
                f"not 'affects' (which picks out permanents)"
            )
        if not model.affects_spells:
            raise DslError(
                f"{where}: grant_evoke needs 'affects_spells' naming which spells "
                f"gain evoke -- without one every spell in the game has it"
            )
        _check_warp_grant_filter(model.affects_spells, f"{where}.affects_spells")
        if not model.evoke_cost:
            raise DslError(
                f"{where}: grant_evoke needs an 'evoke_cost' -- evoke is a price, and "
                f"a grant with none is a free cast the card does not print"
            )
        if ManaCost.parse(model.evoke_cost).x_count:
            raise DslError(f"{where}: an evoke cost with X is not implemented")
    elif model.effect == "grant_blitz":
        # "Each creature spell you cast with mana value 4 or greater has blitz.
        # The blitz cost is equal to its mana cost." Henzie "Toolbox" Torre.
        # `grant_warp`'s guards, less the price -- the grant prices each spell
        # at its own mana cost, so there is nothing to write -- and with the
        # literal `mana_value` comparison the printed filter needs. A grant
        # with no filter is blitz on every spell in the game.
        if model.affects is not None:
            raise DslError(
                f"{where}: grant_blitz filters spells with 'affects_spells', "
                f"not 'affects' (which picks out permanents)"
            )
        if not model.affects_spells:
            raise DslError(
                f"{where}: grant_blitz needs 'affects_spells' naming which spells "
                f"have blitz -- without one every spell in the game has it"
            )
        unknown = set(model.affects_spells) - BLITZ_GRANT_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell being cast has a printed face "
                f"and a caster and no board state; unsupported keys {sorted(unknown)}"
            )
        check_literal_mana_value_key(model.affects_spells, f"{where}.affects_spells")
        if "Creature" not in (model.affects_spells.get("types") or ()):
            # 702.152a's riders are a creature's -- haste, "when this creature
            # dies", a sacrifice -- and no printing grants blitz to anything
            # else. A noncreature spell would load and blitz for its own cost.
            raise DslError(
                f"{where}: grant_blitz's 'affects_spells' must name "
                f"types ['Creature'] -- blitz's riders are a creature's"
            )
    elif model.effect == "grant_miracle":
        # `grant_warp`'s guards for its reasons: no filter is miracle on every
        # card in every hand rather than the printed "nonland cards", and no
        # price is a free cast nobody printed ("{0}" is a price, and is written).
        if model.affects is not None:
            raise DslError(
                f"{where}: grant_miracle filters cards in hand with 'affects_spells', "
                f"not 'affects' (which picks out permanents)"
            )
        if model.affects_spells is None:
            raise DslError(
                f"{where}: grant_miracle needs 'affects_spells' naming which cards in "
                f"hand gain miracle -- without one every card in the game has it"
            )
        _check_warp_grant_filter(model.affects_spells, f"{where}.affects_spells")
        if not model.miracle_cost:
            raise DslError(
                f"{where}: grant_miracle needs a 'miracle_cost' -- miracle is a price; "
                f"write \"{{0}}\" for a free one"
            )
        if ManaCost.parse(model.miracle_cost).x_count:
            raise DslError(f"{where}: a miracle cost with X is not implemented")
    elif model.effect == "grant_pay_generic_with":
        # "Nonartifact spells you cast have improvise" -- Inspiring Statuary.
        # `grant_warp`'s guards for its reasons: no filter is the keyword on
        # every spell rather than the printed "nonartifact spells", and no
        # currency is an inert static wearing a printed grant. `controller` is
        # refused because `affects_player` already names the caster.
        if model.affects is not None:
            raise DslError(
                f"{where}: grant_pay_generic_with filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if not model.affects_spells:
            raise DslError(
                f"{where}: grant_pay_generic_with needs 'affects_spells' naming "
                f"which spells gain the keyword -- without one every spell has it"
            )
        unknown = set(model.affects_spells) - (SPELL_FILTER_KEYS - {"controller"})
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell being cast has a printed face "
                f"and no board state, and `affects_player` already names the "
                f"caster; unsupported keys {sorted(unknown)}"
            )
        if model.pay_generic_with is None:
            raise DslError(
                f"{where}: grant_pay_generic_with needs 'pay_generic_with' -- "
                f"'tap_creatures' (convoke), 'tap_artifacts' (improvise) or "
                f"'exile_from_graveyard' (delve)"
            )
    elif model.effect == "granted_alternative_cost":
        # `free_cast_permission`'s guards, for its reason: a grant with no
        # filter re-prices every spell in the game rather than the printed
        # "permanent spells", and it would load clean and print the narrower
        # line. The price is checked with the other costed statics below.
        if model.affects is not None:
            raise DslError(
                f"{where}: granted_alternative_cost filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if model.affects_spells is None:
            raise DslError(
                f"{where}: granted_alternative_cost needs 'affects_spells' naming "
                f"which spells may be cast this way"
            )
        unknown = set(model.affects_spells) - SPELL_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell being cast has a printed face "
                f"and a caster and no board state; unsupported keys {sorted(unknown)}"
            )
    elif model.effect == "spell_cost_reduction":
        # `affects_spells`, not `affects`: this filter is matched against a card
        # in hand while legality prices it, so it may only read the printed
        # face. A static that reduced nothing would load clean and show
        # nothing, so both halves are required.
        if model.affects is not None:
            raise DslError(
                f"{where}: spell_cost_reduction filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if model.affects_spells is None:
            raise DslError(f"{where}: spell_cost_reduction needs 'affects_spells'")
        unknown = set(model.affects_spells) - SPELL_COST_REDUCTION_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell has a printed face and a caster "
                f"and no board state; unsupported keys {sorted(unknown)}"
            )
        _validate_cast_zone_keys(model.affects_spells, f"{where}.affects_spells")
        # "Spells you cast but don't own": only the literal word. `false` would
        # load clean and say nothing, and a string would read as true.
        if "not_owned" in model.affects_spells and model.affects_spells["not_owned"] is not True:
            raise DslError(
                f"{where}.affects_spells.not_owned: 'spells you cast but don't own' "
                f"is written true or left out; got {model.affects_spells['not_owned']!r}"
            )
        if model.amount is None:
            raise DslError(
                f"{where}: spell_cost_reduction needs an 'amount' -- a reduction "
                f"of nothing is not a card"
            )
        # A surcharge written as a negative discount, in either of the two
        # spellings a card would use -- `-3` and `{"const": -3}`. It would load
        # clean and tax nothing: `cost_reduction.cost_reduction` subtracts this total and
        # clamps the result at zero, so -3 rounds away to "costs the printed
        # price" and the card prints a line it does not perform. Only a written
        # literal is checked, because that is the only one a load-time pass can
        # see; a `count` cannot go negative, and nothing else here is signed.
        # `spell_cost_increase` is the effect that means this, and it is not
        # mana -- see its branch below.
        flat = model.amount
        if isinstance(flat, Mapping) and set(flat) == {"const"}:
            flat = flat["const"]
        if isinstance(flat, int) and not isinstance(flat, bool) and flat < 0:
            raise DslError(
                f"{where}.amount: a reduction cannot be negative; the total is "
                f"subtracted and clamped at zero, so {flat} would tax "
                f"nothing at all. A spell that costs *more* is "
                f"'spell_cost_increase'"
            )
        _validate_static_value(model.amount, f"{where}.amount")
    elif model.effect == "spells_cant_be_countered":
        # "**Creature** spells **you control** can't be countered" -- Rhythm of
        # the Wild, Vexing Shusher, Cavern of Souls' named half. The narrowed
        # form of Lier's symmetrical line, and `_shielded_by_a_static` has read
        # this filter all along; only this validator refused to let a card write
        # one, which made every narrowed printing of the sentence unsayable and
        # the whole family look like Lier's.
        #
        # Optional, because Lier really does print no filter: "spells can't be
        # countered", everyone's, which is the card's whole reputation. An
        # omitted filter is therefore *wider* than any written one, not a
        # defaulted narrow one.
        if model.affects is not None:
            raise DslError(
                f"{where}: spells_cant_be_countered filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if model.affects_spells is not None:
            unknown = set(model.affects_spells) - SPELL_FILTER_KEYS
            if unknown:
                raise DslError(
                    f"{where}.affects_spells: a spell has a printed face and a "
                    f"caster and no board state; unsupported keys {sorted(unknown)}"
                )
    elif model.effect == "spells_have_cascade":
        # Abaddon the Despoiler. The filter is a spell being cast -- its printed
        # face and the zone it was cast from -- and the seat is always the
        # static's controller ("spells **you** cast"), so a `controller` would
        # be read by nothing. Required, because an unfiltered one is every
        # spell you cast cascading, which no card prints.
        if model.affects is not None:
            raise DslError(
                f"{where}: spells_have_cascade filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if not model.affects_spells:
            raise DslError(f"{where}: spells_have_cascade needs 'affects_spells'")
        allowed = (SPELL_FILTER_KEYS - {"controller"}) | {"from_zone", "not_from_zone"}
        unknown = set(model.affects_spells) - allowed
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell you cast has a printed face and "
                f"an origin zone; unsupported keys {sorted(unknown)}"
            )
        _validate_cast_zone_keys(model.affects_spells, f"{where}.affects_spells")
        for key in ("types", "any_types", "not_types"):
            for t in model.affects_spells.get(key) or ():
                if t not in KNOWN_TYPES:
                    raise DslError(f"{where}.affects_spells.{key}: unknown card type {t!r}")
        if model.max_mana_value is not None:
            _validate_static_value(model.max_mana_value, f"{where}.max_mana_value")
        if model.amount is not None:
            raise DslError(
                f"{where}: spells_have_cascade takes no 'amount' -- the ceiling is "
                f"'max_mana_value'"
            )
    elif model.effect == "spell_cost_increase":
        # Terror of the Peaks. The same filter the reduction takes, read the
        # same way and refused on the same grounds -- a tax that named no spell
        # would price every cast in the game.
        if model.affects is not None:
            raise DslError(
                f"{where}: spell_cost_increase filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
        if model.affects_spells is None:
            raise DslError(
                f"{where}: spell_cost_increase needs 'affects_spells' naming whose "
                f"spells it taxes -- without one it prices every cast in the game"
            )
        unknown = set(model.affects_spells) - SPELL_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: a spell has a printed face and a caster "
                f"and no board state; unsupported keys {sorted(unknown)}"
            )
        if model.amount is not None:
            # The size is on the `cost` node, because the tax is not mana.
            # An `amount` here would be read by nothing and would look, on the
            # card, exactly like the number being charged.
            raise DslError(
                f"{where}: spell_cost_increase is priced by its 'cost', not by an "
                f"'amount' -- an 'amount' here would be read by nothing"
            )
    elif model.effect == "cast_from_library_top" and model.affects_spells is not None:
        # "You may cast **creature spells with power 4 or greater** from the top
        # of your library" -- Thundermane Dragon. Matched against the top card
        # by `player_statics.library_top_cast_permissions`; `controller` is
        # refused because `affects_player` already names the caster, and an
        # empty filter would read as every spell -- the unpriced permission the
        # guard above refuses.
        if not model.affects_spells:
            raise DslError(f"{where}.affects_spells: an empty filter would reach every spell")
        unknown = set(model.affects_spells) - LIBRARY_TOP_CAST_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_spells: the top card of a library has a printed "
                f"face and no board state, and `affects_player` already names the "
                f"caster; unsupported keys {sorted(unknown)}"
            )
        _check_library_top_cast_branches(model.affects_spells, f"{where}.affects_spells")
        if model.affects is not None:
            raise DslError(
                f"{where}: cast_from_library_top filters spells with "
                f"'affects_spells', not 'affects' (which picks out permanents)"
            )
    elif model.affects_spells is not None:
        raise DslError(
            f"{where}: 'affects_spells' only means anything on a "
            f"spell_cost_reduction or spell_cost_increase static, not on "
            f"{model.effect!r}"
        )
    if model.effect == "ability_cost_reduction":
        # Which abilities, and how much less. Both required: a discount that
        # names no class reaches every activated ability on the table, and one
        # with no amount loads clean and discounts nothing. Either way the card
        # prints a line it does not perform.
        if not model.affects_abilities:
            raise DslError(
                f"{where}: ability_cost_reduction needs 'affects_abilities' -- "
                f"the class of ability it discounts, e.g. {{'equip': true}}"
            )
        unknown = set(model.affects_abilities) - ABILITY_CLASS_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_abilities: unknown ability classes "
                f"{sorted(unknown)} (implemented: {sorted(ABILITY_CLASS_KEYS)})"
            )
        if model.affects_abilities.get("non_mana"):
            # Read only by the tax: no printed discount says "unless they're
            # mana abilities", and one that loaded would have no test behind it.
            raise DslError(
                f"{where}.affects_abilities: 'non_mana' is an ability_cost_increase "
                f"class (Tithe Taker); ability_cost_reduction does not read it"
            )
        if model.amount is None:
            raise DslError(
                f"{where}: ability_cost_reduction needs an 'amount' -- how much "
                f"less the ability costs to activate"
            )
        who = model.activated_by or "you"
        if who not in ("you", "opponent", "any"):
            raise DslError(
                f"{where}.activated_by: must be 'you', 'opponent' or 'any', got {who!r}"
            )
        if model.from_graveyard:
            # "Activated abilities of cards in your graveyard": the source is a
            # card, not a permanent, so the permanent-describing keys have
            # nothing to read -- `affects` is matched on the battlefield only,
            # and the first-activation snapshots describe permanents.
            if model.affects is not None or model.first_each_turn or model.first_during_your_turn:
                raise DslError(
                    f"{where}: from_graveyard discounts abilities of cards in your "
                    f"graveyard; 'affects', 'first_each_turn' and "
                    f"'first_during_your_turn' describe permanents"
                )
            if who != "you":
                raise DslError(
                    f"{where}: from_graveyard is 'your graveyard', which only you "
                    f"activate from; 'activated_by' must be 'you', got {who!r}"
                )
        if model.affects_abilities.get("any") and model.targeting is None and not (
            model.first_each_turn or model.from_graveyard
        ):
            # A mana ability is priced by the payment solver, which never
            # reaches this static, so "every activated ability" with nothing
            # else said would quietly skip them. A `targeting` clause makes the
            # gap moot: a mana ability has no targets (605.1a). So does
            # `from_graveyard`: the solver taps only permanents, and an ability
            # of a graveyard card is activated by hand and priced through here.
            raise DslError(
                f"{where}: affects_abilities 'any' needs a 'targeting' clause -- "
                f"mana abilities are priced where this static is not read"
            )
        if model.first_during_your_turn:
            # "The first … **you** activate during **your** turn that targets
            # …": the count is of the activator's own matching activations, so
            # it means nothing without both halves.
            if who != "you":
                raise DslError(
                    f"{where}: first_during_your_turn counts your own activations "
                    f"on your turn; 'activated_by' must be 'you', got {who!r}"
                )
            if model.targeting is None:
                raise DslError(
                    f"{where}: first_during_your_turn needs 'targeting' -- the "
                    f"clause that says which activations are counted"
                )
            stray = set(model.targeting) - FIRST_ACTIVATION_TARGETING_KEYS
            if stray:
                raise DslError(
                    f"{where}.targeting: an earlier activation is matched on a "
                    f"snapshot of its targets, which keeps only "
                    f"{sorted(FIRST_ACTIVATION_TARGETING_KEYS)}; unsupported "
                    f"keys {sorted(stray)}"
                )
            if model.affects is not None:
                raise DslError(
                    f"{where}: first_during_your_turn does not read 'affects' -- "
                    f"an earlier activation's source is not snapshotted"
                )
        if model.first_each_turn:
            # "The first activated ability **of an artifact** you activate each
            # turn" (Tezzeret): the count is of the activator's own
            # activations whose *source* matches `affects`, every one of them
            # -- so the class is every activated ability, mana abilities
            # included (a tap-only one has no mana to reduce and a Signet's
            # {1} is priced through `pay`, which reads this static), and the
            # source filter is matched on a snapshot of controller, types and
            # subtypes, since an earlier source may have been sacrificed.
            if who != "you":
                raise DslError(
                    f"{where}: first_each_turn counts your own activations; "
                    f"'activated_by' must be 'you', got {who!r}"
                )
            if not model.affects_abilities.get("any") or len(model.affects_abilities) != 1:
                raise DslError(
                    f"{where}: first_each_turn counts every activated ability of "
                    f"its source, so 'affects_abilities' must be {{'any': true}}"
                )
            if model.first_during_your_turn or model.targeting is not None:
                raise DslError(
                    f"{where}: first_each_turn picks the activation out by its "
                    f"source alone; 'first_during_your_turn' and 'targeting' are "
                    f"Professor Hojo's other sentence"
                )
            if not model.affects:
                raise DslError(
                    f"{where}: first_each_turn needs 'affects' -- the permanents "
                    f"whose activations are counted, e.g. {{'types': ['Artifact']}}"
                )
            stray = set(model.affects) - FIRST_ACTIVATION_TARGETING_KEYS
            if stray:
                raise DslError(
                    f"{where}.affects: an earlier activation's source is matched "
                    f"on a snapshot that keeps only "
                    f"{sorted(FIRST_ACTIVATION_TARGETING_KEYS)}; unsupported keys "
                    f"{sorted(stray)}"
                )

    elif model.effect == "ability_cost_increase":
        # Kopala, Warden of Waves. The reduction's class and activator, refused
        # on the reduction's grounds -- a tax naming no class prices every
        # activated ability on the table -- and priced by a `cost` node, checked
        # with the other priced statics below, as `spell_cost_increase` is.
        if not model.affects_abilities:
            raise DslError(
                f"{where}: ability_cost_increase needs 'affects_abilities' -- "
                f"the class of ability it taxes, e.g. {{'any': true}}"
            )
        unknown = set(model.affects_abilities) - ABILITY_CLASS_KEYS
        if unknown:
            raise DslError(
                f"{where}.affects_abilities: unknown ability classes "
                f"{sorted(unknown)} (implemented: {sorted(ABILITY_CLASS_KEYS)})"
            )
        who = model.activated_by or "you"
        if who not in ("you", "opponent", "any"):
            raise DslError(
                f"{where}.activated_by: must be 'you', 'opponent' or 'any', got {who!r}"
            )
        if model.affects_abilities.get("any") and model.targeting is None:
            # The payment solver activates a tap-only mana ability without
            # reaching this static, so "every activated ability" with nothing
            # else said would tax some of them and not others. A `targeting`
            # clause makes the gap moot: a mana ability has no targets (605.1a).
            # So does `non_mana` -- Tithe Taker's "unless they're mana
            # abilities" -- which `ability_mana_tax` reads against
            # `Ability.is_mana_ability`, so no mana ability is taxed on either
            # path and the solver's silence is the printed answer.
            raise DslError(
                f"{where}: affects_abilities 'any' needs a 'targeting' clause -- "
                f"mana abilities are priced where this static is not read; "
                f"'non_mana' is every activated ability but those (605)"
            )
        if model.amount is not None:
            raise DslError(
                f"{where}: ability_cost_increase is priced by its 'cost', not by an "
                f"'amount' -- an 'amount' here would be read by nothing"
            )
    elif model.activated_by is not None or model.affects_abilities is not None:
        raise DslError(
            f"{where}: 'affects_abilities'/'activated_by' only mean anything on an "
            f"ability_cost_reduction or ability_cost_increase static, not on "
            f"{model.effect!r}"
        )
    if (model.from_graveyard or model.mana_floor is not None) and (
        model.effect != "ability_cost_reduction"
    ):
        raise DslError(
            f"{where}: 'from_graveyard' and 'mana_floor' only mean anything on an "
            f"ability_cost_reduction static, not on {model.effect!r}"
        )
    if model.mana_floor is not None and model.mana_floor < 1:
        raise DslError(
            f"{where}.mana_floor: the fewest mana the discount may leave, at least 1 "
            f"(every reduction already stops at zero), got {model.mana_floor!r}"
        )
    if model.first_each_turn and model.effect != "ability_cost_reduction":
        raise DslError(
            f"{where}: 'first_each_turn' only means anything on an "
            f"ability_cost_reduction static, not on {model.effect!r}"
        )
    if model.first_during_your_turn and model.effect == "replace_token_creation":
        # Esix, Fractal Bloom's "the first time you would create one or more
        # tokens during each of your turns": the window is asked where the
        # copy question is (`effects.tokens.ask_token_copies`), so it means
        # nothing on a mode that asks none.
        if model.copy_instead is None:
            raise DslError(
                f"{where}: 'first_during_your_turn' on replace_token_creation "
                f"limits a 'copy_instead' replacement; no other mode reads it"
            )
    elif model.first_during_your_turn and model.effect != "ability_cost_reduction":
        raise DslError(
            f"{where}: 'first_during_your_turn' only means anything on an "
            f"ability_cost_reduction or replace_token_creation static, not on {model.effect!r}"
        )

    # `targeting` belongs to **both** reductions: Strong Back prints one line of
    # each, and "that target enchanted creature" is the same clause on either.
    # `player_statics.spell_cost_reduction` and `ability_cost_reduction` read it
    # the same way and from the same place.
    if model.targeting is not None:
        if model.effect not in (
            "ability_cost_reduction",
            "spell_cost_reduction",
            # "Spells your opponents cast **that target this creature**" is the
            # same clause pointing the other way, read against the same refs by
            # `player_statics.spell_life_tax`.
            "spell_cost_increase",
            # Kopala's "abilities your opponents activate **that target a
            # Merfolk you control**", read by `player_statics.ability_mana_tax`.
            "ability_cost_increase",
        ):
            raise DslError(
                f"{where}: 'targeting' asks what a spell or ability being priced "
                f"is aimed at, so it only means anything on an "
                f"ability_cost_reduction, ability_cost_increase, "
                f"spell_cost_reduction or spell_cost_increase static, not on "
                f"{model.effect!r}"
            )
        unknown = set(model.targeting) - STATIC_FILTER_KEYS
        if unknown:
            raise DslError(
                f"{where}.targeting: static filters may only read printed "
                f"characteristics; unsupported keys {sorted(unknown)}"
            )

    if model.effect == "replace_token_creation":
        # `affects` names permanents on the battlefield; the token this asks
        # about has not been created and there is nothing on the battlefield for
        # that filter to find. Refused rather than ignored, because a Divine
        # Visitation written with `affects` would load clean, replace nothing,
        # and print a line of text it never performs.
        if model.affects is not None:
            raise DslError(
                f"{where}: replace_token_creation filters the token about to be "
                f"made with 'affects_token', not 'affects' (which picks out "
                f"permanents already on the battlefield)"
            )
        if model.copy_instead is not None:
            # Esix's "one or more tokens" names no token, and a filtered copy
            # replacement is a sentence no printed card takes: which tokens
            # "that many" would count beside the unmatched ones is unsaid.
            if model.affects_token is not None:
                raise DslError(
                    f"{where}: copy_instead replaces the whole creation, so it "
                    f"takes no 'affects_token'"
                )
            if not isinstance(model.copy_instead, Mapping) or not model.copy_instead:
                raise DslError(
                    f"{where}.copy_instead: a selector naming the creature that may "
                    f"be chosen, e.g. {{\"types\": [\"Creature\"], \"exclude_self\": true}}"
                )
            if model.copy_instead.get("zone", "battlefield") != "battlefield":
                raise DslError(
                    f"{where}.copy_instead: the creature copied is on the battlefield"
                )
            validate_selector(model.copy_instead, f"{where}.copy_instead")
        if model.affects_token is not None:
            unknown = set(model.affects_token) - TOKEN_FILTER_KEYS
            if unknown:
                raise DslError(
                    f"{where}.affects_token: a token that does not exist yet has a "
                    f"printed face and nothing else; unsupported keys {sorted(unknown)}"
                )
        # Exactly one mode. Two at once is a shape no printed card takes, and
        # none is a replacement that says nothing about what is made.
        modes = [
            name
            for name, present in (
                ("create_instead", bool(model.create_instead)),
                ("token_multiplier", model.token_multiplier is not None),
                ("and_create", bool(model.and_create)),
                ("copy_instead", model.copy_instead is not None),
            )
            if present
        ]
        if len(modes) > 1:
            raise DslError(
                f"{where}: replace_token_creation takes one of 'create_instead' "
                f"(which tokens), 'token_multiplier' (how many of those tokens) or "
                f"'and_create' (those tokens plus these) or 'copy_instead' (copies of "
                f"a chosen creature), not both {modes[0]!r} and {modes[1]!r}"
            )
        if model.token_multiplier is not None:
            # 1 replaces a creation with itself, and 0 is "no tokens are
            # created" -- a prevention, a different sentence and a much stronger
            # card. The same refusal `replace_life_loss` makes.
            if model.token_multiplier < 2:
                raise DslError(
                    f"{where}.token_multiplier: must be 2 or more; 1 replaces a "
                    f"creation with itself and 0 creates nothing, which is a "
                    f"different effect"
                )
        # A replacement that creates nothing is not this effect. "Instead create
        # one of each", "that many are created instead" and "those tokens plus
        # an additional …" all name what is made; an empty list would silently *delete* every token its filter
        # matched, which is a different and much stronger card.
        elif not model.create_instead and not model.and_create and model.copy_instead is None:
            raise DslError(
                f"{where}: replace_token_creation needs 'create_instead' -- the "
                f"token ids created instead, one of each per token replaced -- "
                f"'and_create' for \"those tokens plus an additional …\", "
                f"or 'token_multiplier' for \"twice that many of those tokens\""
            )
    elif (
        model.affects_token is not None
        or model.create_instead
        or model.token_multiplier is not None
        or model.copy_instead is not None
    ):
        raise DslError(
            f"{where}: 'affects_token'/'create_instead'/'token_multiplier'/'copy_instead' only mean "
            f"anything on a replace_token_creation static, not on {model.effect!r}"
        )

    if isinstance(model.affects_player, dict):
        # "…to **the chosen player**" (Sawhorn Nemesis). Only `replace_damage`
        # reads a seat through `player_statics._reaches_player`, which knows
        # this spelling; every other player-wide reader compares words, and
        # would read the dict as nobody or as everybody.
        if model.affects_player != {"chosen_player_of": "self"}:
            raise DslError(
                f"{where}.affects_player: 'you', 'opponent', 'any', or "
                f'{{"chosen_player_of": "self"}}, not {model.affects_player!r}'
            )
        if model.effect != "replace_damage":
            raise DslError(
                f"{where}.affects_player: {{'chosen_player_of': 'self'}} is read "
                f"by a replace_damage static only, not by {model.effect!r}"
            )
    if model.effect == "replace_damage":
        # Two axes, exactly one per static -- `replace_life_gain`'s shape:
        # "double that damage" (`damage_multiplier`) and "that much damage
        # plus 1" (`damage_addend`, Thor, Asgard's Avenger). One static
        # carrying both would be a single replacement whose internal order
        # nothing prints. Required, because a replacement that says nothing
        # about how much damage is dealt is not this effect.
        #
        # The multiplier is refused below 2 for `token_multiplier`'s reason: 1
        # replaces damage with itself and 0 prevents it, which is
        # `prevent_damage`'s sentence and a much stronger card. The addend is
        # refused below 1: 0 replaces damage with itself, and a negative one is
        # a prevention.
        if model.damage_multiplier is not None and model.damage_addend is not None:
            raise DslError(
                f"{where}: replace_damage takes 'damage_multiplier' (\"double "
                f"that damage\") or 'damage_addend' (\"that much damage plus "
                f"1\"), not both"
            )
        if model.damage_multiplier is None and model.damage_addend is None:
            raise DslError(
                f"{where}: replace_damage needs 'damage_multiplier' -- "
                f"\"deals double that damage instead\" is 2 -- or "
                f"'damage_addend' -- \"that much damage plus 1\" is 1"
            )
        if model.damage_multiplier is not None and model.damage_multiplier < 2:
            raise DslError(
                f"{where}.damage_multiplier: must be 2 or more; 1 replaces damage "
                f"with itself and 0 prevents it, which is 'prevent_damage'"
            )
        if model.damage_addend is not None and model.damage_addend < 1:
            raise DslError(
                f"{where}.damage_addend: must be 1 or more; 0 replaces damage "
                f"with itself, and a negative addend is a prevention"
            )
        # Every filter here is optional. `damage_source` is the dealer and
        # `affects` the *recipient*, both in the printed-characteristic
        # language `affects` reads everywhere else, and a static carrying
        # `affects` never applies to damage dealt to a player -- a player is
        # not a permanent, and "to equipped creature" is a sentence about one.
        #
        # `affects_player` is the recipient's other half, and the one key on
        # this static that names a *seat*: "…would deal damage to an opponent".
        # `replace_damage` is still not one of `PLAYER_WIDE_STATIC_EFFECTS` --
        # those require the key and forbid `affects`, and this one takes either,
        # neither or both. Both is Twinflame Tyrant's printed **or**, and
        # `damage_multiplier` reads the pair as a union for that reason: no one
        # damage event is dealt to a player and a permanent, so ANDing them
        # would double nothing at all.
        if model.damage_source is not None:
            _validate_damage_source(model.damage_source, where)
    elif (
        model.damage_multiplier is not None
        or model.damage_addend is not None
        or (model.damage_source is not None and model.effect != "prevent_damage")
    ):
        raise DslError(
            f"{where}: 'damage_multiplier'/'damage_addend'/'damage_source' only mean "
            f"anything on a replace_damage static ('damage_source' also on a "
            f"prevent_damage static), not on {model.effect!r}"
        )
    elif model.combat_only and model.effect != "prevent_damage":
        # "Prevent all **combat** damage that would be dealt to this creature"
        # (Seraph of the Sword) is the other reader: the same narrowing on a
        # prevention rather than a replacement.
        raise DslError(
            f"{where}: 'combat_only' only means anything on a replace_damage "
            f"or prevent_damage static, not on {model.effect!r}"
        )

    if model.effect == "prevent_all_but":
        # "Prevent all but N of that damage." N is required: absent, the static
        # would read 0 and be a total shield -- `prevent_damage`'s
        # `prevent_all`, a much stronger card.
        if model.amount is None:
            raise DslError(
                f"{where}: prevent_all_but needs an 'amount' -- the damage that "
                f"still gets through ('prevent all but 1' is 1)"
            )
        if isinstance(model.amount, int) and model.amount < 1:
            raise DslError(
                f"{where}.amount: must be 1 or more; all but 0 is the "
                f"'prevent_damage' static's 'prevent_all'"
            )
        # At least one recipient: a cap on *every* damage event in the game is
        # a sentence no printed card says, and it would shield the opponents too.
        if model.affects is None and model.affects_player is None:
            raise DslError(
                f"{where}: prevent_all_but needs 'affects_player' (a seat, 'you') "
                f"and/or 'affects' (permanents) -- whose damage is capped"
            )

    if model.effect == "replace_counters":
        # `affects` names the permanent the counters would be put on, and every
        # printed card names one -- "on a creature you control", "on an
        # artifact, creature, enchantment or land you control". Required rather
        # than defaulted: a replacement with no filter applies to every counter
        # in the game including an opponent's, which is a strictly better card
        # than any that has been printed.
        # "If **you** would put…" (Innkeeper's Talent) is the one printed
        # shape that names no recipient: `put_by` narrows it by who is putting
        # the counters instead, so the filter may go.
        if model.affects is None and model.put_by is None:
            raise DslError(
                f"{where}: replace_counters needs 'affects' -- the permanents the "
                f"counters would be put on -- or 'put_by' (\"if you would put\"); "
                f"without either the replacement reaches every counter on the "
                f"table, which no printed card says"
            )
        if model.counter is not None:
            _check_counter_kind(model.counter, f"{where}.counter")
        # Exactly one axis, for `replace_token_creation`'s reason, and neither
        # is a replacement that says nothing about how many arrive.
        if model.counter_multiplier is not None and model.counter_addend is not None:
            raise DslError(
                f"{where}: replace_counters takes 'counter_multiplier' (\"twice "
                f"that many\") or 'counter_addend' (\"that many plus one\"), not both"
            )
        if model.counter_multiplier is not None:
            # 1 replaces a placement with itself and 0 is "no counters are put
            # on it" -- a prevention, a different and much stronger sentence.
            # The same refusal `token_multiplier` and `replace_life_loss` make.
            if model.counter_multiplier < 2:
                raise DslError(
                    f"{where}.counter_multiplier: must be 2 or more; 1 replaces a "
                    f"placement with itself and 0 puts none on, which is a "
                    f"different effect"
                )
        elif model.counter_addend is not None:
            # Below 1 is the same argument once more: 0 changes nothing, and a
            # negative addend is "that many minus one", which no card prints and
            # which could take a placement to zero -- a prevention again.
            if model.counter_addend < 1:
                raise DslError(
                    f"{where}.counter_addend: must be 1 or more; 0 changes nothing "
                    f"and a negative addend is a prevention, a different effect"
                )
        else:
            raise DslError(
                f"{where}: replace_counters needs 'counter_addend' (\"that many "
                f"plus one\") or 'counter_multiplier' (\"twice that many\")"
            )
    elif (
        model.counter_multiplier is not None
        or model.counter_addend is not None
        or model.effects_only
        or model.put_by is not None
    ):
        raise DslError(
            f"{where}: 'counter_multiplier'/'counter_addend'/'effects_only'/'put_by' "
            f"only mean anything on a replace_counters static, not on {model.effect!r}"
        )

    if model.effect == "replace_life_loss":
        # A multiplier of 1 replaces a loss with an identical loss, and 0 is a
        # *prevention* -- "they lose no life" -- which is a different printed
        # sentence and a strictly stronger card. Both would load clean and
        # neither is what any card says, so both are refused here rather than
        # left to read as a typo nobody notices. Same refusal `ward` makes
        # about ward {0} and `replace_token_creation` about an empty
        # `create_instead`.
        if model.loss_multiplier is None:
            raise DslError(
                f"{where}: replace_life_loss needs 'loss_multiplier' -- what the "
                f"life loss is multiplied by"
            )
        if model.loss_multiplier < 2:
            raise DslError(
                f"{where}.loss_multiplier: must be 2 or more; "
                f"1 replaces a loss with itself and 0 is a prevention, "
                f"which is a different effect"
            )
    elif model.loss_multiplier is not None:
        raise DslError(
            f"{where}: 'loss_multiplier' only means anything on a "
            f"replace_life_loss static, not on {model.effect!r}"
        )
    if model.effect == "add_mana_on_tap":
        _validate_add_mana_on_tap(model, where)
    elif model.tapped_permanent is not None or model.add_mana is not None:
        raise DslError(
            f"{where}: 'tapped_permanent'/'add_mana' only mean anything on an "
            f"add_mana_on_tap static, not on {model.effect!r}"
        )
    if model.effect == "replace_life_gain":
        # The mirror of `replace_life_loss`, refused for its reasons: 1 replaces
        # a gain with an identical gain, and 0 is "you gain no life" -- which
        # is `cant_gain_life`, a different sentence that also stops the
        # life-gain triggers rather than firing them for nothing.
        #
        # Two axes, exactly one per card -- `replace_counters`' shape:
        # "twice that much" (`gain_multiplier`) and "that much plus 1"
        # (`gain_addend`, Angel of Vitality). One static carrying both would be
        # a single replacement whose internal order nothing prints.
        #
        # A third axis, "that player loses that much life instead" (Plague
        # Drone, Tainted Remedy), turns the gain into a loss and is exclusive
        # with both: a static that doubled the gain *and* made it a loss would
        # be two replacements in one, in an order nothing prints.
        axes = [
            key
            for key, value in (
                ("gain_multiplier", model.gain_multiplier),
                ("gain_addend", model.gain_addend),
                ("lose_instead", model.lose_instead),
            )
            if value is not None
        ]
        if len(axes) > 1:
            raise DslError(
                f"{where}: replace_life_gain takes one of 'gain_multiplier' "
                f"(\"twice that much\"), 'gain_addend' (\"that much plus 1\") "
                f"or 'lose_instead' (\"loses that much life instead\"), not both "
                f"({', '.join(axes)})"
            )
        if model.lose_instead is not None:
            if model.lose_instead is not True:
                raise DslError(
                    f"{where}.lose_instead: only true means anything; leave the "
                    f"key out for a gain that stays a gain"
                )
        elif model.gain_multiplier is not None:
            if model.gain_multiplier < 2:
                raise DslError(
                    f"{where}.gain_multiplier: must be 2 or more; "
                    f"1 replaces a gain with itself and 0 is \"can't gain life\", "
                    f"which is a different effect"
                )
        elif model.gain_addend is not None:
            if model.gain_addend < 1:
                raise DslError(
                    f"{where}.gain_addend: must be 1 or more; 0 replaces a gain "
                    f"with itself, and a negative addend is a different card"
                )
        else:
            raise DslError(
                f"{where}: replace_life_gain needs 'gain_multiplier' -- what the "
                f"life gain is multiplied by -- 'gain_addend' -- what is "
                f"added to it -- or 'lose_instead' -- the gain becomes a loss"
            )
        if model.affects is not None or model.amount is not None:
            # "If you would gain life" names a player, and the size is
            # `gain_multiplier` / `gain_addend`; nothing reads either key.
            raise DslError(
                f"{where}: replace_life_gain takes 'affects_player', "
                f"'gain_multiplier', 'gain_addend' or 'lose_instead', and an "
                f"optional 'condition', and no 'affects' or 'amount'"
            )
    elif (
        model.gain_multiplier is not None
        or model.gain_addend is not None
        or model.lose_instead is not None
    ):
        raise DslError(
            f"{where}: 'gain_multiplier'/'gain_addend'/'lose_instead' only mean anything on a "
            f"replace_life_gain static, not on {model.effect!r}"
        )
    if model.effect == "replace_draw":
        # Same refusals as `loss_multiplier`: 1 replaces a draw with an
        # identical draw and 0 is "draw nothing instead" -- a prevention, which
        # no doubler prints and which would load clean as a lock on the
        # controller's own draws.
        if model.draw_multiplier is None:
            raise DslError(
                f"{where}: replace_draw needs 'draw_multiplier' -- how many "
                f"cards each replaced draw becomes"
            )
        if model.draw_multiplier < 2:
            raise DslError(
                f"{where}.draw_multiplier: must be 2 or more; "
                f"1 replaces a draw with itself and 0 draws nothing, "
                f"which is a different effect"
            )
        if model.affects is not None or model.amount is not None:
            # Nothing reads either key; "if you would draw a card" names a
            # player, and the size is `draw_multiplier`.
            raise DslError(
                f"{where}: replace_draw takes 'affects_player', "
                f"'draw_multiplier', 'except_first_in_draw_step' and an "
                f"optional 'condition', and no 'affects' or 'amount'"
            )
    elif model.draw_multiplier is not None or model.except_first_in_draw_step:
        raise DslError(
            f"{where}: 'draw_multiplier'/'except_first_in_draw_step' only mean "
            f"anything on a replace_draw static, not on {model.effect!r}"
        )
    if model.effect == "replace_mill":
        # `draw_multiplier`'s refusals, for its reasons: 1 replaces a mill with
        # an identical mill, and 0 is "mill nothing instead" -- a prevention,
        # which no doubler prints and which would load clean as a lock on the
        # named player's mills.
        if model.mill_multiplier is None:
            raise DslError(
                f"{where}: replace_mill needs 'mill_multiplier' -- how many "
                f"cards each replaced mill becomes"
            )
        if model.mill_multiplier < 2:
            raise DslError(
                f"{where}.mill_multiplier: must be 2 or more; "
                f"1 replaces a mill with itself and 0 mills nothing, "
                f"which is a different effect"
            )
        if model.affects is not None or model.amount is not None:
            # "If an opponent would mill one or more cards" names a player, and
            # the size is `mill_multiplier`; nothing reads either key.
            raise DslError(
                f"{where}: replace_mill takes 'affects_player', "
                f"'mill_multiplier' and an optional 'condition', "
                f"and no 'affects' or 'amount'"
            )
    elif model.mill_multiplier is not None:
        raise DslError(
            f"{where}: 'mill_multiplier' only means anything on a replace_mill "
            f"static, not on {model.effect!r}"
        )
    if model.effect == "replace_surveil":
        # An addend, so 0 is the only number that means nothing; there is no
        # "look at fewer cards" card, and a negative addend would load clean as
        # a smaller surveil than the one printed.
        if model.surveil_addend is None:
            raise DslError(
                f"{where}: replace_surveil needs 'surveil_addend' -- how many "
                f"more cards each surveil looks at"
            )
        if model.surveil_addend < 1:
            raise DslError(
                f"{where}.surveil_addend: must be 1 or more; "
                f"0 adds nothing to a surveil"
            )
        if model.affects is not None or model.amount is not None:
            # "Each time you surveil" names a player, and the size is
            # `surveil_addend`; nothing reads either key.
            raise DslError(
                f"{where}: replace_surveil takes 'affects_player', "
                f"'surveil_addend', 'surveil_optional' and an optional "
                f"'condition', and no 'affects' or 'amount'"
            )
    elif model.surveil_addend is not None or model.surveil_optional:
        raise DslError(
            f"{where}: 'surveil_addend'/'surveil_optional' only mean anything "
            f"on a replace_surveil static, not on {model.effect!r}"
        )
    if model.effect == "reveal_first_draw":
        # "**You** may reveal the first card **you** draw": the reveal is the
        # controller's, and the `reveals_first_draw` trigger beside it reads
        # the revealer as "you". A reveal granted to an opponent would be heard
        # by no trigger this card prints. Nothing reads a filter or a size.
        if model.affects_player not in (None, "you"):
            raise DslError(
                f"{where}: reveal_first_draw reveals its controller's draw; "
                f"'affects_player' must be \"you\", not {model.affects_player!r}"
            )
        if model.affects is not None or model.affects_spells is not None or model.amount is not None:
            raise DslError(
                f"{where}: reveal_first_draw takes 'affects_player', "
                f"'reveal_optional' and an optional 'condition', and no "
                f"'affects', 'affects_spells' or 'amount' -- what the revealed "
                f"card must be is the `reveals_first_draw` trigger's filter"
            )
    elif model.reveal_optional:
        raise DslError(
            f"{where}: 'reveal_optional' only means anything on a "
            f"reveal_first_draw static, not on {model.effect!r}"
        )
    if model.effect == "replace_empty_draw" and (
        model.affects is not None or model.amount is not None
    ):
        # The replacement has no size -- it substitutes winning, or its
        # `effects`, for drawing -- so there is nothing for either key to mean, and a key nothing reads
        # would load clean and print a line that promises more than it does.
        raise DslError(
            f"{where}: replace_empty_draw takes 'affects_player', optional "
            f"'effects' and an optional 'condition', and no 'affects' or 'amount'"
        )
    if model.effect == "replace_proliferate" and (
        model.affects is not None or model.amount is not None
    ):
        # "If you would proliferate, proliferate twice instead" names a player
        # and has no size but "twice"; a filter or an amount written here would
        # load clean and change nothing, printing a line that promises more.
        raise DslError(
            f"{where}: replace_proliferate takes 'affects_player' and an "
            f"optional 'condition', and no 'affects' or 'amount'"
        )
    if model.effect == "replace_explore" and (
        model.affects is None
        or model.affects_player is not None
        or model.amount is not None
    ):
        # "If a creature you control would explore, instead it explores, then
        # it explores again" names the explorer and has no size but "again";
        # no filter would double every explore on the table, and a seat or an
        # amount would load clean and change nothing.
        raise DslError(
            f"{where}: replace_explore needs 'affects' -- the permanents whose "
            f"explores are doubled -- and takes an optional 'condition', and no "
            f"'affects_player' or 'amount'"
        )
    if model.effect == "cant_search_library" and (
        model.affects is not None or model.amount is not None
    ):
        # "…can't cause their controller to search their library" names players
        # and nothing else; a filter ("search for creature cards") or a size
        # written here would load clean and forbid every search.
        raise DslError(
            f"{where}: cant_search_library takes 'affects_player' and an "
            f"optional 'condition', and no 'affects' or 'amount'"
        )
    if model.effect == "opponents_cant_force_discard_or_sacrifice" and (
        model.affects is not None or model.amount is not None
    ):
        # The sentence names players and a cause, nothing else. A permanent
        # filter ("can't cause you to sacrifice creatures") would load clean
        # and shield every permanent and every card in hand.
        raise DslError(
            f"{where}: opponents_cant_force_discard_or_sacrifice takes "
            f"'affects_player' and an optional 'condition', and no 'affects' "
            f"or 'amount'"
        )
    if model.effect == "damage_doesnt_cause_life_loss" and (
        model.affects is not None or model.amount is not None
    ):
        # "Damage doesn't cause you to lose life" names players and nothing
        # else: a permanent filter would read as "damage dealt by creatures
        # you control", a different and much stronger card.
        raise DslError(
            f"{where}: damage_doesnt_cause_life_loss takes 'affects_player' and an "
            f"optional 'condition', and no 'affects' or 'amount'"
        )
    if model.effect in ("cant_lose_the_game", "cant_win_the_game") and (
        model.affects is not None or model.amount is not None
    ):
        # "You can't lose the game" names players and nothing else; a permanent
        # filter or a number has nothing to mean on the outcome of a game.
        raise DslError(
            f"{where}: {model.effect} takes 'affects_player' and an optional "
            f"'condition', and no 'affects' or 'amount'"
        )
    if model.effect == "damage_life_floor":
        # "Damage that would reduce your life total to less than 1 reduces it to
        # 1 instead." The floor is required: absent, `_static_value` reads 0,
        # and a floor of 0 is a different card -- it would let damage take you
        # to exactly 0, which kills, so the static would load and protect
        # nobody. A permanent filter has nothing to mean on a life total.
        if model.amount is None:
            raise DslError(
                f"{where}: damage_life_floor needs an 'amount' -- the life total "
                f"damage may not take the named players below ('to 1 instead' is 1)"
            )
        if isinstance(model.amount, int) and model.amount < 1:
            raise DslError(
                f"{where}.amount: must be 1 or more; a floor of 0 or less stops "
                f"nothing that would not already kill"
            )
        if model.affects is not None:
            raise DslError(
                f"{where}: damage_life_floor takes 'affects_player', 'amount' and "
                f"an optional 'condition', and no 'affects'"
            )
    if model.effect == "all_damage_wither" and (
        model.affects is not None
        or model.affects_player is not None
        or model.amount is not None
    ):
        # "All damage is dealt as though its source had wither" names no
        # source and no recipient. A filter here is read by nothing, so "damage
        # dealt by creatures you control" would load clean and wither everything.
        raise DslError(
            f"{where}: all_damage_wither reaches all damage; it takes an optional "
            f"'condition' and no 'affects', 'affects_player' or 'amount'"
        )
    if model.effect == "note_exiled_mana_value":
        # "Note the mana value of each card as it's put into exile" names no
        # card, no zone and no player -- each card, from anywhere, by anyone.
        # A filter would be read by nothing and load as a narrower card than
        # the printed one.
        extra = set(model.model_fields_set) - {"kind", "text", "effect"}
        if extra:
            raise DslError(
                f"{where}: note_exiled_mana_value notes every card put into exile; "
                f"it takes nothing but its 'text', got {sorted(extra)}"
            )
    if model.effect == "damage_cant_be_prevented" and (
        model.affects is not None
        or model.affects_player is not None
        or model.amount is not None
    ):
        # "Damage can't be prevented" reaches all damage, to anything, from
        # anything. Nothing reads a filter here, so one written ("combat damage
        # dealt by creatures you control can't be prevented") would load clean
        # and switch off every prevention on the table -- a different card.
        raise DslError(
            f"{where}: damage_cant_be_prevented reaches all damage; it takes an "
            f"optional 'condition' and no 'affects', 'affects_player' or 'amount'"
        )
    if model.effect == "draw_limit":
        # "Can't draw more than one card each turn" names players and a number.
        # Without the number `_static_value` reads 0 and the card becomes
        # "can't draw cards" -- a strictly harsher lock than Narset prints --
        # and a permanent filter has nothing to mean on a draw.
        if model.amount is None:
            raise DslError(
                f"{where}: draw_limit needs an 'amount' -- the most cards the "
                f"named players may draw each turn"
            )
        if model.affects is not None:
            raise DslError(
                f"{where}: draw_limit takes 'affects_player', 'amount' and an "
                f"optional 'condition', and no 'affects'"
            )
    if model.effect == "plot_cost_reduction":
        # "Plotting cards from your hand costs {2} less." Without the number
        # `_static_value` reads 0 and the line discounts nothing; a negative
        # one would be a tax the clamp in `suspend.plot_price` rounds away. A
        # permanent filter has nothing to mean on a card in hand.
        if model.amount is None:
            raise DslError(
                f"{where}: plot_cost_reduction needs an 'amount' -- how much "
                f"less generic mana plotting costs"
            )
        size = model.amount.get("const") if isinstance(model.amount, dict) else model.amount
        if isinstance(size, int) and size < 1:
            raise DslError(
                f"{where}.amount: a plot cost reduction is 1 or more, got {size!r}"
            )
        if model.affects is not None:
            raise DslError(
                f"{where}: plot_cost_reduction takes 'affects_player', 'amount' "
                f"and an optional 'condition', and no 'affects'"
            )
    if model.effect == "blitz_cost_reduction":
        # "Blitz costs you pay cost {1} less for each time you've cast your
        # commander from the command zone this game." `plot_cost_reduction`'s
        # guards, for its reasons: without the number nothing is discounted, a
        # constant under 1 is a tax the clamp rounds away, and a permanent
        # filter has nothing to mean on a price.
        if model.amount is None:
            raise DslError(
                f"{where}: blitz_cost_reduction needs an 'amount' -- how much "
                f"less generic mana a blitz cost costs"
            )
        size = model.amount.get("const") if isinstance(model.amount, dict) else model.amount
        if isinstance(size, int) and size < 1:
            raise DslError(
                f"{where}.amount: a blitz cost reduction is 1 or more, got {size!r}"
            )
        if model.affects is not None:
            raise DslError(
                f"{where}: blitz_cost_reduction takes 'affects_player', 'amount' "
                f"and an optional 'condition' -- the cost being paid is the filter"
            )
    if model.effect == "maximum_hand_size":
        # "Your maximum hand size is twenty." Without the number `_static_value`
        # reads 0, and the card would discard its controller's whole hand every
        # cleanup -- the inverse of the printed upside. A permanent filter has
        # nothing to mean on a hand size.
        if model.amount is None:
            raise DslError(
                f"{where}: maximum_hand_size needs an 'amount' -- the hand size "
                f"the named players discard down to at cleanup"
            )
        size = model.amount.get("const") if isinstance(model.amount, dict) else model.amount
        if isinstance(size, int) and size < 0:
            raise DslError(f"{where}.amount: a maximum hand size is 0 or more")
        if model.affects is not None:
            raise DslError(
                f"{where}: maximum_hand_size takes 'affects_player', 'amount' and "
                f"an optional 'condition', and no 'affects'"
            )
    if model.effect in PLAYER_WIDE_STATIC_EFFECTS:
        if model.affects_player is None:
            raise DslError(f"{where}: {model.effect} needs 'affects_player'")
        if model.effect == "cant_gain_life" and (
            model.affects is not None or model.amount is not None
        ):
            # "Your opponents can't gain life" names players and nothing else.
            # Nothing reads either key, and a filter written here ("can't gain
            # life from creatures") would load clean and forbid every gain.
            raise DslError(
                f"{where}: cant_gain_life stops every life gain for the named "
                f"players; it takes 'affects_player' and an optional "
                f"'condition', and no 'affects' or 'amount'"
            )
        if model.effect == "must_attack_with_at_least_one_creature" and (
            model.affects is not None or model.amount is not None
        ):
            # "At least one creature" is any one: a filter would read as "at
            # least one Goblin", which nothing checks, and a count as "at least
            # two", which the reader does not count to.
            raise DslError(
                f"{where}: must_attack_with_at_least_one_creature binds the named "
                f"players' declarations; it takes 'affects_player' and an "
                f"optional 'condition', and no 'affects' or 'amount'"
            )
        if model.effect == "spend_mana_as_any_color" and (
            model.affects is not None or model.amount is not None
        ):
            # "You may spend mana as though it were mana of any color" names
            # players and nothing else. Nothing reads either key, so a filter
            # written here -- an attempt at "…to cast Dragon spells", which is
            # `affects_spells`'s job -- would load clean and loosen every cost,
            # the strictly stronger card this guard exists to refuse.
            raise DslError(
                f"{where}: spend_mana_as_any_color loosens every cost the named "
                f"players pay; it takes 'affects_player', an optional 'affects_spells' "
                f"and an optional 'condition', and no 'affects' or 'amount'"
            )
        if model.effect == "cant_cast_spells" and (
            model.affects is not None or model.amount is not None
        ):
            # Nothing reads either key. The spell filter is `affects_spells`
            # ("can't cast **noncreature** spells", Narset Transcendent's
            # emblem), matched against the face being cast; `affects` picks out
            # permanents and a spell being cast is not one.
            raise DslError(
                f"{where}: cant_cast_spells takes 'affects_player', an optional "
                f"'affects_spells' naming which spells it stops and an optional "
                f"'condition', and no 'affects' or 'amount'"
            )
        if model.effect == "cant_cast_spells_from_zones":
            # Drannith Magistrate. The zone pair is the whole filter, checked by
            # the op's own validator so the two forms accept the same zones.
            # (`affects_spells` is already refused for every static outside the
            # cost family, and must stay so here: the reader is the cast-lock
            # union, which answers per zone and never sees the spell.)
            if model.affects is not None or model.amount is not None:
                raise DslError(
                    f"{where}: cant_cast_spells_from_zones takes 'affects_player', "
                    f"one of 'zones' or 'except_zones' and an optional 'condition', "
                    f"and no 'affects' or 'amount'"
                )
            _validate_cast_lock_zones(model.zones, model.except_zones, where)
        if model.effect == "cant_activate_abilities":
            # The inverse guard to its twin directly above, and it points the
            # other way on purpose. Every printed card in this family names the
            # permanent types it reaches -- Grand Abolisher and Myrel both say
            # "of artifacts, creatures, or enchantments" -- so a filterless
            # version is not the printed card but a strictly stronger lock that
            # would also stop an opponent cracking a fetchland or activating a
            # planeswalker. Required rather than defaulted, because there is no
            # honest default: the types are the clause.
            if model.affects is None:
                raise DslError(
                    f"{where}: cant_activate_abilities needs 'affects' naming the "
                    f"permanent types it reaches -- every printed card in this "
                    f"family says 'of artifacts, creatures, or enchantments', and "
                    f"without the filter it would stop lands and planeswalkers too"
                )
            if model.amount is not None:
                # A prohibition has no size. A number here would read as a
                # limit ("can't activate more than N"), which is a different
                # card and one nothing would enforce.
                raise DslError(
                    f"{where}: cant_activate_abilities is a prohibition, not a "
                    f"limit; it takes 'affects_player', 'affects' and an optional "
                    f"'condition', and no 'amount'"
                )
        if model.effect == "cast_only_at_sorcery_speed" and (
            model.affects is not None or model.amount is not None
        ):
            # Teferi, Time Raveler names players and every spell they cast.
            # Nothing reads either key, so a filter here would load clean and
            # lock every spell anyway -- a card that reads narrower than it is.
            raise DslError(
                f"{where}: cast_only_at_sorcery_speed holds every spell the named "
                f"players cast to sorcery timing; it takes 'affects_player' and an "
                f"optional 'condition', and no 'affects' or 'amount'"
            )
        if model.effect == "cast_as_though_flash" and (
            model.affects is not None or model.amount is not None
        ):
            # The same guard as its prohibitive twin. `affects` picks out
            # permanents, and a spell in hand is not one: written there,
            # "you may cast **artifact** spells as though they had flash"
            # would load clean and read nothing -- a strictly better card
            # than the printed one. The spell filter is `affects_spells`.
            raise DslError(
                f"{where}: cast_as_though_flash takes 'affects_player', an "
                f"optional 'affects_spells' naming which spells it reaches and "
                f"an optional 'condition', and no 'affects' or 'amount'"
            )
    elif model.effect in (
        "spell_cost_reduction",
        # Picks out spells too, through `affects_spells`. "Spells your opponents
        # cast that target **this creature**" names a permanent, but it names it
        # through `targeting` -- the refs the cast chose -- and not through a
        # filter over the board.
        "spell_cost_increase",
        # Picks out *activated abilities* through `affects_abilities`, checked
        # above. `affects` is optional here and names the permanent the ability
        # is printed on -- Strong Back's "equip abilities you activate" says
        # nothing about whose Equipment it is, so requiring one would refuse the
        # printed card.
        "ability_cost_reduction",
        # Its tax, Kopala's line, which takes the same optional `affects`.
        "ability_cost_increase",
        "replace_token_creation",
        # "Spells can't be countered" names no permanent either -- it is about
        # spells on the stack, and its optional `affects_spells` is the only
        # filter it can carry. Lier prints no filter at all: every spell, every
        # player, which is the card's whole reputation.
        "spells_cant_be_countered",
        # "Spells you cast from your hand … have cascade" -- spells again, its
        # required `affects_spells` checked above.
        "spells_have_cascade",
        # Furnace of Rath names neither end -- "if **a source** would deal
        # damage to **a permanent or player**" -- so both of its filters are
        # optional and `affects`, when written, is the *recipient* rather than
        # the usual "which permanents this static describes". Inquisitor's
        # Flail prints one line with each.
        "replace_damage",
        # Ajani Steadfast's emblem names a seat *and* permanents -- "you or a
        # planeswalker you control" -- so `affects` is one of two optional
        # recipient filters, checked in the `prevent_all_but` branch above.
        "prevent_all_but",
        # Orbs of Warding's "…deal damage to **you**" names a seat and no
        # permanent; the `prevent_damage` branch above requires one of the two.
        "prevent_damage",
        # Rest in Peace names nothing at all -- "if **a card or token** would be
        # put into **a graveyard** from **anywhere**" -- so its filter is
        # genuinely optional and is the exception rather than the rule in this
        # family: Leyline of the Void narrows by player and Planar Void by card
        # type, and both write `affects_player` or `affects` to say so.
        "replace_graveyard",
        # Everlasting Torment's "Damage can't be prevented" reaches all damage,
        # to anything, from anything; its own guard above refuses a filter.
        "damage_cant_be_prevented",
        # Its sibling line, "All damage is dealt as though its source had
        # wither": every source, every creature.
        "all_damage_wither",
        # Bell Borca's "note the mana value of each card as it's put into
        # exile": each card, so no filter; its own guard above refuses one.
        "note_exiled_mana_value",
    ):
        # Picks out *spells* or *tokens not yet created*, through
        # `affects_spells` and `affects_token`, both checked above. There are no
        # permanents for `affects` to name.
        pass
    elif model.effect == "replace_counters" and model.put_by is not None:
        # "If **you** would put…" (Innkeeper's Talent) names the putter and no
        # recipient; its own guard above requires one of the two.
        pass
    elif model.affects is None:
        raise DslError(f"{where}: static effect {model.effect!r} needs 'affects'")

    if model.effect == "ward":
        # Ward with no cost is ward {0}: a keyword that prints on the card, shows
        # in the log, taxes nothing and can never be declined. The same refusal
        # `prevent_damage` makes about absorb 0.
        if model.cost is None:
            raise DslError(f"{where}: ward needs a 'cost' -- ward that taxes nothing is not a card")
        # Through the same validator an activated ability's cost goes through, so
        # ward inherits every selector check rather than growing its own. The
        # `Cost` is discarded: what the static stores is the raw spec, because
        # `op_may` charges it from a mapping and building it twice is two places
        # for the price to drift.
        _compile_cost(model.cost, where)
    elif model.effect in ("attack_tax", "block_tax"):
        # Propaganda, and Archangel of Tithes' blocking twin. A tax with no
        # price is `cant_attack` (or `cant_block`) wearing a costume -- an
        # absolute lock that reads as if it could be bought off, which is
        # strictly stronger than what is printed. The same refusal ward makes.
        tax = model.effect
        if model.cost is None:
            raise DslError(
                f"{where}: {tax} needs a 'cost' -- a tax that prices "
                f"nothing is a prohibition, not a tax"
            )
        # Mana and nothing else. A sacrifice or a discard would have to ask a
        # question *inside* the declare-attackers (or -blockers) decision,
        # which would strand it -- and no printed pillowfort asks for one.
        # Refused at load time so the restriction is a rule rather than an
        # assumption `game.py` makes.
        priced = prune_cost(model.cost.model_dump())
        if not str(priced.get("mana") or "").strip():
            raise DslError(f"{where}: {tax} is paid in mana; give its 'cost' a 'mana'")
        if set(priced) - {"mana"}:
            raise DslError(
                f"{where}: {tax} is paid in mana only, not "
                f"{sorted(set(priced) - {'mana'})} -- anything else would have "
                f"to ask a question inside the combat declaration"
            )
        _validate_tax_x(model, str(priced["mana"]), where)
        _compile_cost(model.cost, where)
    elif model.effect == "spell_cost_increase":
        # Ward's refusal, for ward's reason: a tax of nothing prints a line and
        # charges nobody.
        if model.cost is None:
            raise DslError(
                f"{where}: spell_cost_increase needs a 'cost' -- "
                f"'costs an additional 0 to cast' is not a card"
            )
        priced = prune_cost(model.cost.model_dump())
        # Life **or** generic mana, one of them, and nothing else. Life is
        # Terror of the Peaks; generic mana is Kasmina, Enigmatic Mentor's
        # "cost {2} more to cast", netted into `cost_reduction.cost_reduction` as a
        # negative discount so the offer and the charge read one number (see
        # `player_statics.spell_mana_tax`). Coloured mana is refused: the
        # discount arithmetic is generic-only, and a coloured surcharge would
        # silently become a generic one. A sacrifice or a discard is refused for
        # `attack_tax`'s reason: it would ask a question inside the cast, where
        # nothing can answer one.
        currency = "mana" if "mana" in priced else "pay_life"
        if set(priced) - {currency}:
            raise DslError(
                f"{where}: spell_cost_increase is paid in life or in generic mana, "
                f"one of them; give its 'cost' a 'pay_life' or a 'mana' and "
                f"nothing else, not {sorted(set(priced) - {currency})}"
            )
        if currency == "mana":
            surcharge = ManaCost.parse(str(priced["mana"]))
            if surcharge.generic < 1 or surcharge.mana_value() != surcharge.generic:
                raise DslError(
                    f"{where}.cost.mana: spell_cost_increase's mana is generic "
                    f"only, one or more, got {priced['mana']!r}"
                )
        # `prune_cost` drops a `pay_life` of 0, so the missing key and the
        # written zero arrive here as the same thing -- which is right: both are
        # ward {0}, a line that prints on the card and charges nobody.
        elif not isinstance(priced.get("pay_life"), int) or priced["pay_life"] < 1:
            # A value expression would be evaluated against the *taxing*
            # permanent's controller while the other player is the one paying,
            # and no printed card asks for one. A literal 0 is the ward refusal
            # again.
            raise DslError(
                f"{where}.cost.pay_life: spell_cost_increase takes a whole "
                f"number of life, 1 or more, got {priced.get('pay_life')!r}"
            )
        _compile_cost(model.cost, where)
    elif model.effect == "ability_cost_increase":
        # Kopala's "cost {2} more to activate": generic mana, one or more, and
        # nothing else, for `spell_cost_increase`'s mana reason -- it is netted
        # into `costs.ability_mana` as a negative discount, which is generic
        # arithmetic, so a coloured surcharge would silently become a generic
        # one. Life and everything else would be a second payment no printed
        # card asks for.
        if model.cost is None:
            raise DslError(
                f"{where}: ability_cost_increase needs a 'cost' -- "
                f"'costs {{0}} more to activate' is not a card"
            )
        priced = prune_cost(model.cost.model_dump())
        if set(priced) != {"mana"}:
            raise DslError(
                f"{where}: ability_cost_increase is paid in generic mana; give its "
                f"'cost' a 'mana' and nothing else, not {sorted(priced) or 'nothing'}"
            )
        surcharge = ManaCost.parse(str(priced["mana"]))
        if surcharge.generic < 1 or surcharge.mana_value() != surcharge.generic:
            raise DslError(
                f"{where}.cost.mana: ability_cost_increase's mana is generic "
                f"only, one or more, got {priced['mana']!r}"
            )
        _compile_cost(model.cost, where)
    elif model.effect == "granted_alternative_cost":
        # The price that replaces the mana cost, so a grant without one is
        # `free_cast_permission` under another name. Energy or life, a whole
        # number of one of them: the cast line prices its mana half free, so a
        # mana part here would never be charged, and anything that asks a
        # question (a sacrifice, a discard) would have to be asked inside the
        # cast where nothing answers it.
        if model.cost is None:
            raise DslError(
                f"{where}: granted_alternative_cost needs a 'cost' -- a "
                f"replacement price of nothing is free_cast_permission"
            )
        priced = prune_cost(model.cost.model_dump())
        allowed = {"pay_energy", "pay_life"}
        if not priced or set(priced) - allowed:
            raise DslError(
                f"{where}: granted_alternative_cost is paid in energy or life; "
                f"give its 'cost' a 'pay_energy' or a 'pay_life' and nothing "
                f"else, not {sorted(set(priced) - allowed) or 'nothing'}"
            )
        if any(not isinstance(priced[k], int) or priced[k] < 1 for k in priced):
            raise DslError(
                f"{where}.cost: granted_alternative_cost takes whole numbers, "
                f"1 or more, got {priced!r}"
            )
        _compile_cost(model.cost, where)
    elif model.cost is not None:
        raise DslError(
            f"{where}: a static ability has no cost to pay; 'cost' means "
            f"something only on 'ward', 'attack_tax', 'block_tax', "
            f"'spell_cost_increase', 'ability_cost_increase' and "
            f"'granted_alternative_cost' (and on activated abilities)"
        )
    if model.x_per_attacker is not None and model.effect != "attack_tax":
        # The X of a per-attacker price; on any other static it would load,
        # print and size nothing.
        raise DslError(
            f"{where}: 'x_per_attacker' only means anything on an attack_tax, "
            f"not on {model.effect!r}"
        )
    if model.or_planeswalkers and model.effect != "attack_tax":
        # "...attack you **or planeswalkers you control**" is a clause of an
        # attack tax and of nothing else; on any other static it would load,
        # print and change nothing.
        raise DslError(
            f"{where}: 'or_planeswalkers' only means anything on an attack_tax, "
            f"not on {model.effect!r}"
        )
    if model.defending is not None and model.effect != DEFENDING_WORDS[model.defending]:
        # "...attacks <that player> each combat if able" is a clause of the
        # attack requirement, and "can attack players who attacked you during
        # their last turn" a clause of the defender waiver; each word belongs to
        # its one effect, and anywhere else it would load, print and change
        # nothing.
        raise DslError(
            f"{where}: 'defending' only means anything on an "
            f"{DEFENDING_WORDS[model.defending]} when it is {model.defending!r}, "
            f"not on {model.effect!r}"
        )
    if model.player_only and model.effect != "cant_attack_you":
        # "...can't attack you" with the walkers left open is a clause of the
        # wall and of nothing else; `attack_tax` already reaches only the
        # player unless told otherwise, and on any other static the key would
        # load, print and change nothing.
        raise DslError(
            f"{where}: 'player_only' only means anything on a cant_attack_you, "
            f"not on {model.effect!r}"
        )

    for field_name in ("power", "toughness", "amount"):
        value = getattr(model, field_name)
        if value is not None:
            _validate_static_value(value, f"{where}.{field_name}")

    for k in model.keywords:
        if k not in KNOWN_KEYWORDS:
            raise DslError(f"{where}: unknown keyword {k!r}")
    # Annihilator N granted with its number (Eldrazi Conscription's "has
    # trample and annihilator 2"): the one numbered keyword a grant_keyword may
    # hand out, because the static carries N in a key of its own. The word and
    # the number together or not at all, as on a card -- the word alone
    # annihilates nothing, and the number alone is a key nothing reads.
    carried: frozenset[str] = frozenset()
    if model.annihilator is not None or (
        model.effect == "grant_keyword" and "annihilator" in model.keywords
    ):
        if model.effect != "grant_keyword" or "annihilator" not in model.keywords:
            raise DslError(
                f"{where}: 'annihilator' is the N of a granted annihilator and "
                f"belongs on a grant_keyword static whose 'keywords' name it"
            )
        if (
            isinstance(model.annihilator, bool)
            or not isinstance(model.annihilator, int)
            or model.annihilator < 1
        ):
            raise DslError(
                f"{where}: granting annihilator needs its N as a positive whole "
                f"number in 'annihilator' -- \"has annihilator 2\" is "
                f"{{'keywords': ['annihilator'], 'annihilator': 2}}"
            )
        carried = NUMBER_CARRYING_GRANT_KEYWORDS
    # Losing toxic is sayable -- `chars` drops the word and `damage_player`
    # reads the derived keywords -- so only the granting statics are refused.
    # `lose_keyword_timestamped` refuses them below, for its own reason.
    if model.effect not in ("lose_keyword", "lose_keyword_timestamped"):
        refuse_numbered_grant(model.keywords, where, carried)

    if model.effect == "activate_loyalty_as_though_instant":
        # Whose loyalty abilities, in the permanent-filter language every other
        # `affects` static uses. Required rather than defaulted to "self": a
        # missing filter matches *every* permanent, so the omission would hand
        # every planeswalker on the table instant-speed loyalty -- the loudest
        # possible over-grant, arriving silently.
        if model.affects is None:
            raise DslError(
                f"{where}: activate_loyalty_as_though_instant needs 'affects' -- "
                f"whose loyalty abilities are freed; {{'self_only': true}} is the "
                f"printed \"loyalty abilities of this permanent\""
            )
        if model.affects_player is not None or model.amount is not None:
            # It is about a permanent's abilities, not about a seat, and it has
            # no size. A key nothing reads would load clean and promise more
            # than the static does.
            raise DslError(
                f"{where}: activate_loyalty_as_though_instant takes 'affects' and an "
                f"optional 'condition', and no 'affects_player' or 'amount'"
            )

    if model.effect == "set_types" and not model.types:
        raise DslError(f"{where}: set_types needs the types it sets")

    if model.effect == "replace_graveyard":
        # Whose graveyards are replaced is the printed clause and it differs
        # across the family: Rest in Peace says "a card or token" with no player
        # at all (so `"any"`), Leyline of the Void says "your opponents'". Made
        # required rather than defaulted for `enters_tapped`'s reason -- there is
        # no honest default when printed cards disagree, and a silent `"any"`
        # would turn Leyline into Rest in Peace.
        #
        # Deliberately *not* added to `PLAYER_WIDE_STATIC_EFFECTS` despite taking
        # the key: that set is subtracted from `GRANTABLE_STATIC_EFFECTS` because
        # its readers walk printed faces through `_active_player_statics`, and
        # this one reads `_battlefield_statics`, which sees a granted ability. So
        # a granted `replace_graveyard` would work, and marking it ungrantable
        # would be a refusal with no reason behind it.
        if model.affects_player is None:
            raise DslError(
                f"{where}: replace_graveyard needs 'affects_player' -- 'any' for "
                f"Rest in Peace, 'opponent' for Leyline of the Void. There is no "
                f"honest default when the printed cards disagree"
            )
        destination = str(model.destination or "exile")
        if destination not in ("exile", "library", "hand"):
            raise DslError(
                f"{where}: replace_graveyard destination {destination!r} is not a "
                f"zone a printed card in this family redirects to"
            )

    if model.effect == "replace_dies":
        # `affects` is required by the general rule above, and it is the whole
        # printed clause: "a nontoken creature an opponent controls" is a filter
        # on the dying permanent, read against its controller, not a seat whose
        # graveyard is replaced. `affects_player` would be a key nothing reads.
        if model.affects_player is not None:
            raise DslError(
                f"{where}: replace_dies names the dying permanent with 'affects' "
                f"(its controller included); 'affects_player' is replace_graveyard's"
            )
        # Exile is the only zone a printed die-replacement sends a creature to.
        # Required rather than defaulted, for `replace_graveyard`'s reason: the
        # destination is printed and the card file should say it.
        if model.destination != "exile":
            raise DslError(
                f"{where}: replace_dies needs 'destination': 'exile' -- the zone the "
                f"printed card sends the creature to instead"
            )
    elif model.and_create and model.effect != "replace_token_creation":
        raise DslError(
            f"{where}: 'and_create' is a replace_dies or replace_token_creation "
            f"rider; on {model.effect!r} nothing would create the tokens"
        )
    if model.and_create_per_token:
        # "Plus that many" counts the tokens of a creation event and adds the
        # `and_create` ids that many times; anywhere else, or with nothing to
        # add, it would load clean and change nothing.
        if model.effect != "replace_token_creation":
            raise DslError(
                f"{where}: 'and_create_per_token' counts the tokens of a creation "
                f"event, so it only means anything on replace_token_creation, "
                f"not on {model.effect!r}"
            )
        if not model.and_create:
            raise DslError(
                f"{where}: 'and_create_per_token' needs 'and_create' -- the token "
                f"ids added that many times"
            )

    if model.effect == "untap_limit":
        if model.amount is None:
            # A cap with no number is not a cap. Absent, `_static_value` reads it
            # as 0 and the card becomes "can't untap **any** lands" -- Rising
            # Waters rather than Winter Orb, and strictly harsher than anything
            # this effect is meant to express.
            raise DslError(
                f"{where}: untap_limit needs an 'amount' -- the most that may untap. "
                f"Without it the cap is zero, which is a different and harsher card"
            )
        if model.affects is None:
            # Which permanents are capped is the printed clause: Winter Orb says
            # lands. Filterless it would cap every permanent the player controls,
            # and the filter language defaults to the source's own side anyway.
            raise DslError(
                f"{where}: untap_limit needs 'affects' naming which permanents are "
                f"capped -- Winter Orb says lands, and a filterless cap holds down "
                f"the whole board"
            )

    if model.effect == "enters_untapped":
        if model.affects is None:
            # The filter defaults to your own side, so a missing one would be a
            # narrower card than "other permanents enter untapped" and a wider
            # one than nothing; the printed clause says whose.
            raise DslError(
                f"{where}: enters_untapped needs 'affects' naming whose permanents "
                f"arrive untapped -- 'other permanents' is controller 'any' with "
                f"exclude_self"
            )
        if model.amount is not None:
            raise DslError(
                f"{where}: enters_untapped is a fact about an arrival, not a "
                f"quantity; it takes 'affects' and an optional 'condition'"
            )

    if model.effect == "enters_tapped":
        if model.affects is None:
            # Whose permanents arrive tapped is the printed clause, and the
            # filter defaults to `controller: "you"` -- so an absent one would
            # tap the card's own side, which is what `self_enters_tapped` was
            # already doing wrongly on ten cards in the pool. "Permanents enter
            # tapped" (Orb of Dreams) is written with an explicit
            # `controller: "any"`, so the symmetric case is a statement rather
            # than an omission.
            raise DslError(
                f"{where}: enters_tapped needs 'affects' naming whose permanents "
                f"arrive tapped -- the filter defaults to your own side, and "
                f"'permanents enter tapped' is controller 'any' said out loud"
            )
        if model.amount is not None:
            raise DslError(
                f"{where}: enters_tapped is a fact about an arrival, not a "
                f"quantity; it takes 'affects' and an optional 'condition'"
            )

    if model.effect == "cant_have_counters":
        # Darksteel Angel: "Creatures you control can't have -1/-1 counters put
        # on them." Both halves are the printed clause: no filter would shield
        # every permanent on the table, and no kind would forbid every counter
        # -- loyalty and lore included -- which no printed card says.
        if model.affects is None:
            raise DslError(
                f"{where}: cant_have_counters needs 'affects' naming the "
                f"permanents that can't have the counters -- Darksteel Angel says "
                f"creatures you control"
            )
        if model.counter is None:
            raise DslError(
                f"{where}: cant_have_counters needs 'counter', the kind that "
                f"can't be put on (\"-1/-1\")"
            )
        _check_counter_kind(model.counter, f"{where}.counter")

    if model.effect == "legend_rule_exemption":
        # Council of Reeds: "The legend rule doesn't apply to creatures you
        # control." No filter would lift the rule for every permanent on the
        # table, including the opponents', which no printed card of this shape
        # says; Mirror Gallery's "doesn't apply" is written `controller: any`.
        if model.affects is None:
            raise DslError(
                f"{where}: legend_rule_exemption needs 'affects' naming the "
                f"permanents the legend rule doesn't apply to -- Council of "
                f"Reeds says creatures you control"
            )
        if model.amount is not None:
            raise DslError(
                f"{where}: legend_rule_exemption is an exemption, not a "
                f"quantity; it takes 'affects' and an optional 'condition'"
            )

    if model.effect == "enters_with_additional_counters":
        # Oath of Gideon: "Each planeswalker you control enters with an
        # additional loyalty counter on it." All three are the printed clause,
        # and each one missing loads as a different card: no filter reaches
        # every arrival on the table, no kind has nothing to add, and no amount
        # adds none.
        if model.affects is None:
            raise DslError(
                f"{where}: enters_with_additional_counters needs 'affects' naming "
                f"whose arrivals get the counters -- Oath of Gideon says "
                f"planeswalkers you control"
            )
        if model.counter is None:
            raise DslError(
                f"{where}: enters_with_additional_counters needs 'counter', the "
                f"kind the arrival gets more of"
            )
        _check_counter_kind(model.counter, f"{where}.counter")
        if (
            isinstance(model.amount, Mapping)
            and len(model.amount) == 1
            and set(model.amount) <= STATIC_DEATHS_KEYS
        ):
            # Gorma, the Gullet: "...for each creature that died under your
            # control this turn." One turn-ledger death tally alone, read
            # through the static value language as the creature enters, with
            # the bare player specs that language allows. Only the deaths:
            # `spells_cast_this_turn` and `permanents_entered_this_turn` would
            # each count the arrival itself, which is the "already" question
            # below again with no printed card to answer it.
            _validate_static_value(model.amount, f"{where}.amount")
        elif isinstance(model.amount, Mapping):
            # Giada, Font of Hope: "...for each Angel you already control." A
            # count of permanents and nothing else: the engine evaluates it
            # leaving out the entering group ("already"), which only means
            # something for a count over the battlefield -- a `times` or a life
            # total would need its own reading of the word.
            if set(model.amount) != {"count"}:
                raise DslError(
                    f"{where}: enters_with_additional_counters takes an 'amount' of "
                    f"a whole number, {{'count': <battlefield filter>}} or "
                    f"{{'creatures_died_this_turn': <player>}} alone "
                    f"(got {sorted(model.amount)})"
                )
            spec = model.amount["count"]
            if isinstance(spec, Mapping) and str(spec.get("zone", "battlefield")) != "battlefield":
                raise DslError(
                    f"{where}.amount.count: counts what you already control, so it "
                    f"is a battlefield filter (got zone {spec.get('zone')!r})"
                )
            _validate_static_count_filter(spec, f"{where}.amount.count")
        elif (
            not isinstance(model.amount, int) or isinstance(model.amount, bool) or model.amount < 1
        ):
            raise DslError(
                f"{where}: enters_with_additional_counters needs 'amount', a whole "
                f"number of 1 or more, a {{'count': ...}} or a "
                f"{{'creatures_died_this_turn': ...}} (got {model.amount!r})"
            )

    if model.effect == "lose_keyword":
        # Named keywords only. An empty list would subtract nothing and load
        # clean, printing "can't have or gain first strike" over an inert
        # static -- and "lose *all* keywords" is a different sentence that no
        # card in this cycle prints, so it is not the honest default.
        if not model.keywords:
            raise DslError(
                f"{where}: lose_keyword needs the keywords it removes -- an empty "
                f"list is an inert static wearing a printed prohibition"
            )
        if model.affects is None:
            # Whose creatures lose it is the printed clause: the Archetype cycle
            # says "creatures your opponents control", and the filter defaults
            # `controller: "you"`, so an absent one would strip the keyword from
            # the wrong side of the table -- a card that reads as a hoser and
            # hoses its own controller.
            raise DslError(
                f"{where}: lose_keyword needs 'affects' naming whose permanents "
                f"lose the keyword -- the filter defaults to your own, which is "
                f"the opposite of every printed card in this cycle"
            )

    if model.effect == "lose_keyword_timestamped":
        # "Equipped creature ... loses flying" -- the plain removal a newer
        # grant overrides (613.7). Its `lose_keyword` neighbour's two
        # requirements, for that static's reasons: named keywords, and the
        # printed clause naming whose permanents lose them.
        if not model.keywords:
            raise DslError(
                f"{where}: lose_keyword_timestamped needs the keywords it removes "
                f"-- an empty list is an inert static wearing a printed removal"
            )
        if model.affects is None:
            raise DslError(
                f"{where}: lose_keyword_timestamped needs 'affects' naming whose "
                f"permanents lose the keyword -- {{'attached': true}} is the "
                f"printed \"equipped creature\" or \"enchanted creature\""
            )
        numbered = [k for k in model.keywords if k in {w.value for w in NUMBERED_KEYWORDS}]
        if numbered:
            # An instance of annihilator is counted off the printed card and
            # each granting static (`annihilator_instances`), which knows no
            # timestamps, so a removal it cannot order would leave the count
            # disagreeing with the keyword.
            raise DslError(
                f"{where}: lose_keyword_timestamped cannot remove {numbered!r}: a "
                f"numbered keyword's instances are not ordered by timestamp"
            )

    if model.effect == "imprint_characteristics":
        # Duplicant: "…this creature has the power, toughness, and creature
        # types of the last creature card exiled with it. It's still a
        # Shapeshifter." The link it reads is the source's own
        # (`exiled_cards`), so "this creature" is the only thing it can
        # describe; a wider filter would hand every matching creature the
        # source's imprint. The size comes from the card in exile, so a
        # written one is a second answer to the same question, and `subtypes`
        # is the creature type it keeps -- literal names only.
        if dict(model.affects or {}) != {"self_only": True}:
            raise DslError(
                f"{where}: imprint_characteristics describes the creature that "
                f'exiled the card; its \'affects\' is {{"self_only": true}}'
            )
        if model.power is not None or model.toughness is not None or model.types:
            raise DslError(
                f"{where}: imprint_characteristics reads power, toughness and "
                f"creature types off the exiled card; it takes no 'power', "
                f"'toughness' or 'types'"
            )
        for entry in model.subtypes:
            if not isinstance(entry, str):
                raise DslError(
                    f"{where}.subtypes: imprint_characteristics keeps literal "
                    f"creature types ('It's still a Shapeshifter'), not {entry!r}"
                )

    if model.effect in ("grant_exiled_abilities", "grant_graveyard_abilities"):
        # Hazel's Brewmaster: "Foods you control have all activated abilities
        # of all creature cards exiled with this creature." Trazyn the
        # Infinite: "...it has all activated abilities of all artifact cards in
        # your graveyard." `types` is the card type the lending cards must have
        # ("creature cards") and is required: left out, the static would lend
        # the abilities of every card it reads, which is a stronger card than
        # any printed. `affects` is who receives them; without it nothing would.
        effect = model.effect
        cards = "exiled cards'" if effect == "grant_exiled_abilities" else "graveyard cards'"
        if model.affects is None:
            raise DslError(
                f"{where}: {effect} needs 'affects' naming the "
                f"permanents that have the {cards} activated abilities"
            )
        if not model.types:
            raise DslError(
                f"{where}: {effect} needs 'types' -- the card "
                f'types of the cards it reads ("creature cards" is '
                f'["Creature"])'
            )
        unknown = [t for t in model.types if t not in {c.value for c in CardType}]
        if unknown:
            raise DslError(f"{where}.types: unknown card type(s) {unknown}")
        if model.ability is not None or model.subtypes or model.keywords:
            raise DslError(
                f"{where}: {effect} lends what the cards it reads "
                f"print; it takes no 'ability', 'subtypes' or 'keywords'"
            )

    if model.off_battlefield:
        _validate_off_battlefield(model, where)

    if model.effect == "set_creature_types":
        # "…is a Dragon … (It loses all other creature types.)" The list is
        # the creature-type line the permanent ends with, so an empty one is
        # refused -- it would strip a creature's types and print no sentence
        # that says so -- and so is a non-creature subtype: an Equipment named
        # here would be kept off every creature it never belonged on (205.3d)
        # and the line would silently grant nothing. `types` has no reader on
        # this static; "is a green Elk *creature*" is `set_types` beside it.
        if not model.subtypes:
            raise DslError(f"{where}: set_creature_types needs the creature types it sets")
        for entry in model.subtypes:
            if not isinstance(entry, str):
                raise DslError(
                    f"{where}.subtypes: set_creature_types names literal creature "
                    f"types, not {entry!r}"
                )
            if SUBTYPE_CLASS.get(entry, "Creature") != "Creature":
                raise DslError(
                    f"{where}.subtypes: {entry!r} is not a creature type -- "
                    f"set_creature_types replaces creature types only"
                )
        if model.types:
            raise DslError(
                f"{where}: set_creature_types takes no 'types' -- replace the card "
                f"types with a set_types static beside it"
            )

    if model.effect == "set_colors":
        # `[]` is colourless and is the point of the effect, so the check is for
        # the field being *absent* -- a `set_colors` with nothing said would
        # silently repaint everything it touches colourless.
        if model.colors is None:
            raise DslError(
                f"{where}: set_colors needs 'colors' -- use [] for colourless, "
                f"which is a statement rather than an omission"
            )
        for color in model.colors:
            if color not in KNOWN_COLORS:
                raise DslError(f"{where}: unknown colour {color!r}")

    if model.effect == "mana_retention":
        # "You don't lose unspent red mana as steps and phases end." The
        # symbols are the whole of the effect, so an absent or empty list is a
        # static that keeps nothing -- the line printed and never true. `C` is
        # a type of mana and not a colour, and Upwelling's "unspent mana" is
        # all six types, so the list is over mana symbols rather than colours.
        if not model.colors:
            raise DslError(
                f"{where}: mana_retention needs 'colors' -- the mana symbols "
                f"(W, U, B, R, G, C) the player does not lose as steps end"
            )
        unknown = [c for c in model.colors if c not in MANA_SYMBOLS]
        if unknown:
            raise DslError(
                f"{where}.colors: unknown mana symbol(s) {unknown}; "
                f"mana_retention names {list(MANA_SYMBOLS)}"
            )
        if len(set(model.colors)) != len(model.colors):
            raise DslError(f"{where}.colors: a symbol is named twice")
        if model.affects is not None or model.amount is not None:
            raise DslError(
                f"{where}: mana_retention keeps mana for the named players; it "
                f"takes 'affects_player', 'colors' and an optional 'condition', "
                f"and no 'affects' or 'amount'"
            )

    if model.effect == "mana_becomes_colorless" and (
        model.affects is not None or model.amount is not None or model.colors is not None
    ):
        # "If you would lose unspent mana, that mana becomes colorless
        # instead." Every type of mana, so there is no symbol list to name: a
        # `colors` here is an attempt at `mana_retention`, which keeps the
        # colour this static takes away, and nothing would read it.
        raise DslError(
            f"{where}: mana_becomes_colorless turns all of the named players' "
            f"unspent mana colorless; it takes 'affects_player' and an optional "
            f"'condition', and no 'affects', 'amount' or 'colors' (keeping the "
            f"colours is mana_retention)"
        )

    if model.effect == "grant_ability" and model.ability is None:
        raise DslError(
            f"{where}: grant_ability needs 'ability' -- the index into this "
            f"card's 'grantable_abilities'"
        )

    qualities = [*model.from_types, *model.from_subtypes, *model.from_colors]
    if model.from_colors_outside_commander_identity:
        # A quality, and the loudest kind of one: it is up to five colours.
        qualities.append("outside commander identity")
    if model.from_colorless:
        qualities.append("colorless")
    if model.from_mana_value is not None:
        qualities.append("mana value")
    if model.from_everything:
        qualities.append("everything")
    if model.effect in ("protection", "player_protection"):
        # A protection static that names nothing protects from nothing -- a card
        # that looks implemented and is not, which is the one failure this pass
        # exists to stop. The seat-side static spells its qualities with the
        # same keys, so it meets the same checks.
        if not qualities:
            raise DslError(
                f"{where}: {model.effect} needs from_types/from_subtypes/from_colors/"
                f"from_colorless/from_mana_value/from_everything/"
                f"from_colors_outside_commander_identity"
            )
        if model.from_everything and len(qualities) > 1:
            # Everything already contains every other quality; writing one
            # beside it is a second sentence no card prints, and dead weight.
            raise DslError(
                f"{where}: 'from_everything' already covers every other quality -- "
                f"write it alone"
            )
        if model.effect == "player_protection" and model.affects is not None:
            # "You have protection" names a seat. An `affects` beside it would
            # load clean and be read by nothing -- the creature half of
            # "you and creatures you control" is its own `protection` static.
            raise DslError(
                f"{where}: player_protection names players with 'affects_player'; "
                f"protection for permanents is a separate 'protection' static"
            )
        _refuse_protection_sentinels(model.from_subtypes, where)
        if model.from_mana_value is not None:
            _check_protection_mana_value(model.from_mana_value, where)
        if model.from_colors_outside_commander_identity and model.from_colors:
            # The computed set already covers every colour the commander lacks,
            # and a printed colour *inside* the identity is a second sentence no
            # card prints. Written together, one of the two is dead weight or a
            # silent widening, and nothing on the board would say which.
            raise DslError(
                f"{where}: 'from_colors_outside_commander_identity' is the whole "
                f"colour set; do not also list 'from_colors'"
            )
        for t in model.from_types:
            if isinstance(t, dict):
                # "Protection from the chosen card type." The one dynamic
                # entry, and a near miss is refused: unrefused it would resolve
                # to nothing and protect from nothing for ever.
                if t != {"chosen_card_type_of": "self"}:
                    raise DslError(
                        f'{where}: the only dynamic from_types entry is '
                        f'{{"chosen_card_type_of": "self"}}, not {t!r}'
                    )
                continue
            if t not in KNOWN_TYPES:
                raise DslError(f"{where}: unknown type {t!r} in from_types")
        for c in model.from_colors:
            if isinstance(c, dict):
                # "Protection from the chosen color." The colour twin of the
                # chosen card type above, refused on a near miss for the same
                # reason: it would resolve to nothing for ever.
                if c != {"chosen_color_of": "self"}:
                    raise DslError(
                        f'{where}: the only dynamic from_colors entry is '
                        f'{{"chosen_color_of": "self"}}, not {c!r}'
                    )
                continue
            if c in ("C", "colorless"):
                raise DslError(
                    f"{where}: colorless is not a colour (105.2c) -- write "
                    f"'from_colorless': true, not {c!r} in from_colors"
                )
            if c not in KNOWN_COLORS:
                raise DslError(f"{where}: unknown color {c!r} in from_colors")
    elif qualities:
        raise DslError(
            f"{where}: from_types/from_subtypes/from_colors/from_colorless/"
            f"from_mana_value/from_everything/from_colors_outside_commander_identity "
            f"need effect "
            f"'protection' "
            f"or 'player_protection'"
        )
    if model.spares is not None:
        # "This effect doesn't remove this Aura." Only the Aura or Equipment
        # that grants the protection to its host can be the one spared; on any
        # other static there is no attachment for the exemption to keep, and
        # it would load and be read by nothing.
        if model.effect != "protection" or model.spares != "self":
            raise DslError(
                f"{where}: 'spares' is \"self\" on a 'protection' static, "
                f"the Aura or Equipment it does not remove from its host"
            )
        if not (model.affects or {}).get("attached"):
            raise DslError(
                f"{where}: 'spares': \"self\" needs affects "
                f'{{"attached": true}} -- only the host of the static\'s '
                f"own source can be protected from it and keep it"
            )

    _validate_static_condition(model.condition, f"{where}.condition")
    if (
        static_condition_names_affected(model.condition)
        and model.effect not in STATIC_AFFECTED_CONDITION_EFFECTS
    ):
        # Asked once per static everywhere else, with no permanent to name the
        # controller of -- `_static_active` would defer it for ever, and the
        # static would apply as if the clause were not printed.
        raise DslError(
            f"{where}.condition: {AFFECTED_CONTROLLER!r} names the controller of the "
            f"permanent the static is applied to, which only "
            f"{sorted(STATIC_AFFECTED_CONDITION_EFFECTS)} read one at a time; "
            f"{model.effect!r} does not"
        )

    if (
        static_condition_reads_derived(model.condition)
        and model.effect not in STATIC_DERIVED_CONDITION_EFFECTS
    ):
        # Anywhere else the condition is asked inside the pipeline, where the
        # derived board is half-computed; `_static_active` would defer it for
        # ever and the static would apply as if the clause were not printed.
        raise DslError(
            f"{where}.condition: 'exists_derived' reads current characteristics, "
            f"which only {sorted(STATIC_DERIVED_CONDITION_EFFECTS)} read outside the "
            f"layer pipeline; {model.effect!r} does not"
        )

    static: dict[str, Any] = {"effect": model.effect}
    if model.effect == "replace_lose_game" or (
        model.effect in ("prevent_damage", "replace_empty_draw") and model.effects
    ):
        # What happens instead, carried on the mapping because the mapping is
        # all `player_statics.lose_game_replacement` ever sees -- and, on a
        # `prevent_damage` total shield, the 615.5 rider
        # `characteristics.damage_prevented_with_effects` hands to
        # `primitives.damage_permanent`; on `replace_empty_draw`, what
        # `replacements._replace_empty_draw` runs instead of winning.
        static["effects"] = [dict(e) for e in model.effects]
    if model.condition is not None:
        static["condition"] = dict(model.condition)
    if model.affects is not None:
        static["affects"] = dict(model.affects)
    if model.affects_spells is not None:
        static["affects_spells"] = dict(model.affects_spells)
    if model.max_mana_value is not None:
        static["max_mana_value"] = model.max_mana_value
    if model.affects_token is not None:
        static["affects_token"] = dict(model.affects_token)
    if model.create_instead:
        static["create_instead"] = list(model.create_instead)
    if model.token_multiplier is not None:
        static["token_multiplier"] = model.token_multiplier
    if model.copy_instead is not None:
        static["copy_instead"] = dict(model.copy_instead)
    # `replace_counters`' three. Copied explicitly for the whitelist reason
    # spelled out below: a field the schema accepts and this loop forgets
    # loads, compiles and applies with the clause absent -- here that would be
    # a High Score that replaces every counter in the game, or doubles nothing.
    # `replace_damage`'s four, copied explicitly for the whitelist reason
    # below: forgotten here, the Flail would double every source's damage to
    # everything, or none of it.
    # `ability_cost_reduction`'s four, copied explicitly for the whitelist reason
    # below -- and this one bites hardest: without `affects_abilities` the class
    # filter reads empty, and an empty filter discounts *every* activated
    # ability on the table rather than none.
    if model.affects_abilities is not None:
        static["affects_abilities"] = dict(model.affects_abilities)
    if model.activated_by is not None:
        static["activated_by"] = model.activated_by
    if model.targeting is not None:
        static["targeting"] = dict(model.targeting)
    if model.first_during_your_turn:
        static["first_during_your_turn"] = True
    if model.first_each_turn:
        static["first_each_turn"] = True
    if model.from_graveyard:
        static["from_graveyard"] = True
    if model.mana_floor is not None:
        static["mana_floor"] = model.mana_floor
    if model.damage_multiplier is not None:
        static["damage_multiplier"] = model.damage_multiplier
    if model.damage_addend is not None:
        static["damage_addend"] = model.damage_addend
    if model.damage_source is not None:
        static["damage_source"] = dict(model.damage_source)
    if model.combat_only:
        static["combat_only"] = True
    if model.noncombat_only:
        static["noncombat_only"] = True
    if model.counter_multiplier is not None:
        static["counter_multiplier"] = model.counter_multiplier
    if model.counter_addend is not None:
        static["counter_addend"] = model.counter_addend
    if model.counter is not None:
        static["counter"] = model.counter
    if model.remove_counters is not None:
        static["remove_counters"] = {
            "counter": model.remove_counters["counter"],
            "amount": int(model.remove_counters.get("amount", 1)),
        }
    if model.effects_only:
        static["effects_only"] = True
    if model.put_by is not None:
        static["put_by"] = model.put_by
    if model.loss_multiplier is not None:
        static["loss_multiplier"] = model.loss_multiplier
    if model.gain_multiplier is not None:
        static["gain_multiplier"] = model.gain_multiplier
    if model.gain_addend is not None:
        static["gain_addend"] = model.gain_addend
    if model.lose_instead:
        static["lose_instead"] = True
    if model.draw_multiplier is not None:
        static["draw_multiplier"] = model.draw_multiplier
    if model.except_first_in_draw_step:
        static["except_first_in_draw_step"] = True
    if model.mill_multiplier is not None:
        static["mill_multiplier"] = model.mill_multiplier
    if model.surveil_addend is not None:
        static["surveil_addend"] = model.surveil_addend
    if model.surveil_optional:
        static["surveil_optional"] = True
    if model.reveal_optional:
        static["reveal_optional"] = True
    if model.affects_player is not None:
        static["affects_player"] = model.affects_player
    if model.tapped_permanent is not None:
        static["tapped_permanent"] = dict(model.tapped_permanent)
    if model.add_mana is not None:
        static["add_mana"] = model.add_mana
    # `grant_warp`'s price. Copied explicitly like every other field here --
    # this dict is a whitelist, not a dump of the model -- and forgotten it
    # would be the worst of the omissions on this list: the grant would load
    # and offer warp for nothing.
    if model.warp_cost is not None:
        static["warp_cost"] = model.warp_cost
    # `grant_miracle`'s price, whitelisted for `warp_cost`'s reason.
    if model.miracle_cost is not None:
        static["miracle_cost"] = model.miracle_cost
    # `grant_evoke`'s price, whitelisted for `warp_cost`'s reason.
    if model.evoke_cost is not None:
        static["evoke_cost"] = model.evoke_cost
    # `grant_pay_generic_with`'s currency, whitelisted for `warp_cost`'s reason.
    if model.pay_generic_with is not None:
        if model.effect != "grant_pay_generic_with":
            # Read by nothing else: a static carrying it would load clean and
            # grant no keyword.
            raise DslError(
                f"{where}: 'pay_generic_with' on a static is read only by "
                f"grant_pay_generic_with, not {model.effect!r}"
            )
        static["pay_generic_with"] = model.pay_generic_with
    # `double_triggers`' cause clause. Copied explicitly like every other field
    # here: this dict is a whitelist, not a dump of the model, so a field the
    # schema accepts and this loop forgets is silently dropped -- the static
    # loads, compiles and applies with the clause simply absent. Veyran doubled
    # an upkeep trigger for exactly that reason before these three lines.
    if model.cause_events is not None:
        static["cause_events"] = list(model.cause_events)
    if model.cause_controller is not None:
        static["cause_controller"] = model.cause_controller
    if model.cause_filter is not None:
        static["cause_filter"] = dict(model.cause_filter)
    if model.cause_combat_damage_to_player:
        static["cause_combat_damage_to_player"] = True
    for field_name in ("power", "toughness", "amount"):
        value = getattr(model, field_name)
        if value is not None:
            static[field_name] = value
    if model.prevent_all:
        static["prevent_all"] = True
    if model.off_battlefield:
        static[OFF_BATTLEFIELD] = True
    if model.destination is not None:
        static["destination"] = model.destination
    if model.and_create:
        static["and_create"] = list(model.and_create)
    if model.and_create_per_token:
        static["and_create_per_token"] = True
    if model.affects_token is not None:
        static["affects_token"] = model.affects_token
    if model.keywords:
        static["keywords"] = list(model.keywords)
    if model.subtypes:
        static["subtypes"] = list(model.subtypes)
    if model.types:
        static["types"] = list(model.types)
    for field_name in ("from_types", "from_subtypes", "from_colors"):
        value = getattr(model, field_name)
        if value:
            static[field_name] = list(value)
    if model.from_colors_outside_commander_identity:
        static["from_colors_outside_commander_identity"] = True
    if model.from_colorless:
        static["from_colorless"] = True
    if model.from_mana_value is not None:
        static["from_mana_value"] = dict(model.from_mana_value)
    if model.from_everything:
        static["from_everything"] = True
    if model.spares is not None:
        static["spares"] = model.spares
    if model.blockers is not None:
        static["blockers"] = dict(model.blockers)
    if model.require_all:
        static["require_all"] = True
    if model.max_blockers is not None:
        static["max_blockers"] = model.max_blockers
    if model.min_blockers is not None:
        static["min_blockers"] = model.min_blockers
    if model.attackers is not None:
        static["attackers"] = dict(model.attackers)
    # A granted annihilator's N, whitelisted for `warp_cost`'s reason: dropped,
    # the grant would load and `annihilator_instances` would have no N to read.
    if model.annihilator is not None:
        static["annihilator"] = model.annihilator
    if model.effect == "ward":
        # Pruned of the fields the model dump carries unset, because this
        # mapping is also what `carddef.ward_ability` keys its intern table on:
        # two cards writing ward {1} must land on one ability, not two that only
        # differ by a `tap: false` nobody wrote.
        static["cost"] = prune_cost(model.cost.model_dump())
    if model.effect in ("attack_tax", "block_tax"):
        static["cost"] = prune_cost(model.cost.model_dump())
    if model.x_per_attacker is not None:
        static["x_per_attacker"] = dict(model.x_per_attacker)
    if model.or_planeswalkers:
        static["or_planeswalkers"] = True
    if model.player_only:
        static["player_only"] = True
    if model.defending is not None:
        static["defending"] = model.defending
    if model.controller is not None:
        static["controller"] = model.controller
    if model.effect in ("spell_cost_increase", "ability_cost_increase", "granted_alternative_cost"):
        # Pruned like the two above, so the mapping `player_statics.spell_life_tax`
        # and `player_statics.granted_alternative_cost` read carries nothing the
        # card did not write.
        static["cost"] = prune_cost(model.cost.model_dump())
    if model.effect == "cast_from_library_top":
        if model.pay_life_instead:
            static["pay_life_instead"] = True
        if model.cast_gains_keywords:
            static["cast_gains_keywords"] = list(model.cast_gains_keywords)
    if model.effect == "cast_from_graveyard":
        # Carried onto the compiled mapping rather than left on the model, for
        # `grant_ability`'s reason a few lines down: the mapping is all
        # `characteristics` ever sees, and a rate limit left behind would read
        # as no limit at all.
        if model.static_max_per_turn:
            static["max_per_turn"] = int(model.static_max_per_turn)
        elif model.escape is not None or model.grants_retrace or (
            model.surveilled_this_turn and not model.grants_flashback
        ):
            # Unmetered, and written as an explicit None so the reader cannot
            # mistake it for a grant that left the key out. The surveil clause
            # is the bound (see the refusal above).
            static["max_per_turn"] = None
        else:
            static["max_per_turn"] = 1
        if model.pay_life_instead:
            static["pay_life_instead"] = True
        if model.escape is not None:
            # Read by `casting.escape_price`: the line it offers and the price
            # `Game._cast` charges.
            static["escape"] = dict(model.escape)
        if model.grants_retrace:
            # Read by `casting.granted_retrace_permission`: the line it offers
            # and the land discard `Game._cast` charges.
            static["grants_retrace"] = True
        if model.grants_flashback:
            # Read by `Game._cast`, which stamps flashback's exile onto the
            # stack item: a permission that is not flashback exiles nothing.
            static["grants_flashback"] = True
        if model.enters_tapped:
            static["enters_tapped"] = True
        if model.arrived_this_turn_from is not None:
            zones = [str(z) for z in model.arrived_this_turn_from]
            if not zones:
                raise DslError(
                    f"{where}: 'arrived_this_turn_from' names no zone at all, so "
                    f"nothing in the graveyard would ever qualify"
                )

            known = {z.lstrip("!") for z in zones} - set(ZONE_NAMES) - {"any"}
            if known:
                raise DslError(f"{where}.arrived_this_turn_from: unknown zone(s) {sorted(known)}")
            static["arrived_this_turn_from"] = zones
    if model.per_permanent_type:
        # Read by `casting._permission_reaches` and
        # `player_statics.graveyard_land_permission`, which bill each use to
        # its type's slot on the granting permanent.
        static["per_permanent_type"] = True
    if model.graveyard_arrival_this_turn is not None:
        # Read where `surveilled_this_turn` is read, and refused elsewhere for
        # its reason below.
        if model.effect not in ("cast_from_graveyard", "play_lands_from_graveyard"):
            raise DslError(
                f"{where}: 'graveyard_arrival_this_turn' narrows a cast_from_graveyard "
                f"or play_lands_from_graveyard permission; nothing reads it on "
                f"{model.effect!r}"
            )
        validate_graveyard_arrival_ways(
            model.graveyard_arrival_this_turn, f"{where}.graveyard_arrival_this_turn"
        )
        static["graveyard_arrival_this_turn"] = list(model.graveyard_arrival_this_turn)
    if model.surveilled_this_turn:
        # Read by the two graveyard permissions' per-object checks and by
        # nothing else, so anywhere else it would be a clause silently dropped.
        if model.effect not in ("cast_from_graveyard", "play_lands_from_graveyard"):
            raise DslError(
                f"{where}: 'surveilled_this_turn' narrows a cast_from_graveyard or "
                f"play_lands_from_graveyard permission; nothing reads it on "
                f"{model.effect!r}"
            )
        static["surveilled_this_turn"] = True
    if model.effect == "cant_cast_spells_from_zones":
        # Resolved to the positive list here, once, by the op's own helper, so
        # the static carries exactly what a `CastLock` row carries and the
        # reader needs no inversion -- see `primitives.cast_locked_zones`.
        static["zones"] = shut_cast_zones(model.zones, model.except_zones)
    elif model.zones is not None or model.except_zones is not None:
        # Copied for one effect only. Left to load on any other static, the
        # key would be read by nothing -- a "from" clause silently dropped.
        raise DslError(
            f"{where}: 'zones' / 'except_zones' belong to cant_cast_spells_from_zones, "
            f"not {model.effect!r}"
        )
    if model.effect == "mana_retention":
        # Copied for the whitelist reason above: left behind, the static would
        # load and keep no mana at all.
        static["colors"] = list(model.colors or ())
    if model.effect == "grant_ability":
        # Which of the card's `grantable_abilities` is handed over. Carried onto
        # the compiled mapping rather than left on the model, because the
        # mapping is all `characteristics.abilities_of` ever sees: left behind,
        # its `static.get("ability", 0)` read 0 for every card, so one with two
        # grantable abilities silently granted the first whichever it named.
        # Invisible until a card had two, which is what Inspiring Leader's
        # quoted static makes ordinary.
        static["ability"] = int(model.ability or 0)

    # "As long as this card is **in your graveyard** and you control a
    # Mountain..." -- Anger. `active_zones` was read on the activated and
    # triggered branches and dropped here, so every static was pinned to the
    # battlefield default: a static written on Anger switched on the moment it
    # resolved as a 2/2, granting the team haste from play, and switched off
    # when it died -- the exact inverse of the printed card.
    #
    # The zone clause needs no separate condition. Being gathered only while the
    # card sits there *is* "as long as this card is in your graveyard", and
    # `characteristics._active_statics` is what enforces it.
    #
    # `command` joined the two for eminence (702.106): "as long as The Ur-Dragon
    # is in the command zone **or on the battlefield**, other Dragon spells you
    # cast cost {1} less" is one static with both zones on it, because being
    # gathered from either *is* the "as long as" -- the same argument Anger
    # makes one zone over. `characteristics._command_zone_statics` and
    # `player_statics._active_player_statics` are the walks that make it true.
    zones = tuple(Zone(z) for z in model.active_zones)
    unsupported = set(zones) - {Zone.BATTLEFIELD, Zone.GRAVEYARD, Zone.COMMAND}
    if unsupported:
        # Only the three the walks actually visit. A static declaring `hand` or
        # `exile` would load clean and never once be collected, which is the
        # inert-card failure this pass exists to refuse.
        raise DslError(
            f"{where}: a static can be active on the battlefield, in a graveyard "
            f"or in the command zone; nothing collects one in "
            f"{sorted(z.value for z in unsupported)}"
        )
    return Ability(
        kind=AbilityKind.STATIC,
        index=index,
        text=model.text,
        static=static,
        active_zones=zones,
    )
