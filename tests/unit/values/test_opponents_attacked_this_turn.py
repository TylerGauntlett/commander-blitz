"""`opponents_attacked_this_turn` -- Battlefront's X.

    "Battlefront -- Whenever Kurn attacks, you draw X cards and lose X life,
    where X is the number of opponents you attacked this turn."
                                        -- Kurn, Son of Mogh

The count is of *opponents*, not creatures, and of *this turn*, not this
combat: an extra combat against a new opponent adds one, and the same opponent
attacked twice is still one. An attack on a planeswalker or a battle is an
attack on that permanent, not on its controller (506.2), so it adds nobody.

`opponents_attacked_this_combat` (melee) is the near miss on both counts: it
starts again from nought each combat, and it counts a planeswalker's controller
(702.121b). So the value reads `TurnLedger.seats_attacked`, the per-turn record
of the seats a player's creatures attacked, which survives the attacker leaving
the battlefield and is cleared at cleanup.

The rules points, each with a test:

- one opponent is 1, two are 2, however many creatures;
- a second combat adds a new opponent and not an old one;
- attacking only a planeswalker counts nobody;
- an attacker that leaves the battlefield still attacked its opponent;
- only the attacking player has attacked anyone, and cleanup clears it;
- the loader refuses a value without a player spec.
"""

from __future__ import annotations

import pytest

from commanderblitz.engine.effects.context import EffectContext
from commanderblitz.engine.effects.values import evaluate_value, validate_value
from commanderblitz.engine.enums import ActionKind, DecisionKind, Step, Zone
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.primitives import untap_permanent
from commanderblitz.engine.structs import TargetRef
from commanderblitz.engine.turn import grant_extra_phases
from commanderblitz.engine.zones import move_object
from tests.conftest import find_action, oids_of, only_oid, pass_until, settle

BEAR = "t_bear"  # 2/2, no abilities
WALKER = "t_walker"  # loyalty 4

VALUE = {"opponents_attacked_this_turn": "you"}


def position(builder, *, bears=2, players=3, theirs=None):
    b = builder(players=players).battlefield(0, [BEAR] * bears).step(Step.PRECOMBAT_MAIN)
    for pid, cards in (theirs or {}).items():
        b.battlefield(pid, cards)
    game = b.build()
    to_declare_attackers(game)
    return game


def to_declare_attackers(game) -> None:
    pass_until(game, lambda g: g.pending() and g.pending().kind is DecisionKind.DECLARE_ATTACKERS)


def declare(game, attacks: dict[int, TargetRef]) -> None:
    for oid, ref in attacks.items():
        game.apply(find_action(game, ActionKind.ADD_ATTACKER, source=oid, targets=(ref,)))
    game.apply(find_action(game, ActionKind.FINISH_DECLARATION))


def at(pid: int) -> TargetRef:
    return TargetRef.player(pid)


def opponents_attacked(game, controller: int = 0) -> int:
    return evaluate_value(EffectContext(state=game.state, controller=controller), VALUE)


def second_combat(game, untap: list[int]) -> None:
    assert grant_extra_phases(game.state, ["combat"]) == ["combat"]
    for oid in untap:
        untap_permanent(game.state, oid)
    pass_until(
        game,
        lambda g: g.state.extra_phases_taken >= 1
        and g.pending() is not None
        and g.pending().kind is DecisionKind.DECLARE_ATTACKERS,
    )


class TestOpponentsNotCreatures:
    def test_nobody_before_the_declaration(self, builder):
        game = position(builder)
        assert opponents_attacked(game) == 0

    def test_one_opponent_is_one(self, builder):
        game = position(builder)
        a, b = oids_of(game, BEAR, 0)
        declare(game, {a: at(1), b: at(1)})
        assert opponents_attacked(game) == 1, "two creatures at one opponent are one opponent"

    def test_two_opponents_are_two(self, builder):
        game = position(builder)
        a, b = oids_of(game, BEAR, 0)
        declare(game, {a: at(1), b: at(2)})
        assert opponents_attacked(game) == 2


class TestThisTurn:
    def test_a_second_combat_adds_a_new_opponent(self, builder):
        game = position(builder, bears=1)
        a = only_oid(game, BEAR, 0)
        declare(game, {a: at(1)})
        settle(game)
        second_combat(game, [a])
        declare(game, {a: at(2)})
        assert opponents_attacked(game) == 2, "melee's per-combat count would say 1"

    def test_the_same_opponent_twice_is_still_one(self, builder):
        game = position(builder, bears=1)
        bear = only_oid(game, BEAR, 0)
        declare(game, {bear: at(1)})
        settle(game)
        second_combat(game, [bear])
        declare(game, {bear: at(1)})
        assert opponents_attacked(game) == 1


class TestPlaneswalkersAndDepartedAttackers:
    def test_attacking_only_a_planeswalker_counts_nobody(self, builder):
        """506.2: an attack on a planeswalker is not an attack on its controller."""
        game = position(builder, bears=1, theirs={1: [WALKER]})
        declare(game, {only_oid(game, BEAR, 0): TargetRef.obj(only_oid(game, WALKER, 1))})
        assert opponents_attacked(game) == 0

    def test_an_attacker_that_left_still_attacked(self, builder):
        game = position(builder)
        a, b = oids_of(game, BEAR, 0)
        declare(game, {a: at(1), b: at(2)})
        move_object(game.state, b, Zone.GRAVEYARD)
        settle(game)
        assert opponents_attacked(game) == 2


class TestTheValue:
    def test_only_the_attacking_player_has_attacked_anyone(self, builder):
        game = position(builder, bears=1)
        declare(game, {only_oid(game, BEAR, 0): at(1)})
        assert opponents_attacked(game, 0) == 1
        assert opponents_attacked(game, 1) == 0

    def test_cleanup_clears_it(self, builder):
        game = position(builder, bears=1)
        declare(game, {only_oid(game, BEAR, 0): at(1)})
        game.state.turn_ledger.clear()
        assert opponents_attacked(game) == 0

    def test_a_player_spec_loads(self):
        validate_value(VALUE, "test")

    @pytest.mark.parametrize("bad", [True, None, 3, {"you": True}, "everyone"])
    def test_anything_else_is_refused(self, bad):
        with pytest.raises(DslError, match="opponents_attacked_this_turn"):
            validate_value({"opponents_attacked_this_turn": bad}, "test")
