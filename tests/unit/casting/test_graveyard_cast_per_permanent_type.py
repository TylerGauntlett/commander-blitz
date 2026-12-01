"""A graveyard permission metered once per permanent type, the type chosen as it is played.

    During each of your turns, you may play a land and cast a permanent spell
    of each permanent type from your graveyard. (If a card has multiple
    permanent types, choose one as you play it.)    -- Muldrotha, the Gravetide

Six permanent types (110.4a), six separate uses a turn. Edgar's "once during
each of your turns" is one counter per granting permanent, so five Edgar-shaped
statics on one Muldrotha would share it: a cap of one allows one cast in all, a
cap of five allows five creatures. `per_permanent_type` gives each type its own
slot on the granting permanent, and the land play is the land type's use. A
card with several permanent types is billed against exactly one: the cast line
names it (`Action.graveyard_type`), so "choose one as you play it" is the
choice of line (601.2b), the way an alternative cost's is. Muldrotha's rulings
fix the rest: a land played this way is still the turn's land drop (305.2),
the spell's cost and timing are unchanged, and the permission ends when
Muldrotha leaves.

What has to hold, each a class below:

- **One of each type.** A creature spends the creature use and nothing else.
- **A multi-type card is one use, of the type its line named.** An artifact
  creature is offered as either while both are open, and as the one still open
  once the other is spent.
- **Only permanent types.** An instant has none, and a land is played, never
  cast.
- **The land play is a land drop and the land type's use.** An extra land drop
  does not buy a second one from the graveyard; an unmetered Crucible beside it
  is used first and spends nothing.
- **During your turn, while Muldrotha is there, at the printed price.**
- **Beside an Edgar, two permissions.** The plain line spends Edgar's use and
  the typed line Muldrotha's.

Witness: Muldrotha, the Gravetide (`t_gpt_muldrotha`, its two statics on a test
creature).
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.casting import GRAVEYARD_CAST_SLOT, per_type_graveyard_casts
from commanderblitz.engine.enums import ActionKind, Step, Zone
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.player_statics import PERMANENT_TYPE_SLOTS
from tests.conftest import only_oid, settle_to_priority

MULDROTHA = "t_gpt_muldrotha"
GOLEM = "t_gpt_golem"  # {2} artifact creature
BEAR = "t_gpt_bear"  # {1}{G} creature
RELIC = "t_gpt_relic"  # {1} artifact
CHARM = "t_gpt_charm"  # {1} enchantment
SHOCK = "t_gpt_shock"  # {G} instant
VAULT = "t_gpt_vault"  # artifact land
EXPLORER = "t_gpt_explorer"  # one additional land drop a turn
EDGAR = "t_untapped_machinist"  # once a turn, an artifact spell from your graveyard
CRUCIBLE = "ramunap_excavator"  # you may play lands from your graveyard


def position(
    builder, *, graveyard, extra=(), muldrotha=True, hand=(), forests=6, active=0, advance=True
):
    """``game``: player 0 with ``forests`` untapped Forests and ``graveyard``.

    An instant joins ``hand`` so that player 0 always has something to do,
    and the engine's auto-pass leaves the main phase alone after a cast.
    """
    battlefield = ["forest"] * forests + list(extra)
    if muldrotha:
        battlefield.append(MULDROTHA)
    return (
        builder(players=2)
        .battlefield(0, battlefield)
        .battlefield(1, ["plains"])
        .graveyard(0, list(graveyard))
        .hand(0, [*hand, SHOCK])
        .library(0, ["forest"] * 20)
        .library(1, ["forest"] * 20)
        .active(active)
        .step(Step.PRECOMBAT_MAIN)
        .build(advance=advance)
    )


def buried(game, card_id: str) -> list[int]:
    return [o for o in game.state.players[0].graveyard if game.state.objects[o].def_id == card_id]


def casts(game, oid: int):
    return [a for a in game.legal_actions() if a.kind is ActionKind.CAST and a.source == oid]


def land_plays(game, oid: int):
    return [a for a in game.legal_actions() if a.kind is ActionKind.PLAY_LAND and a.source == oid]


def cast(game, oid: int, graveyard_type: str | None = None) -> None:
    """Cast ``oid`` on the line billed as ``graveyard_type`` and resolve it."""
    game.apply(next(a for a in casts(game, oid) if a.graveyard_type == graveyard_type))
    settle_to_priority(game)
    still_mine(game)


def play_land(game, oid: int) -> None:
    game.apply(land_plays(game, oid)[0])
    settle_to_priority(game)
    still_mine(game)


def still_mine(game) -> None:
    """The same turn and main phase, so an empty line list means a spent use."""
    assert (game.state.active_player, game.state.step) == (0, Step.PRECOMBAT_MAIN)


def spent(game, type_name: str) -> int:
    return game.state.turn_ledger.activations(
        only_oid(game, MULDROTHA, 0), PERMANENT_TYPE_SLOTS[type_name]
    )


class TestOneOfEachType:
    def test_each_type_is_offered_once(self, builder):
        game = position(builder, graveyard=[BEAR, RELIC, CHARM])
        for card_id, type_name in ((BEAR, "Creature"), (RELIC, "Artifact"), (CHARM, "Enchantment")):
            (oid,) = buried(game, card_id)
            assert [a.graveyard_type for a in casts(game, oid)] == [type_name]

    def test_a_single_type_line_is_not_labelled_with_it(self, builder):
        game = position(builder, graveyard=[BEAR])
        (line,) = casts(game, buried(game, BEAR)[0])
        assert "(as" not in line.label

    def test_a_creature_spends_the_creature_use_only(self, builder):
        game = position(builder, graveyard=[BEAR, BEAR, RELIC, CHARM])
        first, second = buried(game, BEAR)
        cast(game, first, "Creature")
        assert game.state.objects[first].zone is Zone.BATTLEFIELD
        assert casts(game, second) == []
        assert spent(game, "Creature") == 1
        assert [a.graveyard_type for a in casts(game, buried(game, RELIC)[0])] == ["Artifact"]
        assert [a.graveyard_type for a in casts(game, buried(game, CHARM)[0])] == ["Enchantment"]

    def test_three_types_are_three_casts_in_one_turn(self, builder):
        game = position(builder, graveyard=[BEAR, RELIC, CHARM])
        cast(game, buried(game, BEAR)[0], "Creature")
        cast(game, buried(game, RELIC)[0], "Artifact")
        cast(game, buried(game, CHARM)[0], "Enchantment")
        assert game.state.players[0].graveyard == []

    def test_the_spell_costs_its_printed_cost(self, builder):
        game = position(builder, graveyard=[BEAR])
        cast(game, buried(game, BEAR)[0], "Creature")
        untapped = [
            o for o in game.state.battlefield_objects(0) if o.def_id == "forest" and not o.tapped
        ]
        assert len(untapped) == 4

    def test_the_spell_goes_where_it_normally_would(self, builder):
        game = position(builder, graveyard=[BEAR])
        (bear,) = buried(game, BEAR)
        cast(game, bear, "Creature")
        assert game.state.objects[bear].zone is Zone.BATTLEFIELD


class TestAMultiTypeCardIsOneUse:
    def test_offered_as_either_type_while_both_are_open(self, builder):
        game = position(builder, graveyard=[GOLEM])
        lines = casts(game, buried(game, GOLEM)[0])
        assert sorted(a.graveyard_type for a in lines) == ["Artifact", "Creature"]
        assert sorted(a.label for a in lines) == [
            "Cast Test Gravetide Golem (as artifact)",
            "Cast Test Gravetide Golem (as creature)",
        ]

    def test_as_a_creature_it_leaves_the_artifact_use_open(self, builder):
        game = position(builder, graveyard=[GOLEM, BEAR, RELIC])
        cast(game, buried(game, GOLEM)[0], "Creature")
        assert (spent(game, "Creature"), spent(game, "Artifact")) == (1, 0)
        assert casts(game, buried(game, BEAR)[0]) == []
        assert [a.graveyard_type for a in casts(game, buried(game, RELIC)[0])] == ["Artifact"]

    def test_as_an_artifact_it_leaves_the_creature_use_open(self, builder):
        game = position(builder, graveyard=[GOLEM, BEAR, RELIC])
        cast(game, buried(game, GOLEM)[0], "Artifact")
        assert (spent(game, "Creature"), spent(game, "Artifact")) == (0, 1)
        assert casts(game, buried(game, RELIC)[0]) == []
        assert [a.graveyard_type for a in casts(game, buried(game, BEAR)[0])] == ["Creature"]

    def test_a_second_one_is_offered_only_as_the_type_still_open(self, builder):
        game = position(builder, graveyard=[GOLEM, GOLEM])
        first, second = buried(game, GOLEM)
        cast(game, first, "Artifact")
        assert [a.graveyard_type for a in casts(game, second)] == ["Creature"]
        cast(game, second, "Creature")
        assert game.state.players[0].graveyard == []


class TestOnlyPermanentTypes:
    def test_an_instant_is_not_offered(self, builder):
        game = position(builder, graveyard=[SHOCK])
        assert casts(game, buried(game, SHOCK)[0]) == []

    def test_an_artifact_land_is_played_not_cast(self, builder):
        game = position(builder, graveyard=[VAULT, RELIC])
        (vault,) = buried(game, VAULT)
        assert casts(game, vault) == []
        play_land(game, vault)
        assert game.state.objects[vault].zone is Zone.BATTLEFIELD
        assert (spent(game, "Land"), spent(game, "Artifact")) == (1, 0)
        assert [a.graveyard_type for a in casts(game, buried(game, RELIC)[0])] == ["Artifact"]


class TestTheLandPlay:
    def test_a_land_is_playable_from_the_graveyard(self, builder):
        game = position(builder, graveyard=["forest"])
        (forest,) = buried(game, "forest")
        play_land(game, forest)
        assert game.state.objects[forest].zone is Zone.BATTLEFIELD
        assert game.state.players[0].lands_played == 1

    def test_it_is_the_turns_land_drop(self, builder):
        game = position(builder, graveyard=["forest"], hand=["forest"])
        play_land(game, game.state.players[0].hand[0])
        assert land_plays(game, buried(game, "forest")[0]) == []

    def test_an_extra_land_drop_does_not_buy_a_second_one(self, builder):
        game = position(builder, graveyard=["forest", "forest"], extra=[EXPLORER], hand=["forest"])
        first, second = buried(game, "forest")
        play_land(game, first)
        assert land_plays(game, second) == []
        assert land_plays(game, game.state.players[0].hand[0]) != []

    def test_an_unmetered_permission_is_used_first(self, builder):
        game = position(builder, graveyard=["forest", "forest"], extra=[EXPLORER, CRUCIBLE])
        first, second = buried(game, "forest")
        play_land(game, first)
        assert spent(game, "Land") == 0
        assert land_plays(game, second) != []


class TestDuringYourTurnWhileItIsThere:
    def test_without_muldrotha_nothing_is_offered(self, builder):
        game = position(builder, graveyard=[BEAR, "forest"], muldrotha=False)
        assert casts(game, buried(game, BEAR)[0]) == []
        assert land_plays(game, buried(game, "forest")[0]) == []

    def test_on_an_opponents_turn_nothing_is_offered(self, builder):
        game = position(builder, graveyard=[BEAR], active=1, advance=False)
        assert game.state.active_player == 1
        (bear,) = buried(game, BEAR)
        assert per_type_graveyard_casts(game.state, 0, game.state.card(bear), bear) == []

    def test_the_uses_come_back_next_turn(self, builder):
        game = position(builder, graveyard=[BEAR, BEAR])
        first, second = buried(game, BEAR)
        cast(game, first, "Creature")
        card = game.state.card(second)
        assert per_type_graveyard_casts(game.state, 0, card, second) == []
        game.state.turn_ledger.clear()  # what the turn's cleanup does
        assert per_type_graveyard_casts(game.state, 0, card, second) == ["Creature"]


class TestBesideAnEdgar:
    def test_two_lines_one_per_permission(self, builder):
        game = position(builder, graveyard=[RELIC], extra=[EDGAR])
        lines = casts(game, buried(game, RELIC)[0])
        assert sorted((a.graveyard_type or "", a.label) for a in lines) == [
            ("", "Cast Test Gravetide Relic"),
            ("Artifact", "Cast Test Gravetide Relic (as artifact)"),
        ]

    def test_the_plain_line_spends_edgars_use_and_not_muldrothas(self, builder):
        game = position(builder, graveyard=[RELIC, RELIC], extra=[EDGAR])
        first, second = buried(game, RELIC)
        cast(game, first, None)
        edgar = only_oid(game, EDGAR, 0)
        assert game.state.turn_ledger.activations(edgar, GRAVEYARD_CAST_SLOT) == 1
        assert spent(game, "Artifact") == 0
        assert [a.graveyard_type for a in casts(game, second)] == ["Artifact"]

    def test_the_typed_line_spends_muldrothas_use_and_not_edgars(self, builder):
        game = position(builder, graveyard=[RELIC, RELIC], extra=[EDGAR])
        first, second = buried(game, RELIC)
        cast(game, first, "Artifact")
        edgar = only_oid(game, EDGAR, 0)
        assert game.state.turn_ledger.activations(edgar, GRAVEYARD_CAST_SLOT) == 0
        assert [a.graveyard_type for a in casts(game, second)] == [None]


def _static(effect="cast_from_graveyard", **fields):
    ability = {
        "kind": "static",
        "text": "x",
        "effect": effect,
        "affects_player": "you",
        "per_permanent_type": True,
        **fields,
    }
    if effect == "cast_from_graveyard":
        ability.setdefault("affects_spells", {"any_types": ["Creature", "Artifact"]})
    return {
        "id": "t_bad_gravetide",
        "name": "Bad Gravetide",
        "oracle_text": "",
        "mana_cost": "{4}{G}",
        "types": ["Enchantment"],
        "abilities": [ability],
    }


class TestTheLoader:
    def test_it_needs_no_max_per_turn(self):
        compiled = compile_card(CardModel.model_validate(_static()))
        assert compiled.abilities[0].static["per_permanent_type"] is True

    def test_the_land_half_is_accepted(self):
        compiled = compile_card(CardModel.model_validate(_static("play_lands_from_graveyard")))
        assert compiled.abilities[0].static["per_permanent_type"] is True

    @pytest.mark.parametrize(
        "rider",
        [
            {"static_max_per_turn": 2},
            {"grants_flashback": True},
            {"pay_life_instead": True},
            {"grants_retrace": True},
            {"escape": {"exile_from_graveyard": 3}},
        ],
    )
    def test_a_second_meter_or_price_is_refused(self, rider):
        with pytest.raises(DslError, match="per_permanent_type"):
            compile_card(CardModel.model_validate(_static(**rider)))

    def test_on_another_static_it_is_refused(self):
        card = _static("cast_from_library_top", affects_spells={"types": ["Creature"]})
        with pytest.raises(DslError, match="per_permanent_type"):
            compile_card(CardModel.model_validate(card))

    def test_on_a_cards_own_permission_it_is_refused(self):
        card = _static()
        del card["abilities"][0]["affects_spells"]
        card["abilities"][0]["active_zones"] = ["graveyard"]
        with pytest.raises(DslError, match="per_permanent_type"):
            compile_card(CardModel.model_validate(card))
