"""A damage source's quality, read in whatever zone the source deals from.

    "Convoke
     As this enchantment enters, choose a creature type.
     Double all damage that sources you control of the chosen type would deal."
                                            -- Collective Inferno

109.5 makes a **source** of damage anything that deals it -- the instant on
the stack as readily as the creature on the battlefield -- while 109.2 makes
"a Goblin" or "a creature" with no "card", "spell" or "source" a permanent. A
`replace_damage` `damage_source` naming only ``controller`` already took the
first reading; one naming a quality (a type, a colour) took the second, and
read the printed face besides. So Collective Inferno, written with the only
filter there was, doubled neither the Kindred instant of the chosen type
burning from the stack nor the creature Arcane Adaptation (or Maskwood Nexus,
or "it becomes a Dragon") had made that type -- exactly the sources a tribal
deck plays it for, on a card that loaded and looked right.

``any_zone: true`` is the printed word "source" beside a quality. The quality
is read off the dealer's **current** characteristics: `chars` for a permanent
(changeling and every type grant included), `off_battlefield_face` for a
spell (its changeling CDA, 604.3, and the off-battlefield type grants). The
filter without it stays a permanent's, now read after every layer.

Collective Inferno is the witness; Calamity Bearer ("a Giant source"),
Torbran ("a red source") and Mechanized Warfare are the same word, and Valley
Flamecaller's "a Lizard ... you control" the near miss that must stay a
permanent. `t_dsct_*` are in
`tests/data/damage_source_creature_type.cards.json`.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.enums import ActionKind, Step
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.primitives import damage_permanent, damage_player
from commanderblitz.engine.structs import TargetRef
from tests.conftest import only_oid, pass_until

INFERNO = "t_dsct_inferno"
GOBLIN = "t_dsct_goblin"  # Creature -- Goblin 2/2
GOBLIN_BOLT = "t_dsct_goblin_bolt"  # Kindred Instant -- Goblin, 3 to a player
CHANGELING_BOLT = "t_dsct_changeling_bolt"  # Kindred changeling instant, 2 to a player
FLAMECALLER = "t_dsct_flamecaller"  # "a Goblin you control": a permanent, +1
TORBRAN = "t_dsct_torbran"  # "a red source you control", +2 to opponents
SCORCH = "t_rd_scorch"  # a plain red instant, 3 to a player
CHANGELING = "t_cez_changeling"  # Shapeshifter 1/1, changeling narrowed to Elemental, Elf
ADAPTATION = "arcane_adaptation"  # creatures you control are the chosen type
BEARS = "grizzly_bears"
OGRE = "t_rd_ogre"  # 3/9, survives a doubled hit


def choose(game, card_id: str, creature_type: str | None, *, seat: int = 0) -> None:
    """Name ``creature_type`` for ``seat``'s ``card_id``, as its enters line would."""
    oid = next(
        o.oid
        for o in game.state.objects.values()
        if o.def_id == card_id and o.controller == seat and o.on_battlefield
    )
    game.state.objects[oid].chosen_type = creature_type
    game.state.bump_chars()


def position(builder, *, mine=(), theirs=(), hand=(), their_hand=(), chosen="Goblin"):
    """Player 0's Inferno, having named ``chosen``, beside ``mine``. Returns the game."""
    game = (
        builder(players=2)
        .battlefield(0, [INFERNO, "mountain", *mine])
        .battlefield(1, ["mountain", *theirs])
        .hand(0, list(hand))
        .hand(1, list(their_hand))
        .step(Step.PRECOMBAT_MAIN)
        .build()
    )
    choose(game, INFERNO, chosen)
    return game


def cast_at(game, card_id: str, pid: int, *, caster: int = 0) -> None:
    """``caster`` casts ``card_id`` at seat ``pid`` and it resolves.

    The dealer is then the resolving **spell**, on the stack -- the case a
    permanent's reading cannot see.
    """
    if caster != 0:
        pass_until(game, lambda g: g.pending() is not None and g.pending().player == caster)
    for action in game.legal_actions():
        if action.kind is not ActionKind.CAST or action.source is None:
            continue
        obj = game.state.objects.get(action.source)
        if obj is None or obj.def_id != card_id:
            continue
        if TargetRef.player(pid) in action.targets:
            game.apply(action)
            pass_until(game, lambda g: not g.state.stack)
            return
    raise AssertionError(f"no cast of {card_id} at player {pid}")


def hit(game, dealer: str, *, seat: int = 0) -> int:
    """The damage ``seat``'s ``dealer`` permanent deals for 2 to player 1."""
    oid = next(
        o.oid
        for o in game.state.objects.values()
        if o.def_id == dealer and o.controller == seat and o.on_battlefield
    )
    life = game.state.players[1].life
    damage_player(game.state, 1, 2, oid, is_combat=True)
    return life - game.state.players[1].life


class TestAPermanentOfTheChosenType:
    def test_a_creature_of_the_chosen_type_deals_double(self, builder):
        game = position(builder, mine=[GOBLIN])
        assert hit(game, GOBLIN) == 4

    def test_a_creature_of_another_type_does_not(self, builder):
        game = position(builder, mine=[BEARS])
        assert hit(game, BEARS) == 2

    def test_and_the_doubled_hit_on_a_creature_is_marked(self, builder):
        game = position(builder, mine=[GOBLIN], theirs=[OGRE])
        ogre = only_oid(game, OGRE)
        dealt = damage_permanent(game.state, ogre, 2, only_oid(game, GOBLIN), is_combat=True)
        assert dealt == 4
        assert game.state.objects[ogre].damage == 4

    def test_a_changeling_is_the_chosen_type(self, builder):
        """Its every-type CDA is a layer-4 static the printed face never shows."""
        game = position(builder, mine=[CHANGELING], chosen="Elf")
        assert hit(game, CHANGELING) == 4

    def test_a_creature_granted_the_type_is_the_chosen_type(self, builder):
        """Arcane Adaptation makes the Bears Goblins; the printed line says Bear."""
        game = position(builder, mine=[ADAPTATION, BEARS])
        choose(game, ADAPTATION, "Goblin")
        assert hit(game, BEARS) == 4

    def test_and_stops_being_it_when_the_grant_does(self, builder):
        game = position(builder, mine=[ADAPTATION, BEARS])
        choose(game, ADAPTATION, "Goblin")
        choose(game, ADAPTATION, "Elf")
        assert hit(game, BEARS) == 2


class TestASpellOfTheChosenType:
    def test_a_kindred_instant_of_the_type_doubles_from_the_stack(self, builder):
        game = position(builder, hand=[GOBLIN_BOLT])
        life = game.state.players[1].life
        cast_at(game, GOBLIN_BOLT, 1)
        assert game.state.players[1].life == life - 6

    def test_a_changeling_instant_is_every_type_on_the_stack(self, builder):
        """604.3: the CDA works on the stack, so a Kindred changeling counts."""
        game = position(builder, hand=[CHANGELING_BOLT], chosen="Elf")
        life = game.state.players[1].life
        cast_at(game, CHANGELING_BOLT, 1)
        assert game.state.players[1].life == life - 4

    def test_a_spell_of_no_creature_type_does_not(self, builder):
        game = position(builder, hand=[SCORCH])
        life = game.state.players[1].life
        cast_at(game, SCORCH, 1)
        assert game.state.players[1].life == life - 3

    def test_an_opponents_spell_of_the_type_does_not(self, builder):
        """"Sources **you control**": a spell's controller is its caster."""
        game = position(builder, their_hand=[GOBLIN_BOLT])
        life = game.state.players[0].life
        cast_at(game, GOBLIN_BOLT, 0, caster=1)
        assert game.state.players[0].life == life - 3

    def test_an_opponents_creature_of_the_type_does_not(self, builder):
        game = position(builder, theirs=[GOBLIN])
        oid = next(o.oid for o in game.state.objects.values() if o.def_id == GOBLIN)
        life = game.state.players[0].life
        damage_player(game.state, 0, 2, oid, is_combat=True)
        assert game.state.players[0].life == life - 2


class TestBeforeATypeIsChosen:
    def test_nothing_is_doubled(self, builder):
        """No chosen type matches nothing, not everything."""
        game = position(builder, mine=[GOBLIN], hand=[GOBLIN_BOLT], chosen=None)
        assert hit(game, GOBLIN) == 2
        life = game.state.players[1].life
        cast_at(game, GOBLIN_BOLT, 1)
        assert game.state.players[1].life == life - 3


class TestAPermanentIsNotASource:
    """"If a Goblin you control would deal damage" (Valley Flamecaller's
    shape) names a permanent, 109.2: without ``any_zone`` a spell is never
    one, however Goblin its type line."""

    def test_the_goblin_creature_gets_the_addend(self, builder):
        game = position(builder, mine=[FLAMECALLER, GOBLIN], chosen=None)
        assert hit(game, GOBLIN) == 3

    def test_a_permanent_granted_the_type_does_too(self, builder):
        """Read after every layer, so a granted Goblin is one."""
        game = position(builder, mine=[FLAMECALLER, ADAPTATION, BEARS], chosen=None)
        choose(game, ADAPTATION, "Goblin")
        assert hit(game, BEARS) == 3

    def test_the_kindred_goblin_spell_does_not(self, builder):
        game = position(builder, mine=[FLAMECALLER], hand=[GOBLIN_BOLT], chosen=None)
        life = game.state.players[1].life
        cast_at(game, GOBLIN_BOLT, 1)
        assert game.state.players[1].life == life - 3


class TestAColourIsAQualityToo:
    """"A **red** source you control" (Torbran, Thane of Red Fell): the same
    word with a colour, so the plain red instant gets the +2 from the stack."""

    def test_a_red_spell(self, builder):
        game = position(builder, mine=[TORBRAN], hand=[SCORCH], chosen=None)
        life = game.state.players[1].life
        cast_at(game, SCORCH, 1)
        assert game.state.players[1].life == life - 5

    def test_a_red_creature(self, builder):
        game = position(builder, mine=[TORBRAN, GOBLIN], chosen=None)
        assert hit(game, GOBLIN) == 4

    def test_a_green_creature_does_not(self, builder):
        game = position(builder, mine=[TORBRAN, BEARS], chosen=None)
        assert hit(game, BEARS) == 2


class TestTheLoaderPlacesIt:
    TEXT = "Double all damage that sources you control of the chosen type would deal."

    def _card(self, damage_source):
        return CardModel.model_validate(
            {
                "id": "x",
                "name": "X",
                "oracle_text": self.TEXT,
                "mana_cost": "{R}",
                "types": ["Enchantment"],
                "abilities": [
                    {
                        "kind": "static",
                        "text": self.TEXT,
                        "effect": "replace_damage",
                        "damage_multiplier": 2,
                        "damage_source": damage_source,
                    }
                ],
            }
        )

    def test_a_source_quality_loads(self):
        compile_card(
            self._card(
                {"any_zone": True, "controller": "you", "subtypes": [{"chosen_type_of": "self"}]}
            )
        )

    def test_the_key_reaches_the_compiled_static(self):
        card = compile_card(self._card({"any_zone": True, "colors": ["R"]}))
        assert card.abilities[0].static["damage_source"]["any_zone"] is True

    def test_only_true(self):
        with pytest.raises(DslError, match="only true"):
            compile_card(self._card({"any_zone": False, "subtypes": ["Goblin"]}))

    @pytest.mark.parametrize("key", [{"tapped": True}, {"attached": True}])
    def test_a_permanent_only_key_is_refused_beside_it(self, key):
        """A spell is never tapped or attached; the filter would answer off a
        state the source cannot have."""
        with pytest.raises(DslError, match="describe only a permanent"):
            compile_card(self._card({"any_zone": True, "subtypes": ["Goblin"], **key}))
