""""As this land enters, you may reveal an Elemental card from your hand. If you
don't, this land enters tapped."

The Lorwyn tribal lands (Primal Beyond, Gilt-Leaf Palace, ...) and the snarls
("a Forest or Island card"). The shape is the shock land's: a price paid as the
land arrives, so `unless_cost` on the `self_enters_tapped` replacement, here a
`reveal_from_hand` selector rather than `pay_life`.

THE READING. The proxy generator had no reading for this sentence. It has no
"unless" in it and no "if you control", so it fell through to the plain tapland
*with no note* -- and the importer, seeing no note, counted every one of these
lands as native while it entered tapped no matter what was in hand. A note is
the importer's only evidence that something was dropped, so a reveal sentence the
generator still cannot read (Temple of the Dragon Queen's "unless you revealed a
Dragon card this way or you control a Dragon") is noted now rather than silent.

THE WITNESS. Primal Beyond, in the Ashling, the Limitless deck.
"""

from __future__ import annotations

from types import SimpleNamespace

from commanderblitz.cards.proxy import _enters_tapped
from commanderblitz.engine.enums import ActionKind, DecisionKind
from tests.conftest import _default_answer

SNARL = (
    "({T}: Add {U} or {B}.)\nAs this land enters, you may reveal an Island or Swamp card "
    "from your hand. If you don't, this land enters tapped."
)
TRIBAL = (
    "As this land enters, you may reveal an Elemental card from your hand. "
    "If you don't, this land enters tapped.\n{T}: Add {C}."
)
TEMPLE = (
    "As this land enters, you may reveal a Dragon card from your hand. This land enters "
    "tapped unless you revealed a Dragon card this way or you control a Dragon."
)


def facts(text: str):
    return SimpleNamespace(oracle_text=text)


class TestTheGeneratorReadsIt:
    def test_one_creature_type(self):
        [replacement], notes, consumed = _enters_tapped(facts(TRIBAL), ["Land"])
        assert replacement == {
            "event": "self_enters_tapped",
            "unless_cost": {"reveal_from_hand": {"subtypes": ["Elemental"]}},
        }
        assert notes == []
        assert len(consumed) == 1

    def test_two_land_types_share_one_article(self):
        """The snarls print "an Island or Swamp card" -- one article for both."""
        [replacement], notes, _ = _enters_tapped(facts(SNARL), ["Land"])
        assert replacement["unless_cost"] == {
            "reveal_from_hand": {"any_of": [{"subtypes": ["Island"]}, {"subtypes": ["Swamp"]}]}
        }
        assert notes == []

    def test_a_disjunction_with_control_is_noted_not_read(self):
        """Temple's second half ("or you control a Dragon") is not a cost, so
        the reading refuses it -- tapped always, and the importer is told."""
        [replacement], notes, _ = _enters_tapped(facts(TEMPLE), ["Land"])
        assert replacement == {"event": "self_enters_tapped"}
        assert notes == ["enters tapped unconditionally; the printed reveal is not modelled"]


def drops(game) -> list:
    return [a for a in game.legal_actions() if a.kind is ActionKind.PLAY_LAND]


def play_estuary(builder, hand: list[str], *, reveal: bool):
    game = builder(players=2).hand(0, ["choked_estuary", *hand]).build()
    [line] = [
        a
        for a in drops(game)
        if game.state.objects[a.source].def_id == "choked_estuary"
        and a.enters_paid in (reveal, None)
    ]
    oid = line.source
    game.apply(line)
    while (p := game.pending()) is not None and p.kind is not DecisionKind.PRIORITY:
        game.apply(_default_answer(game, p))
    return game, game.state.objects[oid]


class TestTheLandInPlay:
    def test_with_an_island_in_hand_it_may_enter_untapped(self, builder):
        game, obj = play_estuary(builder, ["island"], reveal=True)
        assert not obj.tapped
        # A reveal, not a discard: the Island is still in hand.
        assert len(game.state.players[0].hand) == 1

    def test_declining_enters_tapped(self, builder):
        _, obj = play_estuary(builder, ["island"], reveal=False)
        assert obj.tapped

    def test_with_nothing_to_reveal_it_enters_tapped(self, builder):
        """A Forest is not an Island or a Swamp: there is only the tapped drop."""
        game = builder(players=2).hand(0, ["choked_estuary", "forest"]).build()
        estuary = [a for a in drops(game) if game.state.objects[a.source].def_id == "choked_estuary"]
        assert [a.enters_paid for a in estuary] == [None]
        _, obj = play_estuary(builder, ["forest"], reveal=False)
        assert obj.tapped

    def test_the_land_cannot_reveal_itself(self, builder):
        """A snarl alone in hand has nothing to show: it is not in hand as it
        enters, and it is a Land, not an Island card, anyway."""
        game = builder(players=2).hand(0, ["choked_estuary"]).build()
        assert [a.enters_paid for a in drops(game)] == [None]
