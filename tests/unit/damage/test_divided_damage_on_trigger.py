"""Damage divided among a triggered ability's targets -- 601.2d via 603.3d.

    "When this creature enters, it deals 4 damage divided as you choose among
     any number of target creatures and/or planeswalkers." (Fury)

603.3d: a triggered ability's controller chooses its modes and targets as it
is put on the stack, and makes every other 601.2 choice there too -- 601.2d's
division among them included. So the split is announced **before** the ability
is on the stack and before anyone could respond to it, each target is dealt at
least one, and "any number" of targets is capped at the amount. The near miss
is dividing on resolution, which would let the split follow the responses
(kill one target and move its share to the other): a strictly better card. An
illegal target takes its share with it (608.2b), the same as a spell's
division in `test_divided_damage.py`.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.authoring.verify import _answer
from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.enums import ActionKind, DecisionKind, Step
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.zones import destroy
from tests.conftest import action_for_card, declare_targets, oids_of, only_oid, pass_until

FURY = "t_dt_fury"  # enters: 4 damage divided among any number of targets
WALL = "t_dd_wall"  # 0/6, survives any share


def position(builder, *, theirs=()):
    """Fury in hand with the mana to cast it; ``theirs`` for player 1.

    The Lightning Bolt is an anchor: an instant in hand keeps the engine from
    auto-passing the trigger away before a test can look at it.
    """
    game = (
        builder(players=2)
        .battlefield(0, ["mountain"] * 6)
        .hand(0, [FURY, "lightning_bolt"])
        .battlefield(1, list(theirs))
        .library(0, ["mountain"] * 10)
        .library(1, ["mountain"] * 10)
        .step(Step.PRECOMBAT_MAIN)
        .build(advance=False)
    )
    game._advance()
    return game


def _purpose(game) -> str | None:
    pending = game.pending()
    if pending is None or pending.kind is not DecisionKind.CHOOSE_OBJECTS:
        return None
    return pending.context.get("purpose")


def to_the_trigger(game):
    """Cast Fury and let it resolve, up to its trigger's target question."""
    game.apply(action_for_card(game, ActionKind.CAST, FURY))
    pass_until(game, lambda g: _purpose(g) == "target")
    return game.pending()


def one_more_to(game, oid: int) -> None:
    assert _purpose(game) == "divide_damage"
    game.apply(
        next(
            a
            for a in game.legal_actions()
            if a.kind is ActionKind.CHOOSE and any(t.id == oid for t in a.targets)
        )
    )


def trigger_item(game):
    return next(item for item in game.state.stack if item.ability_kind == "triggered")


def resolve(game) -> None:
    pass_until(game, lambda g: not g.state.stack)


def damage(game, oid: int) -> int:
    return game.state.objects[oid].damage


class TestTheDivision:
    def test_one_target_is_dealt_all_four(self, builder):
        game = position(builder, theirs=[WALL])
        to_the_trigger(game)
        wall = only_oid(game, WALL, 1)
        declare_targets(game, wall)
        assert _purpose(game) != "divide_damage", "a forced split asks nothing"
        resolve(game)
        assert damage(game, wall) == 4

    def test_two_targets_split_as_chosen(self, builder):
        game = position(builder, theirs=[WALL, WALL])
        to_the_trigger(game)
        walls = oids_of(game, WALL, 1)
        declare_targets(game, *walls)
        one_more_to(game, walls[0])
        one_more_to(game, walls[0])
        resolve(game)
        assert [damage(game, w) for w in walls] == [3, 1]

    def test_no_targets_deals_nothing(self, builder):
        game = position(builder, theirs=[WALL])
        to_the_trigger(game)
        declare_targets(game)
        resolve(game)
        assert damage(game, only_oid(game, WALL, 1)) == 0


class TestItIsAnnouncedAsTheTriggerGoesOnTheStack:
    def test_the_split_is_asked_before_the_ability_is_on_the_stack(self, builder):
        game = position(builder, theirs=[WALL, WALL])
        to_the_trigger(game)
        declare_targets(game, *oids_of(game, WALL, 1))
        assert _purpose(game) == "divide_damage"
        assert not any(item.ability_kind == "triggered" for item in game.state.stack)

    def test_the_split_rides_on_the_stack_item(self, builder):
        game = position(builder, theirs=[WALL, WALL])
        to_the_trigger(game)
        walls = oids_of(game, WALL, 1)
        declare_targets(game, *walls)
        one_more_to(game, walls[1])
        one_more_to(game, walls[1])
        assert sorted(map(tuple, trigger_item(game).bindings["distribution"]["t1"])) == sorted(
            [(walls[0], 1), (walls[1], 3)]
        )


class TestNeverMoreTargetsThanDamage:
    def test_the_pick_is_capped_at_the_amount(self, builder):
        game = position(builder, theirs=[WALL] * 6)
        assert to_the_trigger(game).max_count == 4


class TestAnIllegalTargetTakesItsShare:
    def test_the_survivor_is_not_dealt_more(self, builder):
        game = position(builder, theirs=[WALL, WALL])
        to_the_trigger(game)
        walls = oids_of(game, WALL, 1)
        declare_targets(game, *walls)
        one_more_to(game, walls[0])
        one_more_to(game, walls[0])
        destroy(game.state, walls[0])
        resolve(game)
        assert damage(game, walls[1]) == 1


class TestTheVerifierAnswersIt:
    def test_the_authoring_harness_walks_the_trigger_through(self, builder):
        """`/author-cards`' behaviour gate answers every decision on its own; the
        trigger's target pick and division are ordinary `CHOOSE_OBJECTS`."""
        game = position(builder, theirs=[WALL, WALL])
        to_the_trigger(game)
        for _ in range(20):
            if _purpose(game) not in ("target", "divide_damage"):
                break
            game.apply(_answer(game, game.pending()))
        resolve(game)
        assert sum(damage(game, w) for w in oids_of(game, WALL, 1)) + damage(
            game, only_oid(game, FURY, 0)
        ) == 4


class TestTheLoader:
    def _card(self, ability: dict, *, kind: str = "triggered"):
        base = {"kind": kind, "text": "X", "targets": [_target("any")]}
        if kind == "triggered":
            base["trigger"] = {"event": "self_enters"}
        else:
            base["cost"] = {"tap": True}
        data = {
            "id": "x",
            "name": "X",
            "oracle_text": "X",
            "mana_cost": "{1}",
            "types": ["Creature"],
            "power": 1,
            "toughness": 1,
            "abilities": [{**base, **ability}],
        }
        return compile_card(CardModel.model_validate(data))

    def test_a_top_level_trigger_effect_loads(self):
        self._card({"effects": [{"op": "damage", "amount": 4, "divided": "t1"}]})

    def test_a_nested_one_is_refused(self):
        nested = {"op": "may", "effects": [{"op": "damage", "amount": 4, "divided": "t1"}]}
        with pytest.raises(DslError, match="top-level effect"):
            self._card({"effects": [nested]})

    def test_an_activated_ability_is_refused(self):
        with pytest.raises(DslError, match="top-level effect"):
            self._card(
                {"effects": [{"op": "damage", "amount": 4, "divided": "t1"}]}, kind="activated"
            )

    def test_an_undeclared_target_is_refused(self):
        with pytest.raises(DslError, match="does not declare"):
            self._card({"effects": [{"op": "damage", "amount": 4, "divided": "t9"}]})

    def test_more_fixed_targets_than_damage_is_refused(self):
        with pytest.raises(DslError, match="at most 2"):
            self._card(
                {
                    "targets": [_target(3)],
                    "effects": [{"op": "damage", "amount": 2, "divided": "t1"}],
                }
            )

    def test_an_x_is_refused(self):
        with pytest.raises(DslError, match="announced X"):
            self._card({"effects": [{"op": "damage", "amount": {"x": True}, "divided": "t1"}]})


def _target(count) -> dict:
    return {
        "id": "t1",
        "kind": "permanent",
        "count": count,
        "selector": {"types": ["Creature"], "controller": "any"},
    }
