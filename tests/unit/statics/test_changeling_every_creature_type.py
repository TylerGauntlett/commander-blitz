"""Changeling is **every** creature type -- the 205.3m list, not a sample of it.

    Changeling (This object is every creature type.)

702.73a, and Mutavault's "with all creature types" and Maskwood Nexus's "are
every creature type" mean the same set. The DSL used to write it as an
`add_subtype` static over a closed list of thirty common types, so a
changeling was no Elk, Sorcerer, Mutant, Avatar or Incarnation: Jegantha's
Elk count, a Sorcerer lord, Omni-Changeling copying "a creature of the chosen
type" all passed it by -- the Ashling, the Limitless deck is the witness.

The fix is a spelling, ``"subtypes": "all_creature_types"``, that the loader
expands to `enums.CREATURE_TYPES` before validation, so every reader of a
subtype set keeps reading plain names. The list is derived from the
committed catalog the way `SUBTYPE_CLASS` is, and that derivation is pinned
here so a catalog refresh that prints a new creature type fails a test rather
than leaving every changeling one type short.

`t_cect_*` in `tests/data/changeling_every_creature_type.cards.json` are the
shapes: a changeling, an Elk lord and a Time Lord lord (two types the closed
list never had, one of them two words), and a Mutavault.
"""

from __future__ import annotations

import sqlite3

import pytest

from commanderblitz.cards.authoring.templates import _translate_line
from commanderblitz.cards.images import catalog_path
from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.registry import CardRegistry
from commanderblitz.cards.schema import CardModel, expand_all_creature_types
from commanderblitz.engine.characteristics import chars, creature_types_of
from commanderblitz.engine.effects.context import EffectContext
from commanderblitz.engine.effects.selectors import matches
from commanderblitz.engine.enums import (
    ALL_CREATURE_TYPES,
    CREATURE_TYPES,
    CREATURE_TYPES_NOT_IN_CATALOG,
    SUBTYPE_CLASS,
)
from tests.conftest import activations, only_oid, pt, settle

CHANGELING = "t_cect_changeling"
ELK_LORD = "t_cect_elk_lord"
TIME_LORD_LORD = "t_cect_time_lord_lord"
VAULT = "t_cect_vault"
BEARS = "grizzly_bears"

#: The types the old closed list lacked, which the Ashling deck reads.
MISSING_BEFORE = ("Elk", "Sorcerer", "Mutant", "Avatar", "Incarnation", "Alien", "Time Lord")


def a_card(**fields) -> dict:
    """A creature card around ``fields``, for the load-time claims."""
    return {
        "id": "x",
        "name": "X",
        "types": ["Creature"],
        "subtypes": ["Shapeshifter"],
        "power": 1,
        "toughness": 1,
        **fields,
    }


def changeling_static(**over) -> dict:
    return {
        "kind": "static",
        "text": "Changeling",
        "effect": "add_subtype",
        "affects": {"self_only": True},
        "subtypes": ALL_CREATURE_TYPES,
        **over,
    }


class TestTheList:
    def test_it_agrees_with_the_catalog(self):
        """Every subtype on a Creature or Kindred type line that `SUBTYPE_CLASS`
        does not file under another type, plus the 205.3m types the catalog
        has no creature of -- exactly, in both directions."""
        con = sqlite3.connect(f"file:{catalog_path().as_posix()}?mode=ro", uri=True)
        found: set[str] = set()
        query = "SELECT DISTINCT type_line FROM cards WHERE type_line IS NOT NULL"
        for (type_line,) in con.execute(query):
            for face in type_line.split(" // "):
                if "—" not in face:
                    continue
                left, right = face.split("—", 1)
                if not {"Creature", "Kindred", "Tribal"} & set(left.split()):
                    continue
                # The one creature type that is two words.
                right = right.replace("Time Lord", "Time_Lord")
                found.update(word.replace("_", " ") for word in right.split())
        con.close()
        derived = found - set(SUBTYPE_CLASS)

        assert not derived & CREATURE_TYPES_NOT_IN_CATALOG, (
            "the catalog now prints these; drop them from CREATURE_TYPES_NOT_IN_CATALOG"
        )
        assert derived | CREATURE_TYPES_NOT_IN_CATALOG == set(CREATURE_TYPES)

    def test_it_is_sorted_and_unique(self):
        """Sorted, so the expansion is the same list on every run."""
        assert list(CREATURE_TYPES) == sorted(set(CREATURE_TYPES))

    def test_no_entry_belongs_to_another_card_type(self):
        assert not set(CREATURE_TYPES) & set(SUBTYPE_CLASS)


class TestTheSpelling:
    def test_a_changeling_is_every_creature_type(self, registry):
        card = registry.get(CHANGELING)

        assert card.cda_subtypes == frozenset(CREATURE_TYPES)

    def test_the_compiled_static_holds_plain_names(self, registry):
        """Expanded at load: no reader ever sees the spelling."""
        [static] = [a.static for a in registry.get(CHANGELING).abilities if a.is_static]

        assert list(static["subtypes"]) == list(CREATURE_TYPES)

    def test_a_copy_exception_takes_it(self):
        """Omni-Changeling: "…except it has changeling"."""
        spec = {"replacements": [{"event": "self_enters_as_copy", "except_": {"add_subtypes": ALL_CREATURE_TYPES}}]}

        out = expand_all_creature_types(spec)

        assert out["replacements"][0]["except_"]["add_subtypes"] == list(CREATURE_TYPES)

    def test_an_add_subtype_op_takes_it(self):
        """Amoeboid Changeling: "target creature gains all creature types"."""
        spec = {"effects": [{"op": "add_subtype", "subtypes": ALL_CREATURE_TYPES}]}

        assert expand_all_creature_types(spec)["effects"][0]["subtypes"] == list(CREATURE_TYPES)

    def test_a_selector_refuses_it(self):
        """A filter's ``subtypes`` would iterate the string as its letters."""
        static = {
            "kind": "static",
            "text": "Creatures of every type get +1/+1.",
            "effect": "buff",
            "affects": {"subtypes": ALL_CREATURE_TYPES},
            "power": {"const": 1},
            "toughness": {"const": 1},
        }

        with pytest.raises(ValueError, match="all_creature_types"):
            CardModel.model_validate(a_card(abilities=[static]))

    def test_another_static_refuses_it(self):
        """``set_creature_types`` replaces the line: "is every type" is a grant."""
        with pytest.raises(ValueError, match="all_creature_types"):
            CardModel.model_validate(
                a_card(abilities=[changeling_static(effect="set_creature_types")])
            )

    def test_a_printed_type_line_refuses_it(self):
        with pytest.raises(ValueError, match="all_creature_types"):
            CardModel.model_validate(a_card(subtypes=ALL_CREATURE_TYPES))

    def test_it_loads_end_to_end(self):
        card = compile_card(CardModel.model_validate(a_card(abilities=[changeling_static()])))

        assert set(MISSING_BEFORE) <= card.cda_subtypes


class TestOnTheBattlefield:
    @pytest.mark.parametrize(("lord", "size"), [(ELK_LORD, (2, 2)), (TIME_LORD_LORD, (1, 3))])
    def test_a_lord_of_an_uncommon_type_pumps_it(self, builder, lord, size):
        game = builder(players=2).battlefield(0, [lord, CHANGELING, BEARS]).build()

        assert pt(game, only_oid(game, CHANGELING, 0)) == size
        assert pt(game, only_oid(game, BEARS, 0)) == (2, 2)

    def test_creature_types_of_reads_them_all(self, builder):
        game = builder(players=2).battlefield(0, [CHANGELING]).build()

        assert creature_types_of(game.state, only_oid(game, CHANGELING, 0)) == frozenset(
            CREATURE_TYPES
        )

    def test_an_animated_vault_is_every_type(self, builder):
        game = builder(players=2).battlefield(0, [VAULT, "forest"]).build()
        vault = only_oid(game, VAULT, 0)
        assert "Elk" not in chars(game.state, vault).subtypes

        game.apply(activations(game, vault)[0])
        settle(game)

        assert set(MISSING_BEFORE) <= chars(game.state, vault).subtypes


class TestOffTheBattlefield:
    @pytest.mark.parametrize("zone", ["hand", "graveyard"])
    def test_a_search_for_an_elk_finds_it(self, builder, zone):
        b = builder(players=2).battlefield(0, ["forest"])
        game = getattr(b, zone)(0, [CHANGELING]).build()
        oid = next(o.oid for o in game.state.objects.values() if o.def_id == CHANGELING)
        ctx = EffectContext(state=game.state, controller=0)

        assert matches(ctx, oid, {"zone": zone, "subtypes": ["Elk"]})


class TestTheTemplates:
    def test_changeling_is_written_with_the_spelling(self):
        produced = _translate_line("Changeling (This card is every creature type.)", is_spell=False)

        assert produced is not None
        _kind, payload, _translation, name = produced
        assert name == "changeling"
        assert payload["subtypes"] == ALL_CREATURE_TYPES

    def test_mutavault_is_written_with_the_spelling(self):
        line = (
            "{1}: This land becomes a 2/2 creature with all creature types until end "
            "of turn. It's still a land."
        )
        produced = _translate_line(line, is_spell=False)

        assert produced is not None
        [effect] = produced[1]["effects"]
        assert effect["subtypes"] == ALL_CREATURE_TYPES

    @staticmethod
    def _animated(subtype: str) -> str:
        return (
            f"{{1}}: This land becomes a 2/2 {subtype} creature with all creature types "
            "until end of turn. It's still a land."
        )

    def test_a_named_creature_type_is_already_among_them(self):
        produced = _translate_line(self._animated("Elf"), is_spell=False)

        assert produced is not None
        [effect] = produced[1]["effects"]
        assert effect["subtypes"] == ALL_CREATURE_TYPES

    def test_a_named_subtype_that_is_no_creature_type_is_refused(self):
        """Every creature type has no room for Forest, so the template declines."""
        assert _translate_line(self._animated("Forest"), is_spell=False) is None


class TestChooseACreatureType:
    """`choose_type`'s options are the pool's creature types, and only those."""

    def card(self, card_id: str, types: list[str], subtypes: list[str], **extra):
        fields = {"id": card_id, "name": card_id, "types": types, "subtypes": subtypes, **extra}
        if "Creature" in types:
            fields |= {"power": 1, "toughness": 1}
        return compile_card(CardModel.model_validate(fields))

    def test_a_non_creature_subtype_on_a_creature_is_not_offered(self):
        """Dryad Arbor's Forest, an artifact creature's Equipment."""
        pool = CardRegistry(
            {
                "arbor": self.card("arbor", ["Land", "Creature"], ["Forest", "Dryad"]),
                "blades": self.card("blades", ["Artifact", "Creature"], ["Equipment", "Lizard"]),
            }
        )

        assert pool.creature_types() == {"Dryad", "Lizard"}

    def test_a_kindred_card_s_types_are_offered(self):
        """308.3: a Kindred card's subtypes are creature types."""
        pool = CardRegistry({"tribal": self.card("tribal", ["Kindred", "Instant"], ["Goblin"])})

        assert pool.creature_types() == {"Goblin"}
