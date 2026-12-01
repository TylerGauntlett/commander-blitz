"""``choose_type`` -- "choose a creature type and behold two creatures of that type".

Celestial Reunion: "As an additional cost to cast this spell, you may choose a
creature type and behold two creatures of that type. Search your library for a
creature card with mana value X or less, reveal it, put it into your hand, then
shuffle. If this spell's additional cost was paid and the revealed card is the
chosen type, put that card onto the battlefield instead of putting it into your
hand."

**The rules argument.** The type is chosen as part of paying the additional
cost (601.2f-h), not as the spell resolves, and it is the *spell's*: the
resolving search asks "is the revealed card the chosen type", which is a
question about a choice made while casting. Two near misses, both cheaper
cards than the printed one:

* the ``choose_type`` **op** in ``spell_effects`` chooses at resolution, after
  the behold has already been paid with a literal type -- so the beheld
  creatures and the chosen type could differ, and a Goblin player could behold
  two Goblins and then name Dragon;
* a ``behold`` cost with a literal ``subtypes`` fixes the type when the card is
  written, so the card only ever pays with one tribe.

601.2h also bounds the question: a player may begin paying only a cost they can
pay, so only the types with enough creatures to behold are offered, and a cast
line is offered at all only when one such type exists.

`t_bct_reunion` is the witness; `t_bct_rally` is the same cost on an instant
whose whole effect reads the chosen type, so the read-back is seen on its own.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.effects.behold import payable_types
from commanderblitz.engine.enums import ActionKind, DecisionKind
from commanderblitz.engine.errors import DslError
from tests.conftest import _default_answer, battlefield_ids, hand_ids, oids_of, pt

REUNION = "t_bct_reunion"
RALLY = "t_bct_rally"
GOBLIN = "t_nsf_goblin"
BEAR = "t_nsf_bear"
CHANGELING = "t_nsf_changeling"

CHOSEN = {"chosen_type_of": "self"}


def board(builder, card: str, *, mine=(), hand=(), theirs=(), library=(), lands: int = 4):
    return (
        builder(players=2)
        .battlefield(0, ["forest"] * lands + list(mine))
        .hand(0, [card, *hand])
        .battlefield(1, list(theirs))
        .library(0, [*library, *(["forest"] * 10)])
        .build()
    )


def lines(game, card: str):
    return [
        a
        for a in game.legal_actions()
        if a.kind is ActionKind.CAST and game.state.objects[a.source].def_id == card
    ]


def cast(game, card: str, *, paid: bool, x: int = 1, type_label: str | None = None,
         find: str | None = None) -> list[list[str]]:
    """Cast ``card`` paying (or declining) its cost, and resolve it.

    Answers X with ``x``, the type question with ``type_label``, every object
    choice with ``find`` where it is offered (else the first option). Returns
    the labels of every type question asked.
    """
    line = next(a for a in lines(game, card) if (a.additional_times == 1) is paid)
    game.apply(line)
    asked: list[list[str]] = []
    for _ in range(100):
        decision = game.pending()
        if decision is None:
            break
        if decision.kind is DecisionKind.PRIORITY:
            if not game.state.stack and not game.state.pending_triggers:
                break
            game.apply(next(a for a in game.legal_actions() if a.kind is ActionKind.PASS))
            continue
        if decision.kind is DecisionKind.CHOOSE_X:
            game.apply(
                next(a for a in game.legal_actions() if a.kind is ActionKind.CHOOSE and a.choice == x)
            )
            continue
        if decision.kind is DecisionKind.CHOOSE_MODE:
            labels = [o.label for o in decision.options]
            asked.append(labels)
            index = labels.index(type_label) if type_label is not None else 0
            game.apply(
                next(
                    a
                    for a in game.legal_actions()
                    if a.kind is ActionKind.CHOOSE and a.choice == index
                )
            )
            continue
        if decision.kind is DecisionKind.CHOOSE_OBJECTS:
            chooses = [a for a in game.legal_actions() if a.kind is ActionKind.CHOOSE]
            wanted = [
                a
                for a in chooses
                if find is not None
                and game.state.objects[decision.options[a.choice].value].def_id == find
            ]
            if wanted or chooses:
                game.apply((wanted or chooses)[0])
            else:
                game.apply(_default_answer(game, decision))
            continue
        game.apply(_default_answer(game, decision))
    return asked


def reveals(game) -> list[list[str]]:
    return [e.data["cards"] for e in game.state.events if e.type == "reveal"]


class TestWhenTheCostCanBePaid:
    def test_two_of_one_type_offers_the_paid_line(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN, GOBLIN])
        assert sorted(a.additional_times for a in lines(game, REUNION)) == [0, 1]

    def test_two_creatures_of_different_types_do_not(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN, BEAR])
        assert [a.additional_times for a in lines(game, REUNION)] == [0]

    def test_a_card_in_hand_counts_toward_the_two(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN], hand=[GOBLIN])
        assert sorted(a.additional_times for a in lines(game, REUNION)) == [0, 1]

    def test_an_opponents_creatures_do_not(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN], theirs=[GOBLIN])
        assert [a.additional_times for a in lines(game, REUNION)] == [0]


class TestTheTypeQuestion:
    def test_only_the_types_that_can_pay_are_offered(self, builder):
        """A changeling is every type, so it pairs with the Goblin *and* the
        Bear -- but nothing pairs with its own Shapeshifter."""
        game = board(builder, REUNION, mine=[GOBLIN, BEAR, CHANGELING])
        selector = {"types": ["Creature"], "subtypes": [CHOSEN], "count": 2}
        assert payable_types(game.state, 0, selector, None) == ["Bear", "Goblin"]
        asked = cast(game, REUNION, paid=True, type_label="Bear")
        assert asked == [["Bear", "Goblin"]]

    def test_one_payable_type_is_taken_without_asking(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN, GOBLIN, BEAR], library=[GOBLIN])
        assert cast(game, REUNION, paid=True, find=GOBLIN) == []
        assert battlefield_ids(game, 0).count(GOBLIN) == 3

    def test_the_behold_takes_creatures_of_the_chosen_type(self, builder):
        """Choosing Bear, the Goblin in hand is not offered to behold; the
        changeling and the Bear are, and the Bear card is not revealed from a
        hand it is not in."""
        game = board(builder, REUNION, mine=[BEAR, CHANGELING], hand=[GOBLIN])
        cast(game, REUNION, paid=True, type_label="Bear")
        assert [GOBLIN] not in reveals(game)


class TestTheSpellReadsTheChosenType:
    def test_paid_and_the_chosen_type_goes_onto_the_battlefield(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN], hand=[GOBLIN], library=[GOBLIN, BEAR])
        cast(game, REUNION, paid=True, find=GOBLIN)
        assert battlefield_ids(game, 0).count(GOBLIN) == 2
        assert hand_ids(game).count(GOBLIN) == 1, "the beheld card stays in hand"
        assert [GOBLIN] in reveals(game)

    def test_paid_but_another_type_goes_to_hand(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN, GOBLIN], library=[GOBLIN, BEAR])
        cast(game, REUNION, paid=True, find=BEAR)
        assert BEAR in hand_ids(game)
        assert BEAR not in battlefield_ids(game, 0)

    def test_not_paid_the_chosen_type_still_goes_to_hand(self, builder):
        """No type was chosen, so nothing is the chosen type."""
        game = board(builder, REUNION, mine=[GOBLIN, GOBLIN], library=[GOBLIN])
        asked = cast(game, REUNION, paid=False, find=GOBLIN)
        assert asked == []
        assert battlefield_ids(game, 0).count(GOBLIN) == 2
        assert GOBLIN in hand_ids(game)

    def test_the_mana_value_bound_is_x(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN, GOBLIN], library=[GOBLIN])
        cast(game, REUNION, paid=True, x=0, find=GOBLIN)
        assert battlefield_ids(game, 0).count(GOBLIN) == 2
        assert GOBLIN not in hand_ids(game)

    def test_the_choice_does_not_outlive_the_spell(self, builder):
        game = board(builder, REUNION, mine=[GOBLIN, GOBLIN], library=[GOBLIN])
        cast(game, REUNION, paid=True, find=GOBLIN)
        spell = next(
            o for o in game.state.players[0].graveyard if game.state.objects[o].def_id == REUNION
        )
        assert game.state.objects[spell].chosen_type is None


class TestAStaticReadOfTheChosenType:
    """A second Rally stays in hand so the caster keeps priority and the turn
    -- and the pump -- does not end under the assertions."""

    def test_creatures_of_the_chosen_type_are_pumped(self, builder):
        game = board(builder, RALLY, mine=[GOBLIN, BEAR, CHANGELING], hand=[RALLY])
        cast(game, RALLY, paid=True, type_label="Goblin")
        assert pt(game, oids_of(game, GOBLIN, 0)[0]) == (2, 2)
        assert pt(game, oids_of(game, CHANGELING, 0)[0]) == (2, 2)
        assert pt(game, oids_of(game, BEAR, 0)[0]) == (1, 1)

    def test_unpaid_pumps_nobody(self, builder):
        game = board(builder, RALLY, mine=[GOBLIN, BEAR], hand=[RALLY])
        cast(game, RALLY, paid=False)
        assert pt(game, oids_of(game, GOBLIN, 0)[0]) == (1, 1)
        assert pt(game, oids_of(game, BEAR, 0)[0]) == (1, 1)


class TestTheLoaderRefuses:
    BEHOLD = {"types": ["Creature"], "subtypes": [CHOSEN], "count": 2}

    def card(self, **extra):
        return CardModel.model_validate(
            {
                "id": "t_bad_choose_type",
                "name": "Test Bad Choose Type",
                "oracle_text": "Draw a card.",
                "mana_cost": "{1}{G}",
                "types": ["Sorcery"],
                "spell_effects": [{"op": "draw", "player": "you"}],
                **extra,
            }
        )

    def test_the_witness_loads(self):
        compile_card(
            self.card(
                additional_cost={"choose_type": "creature_type", "behold": self.BEHOLD},
                additional_optional=True,
            ),
            source="t",
        )

    def test_without_a_behold(self):
        with pytest.raises(DslError, match="needs a 'behold'"):
            compile_card(
                self.card(additional_cost={"choose_type": "creature_type", "mana": "{1}"}),
                source="t",
            )

    def test_a_behold_of_a_literal_type(self):
        with pytest.raises(DslError, match="needs a 'behold'"):
            compile_card(
                self.card(
                    additional_cost={
                        "choose_type": "creature_type",
                        "behold": {"subtypes": ["Goblin"], "count": 2},
                    }
                ),
                source="t",
            )

    def test_an_unknown_axis(self):
        with pytest.raises(DslError, match="creature_type"):
            compile_card(
                self.card(additional_cost={"choose_type": "color", "behold": self.BEHOLD}),
                source="t",
            )

    def test_a_spell_beholding_the_chosen_type_without_choosing_one(self):
        with pytest.raises(DslError, match="choose_type"):
            compile_card(self.card(additional_cost={"behold": self.BEHOLD}), source="t")

    def test_on_an_alternative_cost(self):
        """Only the additional cost's payment is handed a place to keep it."""
        with pytest.raises(DslError, match="only a spell's 'additional_cost'"):
            compile_card(
                self.card(
                    alternative_cost={"choose_type": "creature_type", "behold": self.BEHOLD}
                ),
                source="t",
            )

    def test_a_repeatable_cost(self):
        with pytest.raises(DslError, match="repeatable"):
            compile_card(
                self.card(
                    additional_cost={"choose_type": "creature_type", "behold": self.BEHOLD},
                    additional_optional=True,
                    additional_repeatable=True,
                ),
                source="t",
            )
