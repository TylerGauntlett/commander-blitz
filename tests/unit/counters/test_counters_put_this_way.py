"""The counters put this way: `add_counters`' ``as`` binding.

    "{1}, {T}: Put a +1/+1 counter on each creature you control that entered
    this turn. If you put two or more +1/+1 counters on creatures this way,
    draw a card."                          -- Guinan, Ancient Advisor

The second sentence reads a number the first one produced (608.2c), and the
number is the counters that **arrived**, not the creatures that were offered
one. A counter placement can be replaced (614.1; Hardened Scales' "that many
plus one", Doubling Season's "twice that many"), so one creature that entered
this turn under Hardened Scales gets two counters and draws; and a placement
can be unable to happen at all (101.2, "can't have +1/+1 counters put on it"),
so two creatures where one refuses the counter is one counter and no card.
Counting the creatures that entered this turn agrees with the printed card
only while nothing replaces or prohibits; `counters_put_this_turn` is turn-wide
and counts every earlier placement too.

`primitives.add_counters` has always returned the number that arrived;
`op_add_counters` threw it away. ``as`` keeps it, summed over every recipient
the one op reached, as a plain int read back with ``{"binding": …}`` -- the same
shape as `remove_counters`' and `lose_life`'s. The witness is Guinan's ability,
run below as written on the card and then activated off the shipped card.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader.effects import _validate_effect
from commanderblitz.engine.effects import RECORDING_OPS, execute
from commanderblitz.engine.effects.context import EffectContext
from commanderblitz.engine.enums import Step, Zone
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.zones import move_object
from tests.conftest import activations, only_oid, settle

GUINAN = "guinan_ancient_advisor"
BEAR = "t_rc_bear"  # a vanilla 2/2
UNMARKABLE = "t_cptw_unmarkable"  # "This creature can't have +1/+1 counters put on it."
SCALES = "t_rc_scales"  # Hardened Scales: "that many plus one" +1/+1
SEASON = "t_rc_season"  # Doubling Season: twice that many of any kind

GUINAN_EFFECTS = [
    {
        "op": "add_counters",
        "counter": "+1/+1",
        "amount": {"const": 1},
        "objects": {
            "zone": "battlefield",
            "controller": "you",
            "types": ["Creature"],
            "entered_this_turn": True,
            "count": "all",
        },
        "as": "placed",
    },
    {
        "op": "if",
        "condition": {"cmp": ">=", "left": {"binding": "placed"}, "right": {"const": 2}},
        "then": [{"op": "draw", "player": "you", "amount": {"const": 1}}],
    },
]


def position(builder, *, arriving=(), board=()):
    """Guinan, eight Forests and ``board`` on player 0's battlefield since
    before this turn; then each of ``arriving`` enters this turn from hand.
    Returns the game and the oids that entered, in order."""
    game = (
        builder(players=2)
        .battlefield(0, ["forest"] * 8 + [GUINAN] + list(board))
        .hand(0, list(arriving))
        .library(0, ["forest"] * 20)
        .library(1, ["forest"] * 20)
        .step(Step.PRECOMBAT_MAIN)
        .build(advance=False)
    )
    game._advance()
    entered = []
    for card_id in arriving:
        oid = next(
            o
            for o in game.state.players[0].hand
            if game.state.objects[o].def_id == card_id
        )
        move_object(game.state, oid, Zone.BATTLEFIELD, to_player=0)
        entered.append(oid)
    return game, entered


def run(game, effects) -> EffectContext:
    """Resolve a decision-free effect list for player 0."""
    ctx = EffectContext(state=game.state, controller=0)
    for _ in execute(ctx, effects):  # pragma: no cover - nothing here asks
        raise AssertionError("Guinan's ability asks no questions")
    return ctx


def plus(game, oid: int) -> int:
    return game.state.objects[oid].counter("+1/+1")


def hand(game) -> int:
    return len(game.state.players[0].hand)


class TestTheBindingIsWhatArrived:
    def test_two_creatures_that_entered_are_two_counters_and_a_card(self, builder):
        game, (a, b) = position(builder, arriving=[BEAR, BEAR])
        before = hand(game)
        ctx = run(game, GUINAN_EFFECTS)
        assert ctx.bindings["placed"] == 2
        assert (plus(game, a), plus(game, b)) == (1, 1)
        assert hand(game) == before + 1

    def test_one_creature_is_one_counter_and_no_card(self, builder):
        game, (a,) = position(builder, arriving=[BEAR])
        before = hand(game)
        ctx = run(game, GUINAN_EFFECTS)
        assert ctx.bindings["placed"] == 1
        assert plus(game, a) == 1
        assert hand(game) == before

    def test_a_creature_already_there_is_not_counted(self, builder):
        """Only the creatures that entered this turn get one, so only theirs count."""
        game, (a,) = position(builder, arriving=[BEAR], board=[BEAR])
        ctx = run(game, GUINAN_EFFECTS)
        assert ctx.bindings["placed"] == 1
        assert plus(game, a) == 1

    def test_nothing_entered_binds_zero(self, builder):
        """The binding is written even when nothing arrived, so the `if` reads 0
        rather than a missing or stale name."""
        game, _ = position(builder)
        ctx = run(game, GUINAN_EFFECTS)
        assert ctx.bindings["placed"] == 0

    def test_it_is_a_plain_int(self, builder):
        """The `binding` value leaf reads ints only; a list would read as 0."""
        game, _ = position(builder, arriving=[BEAR])
        ctx = run(game, GUINAN_EFFECTS[:1])
        assert isinstance(ctx.bindings["placed"], int)


class TestReplacementsAreCounted:
    def test_hardened_scales_makes_one_creature_two_counters(self, builder):
        """The witness case: one creature, two counters, a card."""
        game, (a,) = position(builder, arriving=[BEAR], board=[SCALES])
        before = hand(game)
        ctx = run(game, GUINAN_EFFECTS)
        assert plus(game, a) == 2
        assert ctx.bindings["placed"] == 2
        assert hand(game) == before + 1

    def test_doubling_season_doubles_the_count(self, builder):
        game, (a, b) = position(builder, arriving=[BEAR, BEAR], board=[SEASON])
        ctx = run(game, GUINAN_EFFECTS)
        assert (plus(game, a), plus(game, b)) == (2, 2)
        assert ctx.bindings["placed"] == 4


class TestAProhibitedPlacementCountsNothing:
    def test_a_creature_that_cant_have_them_adds_none(self, builder):
        """Two creatures entered, one refuses the counter: one arrived, no card."""
        game, (bear, unmarkable) = position(builder, arriving=[BEAR, UNMARKABLE])
        before = hand(game)
        ctx = run(game, GUINAN_EFFECTS)
        assert (plus(game, bear), plus(game, unmarkable)) == (1, 0)
        assert ctx.bindings["placed"] == 1
        assert hand(game) == before

    def test_hardened_scales_does_not_rescue_it(self, builder):
        """A placement that cannot happen is not one Hardened Scales modifies."""
        game, (unmarkable,) = position(builder, arriving=[UNMARKABLE], board=[SCALES])
        ctx = run(game, GUINAN_EFFECTS)
        assert plus(game, unmarkable) == 0
        assert ctx.bindings["placed"] == 0


class TestTheShippedCard:
    def _activate(self, game) -> None:
        guinan = only_oid(game, GUINAN, 0)
        (action,) = activations(game, guinan)
        game.apply(action)
        settle(game)

    def test_two_entered_draws(self, builder):
        game, (a, b) = position(builder, arriving=[BEAR, BEAR])
        before = hand(game)
        self._activate(game)
        assert (plus(game, a), plus(game, b)) == (1, 1)
        assert hand(game) == before + 1

    def test_one_entered_under_hardened_scales_draws(self, builder):
        game, (a,) = position(builder, arriving=[BEAR], board=[SCALES])
        before = hand(game)
        self._activate(game)
        assert plus(game, a) == 2
        assert hand(game) == before + 1

    def test_one_entered_alone_does_not_draw(self, builder):
        game, (a,) = position(builder, arriving=[BEAR])
        before = hand(game)
        self._activate(game)
        assert plus(game, a) == 1
        assert hand(game) == before


class TestTheLoader:
    def test_add_counters_records(self):
        assert "add_counters" in RECORDING_OPS

    def test_a_named_binding_loads(self):
        _validate_effect(GUINAN_EFFECTS[0], "guinan", {})

    @pytest.mark.parametrize("bad", ["", 2, ["placed"]])
    def test_a_binding_that_is_not_a_name_is_refused(self, bad):
        with pytest.raises(DslError, match="'as'"):
            _validate_effect({**GUINAN_EFFECTS[0], "as": bad}, "guinan", {})
