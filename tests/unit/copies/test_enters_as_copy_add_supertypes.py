"""The as-enters copy that is legendary in addition to what it copies.

    "You may have Ezri Dax enter as a copy of any creature card in your
    graveyard that was put there from the battlefield this turn, except her
    name is Ezri Dax, Newly Joined **and she's a legendary Trill in addition to
    her other types**."                           -- Ezri Dax, Newly Joined

707.9b: an exception to a copy effect is part of the copiable values. So
``except_.add_supertypes`` is written onto the copy itself
(`copying_add_supertypes`, read by `GameState.card_of` beside
`copying_remove_supertypes`), and Ezri copying a Bear is a *legendary* Bear
Trill from the moment she arrives (614.1b). Without it the copy of a
nonlegendary creature would be no legend: the legend rule (704.5j) would never
see two Ezris, and every legendary count would miss her -- a different card.

The pool is the other half of the card. A creature *card* in a graveyard has
copiable values like a permanent does (707.2), and the `copying` selector's
``graveyard_arrival_this_turn`` narrows it to the cards that died this turn:
a card that died on an earlier turn, a card discarded this turn and a card in
an opponent's graveyard are not offered, and with none to offer nothing is
asked and Ezri enters as herself.

The supertype is the copy's and ends with it: an Ezri that leaves the
battlefield is a new object copying nothing (400.7).
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.characteristics import chars
from commanderblitz.engine.enums import ActionKind, DecisionKind, Step, Zone
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.zones import move_object
from tests.conftest import oids_of, only_oid
from tests.unit.copies.test_enters_as_copy import cast, name_of

EZRI = "t_eacs_ezri"  # legendary 2/2 Trill; may enter as a copy of a creature that died this turn
BEAR = "t_bear"  # 2/2 vanilla Bear, the thing copied


def position(builder, *, board=(), graveyard=(), their_board=(), hand=(EZRI,)):
    """Player 0 at main phase with ``board`` to kill and ``graveyard`` already dead."""
    game = (
        builder(players=2)
        .battlefield(0, ["forest"] * 4)
        .battlefield(0, list(board))
        .battlefield(1, list(their_board))
        .graveyard(0, list(graveyard))
        .hand(0, list(hand))
        .library(0, ["forest"] * 20)
        .library(1, ["forest"] * 20)
        .step(Step.PRECOMBAT_MAIN)
        .build(advance=False)
    )
    game._advance()
    return game


def dies(game, card_id: str, pid: int) -> None:
    """Put ``card_id`` from the battlefield into its owner's graveyard this turn."""
    move_object(game.state, only_oid(game, card_id, pid), Zone.GRAVEYARD, cause="test")


def card_in(game, card_id: str, zone: Zone) -> int:
    """The one ``card_id`` player 0 owns in ``zone`` -- `only_oid` reads only
    the battlefield, and these cards are in a hand or a graveyard."""
    (oid,) = [
        o.oid
        for o in game.state.objects.values()
        if o.def_id == card_id and o.owner == 0 and o.zone is zone
    ]
    return oid


def supertypes_of(game, oid: int) -> set[str]:
    return {str(s) for s in chars(game.state, oid).supertypes}


def subtypes_of(game, oid: int) -> set[str]:
    return {str(s) for s in chars(game.state, oid).subtypes}


def ezri_on_battlefield(game) -> int:
    return only_oid(game, EZRI, 0)


class TestTheCopyIsALegendaryTrill:
    def test_a_copy_of_a_bear_is_a_legendary_bear_trill(self, builder):
        game = position(builder, board=[BEAR])
        dies(game, BEAR, 0)
        cast(game, EZRI)
        oid = ezri_on_battlefield(game)
        assert game.state.objects[oid].copying == BEAR
        assert name_of(game, oid) == "Test Ezri"
        assert supertypes_of(game, oid) == {"Legendary"}
        assert subtypes_of(game, oid) == {"Bear", "Trill"}
        c = chars(game.state, oid)
        assert (c.power, c.toughness) == (2, 2)

    def test_the_legend_rule_sees_the_copy(self, builder):
        """The witness for the key: a printed Ezri already on the battlefield
        and a second one entering as a Bear are two legends with one name, so
        one goes (704.5j). Without the added supertype the copy is a
        nonlegendary Bear named Test Ezri, and both would stay."""
        game = position(builder, board=[BEAR, EZRI])
        dies(game, BEAR, 0)
        cast(game, EZRI)
        assert len(oids_of(game, EZRI, 0)) == 1
        assert card_in(game, EZRI, Zone.GRAVEYARD)

    def test_the_card_in_the_graveyard_is_untouched(self, builder):
        game = position(builder, board=[BEAR])
        dies(game, BEAR, 0)
        cast(game, EZRI)
        bear = card_in(game, BEAR, Zone.GRAVEYARD)
        assert "Legendary" not in game.state.card_of(game.state.objects[bear]).supertypes

    def test_the_supertype_does_not_outlive_the_object(self, builder):
        game = position(builder, board=[BEAR])
        dies(game, BEAR, 0)
        cast(game, EZRI)
        oid = ezri_on_battlefield(game)
        move_object(game.state, oid, Zone.HAND)
        obj = game.state.objects[oid]
        assert obj.copying is None and obj.copying_add_supertypes is None
        assert game.state.card_of(obj).name == "Test Ezri"


class TestThePoolIsWhatDiedThisTurn:
    def asked(self, game) -> bool:
        """Cast Ezri and report whether the may-copy question came up."""
        seen = []
        action = next(
            a
            for a in game.legal_actions()
            if a.kind is ActionKind.CAST and game.state.objects[a.source].def_id == EZRI
        )
        game.apply(action)
        for _ in range(20):
            pending = game.pending()
            if pending is None:
                break
            if pending.kind is DecisionKind.MAY:
                seen.append(pending)
                game.apply(next(a for a in game.legal_actions() if a.kind is ActionKind.NO))
                continue
            if pending.kind is DecisionKind.PRIORITY and not game.state.stack:
                break
            game.apply(game.legal_actions()[0])
        return bool(seen)

    def test_a_creature_that_died_on_an_earlier_turn_is_not_offered(self, builder):
        game = position(builder, graveyard=[BEAR])
        assert not self.asked(game)
        oid = ezri_on_battlefield(game)
        assert game.state.objects[oid].copying is None
        assert subtypes_of(game, oid) == {"Trill", "Advisor"}

    def test_a_creature_card_discarded_this_turn_is_not_offered(self, builder):
        game = position(builder, hand=(EZRI, BEAR))
        move_object(game.state, card_in(game, BEAR, Zone.HAND), Zone.GRAVEYARD, cause="discard")
        assert not self.asked(game)

    def test_an_opponents_creature_is_not_offered(self, builder):
        game = position(builder, their_board=[BEAR])
        dies(game, BEAR, 1)
        assert not self.asked(game)

    def test_a_creature_that_died_this_turn_is_offered(self, builder):
        game = position(builder, board=[BEAR])
        dies(game, BEAR, 0)
        assert self.asked(game)


def _model(except_: dict) -> CardModel:
    return CardModel.model_validate(
        {
            "id": "t_eacs_probe",
            "name": "Probe",
            "mana_cost": "{3}",
            "types": ["Creature"],
            "power": 0,
            "toughness": 0,
            "replacements": [
                {
                    "event": "self_enters_as_copy",
                    "copying": {"zone": "battlefield", "types": ["Creature"]},
                    "except_": except_,
                }
            ],
        }
    )


class TestTheLoaderChecksTheSupertypes:
    def test_a_known_supertype_loads(self):
        compile_card(_model({"add_supertypes": ["Legendary"]}))

    def test_an_unknown_supertype_is_refused(self):
        with pytest.raises(DslError, match="unknown supertype"):
            compile_card(_model({"add_supertypes": ["Legend"]}))

    def test_an_empty_list_is_refused(self):
        with pytest.raises(DslError, match="non-empty list"):
            compile_card(_model({"add_supertypes": []}))

    def test_adding_and_removing_one_supertype_is_refused(self):
        with pytest.raises(DslError, match="both added and removed"):
            compile_card(
                _model({"add_supertypes": ["Legendary"], "remove_supertypes": ["Legendary"]})
            )
