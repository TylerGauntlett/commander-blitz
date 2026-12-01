""""Whenever this creature transforms into <this face>" -- the `transforms`
trigger event.

Ashling, Rekindled // Ashling, Rimebound is the witness: the front prints
"whenever this creature enters **or transforms into Ashling, Rekindled**, you
may discard a card. If you do, draw a card", the back "whenever this creature
**transforms into Ashling, Rimebound** and at the beginning of your first main
phase, add two mana of any one color". `primitives.transform` had always fired
`EventType.TRANSFORMED` through the trigger bus and nothing had a name for it,
so both halves could only be written as their other half -- a loot on entering
alone, mana at the main phase alone -- which is a different card.

The rules arguments, a class each:

`TestIntoThisFace`
    "Into" is carried by where the ability is printed, not by a key. Triggers
    look at the game after the event (603.2), so after a transformation the
    abilities that exist are the new face's: the back's line hears a turn to
    the back, the front's a turn back to the front, and neither hears the
    other direction. Fired before the flag flipped, every "transforms into"
    would hear the wrong direction.
`TestEnteringTransformedIsNotTransforming`
    A permanent put onto the battlefield back face up did not transform
    (701.28): an `exile_and_return` to the back face fires nothing here, and
    the front's "enters" half does not fire either, because the front is not
    the face that entered.
`TestAnotherPermanentTransforming`
    Cult of the Waxing Moon's "a permanent you control transforms into a
    non-Human creature", narrowed here to "into a Werewolf" -- the subject is
    the permanent showing its new face, so the filter asks what it became, and
    `controller` whose it is.
"""

from __future__ import annotations

from commanderblitz.engine.events import EventType
from commanderblitz.engine.primitives import transform
from tests.conftest import activations, only_oid, settle

FRONT = "t_tf_front"  # Human Peasant; enters or transforms into it: gain 1
BACK = "t_tf_back"  # Werewolf; transforms into it: draw a card
CULT = "t_tf_cult"  # a permanent you control transforms into a Werewolf: gain 2

#: Printed positions on the front face.
F_ENTERS, F_TRANSFORMS, F_TURN, F_BLINK = range(4)


def position(builder, *mine: str, theirs: tuple[str, ...] = ()):
    """Player 0's main phase with Forests, the werewolf and ``mine``; player 1
    with ``theirs``. Returns ``(game, werewolf_oid)``."""
    game = (
        builder(players=2)
        .battlefield(0, ["forest"] * 4 + [FRONT, *mine])
        .battlefield(1, ["forest"] * 4 + list(theirs))
        .library(0, ["forest"] * 10)
        .library(1, ["forest"] * 10)
        .build()
    )
    return game, only_oid(game, FRONT, 0)


def life(game, pid: int = 0) -> int:
    return game.state.players[pid].life


def hand(game, pid: int = 0) -> int:
    return len(game.state.players[pid].hand)


def turn_over(game, oid: int) -> None:
    """Transform ``oid`` in place and let whatever triggered resolve."""
    assert transform(game.state, oid) is True
    settle(game)


class TestTheEvent:
    def test_transforming_fires_it_naming_the_permanent_and_its_new_face(self, builder):
        game, wolf = position(builder)

        transform(game.state, wolf)

        fired = [e for e in game.state.events if e.type == EventType.TRANSFORMED]
        assert len(fired) == 1
        assert (fired[0].source, fired[0].data["card"], fired[0].data["face"]) == (wolf, BACK, "back")

    def test_it_fires_through_the_printed_transform_ability_too(self, builder):
        game, wolf = position(builder)
        cards = hand(game)

        game.apply(activations(game, wolf, F_TURN)[0])
        settle(game)

        assert game.state.objects[wolf].transformed is True
        assert hand(game) == cards + 1


class TestIntoThisFace:
    def test_the_back_hears_a_turn_to_the_back(self, builder):
        game, wolf = position(builder)
        cards, before = hand(game), life(game)

        turn_over(game, wolf)

        assert hand(game) == cards + 1
        assert life(game) == before, "the front's line is gone once the back shows"

    def test_the_front_hears_a_turn_back_to_the_front(self, builder):
        game, wolf = position(builder)
        turn_over(game, wolf)
        cards, before = hand(game), life(game)

        turn_over(game, wolf)

        assert life(game) == before + 1
        assert hand(game) == cards, "the back's line is gone once the front shows"

    def test_every_transformation_is_heard_again(self, builder):
        game, wolf = position(builder)
        cards, before = hand(game), life(game)

        for _ in range(4):
            turn_over(game, wolf)

        assert (hand(game), life(game)) == (cards + 2, before + 2)

    def test_a_transform_that_does_nothing_fires_nothing(self, builder):
        """Forcing the face it already shows is no transformation (701.28)."""
        game, wolf = position(builder)
        cards, before = hand(game), life(game)

        assert transform(game.state, wolf, to_back=False) is False
        settle(game)

        assert (hand(game), life(game)) == (cards, before)
        assert not [e for e in game.state.events if e.type == EventType.TRANSFORMED]


class TestEnteringTransformedIsNotTransforming:
    def test_returning_transformed_fires_neither_half(self, builder):
        game, wolf = position(builder)
        cards, before = hand(game), life(game)

        game.apply(activations(game, wolf, F_BLINK)[0])
        settle(game)

        back = only_oid(game, FRONT, 0)
        assert game.state.objects[back].transformed is True
        assert (hand(game), life(game)) == (cards, before)
        assert not [e for e in game.state.events if e.type == EventType.TRANSFORMED]


class TestAnotherPermanentTransforming:
    def test_a_turn_to_a_werewolf_pays_the_watcher(self, builder):
        game, wolf = position(builder, CULT)
        before = life(game)

        turn_over(game, wolf)

        assert life(game) == before + 2

    def test_the_filter_reads_the_new_face(self, builder):
        """Back to the Human front: the front's own line pays 1, the watcher
        nothing -- what it became is not a Werewolf, whatever it was before."""
        game, wolf = position(builder, CULT)
        turn_over(game, wolf)
        before = life(game)

        turn_over(game, wolf)

        assert life(game) == before + 1

    def test_an_opponents_transformation_is_not_yours(self, builder):
        game, _ = position(builder, theirs=(CULT,))
        wolf = only_oid(game, FRONT, 0)
        before = life(game, 1)

        turn_over(game, wolf)

        assert life(game, 1) == before
