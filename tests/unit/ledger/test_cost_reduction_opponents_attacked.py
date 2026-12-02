"""A price that reads Battlefront: "{1} less for each opponent you attacked this turn".

Own the Day -- "Battlefront -- This spell costs {1} less to cast for each
opponent you attacked this turn." -- is the witness. The reduction is generic
only (601.2f) and is priced from `TurnLedger.seats_attacked`, the record the
`opponents_attacked_this_turn` value leaf reads: opponents, not creatures, and
across every combat of the turn.

A flat `amount` behind a condition is the near miss and gives {1} at most; and
`count` walks the battlefield, which knows nothing of whom you attacked. So the
card-level `cost_reduction` gained the ledger head
`opponents_attacked_this_turn`, taking a player spec as its siblings
`energy_spent_this_turn` and `creatures_died_this_turn` do.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.engine.cost_reduction import cost_reduction
from commanderblitz.engine.enums import ActionKind, DecisionKind, Step
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.structs import TargetRef
from tests.conftest import cost_reduction_probe, find_action, oids_of, pass_until

BEAR = "t_bear"  # 2/2, no abilities
WALKER = "t_walker"  # loyalty 4
HEAD = {"opponents_attacked_this_turn": "you"}


def probe():
    return compile_card(cost_reduction_probe(HEAD))


def position(builder, *, bears=3, theirs=None):
    b = builder(players=4).battlefield(0, [BEAR] * bears).step(Step.PRECOMBAT_MAIN)
    for pid, cards in (theirs or {}).items():
        b.battlefield(pid, cards)
    game = b.build()
    pass_until(game, lambda g: g.pending() and g.pending().kind is DecisionKind.DECLARE_ATTACKERS)
    return game


def declare(game, attacks: dict[int, TargetRef]) -> None:
    for oid, ref in attacks.items():
        game.apply(find_action(game, ActionKind.ADD_ATTACKER, source=oid, targets=(ref,)))
    game.apply(find_action(game, ActionKind.FINISH_DECLARATION))


class TestTheDiscount:
    def test_no_attack_nothing_off(self, builder):
        game = position(builder)
        assert cost_reduction(game.state, 0, probe()) == 0

    def test_one_per_opponent(self, builder):
        game = position(builder)
        a, b, c = oids_of(game, BEAR, 0)
        declare(game, {a: TargetRef.player(1), b: TargetRef.player(2), c: TargetRef.player(3)})
        assert cost_reduction(game.state, 0, probe()) == 3

    def test_opponents_not_creatures(self, builder):
        game = position(builder)
        a, b, c = oids_of(game, BEAR, 0)
        declare(game, {a: TargetRef.player(1), b: TargetRef.player(1), c: TargetRef.player(2)})
        assert cost_reduction(game.state, 0, probe()) == 2

    def test_a_planeswalker_is_not_its_controller(self, builder):
        """506.2: attacking a planeswalker is not attacking its controller."""
        game = position(builder, bears=1, theirs={1: [WALKER]})
        (bear,) = oids_of(game, BEAR, 0)
        walker = next(o for o in game.state.battlefield if game.state.objects[o].def_id == WALKER)
        declare(game, {bear: TargetRef.obj(walker)})
        assert cost_reduction(game.state, 0, probe()) == 0

    def test_another_players_attacks_do_not_discount_yours(self, builder):
        game = position(builder, bears=1)
        (bear,) = oids_of(game, BEAR, 0)
        declare(game, {bear: TargetRef.player(1)})
        assert cost_reduction(game.state, 1, probe()) == 0

    def test_it_wears_off_with_the_turn(self, builder):
        game = position(builder)
        a, b, _ = oids_of(game, BEAR, 0)
        declare(game, {a: TargetRef.player(1), b: TargetRef.player(2)})
        game.state.turn_ledger.clear()
        assert cost_reduction(game.state, 0, probe()) == 0


class TestLoading:
    def test_the_printed_shape_loads(self):
        assert probe().cost_reduction == HEAD

    @pytest.mark.parametrize("bad", ["nobody", 3, None])
    def test_it_needs_a_player_spec(self, bad):
        with pytest.raises(DslError, match="opponents_attacked_this_turn"):
            compile_card(cost_reduction_probe({"opponents_attacked_this_turn": bad}))

    def test_it_refuses_a_second_head(self):
        with pytest.raises(DslError):
            compile_card(cost_reduction_probe({**HEAD, "count": {}}))
