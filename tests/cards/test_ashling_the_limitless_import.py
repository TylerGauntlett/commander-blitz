"""The Ashling, the Limitless Elemental deck, every card engine-native.

A five-colour Elemental list ("Burnt Offerings") built around Ashling, the
Limitless, imported through the same `importer.import_deck` a pasted link goes
through, with **every one of its 90 distinct cards resolving `native`**.

It started at 75 of 90. The rest took a catalog refresh, the reveal-land
reading (Primal Beyond had shipped entering tapped whatever was revealed),
and engine capabilities: granted evoke, divided damage from a trigger, a
foretold condition, a chosen-type behold cost, per-permanent-type graveyard
casting, mana that can't pay generic costs, mana spent of one colour, the
companion line, the transforms trigger, last-known copiable values and
changeling in every zone. This file stops any of that quietly rotting: a card
dropping out of the pool turns a `native` into a `partial` here.

A list rather than a `data/decks/*.deck.json`, for `test_lucy_maclean_import`'s
reason: the deliverable is card-level support reached through the importer.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.images import load_index
from commanderblitz.cards.importer import import_deck
from commanderblitz.cards.moxfield import ParsedDeck
from commanderblitz.cards.registry import default_registry

COMMANDER = "Ashling, the Limitless"

#: Names exactly as printed, since `importer` reconciles against the catalog by
#: name and a typo here would be indistinguishable from a missing card.
DECK: tuple[tuple[str, int], ...] = (
    ("Abundant Countryside", 1),
    ("Abundant Growth", 1),
    ("Arcane Signet", 1),
    ("Ashling, Rekindled // Ashling, Rimebound", 1),
    ("Avenger of Zendikar", 1),
    ("Bala Ged Recovery // Bala Ged Sanctuary", 1),
    ("Baxter Building", 1),
    ("Belonging", 1),
    ("Blasphemous Act", 1),
    ("Blood Crypt", 1),
    ("Cavalier of Thorns", 1),
    ("Celestial Reunion", 1),
    ("Chromatic Lantern", 1),
    ("Collective Inferno", 1),
    ("Command Tower", 1),
    ("Descendants' Fury", 1),
    ("Exotic Orchard", 1),
    ("Faeburrow Elder", 1),
    ("Fell the Profane // Fell Mire", 1),
    ("Fellwar Stone", 1),
    ("Flamebraider", 1),
    ("Flamekin Village", 1),
    ("Forest", 7),
    ("Foundation Breaker", 1),
    ("Frontier Bivouac", 1),
    ("Fury", 1),
    ("Gardenize", 1),
    ("Garruk's Uprising", 1),
    ("Godless Shrine", 1),
    ("Graveshifter", 1),
    ("Greenwarden of Murasa", 1),
    ("Hallowed Fountain", 1),
    ("Haunting Voyage", 1),
    ("Horde of Notions", 1),
    ("Impulsivity", 1),
    ("Incandescent Soulstoke", 1),
    ("Ingot Chewer", 1),
    ("Island", 2),
    ("Jegantha, the Wellspring", 1),
    ("Jenova, Ancient Calamity", 1),
    ("Jubilation", 1),
    ("Jungle Shrine", 1),
    ("Lamentation", 1),
    ("Maelstrom Wanderer", 1),
    ("Malakir Rebirth // Malakir Mire", 1),
    ("Mass of Mysteries", 1),
    ("Mountain", 2),
    ("Muldrotha, the Gravetide", 1),
    ("Mulldrifter", 1),
    ("Mystic Monastery", 1),
    ("Omnath, Locus of Rage", 1),
    ("Omnath, Locus of the Roil", 1),
    ("Omni-Changeling", 1),
    ("Opulent Palace", 1),
    ("Path of Ancestry", 1),
    ("Path to Exile", 1),
    ("Plains", 2),
    ("Primal Beyond", 1),
    ("Reality Shift", 1),
    ("Realmwalker", 1),
    ("Replicator", 1),
    ("Return of the Wildspeaker", 1),
    ("Risen Reef", 1),
    ("Sandsteppe Citadel", 1),
    ("Savage Lands", 1),
    ("Secluded Courtyard", 1),
    ("Selvala, Heart of the Wilds", 1),
    ("Shimmercreep", 1),
    ("Shinestriker", 1),
    ("Shriekmaw", 1),
    ("Slithermuse", 1),
    ("Smokebraider", 1),
    ("Sodden Verdure", 1),
    ("Sol Ring", 1),
    ("Springleaf Parade", 1),
    ("Stormcarved Coast", 1),
    ("Subterfuge", 1),
    ("Sundown Pass", 1),
    ("Swamp", 2),
    ("Swords to Plowshares", 1),
    ("Time Wipe", 1),
    ("Timeless Lotus", 1),
    ("Titan of Industry", 1),
    ("Twinflame Travelers", 1),
    ("Unclaimed Territory", 1),
    ("Vernal Sovereign", 1),
    ("Watery Grave", 1),
    ("Wistfulness", 1),
    ("Yarok, the Desecrated", 1),
)

pytestmark = pytest.mark.skipif(
    load_index() is None, reason="no card catalog; run scripts/build_card_index.py"
)


@pytest.fixture(scope="module")
def report():
    """The import, as a dry run -- it writes nothing to `data/generated/`."""
    deck = ParsedDeck(
        public_id="ashlinglimitless",
        name=COMMANDER,
        format="commander",
        commanders=(COMMANDER,),
        cards=DECK,
    )
    return import_deck(deck, default_registry().registry, load_index(), dry_run=True)


class TestEveryCardIsNative:
    def test_the_list_is_a_hundred_cards(self, report):
        """Asserted first: a dropped name would lower the count while every
        other assertion here still passed."""
        assert report.total == 100
        assert len(report.cards) == 90

    def test_nothing_is_a_proxy(self, report):
        not_native = sorted(c.name for c in report.cards if c.origin != "native")
        assert not_native == []

    def test_nothing_was_simplified(self, report):
        assert report.simplified == 0
        assert report.playable == 100

    def test_no_card_carries_a_note(self, report):
        noted = {c.name: c.notes for c in report.cards if c.notes}
        assert noted == {}


class TestTheManaBaseIsReal:
    def test_every_land_makes_mana_or_does_something(self, report):
        assert report.lands == 37
        assert report.lands_inert == 0
