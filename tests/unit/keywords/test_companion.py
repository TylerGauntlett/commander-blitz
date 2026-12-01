"""Companion: a keyword that does nothing in a game.

    Companion — No card in your starting deck has more than one of the same
    mana symbol in its mana cost. (If this card is your chosen companion, you
    may put it into your hand from outside the game for {3} as a sorcery.)

702.139a: companion is a keyword ability that functions outside the game, and
it does nothing while the card is in any game zone. This engine has no
outside-the-game zone -- no sideboard, no companion slot -- so a companion card
it sees came from the deck, and there the printed line is exactly inert.

The card-level `companion` field is the condition after the dash. It exists for
gate 3: the line is not a bare keyword, so `lift_keywords` cannot consume it,
and without the field a card printing it can never be authored. What would be
wrong without the **strictness** is a card claiming one companion's line with
another's condition; what would be wrong without the **inertness** is a field
that changes the card it rides on.

Witness: Jegantha, the Wellspring, run in the main hundred of the Ashling deck.
Its test twin is `t_companion_wellspring`, a vanilla 2/2 printing the line.
"""

from __future__ import annotations

import dataclasses

import pytest

from commanderblitz.cards.authoring.templates import _translate_line
from commanderblitz.cards.authoring.verify import residual_text
from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.characteristics import chars
from commanderblitz.engine.enums import ActionKind, Zone
from commanderblitz.engine.errors import DslError
from tests.conftest import action_for_card, pass_until

TWIN = "t_companion_wellspring"  # {1}{G} 2/2 Elemental, Jegantha's Companion line

CONDITION = (
    "No card in your starting deck has more than one of the same mana symbol in "
    "its mana cost."
)
LINE = (
    f"Companion — {CONDITION} (If this card is your chosen companion, you may put "
    "it into your hand from outside the game for {3} as a sorcery.)"
)
JEGANTHA_MANA = (
    "{T}: Add {W}{U}{B}{R}{G}. This mana can't be spent to pay generic mana costs."
)


def _model(**overrides):
    base = dict(
        id="t_bad",
        name="Bad",
        oracle_text=LINE,
        mana_cost="{4}{R}",
        types=["Creature"],
        power=5,
        toughness=5,
        companion=CONDITION,
    )
    base.update(overrides)
    return CardModel(**base)


def position(builder):
    """Player 0 with the twin in hand on two Forests; return ``(game, oid)``."""
    game = (
        builder(players=2)
        .hand(0, [TWIN, "forest"])
        .battlefield(0, ["forest"] * 2)
        .hand(1, ["forest"])
        .library(0, ["forest"] * 30)
        .library(1, ["forest"] * 30)
        .build()
    )
    oid = next(
        o for o in game.state.players[0].hand if game.state.objects[o].def_id == TWIN
    )
    return game, oid


def own_actions(game, oid):
    return [a for a in game.legal_actions() if a.source == oid]


class TestTheFieldIsInert:
    """702.139a: nothing in a game zone reads it."""

    def test_the_card_records_the_condition(self):
        assert compile_card(_model()).companion == CONDITION

    def test_it_compiles_to_the_same_card_as_one_without_it(self):
        with_it = compile_card(_model())
        without = compile_card(_model(companion=None, oracle_text=""))
        assert dataclasses.replace(with_it, companion=None, oracle_text="") == without

    def test_in_hand_it_is_only_cast_for_its_mana_cost(self, builder):
        game, oid = position(builder)
        actions = own_actions(game, oid)
        assert [a.kind for a in actions] == [ActionKind.CAST]

    def test_on_the_battlefield_it_is_a_vanilla_two_two(self, builder):
        game, oid = position(builder)
        game.apply(action_for_card(game, ActionKind.CAST, TWIN))
        pass_until(game, lambda g: not g.state.stack)
        assert game.state.objects[oid].zone is Zone.BATTLEFIELD
        c = chars(game.state, oid)
        assert (c.power, c.toughness) == (2, 2)
        assert not c.keywords
        assert not any(
            a.kind is ActionKind.ACTIVATE for a in own_actions(game, oid)
        )


class TestThePrintedLineIsClaimed:
    """Gate 3: the field claims the line, and only with the printed condition."""

    def residual(self, **overrides):
        card = compile_card(_model(**overrides))
        return residual_text(card, card.oracle_text)

    def test_the_printed_line_is_claimed(self):
        assert self.residual() == ""

    def test_case_spacing_and_the_full_stop_do_not_matter(self):
        assert self.residual(companion="  no card in your starting deck has more than "
                             "one of the same mana symbol in its   mana cost") == ""

    def test_a_card_without_the_field_leaves_it_residual(self):
        assert "Companion" in self.residual(companion=None)

    def test_another_companions_condition_cannot_claim_it(self):
        lurrus = "Each permanent card in your starting deck has mana value 2 or less."
        assert "Companion" in self.residual(companion=lurrus)

    def test_it_claims_only_its_own_line(self):
        # Jegantha's second line is a mana ability; the companion field must
        # not wave it through on the strength of sitting beside the first.
        leftover = self.residual(oracle_text=f"{LINE}\n{JEGANTHA_MANA}")
        assert "Companion" not in leftover
        assert "{T}: Add" in leftover


class TestTheLoaderRefusesWhatGate3NeverMatches:
    """Each would load clean and leave the printed line residual forever."""

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "   ",
            f"Companion — {CONDITION}",
            f"— {CONDITION}",
            f"{CONDITION} (If this card is your chosen companion, …)",
            f"{CONDITION}\nSecond line.",
        ],
    )
    def test_a_malformed_condition_is_refused(self, bad):
        with pytest.raises(DslError, match="'companion'"):
            compile_card(_model(companion=bad))


class TestTheTemplateReadsTheLine:
    """The template tier writes the field from the printed line."""

    def test_the_line_becomes_the_field(self):
        produced = _translate_line(LINE, is_spell=False)
        assert produced is not None
        kind, payload, _, name = produced
        assert (kind, name) == ("card", "companion")
        assert payload == {"companion": CONDITION}
        card = compile_card(_model(**payload))
        assert residual_text(card, LINE) == ""
