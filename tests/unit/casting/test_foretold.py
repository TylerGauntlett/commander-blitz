"""`foretold` — "if this spell was foretold".

    "Choose a creature type. Return up to two creature cards of that type from
    your graveyard to the battlefield. If this spell was foretold, return all
    creature cards of that type from your graveyard to the battlefield
    instead."  — Haunting Voyage

**What "foretold" means.** 702.143a makes foretelling a special action that
exiles the card face down, and the word names that history: a foretold card is
one in exile that its foretell ability put there. So "this spell was foretold"
asks whether the card was a foretold card as it was cast out of exile -- not
which cost was paid for it. The Kaldheim release notes read it the same way:
the cost a foretold card is cast for is a separate question from whether it was
foretold, and a foretold card cast from exile without paying its foretell cost
(free, under some other permission) was still foretold. That is the definition
this key implements, and the one the tests below pin:

- A foretold card cast for its foretell cost: foretold.
- A foretold card cast out of the same exile for another cost: foretold.
- A card cast from exile it was **not** foretold into (plot, an impulse draw,
  an exile play permission): not foretold. That is `cast_from_exile`, which is
  deliberately wider, and a card branching on it would take its "instead" half
  for every one of them.
- A card cast from hand, and a copy, which was never cast (707.10): not
  foretold.

**Why a stamp.** The foretelling (`foretold_by`) is a fact about the card in
exile, forgotten the next time the card moves (400.7), and by resolution every
spell is on the stack -- so `zone_is` cannot see it either. `stack.push_spell`
records it as `cast_foretold` the moment the card leaves exile, and the
condition reads that.

Without it Haunting Voyage loses the half its foretell cost pays for: a
foretold Voyage would return two creatures where the printed card returns all
of them. Witness: Haunting Voyage (`data/authoring/gaps/haunting_voyage.json`).
"""

from __future__ import annotations

import pytest

from commanderblitz.engine import stack
from commanderblitz.engine.effects.conditions import evaluate_condition, validate_condition
from commanderblitz.engine.enums import ActionKind, DecisionKind, Step, Zone
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.zones import move_object
from tests.conftest import _default_answer, pass_until

SWAMP = "swamp"
PASSAGE = "t_haunting_passage"  # {1}{B}, foretell {B}: up to two of a type, all if foretold
ZOMBIE = "t_ftd_zombie"
BEAR = "t_bear"


def position(builder, *, zombies: int = 3):
    game = (
        builder(players=2)
        .battlefield(0, [SWAMP] * 4)
        .hand(0, [PASSAGE])
        .graveyard(0, [ZOMBIE] * zombies + [BEAR])
        .library(0, [SWAMP] * 20)
        .library(1, [SWAMP] * 20)
        .build()
    )
    return game, game.state.players[0].hand[0]


def to_my_main(game, turn: int) -> None:
    pass_until(
        game,
        lambda g: (
            g.state.turn >= turn
            and g.state.step in (Step.PRECOMBAT_MAIN, Step.POSTCOMBAT_MAIN)
            and (d := g.pending()) is not None
            and d.player == 0
        ),
    )


def foretell(game) -> None:
    game.apply(next(a for a in game.legal_actions() if a.kind is ActionKind.SUSPEND))


def cast(game, oid: int, *, foretold_cost: bool | None = None) -> None:
    """Cast the Passage; ``foretold_cost`` picks the foretell-cost line or not."""
    game.apply(
        next(
            a
            for a in game.legal_actions()
            if a.kind is ActionKind.CAST
            and a.source == oid
            and (foretold_cost is None or a.foretold is foretold_cost)
        )
    )


def resolve(game, type_name: str = "Zombie") -> None:
    """Resolve the spell, naming ``type_name`` and taking as many cards as offered."""
    for _ in range(400):
        decision = game.pending()
        if decision is None:
            return
        if decision.kind is DecisionKind.PRIORITY and not game.state.stack:
            return
        if decision.kind is DecisionKind.CHOOSE_MODE:
            index = next(o.value for o in decision.options if o.label == type_name)
            game.apply(
                next(
                    a
                    for a in game.legal_actions()
                    if a.kind is ActionKind.CHOOSE and a.choice == index
                )
            )
            continue
        if decision.kind is DecisionKind.CHOOSE_OBJECTS:
            # "Up to two": take the most the question allows.
            pick = next((a for a in game.legal_actions() if a.kind is ActionKind.CHOOSE), None)
            game.apply(pick or _default_answer(game, decision))
            continue
        game.apply(_default_answer(game, decision))
    raise AssertionError("the spell never finished resolving")


def zombies_on_battlefield(game) -> int:
    return sum(1 for o in game.state.battlefield if game.state.objects[o].def_id == ZOMBIE)


def bears_on_battlefield(game) -> int:
    return sum(1 for o in game.state.battlefield if game.state.objects[o].def_id == BEAR)


def grant_free_exile_play(game, oid: int) -> None:
    """A standing "you may cast it from exile without paying its mana cost"."""
    obj = game.state.objects[oid]
    obj.playable_by = 0
    obj.playable_turn = game.state.turn
    obj.playable_duration = "while_exiled"
    obj.playable_free = True
    obj.playable_cast_only = True


class TestTheCast:
    def test_from_hand_returns_up_to_two(self, builder):
        game, oid = position(builder)
        to_my_main(game, 3)
        cast(game, oid)
        resolve(game)
        assert zombies_on_battlefield(game) == 2
        assert game.state.objects[oid].cast_foretold is False

    def test_foretold_and_cast_for_its_foretell_cost_returns_all(self, builder):
        game, oid = position(builder)
        to_my_main(game, 3)
        foretell(game)
        to_my_main(game, 5)
        cast(game, oid, foretold_cost=True)
        resolve(game)
        assert zombies_on_battlefield(game) == 3

    def test_all_means_only_the_chosen_type(self, builder):
        game, oid = position(builder)
        to_my_main(game, 3)
        foretell(game)
        to_my_main(game, 5)
        cast(game, oid, foretold_cost=True)
        resolve(game)
        assert bears_on_battlefield(game) == 0

    def test_foretold_but_cast_for_another_cost_is_still_foretold(self, builder):
        """The history, not the price: a foretold card cast free out of the
        same exile was foretold all the same."""
        game, oid = position(builder)
        to_my_main(game, 3)
        foretell(game)
        to_my_main(game, 5)
        grant_free_exile_play(game, oid)
        cast(game, oid, foretold_cost=False)
        resolve(game)
        assert zombies_on_battlefield(game) == 3

    def test_cast_from_exile_it_was_not_foretold_into_is_not_foretold(self, builder):
        """`cast_from_exile`'s case and not this one's: exiled by something
        other than its foretell ability, then cast from there."""
        game, oid = position(builder)
        to_my_main(game, 3)
        move_object(game.state, oid, Zone.EXILE, cause="test")
        grant_free_exile_play(game, oid)
        cast(game, oid)
        resolve(game)
        assert game.state.objects[oid].cast_from_zone == Zone.EXILE.value
        assert zombies_on_battlefield(game) == 2


class TestTheStamp:
    def test_written_as_a_foretold_card_leaves_exile(self, builder):
        game, oid = position(builder)
        move_object(game.state, oid, Zone.EXILE, cause="test")
        game.state.objects[oid].foretold_by = 0
        stack.push_spell(game.state, oid, 0)
        assert game.state.objects[oid].cast_foretold is True

    def test_an_unforetold_exiled_card_is_not_stamped(self, builder):
        game, oid = position(builder)
        move_object(game.state, oid, Zone.EXILE, cause="test")
        stack.push_spell(game.state, oid, 0)
        assert game.state.objects[oid].cast_foretold is False

    def test_a_card_never_cast_answers_false(self, builder):
        """A copy is backed by a token whose stamp is never written (707.10)."""
        game, oid = position(builder)
        assert evaluate_condition(game.state, {"foretold": True}, controller=0, source=oid) is False
        assert evaluate_condition(game.state, {"foretold": False}, controller=0, source=oid) is True

    def test_the_condition_reads_the_stamp(self, builder):
        game, oid = position(builder)
        game.state.objects[oid].cast_foretold = True
        assert evaluate_condition(game.state, {"foretold": True}, controller=0, source=oid) is True


class TestTheLoaderRefusesANonBoolean:
    def test_a_string_is_refused(self):
        """`"false"` is a non-empty string and would read as true."""
        with pytest.raises(DslError, match="foretold"):
            validate_condition({"foretold": "false"}, "card")

    def test_a_boolean_loads(self):
        validate_condition({"foretold": True}, "card")
