"""Changeling -- a characteristic-defining ability, so it works in every zone.

    Changeling (This object is every creature type.)

702.73a makes changeling a characteristic-defining ability, and 604.3 has a
CDA function **everywhere**, not only on the battlefield; 613.3 applies it
first in layer 4. The DSL writes it as an unconditional `add_subtype` static
whose `affects` is the card alone, which the layer pipeline applies to
permanents only -- so without `CardDef.cda_subtypes` a changeling card in a
hand, a library, a graveyard or on the stack keeps its printed Shapeshifter
line and nothing else. The cards that broke are the ones a tribal deck plays
it for: Flamekin Village's "reveal an Elemental card from your hand", a
search for "an Elemental card", Celestial Reunion's behold, "Elemental spells
you cast cost {1} less", Ashling, the Limitless's evoke grant to Elemental
spells reaching Omni-Changeling, and a Kindred changeling instant (Crib Swap)
cast as an Elemental spell. And on the battlefield, because a static's filter
reads the printed face (ADR 0001), an Elemental lord passed a changeling by.

The witnesses are Omni-Changeling and Crib Swap; `t_cez_*` in
`tests/data/changeling_in_every_zone.cards.json` are changelings narrowed to
Elemental and Elf, so a test can tell the CDA from a printed type.
"""

from __future__ import annotations

import pytest

from commanderblitz.engine.characteristics import chars, creature_types_of
from commanderblitz.engine.costs import spell_purpose
from commanderblitz.engine.effects.behold import reveal_pool
from commanderblitz.engine.effects.context import EffectContext
from commanderblitz.engine.effects.selectors import matches
from commanderblitz.engine.enums import ActionKind, Zone
from commanderblitz.engine.player_statics import spell_cost_reduction
from commanderblitz.engine.zones import move_object
from tests.conftest import action_for_card, only_oid, pt, settle

CHANGELING = "t_cez_changeling"
KINDRED = "t_cez_kindred"
PATRON = "t_cez_patron"
LORD = "t_cez_lord"
WATCHER = "t_cez_elf_watcher"
BEARS = "grizzly_bears"


def card(game, card_id: str) -> int:
    """The one object of ``card_id`` player 0 owns, in whatever zone it is."""
    [oid] = [o.oid for o in game.state.objects.values() if o.def_id == card_id and o.owner == 0]
    return oid


def position(builder, zone: str, cards=(CHANGELING, KINDRED, BEARS), battlefield=()):
    """Player 0 holding ``cards`` in ``zone``. Returns ``(game, oid_of)``."""
    b = builder(players=2).battlefield(0, ["forest", "forest", *battlefield])
    game = getattr(b, zone)(0, list(cards)).build()
    return game, lambda card_id: card(game, card_id)


def is_elemental(game, oid: int, zone: str) -> bool:
    """Would a selector searching ``zone`` for an Elemental card find ``oid``?"""
    ctx = EffectContext(state=game.state, controller=0)
    return matches(ctx, oid, {"zone": zone, "subtypes": ["Elemental"]})


class TestOffTheBattlefield:
    @pytest.mark.parametrize("zone", ["hand", "library", "graveyard"])
    def test_a_changeling_card_is_every_type(self, builder, zone):
        game, oid_of = position(builder, zone)

        for card_id in (CHANGELING, KINDRED):
            oid = oid_of(card_id)
            assert {"Elemental", "Elf", "Shapeshifter"} <= chars(game.state, oid).subtypes
            assert "Elemental" in creature_types_of(game.state, oid)
            assert is_elemental(game, oid, zone)

    @pytest.mark.parametrize("zone", ["hand", "library", "graveyard"])
    def test_a_card_without_the_cda_is_not(self, builder, zone):
        game, oid_of = position(builder, zone)

        assert not is_elemental(game, oid_of(BEARS), zone)

    def test_in_exile(self, builder):
        game, oid_of = position(builder, "graveyard")
        move_object(game.state, oid_of(CHANGELING), Zone.EXILE)

        assert is_elemental(game, oid_of(CHANGELING), "exile")

    def test_revealed_from_hand_as_an_elemental(self, builder):
        """Flamekin Village's cost: "reveal an Elemental card from your hand"."""
        game, oid_of = position(builder, "hand")

        pool = reveal_pool(game.state, 0, {"subtypes": ["Elemental"]}, None)

        assert sorted(pool) == sorted([oid_of(CHANGELING), oid_of(KINDRED)])


class TestOnTheStack:
    @pytest.mark.parametrize("card_id", [CHANGELING, KINDRED])
    def test_an_elemental_spell_costs_less(self, builder, card_id):
        """{1}{G} less {1}: priced as an Elemental spell, creature or Kindred."""
        game, _ = position(builder, "hand", battlefield=[PATRON])

        assert spell_cost_reduction(game.state, 0, game.state.registry.get(card_id)) == 1
        assert spell_cost_reduction(game.state, 0, game.state.registry.get(BEARS)) == 0

    @pytest.mark.parametrize("card_id", [CHANGELING, KINDRED])
    def test_casting_it_is_casting_an_elemental_spell(self, builder, card_id):
        game, oid_of = position(builder, "hand", battlefield=[PATRON])
        life = game.state.players[0].life

        game.apply(action_for_card(game, ActionKind.CAST, card_id))
        assert "Elemental" in chars(game.state, oid_of(card_id)).subtypes
        settle(game)

        gained = 1 + (2 if card_id == KINDRED else 0)
        assert game.state.players[0].life == life + gained

    def test_restricted_mana_sees_the_type(self, registry):
        """Cavern of Souls' "…a creature spell of the chosen type"."""
        names = spell_purpose(registry.get(CHANGELING)).names

        assert "elemental" in names
        assert "elemental" not in spell_purpose(registry.get(BEARS)).names


class TestOnTheBattlefield:
    def test_an_elemental_lord_pumps_it(self, builder):
        """613.3: the CDA is applied first, so another static's filter sees it."""
        game = builder(players=2).battlefield(0, [LORD, CHANGELING, BEARS]).build()

        assert pt(game, only_oid(game, CHANGELING, 0)) == (2, 2)
        assert pt(game, only_oid(game, BEARS, 0)) == (2, 2)

    def test_it_enters_as_an_elf(self, builder):
        game, _ = position(builder, "hand", cards=[CHANGELING], battlefield=[WATCHER])
        life = game.state.players[0].life

        game.apply(action_for_card(game, ActionKind.CAST, CHANGELING))
        settle(game)

        assert game.state.objects[card(game, CHANGELING)].zone is Zone.BATTLEFIELD
        assert game.state.players[0].life == life + 1

    def test_a_plain_creature_entering_is_not_an_elf(self, builder):
        game = (
            builder(players=2)
            .battlefield(0, ["forest", "forest", WATCHER])
            .hand(0, [BEARS])
            .build()
        )
        life = game.state.players[0].life

        game.apply(action_for_card(game, ActionKind.CAST, BEARS))
        settle(game)

        assert game.state.players[0].life == life
