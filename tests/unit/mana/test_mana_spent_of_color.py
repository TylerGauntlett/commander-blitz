""""If {G}{G} was spent to cast it" -- how much of one colour a cast was paid with.

    Wistfulness — "When this creature enters, if {G}{G} was spent to cast it,
    exile target artifact or enchantment an opponent controls. / When this
    creature enters, if {U}{U} was spent to cast it, draw two cards, then
    discard a card. / Evoke {G/U}{G/U}"

The sentence asks about the **payment** (rule 601.2h), and about amounts: two
green mana, not "green mana". The engine kept which colours were spent as a set
(`GameObject.colors_spent`, sunburst and converge), which cannot tell one green
from two, and the total (`mana_spent`), which cannot tell green from blue. Read
off either, Wistfulness evoked with one Forest and one Island would fire both
halves or neither by accident of the cost, not of the payment.

So `ManaPool.spend` counts the units it takes per colour -- coloured, hybrid
and generic alike, because mana spent on the generic part was spent to cast it
too -- and `pay_mana` accumulates them onto the cast object
(`GameObject.mana_spent_by_color`), read by ``{"mana_spent_of_color": "G"}``.
A hybrid pip reports the half that was actually paid, so the same evoke cost
paid with Forests fires the green trigger and with Islands the blue one.

The record belongs to this cast. An evoked Wistfulness's own sacrifice resolves
before its enters triggers (it is put on the stack last), and each trigger
re-asks its intervening-if as it resolves (603.4) -- of a card that is by then
in the graveyard, so leaving the battlefield must not wipe it. A card cast
again starts over, and a permanent that arrives any other way was cast with
nothing (400.7). `t_wistful_probe` is the witness; `t_green_tally` makes the
count itself observable.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.enums import ActionKind, Zone
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.zones import move_object
from tests.conftest import oids_of, settle_completely

PROBE = "t_wistful_probe"
TALLY = "t_green_tally"
#: An artifact for the green half to exile; an opponent controls it.
RELIC = "sol_ring"


#: A Forest held unplayed, so player 0 keeps priority after a cast -- a player
#: with nothing to do is auto-passed, and a recast would find the turn over.
HELD = 1


def position(builder, card_id: str, lands, *, relics=1, library=("island",) * 10):
    """``card_id`` in player 0's hand over ``lands``, an opponent's Sol Rings, and the oid."""
    game = (
        builder(players=2)
        .hand(0, [card_id, "forest"])
        .battlefield(0, list(lands))
        .battlefield(1, [RELIC] * relics)
        .library(0, list(library))
        .build()
    )
    oid = next(o for o in game.state.players[0].hand if game.state.objects[o].def_id == card_id)
    return game, oid


def cast(game, oid: int, *, evoked: bool = False) -> None:
    action = next(
        a
        for a in game.legal_actions()
        if a.kind is ActionKind.CAST and a.source == oid and a.evoked == evoked
    )
    game.apply(action)
    settle_completely(game)


def spent(game, oid: int) -> dict[str, int]:
    return dict(zip("WUBRG", game.state.objects[oid].mana_spent_by_color, strict=True))


def relic_exiled(game) -> bool:
    return not oids_of(game, RELIC, 1)


def drew_and_discarded(game, before: int) -> bool:
    """Draw two, discard one: one card more in hand than the cast left."""
    return len(game.state.players[0].hand) == before + 1


class TestTheCount:
    def test_mana_on_the_generic_part_counts(self, builder):
        """{2}{G} off three Forests is three green spent, not one."""
        game, oid = position(builder, TALLY, ["forest"] * 3)
        life = game.state.players[0].life
        cast(game, oid)
        assert game.state.players[0].life == life + 3

    def test_other_colours_do_not(self, builder):
        game, oid = position(builder, TALLY, ["forest", "island", "island"])
        life = game.state.players[0].life
        cast(game, oid)
        assert game.state.players[0].life == life + 1
        assert spent(game, oid) == {"W": 0, "U": 2, "B": 0, "R": 0, "G": 1}


class TestTheHybridPipReportsTheHalfPaid:
    def test_evoked_with_forests_is_green(self, builder):
        game, oid = position(builder, PROBE, ["forest", "forest"])
        cast(game, oid, evoked=True)
        assert spent(game, oid)["G"] == 2
        assert relic_exiled(game)
        assert len(game.state.players[0].hand) == HELD

    def test_evoked_with_islands_is_blue(self, builder):
        game, oid = position(builder, PROBE, ["island", "island"])
        cast(game, oid, evoked=True)
        assert spent(game, oid)["U"] == 2
        assert not relic_exiled(game)
        assert drew_and_discarded(game, HELD)

    def test_one_of_each_is_neither(self, builder):
        """The boundary: one green is not {G}{G}, and a set of colours says yes."""
        game, oid = position(builder, PROBE, ["forest", "island"])
        cast(game, oid, evoked=True)
        assert game.state.objects[oid].colors_spent == {"G", "U"}
        assert not relic_exiled(game)
        assert len(game.state.players[0].hand) == HELD

    def test_the_printed_cost_can_be_both(self, builder):
        """Three Forests and two Islands: every unit was spent, whichever pip it paid."""
        game, oid = position(builder, PROBE, ["forest"] * 3 + ["island"] * 2)
        cast(game, oid)
        assert relic_exiled(game)
        assert drew_and_discarded(game, HELD)
        assert game.state.objects[oid].zone is Zone.BATTLEFIELD

    def test_the_printed_cost_off_forests_is_green_only(self, builder):
        game, oid = position(builder, PROBE, ["forest"] * 5)
        cast(game, oid)
        assert relic_exiled(game)
        assert len(game.state.players[0].hand) == HELD


class TestWhoseCastItIs:
    def test_an_evoked_creature_is_read_after_its_sacrifice(self, builder):
        """603.4 re-asks the condition of a card already in the graveyard."""
        game, oid = position(builder, PROBE, ["forest", "forest"])
        cast(game, oid, evoked=True)
        assert game.state.objects[oid].zone is Zone.GRAVEYARD
        assert relic_exiled(game)

    def test_a_card_cast_again_starts_over(self, builder):
        game, oid = position(builder, PROBE, ["forest", "forest", "island", "island"])
        cast(game, oid, evoked=True)
        assert spent(game, oid)["G"] == 2
        move_object(game.state, oid, Zone.HAND, to_player=0)
        cast(game, oid, evoked=True)
        assert spent(game, oid) == {"W": 0, "U": 2, "B": 0, "R": 0, "G": 0}

    def test_a_permanent_that_was_not_cast_spent_nothing(self, builder):
        """Reanimated after a green cast: a new object (400.7), never cast."""
        game, oid = position(builder, PROBE, ["forest"] * 5, relics=2)
        cast(game, oid)
        assert len(oids_of(game, RELIC, 1)) == 1
        move_object(game.state, oid, Zone.GRAVEYARD)
        move_object(game.state, oid, Zone.BATTLEFIELD, to_player=0)
        settle_completely(game)
        assert spent(game, oid)["G"] == 0
        assert len(oids_of(game, RELIC, 1)) == 1


class TestLoaderRefusals:
    def _card(self, color) -> CardModel:
        return CardModel(
            id="t_mana_spent_of_color_probe",
            name="Mana Spent Of Color Probe",
            mana_cost="{G}",
            types=["Sorcery"],
            spell_effects=[
                {"op": "gain_life", "player": "you", "amount": {"mana_spent_of_color": color}}
            ],
        )

    def test_the_witness_shape_loads(self):
        compile_card(self._card("G"))

    @pytest.mark.parametrize("color", ["C", "green", ["G"], None])
    def test_anything_but_one_colour_letter(self, color):
        with pytest.raises(DslError, match="mana_spent_of_color"):
            compile_card(self._card(color))
