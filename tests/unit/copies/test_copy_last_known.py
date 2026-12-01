"""A token copy of a permanent copies its copiable values, as it last existed.

    "Whenever you sacrifice a nontoken Elemental, create a token that's a copy
    of **it**."                                    -- Ashling, the Limitless

707.2 and 707.3: a copy of a permanent copies its copiable values, and those
include any copy effect it was under together with that effect's exceptions
(707.9b) -- but not its counters, its damage or any other effect on it. An
Omni-Changeling that entered as a copy of a Bear is a Bear with changeling, so
a copy of it is a Bear with changeling too, and never a 0/0 Omni-Changeling.

608.2h: when the permanent has left the battlefield by the time the copy is
made -- Ashling's trigger resolves after the sacrifice, Saw in Half's after the
destruction, Jace, Cunning Castaway's -5 after his last loyalty -- the copy
uses its last-known information. `reset_permanent_state` clears the copy
effect on the way out, so `zones.move_object` snapshots the copiable values as
the permanent leaves (`GameObject.left_copiable`) and `copy_permanent` reads
them. Without it the token is the copier's printed card, which then asks its
own "you may have this enter as a copy" question: a different and much worse
card.

The snapshot answers only for the departure it describes. A card that has moved
since (embalm's exile cost, Mimic Vat's exile) and a card targeted where it
lies (Feldon of the Third Path's "target creature card in your graveyard") are
copied as the cards they are.
"""

from __future__ import annotations

from commanderblitz.engine.characteristics import chars
from commanderblitz.engine.effects import execute
from commanderblitz.engine.effects.context import EffectContext
from commanderblitz.engine.enums import DecisionKind, Zone
from commanderblitz.engine.structs import TargetRef
from commanderblitz.engine.zones import destroy, move_object, sacrifice
from tests.conftest import keywords, only_oid, pass_until
from tests.unit.copies.test_enters_as_copy import cast, name_of, position

CHANGELING = "t_clk_changeling"  # 0/0, may enter as a copy of a creature, except Elemental
ASHLING = "t_clk_ashling"  # whenever you sacrifice a nontoken Elemental, copy it
BEAR = "t_bear"  # 2/2 vanilla, the thing copied


def board(builder):
    """A Changeling that entered as a copy of the Bear, beside Ashling."""
    game = position(builder, CHANGELING, board=[BEAR, ASHLING])
    cast(game, CHANGELING, copy_id=BEAR)
    oid = only_oid(game, CHANGELING, 0)
    assert name_of(game, oid) == "Test Bear", "the setup is a copy of the Bear"
    return game, oid


def tokens(game, pid: int = 0) -> list[int]:
    return [o.oid for o in game.state.battlefield_objects(pid) if o.is_token]


def subtypes(game, oid: int) -> set[str]:
    return {str(s) for s in chars(game.state, oid).subtypes}


def settle_recording(game) -> list[DecisionKind]:
    """Settle the stack, recording every question other than priority."""
    asked: list[DecisionKind] = []

    def done(g) -> bool:
        pending = g.pending()
        if pending is not None and pending.kind is not DecisionKind.PRIORITY:
            asked.append(pending.kind)
        return not g.state.stack and not g.state.pending_triggers

    pass_until(game, done)
    return asked


def _run(game, source: int, objects: dict, spec: dict) -> tuple[EffectContext, list]:
    ctx = EffectContext(
        state=game.state,
        controller=0,
        source_oid=source,
        bindings=spec.pop("bindings", {}),
        targets=spec.pop("targets", {}),
    )
    effects = [{"op": "copy_permanent", "objects": objects, "as": "made", **spec}]
    return ctx, list(execute(ctx, effects))


def copy_of(game, source: int, objects: dict, **spec) -> list[int]:
    """The tokens one `copy_permanent` makes, every question passed."""
    ctx, _ = _run(game, source, objects, spec)
    return list(ctx.bindings.get("made") or [])


def asks(game, source: int, objects: dict, **spec) -> list:
    """The questions one `copy_permanent` asks on its way."""
    _, asked = _run(game, source, objects, spec)
    return asked


class TestAshlingCopiesWhatItWas:
    def test_the_token_is_the_copied_creature_with_the_exception(self, builder):
        game, oid = board(builder)
        sacrifice(game.state, oid, by=0)
        settle_recording(game)
        (token,) = tokens(game)
        assert name_of(game, token) == "Test Bear"
        assert subtypes(game, token) >= {"Bear", "Elemental"}
        c = chars(game.state, token)
        assert (c.power, c.toughness) == (2, 2), "a Bear, not a 0/0 that dies"
        assert game.state.objects[token].zone is Zone.BATTLEFIELD

    def test_the_token_is_not_asked_the_copiers_question(self, builder):
        """A copy of a Bear does not have Omni-Changeling's replacement."""
        game, oid = board(builder)
        sacrifice(game.state, oid, by=0)
        asked = settle_recording(game)
        assert DecisionKind.MAY not in asked
        assert DecisionKind.CHOOSE_OBJECTS not in asked

    def test_counters_on_it_are_not_copied(self, builder):
        game, oid = board(builder)
        game.state.objects[oid].counters["+1/+1"] = 2
        game.state.bump_chars()
        sacrifice(game.state, oid, by=0)
        settle_recording(game)
        (token,) = tokens(game)
        assert game.state.objects[token].counters == {}
        assert chars(game.state, token).power == 2

    def test_an_uncopying_changeling_is_copied_as_itself(self, builder):
        """One that copied nothing was its printed self, and so is its copy --
        which is asked the question, because its printed card has the clause."""
        game = builder(players=2).battlefield(0, [CHANGELING, BEAR]).build(advance=False)
        oid = only_oid(game, CHANGELING, 0)
        move_object(game.state, oid, Zone.GRAVEYARD)
        asked = asks(game, oid, {"binding": "it"}, bindings={"it": [oid]})
        assert asked, "the printed card's as-enters copy is offered"

    def test_a_copy_asks_nothing(self, builder):
        game, oid = board(builder)
        move_object(game.state, oid, Zone.GRAVEYARD)
        assert not asks(game, oid, {"binding": "it"}, bindings={"it": [oid]})


class TestTheSnapshot:
    def test_it_is_taken_as_the_permanent_leaves(self, builder):
        game, oid = board(builder)
        move_object(game.state, oid, Zone.GRAVEYARD)
        obj = game.state.objects[oid]
        assert obj.copying is None, "the card in the graveyard copies nothing"
        assert obj.left_copiable is not None
        assert obj.left_copiable.effect["copying"] == BEAR
        assert game.state.card_of(obj).name == "Test Changeling"

    def test_a_later_move_replaces_it(self, builder):
        game, oid = board(builder)
        move_object(game.state, oid, Zone.GRAVEYARD)
        move_object(game.state, oid, Zone.EXILE)
        assert game.state.objects[oid].left_copiable is None

    def test_a_card_that_moved_since_is_copied_as_the_card(self, builder):
        """Embalm's exile cost, Mimic Vat's exile: the card, not the permanent."""
        game, oid = board(builder)
        move_object(game.state, oid, Zone.GRAVEYARD)
        move_object(game.state, oid, Zone.EXILE)
        (token,) = copy_of(game, oid, {"binding": "it"}, bindings={"it": [oid]})
        assert game.state.objects[token].copying is None
        assert game.state.objects[token].def_id == CHANGELING

    def test_a_targeted_card_is_copied_as_the_card(self, builder):
        """Feldon of the Third Path: a creature card chosen in a graveyard."""
        game, oid = board(builder)
        move_object(game.state, oid, Zone.GRAVEYARD)
        (token,) = copy_of(
            game, oid, {"target": "t1"}, targets={"t1": (TargetRef.obj(oid),)}
        )
        assert game.state.objects[token].copying is None
        assert game.state.objects[token].def_id == CHANGELING


class TestEveryWayOfLeaving:
    def test_a_destroyed_permanent(self, builder):
        """Saw in Half: "if that creature dies this way", copies of it."""
        game, oid = board(builder)
        destroy(game.state, oid)
        (token,) = copy_of(
            game,
            oid,
            {"binding": "destroyed", "zone": "graveyard"},
            bindings={"destroyed": [oid]},
        )
        assert name_of(game, token) == "Test Bear"
        assert "Elemental" in subtypes(game, token)

    def test_the_source_of_the_ability(self, builder):
        """Jace, Cunning Castaway's -5: copies of Jace, who is gone."""
        game, oid = board(builder)
        move_object(game.state, oid, Zone.GRAVEYARD)
        (token,) = copy_of(game, oid, {"self_only": True})
        assert name_of(game, token) == "Test Bear"

    def test_a_timed_copy_still_in_effect_as_it_left(self, builder):
        """Gogo's "until end of turn": in effect when it left, so it counts,
        and the token is a copy for as long as it exists."""
        game, _ = board(builder)
        bear = only_oid(game, BEAR, 0)
        gogo = only_oid(game, ASHLING, 0)
        ctx = EffectContext(
            state=game.state, controller=0, source_oid=gogo, bindings={"bear": [bear]}
        )
        list(
            execute(
                ctx,
                [
                    {
                        "op": "become_copy",
                        "objects": {"self_only": True},
                        "copying": {"binding": "bear"},
                        "duration": "end_of_turn",
                    }
                ],
            )
        )
        assert name_of(game, gogo) == "Test Bear"
        move_object(game.state, gogo, Zone.GRAVEYARD)
        (token,) = copy_of(game, gogo, {"self_only": True})
        obj = game.state.objects[token]
        assert name_of(game, token) == "Test Bear"
        assert obj.copying == BEAR and not obj.copying_until_eot


class TestALiveCopy:
    def test_a_copy_of_a_permanent_copying_something(self, builder):
        game, oid = board(builder)
        (token,) = copy_of(game, oid, {"self_only": True})
        assert name_of(game, token) == "Test Bear"
        assert subtypes(game, token) >= {"Bear", "Elemental"}

    def test_its_own_exception_goes_on_top(self, builder):
        """707.9b: the inherited copy and this copy's exception, both."""
        game, oid = board(builder)
        move_object(game.state, oid, Zone.GRAVEYARD)
        (token,) = copy_of(
            game,
            oid,
            {"self_only": True},
            except_={"add_keywords": ["haste"], "name": "Test Copy"},
        )
        assert name_of(game, token) == "Test Copy"
        assert "haste" in keywords(game, token)
        assert subtypes(game, token) >= {"Bear", "Elemental"}
        (again,) = copy_of(game, token, {"self_only": True})
        assert name_of(game, again) == "Test Copy", "a copy of the token inherits both"
        assert "haste" in keywords(game, again)

    def test_a_later_copy_overwrites_the_inherited_one(self, builder):
        """613.2a: a copy effect applied to the token afterwards replaces
        every copiable value, the inherited exception included."""
        game, oid = board(builder)
        (token,) = copy_of(
            game, oid, {"self_only": True}, except_={"add_keywords": ["haste"]}
        )
        ashling = only_oid(game, ASHLING, 0)
        ctx = EffectContext(
            state=game.state, controller=0, source_oid=token, bindings={"it": [ashling]}
        )
        list(
            execute(
                ctx,
                [
                    {
                        "op": "become_copy",
                        "objects": {"self_only": True},
                        "copying": {"binding": "it"},
                        "duration": "permanent",
                    }
                ],
            )
        )
        assert name_of(game, token) == "Test Ashling"
        assert "haste" not in keywords(game, token)
