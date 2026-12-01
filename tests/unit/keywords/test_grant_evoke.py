"""`grant_evoke` -- evoke at a fixed price handed to a class of spells by another permanent.

    Elemental permanent spells you cast from your hand gain evoke {4} as you
    cast them. (You may cast them for {4}. If you do, they're sacrificed when
    they enter.)

Witness: Ashling, the Limitless.

Rule 702.74a makes evoke an alternative cost with one rider: "When this
permanent enters, if its evoke cost was paid, its controller sacrifices it." A
printed evoke is the card's `evoke` slot, and the card writes that sacrifice
itself on an `{"evoked": true}` enters trigger (Mulldrifter). A granted one
cannot: the Elemental prints no sentence to hang a trigger on, so the
sacrifice is the rule's and the engine owes it (`EVOKE_SACRIFICE`), the way it
owes warp's exile and a granted blitz's riders.

What would be wrong without each claim below:

* **The price is the grant's**, offered beside the printed line and charged as
  offered. A version that re-priced the printed line would take the full-price
  cast away.
* **The permanent is sacrificed as it enters**, and its own enters trigger still
  fires -- the whole reason to evoke a creature. A sacrifice scheduled for the
  end step would let it attack; none at all is a six-drop for four.
* **The spell is evoked**: anything that reads `evoked` cannot tell a granted
  evoke from a printed one, so a printed evoke card cast for the granted price
  sacrifices itself once, by its own trigger.
* **A dash card is not dashed by it.** The evoke slot also holds dash, and a
  dash card cast for a granted evoke is sacrificed rather than returned.
* **The scope is the printed filter and the hand**: Elemental permanent spells
  their controller casts from hand. The near miss is `grant_warp`, which exiles
  at the end step instead of sacrificing on arrival.
* **The sacrifice belongs to that arrival.** The same card put onto the
  battlefield later is a new object (400.7) and stays.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.schema import AbilityModel, CardModel
from commanderblitz.engine.enums import ActionKind, Zone
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.zones import destroy, move_object
from tests.conftest import settle

GRANTER = "t_evoke_granter"  # Ashling's first line on a free body
WARRIOR_GRANTER = "t_evoke_warrior_granter"  # evoke {1} to Warriors
TITAN = "t_evoke_titan"  # {5}{G} Elemental, "When this enters, draw a card."
BEAR = "t_evoke_bear"  # {1}{G}, not an Elemental
MULLDRIFTER = "mulldrifter"  # {4}{U} Elemental, prints Evoke {2}{U}
FLAMERUSH = "flamerush_rider"  # {4}{R} Warrior, prints Dash {2}{R}{R}


def board(builder, *, hand, granter=GRANTER, granter_seat=0, lands=None):
    """Player 0 on eight lands of three colours, with the granter out.

    The Forest in hand keeps a play on offer, so the main phase does not
    auto-advance before a test looks at it.
    """
    lands = lands or ["forest"] * 4 + ["island"] * 2 + ["mountain"] * 2
    b = (
        builder(players=2)
        .hand(0, [*hand, "forest"])
        .battlefield(0, list(lands))
        .hand(1, ["forest"])
        .library(0, ["forest"] * 30)
        .library(1, ["forest"] * 30)
    )
    if granter is not None:
        b = b.battlefield(granter_seat, [granter])
    return b.build()


def casts(game, card_id, pid=0):
    oid = next(o for o in game.state.players[pid].hand if game.state.objects[o].def_id == card_id)
    return [a for a in game.legal_actions() if a.kind is ActionKind.CAST and a.source == oid]


def evoke_line(game, card_id):
    return next(a for a in casts(game, card_id) if a.granted_evoke is not None)


def printed_line(game, card_id):
    return next(
        a for a in casts(game, card_id) if a.granted_evoke is None and not a.evoked
    )


def cast(game, action):
    game.apply(action)
    settle(game)


def on_battlefield(game, card_id, pid=0):
    return any(o.def_id == card_id for o in game.state.battlefield_objects(pid))


def zone_ids(game, zone, pid=0):
    return [game.state.objects[o].def_id for o in game.state.players[pid].zone_list(zone)]


def tapped_lands(game, pid=0):
    return sum(
        1 for o in game.state.battlefield_objects(pid) if o.tapped and game.state.card_of(o).is_land
    )


class TestTheGrantedLine:
    """An alternative cost at the grant's price, offered beside the printed line."""

    def test_both_lines_are_offered(self, builder):
        game = board(builder, hand=[TITAN])
        assert sorted(a.granted_evoke or "" for a in casts(game, TITAN)) == ["", "{4}"]

    def test_the_evoke_line_charges_the_granted_price(self, builder):
        game = board(builder, hand=[TITAN])
        game.apply(evoke_line(game, TITAN))
        assert tapped_lands(game) == 4

    def test_the_two_lines_are_different_actions(self, builder):
        game = board(builder, hand=[TITAN])
        assert evoke_line(game, TITAN).key() != printed_line(game, TITAN).key()

    def test_the_label_names_the_price(self, builder):
        game = board(builder, hand=[TITAN])
        assert "(evoke {4})" in evoke_line(game, TITAN).base_label

    def test_four_lands_cast_it_evoked_and_no_other_way(self, builder):
        game = board(builder, hand=[TITAN], lands=["forest"] * 4)
        assert [a.granted_evoke for a in casts(game, TITAN)] == ["{4}"]

    def test_three_lands_cast_it_no_way(self, builder):
        game = board(builder, hand=[TITAN], lands=["forest"] * 3)
        assert casts(game, TITAN) == []


class TestTheSacrifice:
    """It enters, its own enters trigger fires, and it is sacrificed."""

    def test_it_is_sacrificed_as_it_enters(self, builder):
        game = board(builder, hand=[TITAN])
        cast(game, evoke_line(game, TITAN))
        assert not on_battlefield(game, TITAN)
        assert zone_ids(game, Zone.GRAVEYARD) == [TITAN]

    def test_its_enters_trigger_still_fires(self, builder):
        game = board(builder, hand=[TITAN])
        hand = len(game.state.players[0].hand)
        cast(game, evoke_line(game, TITAN))
        # The Titan left the hand, and its enters trigger drew one back.
        assert len(game.state.players[0].hand) == hand

    def test_the_spell_is_evoked(self, builder):
        # What `{"evoked": true}` reads, so a granted evoke answers it.
        game = board(builder, hand=[TITAN])
        line = evoke_line(game, TITAN)
        cast(game, line)
        assert game.state.objects[line.source].cast_evoked is True

    def test_the_printed_cast_stays(self, builder):
        game = board(builder, hand=[TITAN], lands=["forest"] * 6)
        cast(game, printed_line(game, TITAN))
        assert on_battlefield(game, TITAN)

    def test_the_sacrifice_outlives_the_granter(self, builder):
        # The grant decides the cast; the rider is the evoked spell's.
        game = board(builder, hand=[TITAN])
        game.apply(evoke_line(game, TITAN))
        granter = next(o.oid for o in game.state.battlefield_objects(0) if o.def_id == GRANTER)
        destroy(game.state, granter)
        settle(game)
        assert not on_battlefield(game, TITAN)

    def test_a_later_arrival_is_not_sacrificed(self, builder):
        # 400.7: the card returned from the graveyard is a new object that was
        # never cast, so the evoked cast's sacrifice is not its.
        game = board(builder, hand=[TITAN])
        cast(game, evoke_line(game, TITAN))
        oid = game.state.players[0].graveyard[0]
        move_object(game.state, oid, Zone.BATTLEFIELD, cause="effect")
        settle(game)
        assert on_battlefield(game, TITAN)


class TestAPrintedEvokeBesideAGrantedOne:
    """Mulldrifter: two evoke lines because the prices differ, one sacrifice each."""

    def test_three_lines(self, builder):
        game = board(builder, hand=[MULLDRIFTER])
        lines = casts(game, MULLDRIFTER)
        assert sorted((a.evoked, a.granted_evoke or "") for a in lines) == [
            (False, ""),
            (False, "{4}"),
            (True, ""),
        ]
        assert len({a.base_label for a in lines}) == 3

    def test_the_granted_line_is_evoked_and_sacrificed_once(self, builder):
        game = board(builder, hand=[MULLDRIFTER])
        hand = len(game.state.players[0].hand)
        game.apply(evoke_line(game, MULLDRIFTER))
        assert tapped_lands(game) == 4
        settle(game)
        assert not on_battlefield(game, MULLDRIFTER)
        assert zone_ids(game, Zone.GRAVEYARD) == [MULLDRIFTER]
        # Its own "draw two cards" ran, net of Mulldrifter leaving the hand.
        assert len(game.state.players[0].hand) == hand + 1
        # Its own evoked trigger did the sacrificing: the rule owes none.
        obj = game.state.objects[game.state.players[0].graveyard[0]]
        assert not obj.cast_evoke_sacrifice


class TestADashCardIsNotDashed:
    """The evoke slot also holds dash; a granted evoke must not read as it."""

    def test_it_is_sacrificed_not_returned(self, builder):
        game = board(builder, hand=[FLAMERUSH], granter=WARRIOR_GRANTER)
        line = evoke_line(game, FLAMERUSH)
        cast(game, line)
        assert game.state.objects[line.source].cast_evoked is False
        assert not on_battlefield(game, FLAMERUSH)
        assert zone_ids(game, Zone.GRAVEYARD) == [FLAMERUSH]
        assert not game.state.delayed_triggers


class TestTheGrantsScope:
    def test_a_non_elemental_has_no_evoke(self, builder):
        game = board(builder, hand=[BEAR])
        assert [a.granted_evoke for a in casts(game, BEAR)] == [None]

    def test_without_the_granter_nothing_has_evoke(self, builder):
        game = board(builder, hand=[TITAN], granter=None)
        assert all(a.granted_evoke is None for a in casts(game, TITAN))

    def test_an_opponents_granter_grants_you_nothing(self, builder):
        game = board(builder, hand=[TITAN], granter_seat=1)
        assert all(a.granted_evoke is None for a in casts(game, TITAN))

    def test_the_command_zone_is_not_the_hand(self, builder):
        game = (
            builder(players=2)
            .commander(0, [TITAN])
            .hand(0, ["forest"])
            .battlefield(0, ["forest"] * 8 + [GRANTER])
            .library(0, ["forest"] * 30)
            .library(1, ["forest"] * 30)
            .build()
        )
        lines = [
            a for a in game.legal_actions()
            if a.kind is ActionKind.CAST and game.state.objects[a.source].def_id == TITAN
        ]
        assert lines and all(a.granted_evoke is None for a in lines)


class TestTheLoaderRefusesTheSilentFailures:
    """Each of these would load clean and grant evoke the card does not print."""

    def _card(self, **grant):
        base = dict(
            kind="static",
            text="x",
            effect="grant_evoke",
            affects_player="you",
            affects_spells={"controller": "you", "subtypes": ["Elemental"]},
            evoke_cost="{4}",
        )
        base.update(grant)
        return CardModel(
            id="t_bad", name="Bad", mana_cost="{3}", types=["Creature"],
            power=1, toughness=1, abilities=[AbilityModel(**base)],
        )

    def test_the_well_formed_grant_loads(self):
        compile_card(self._card())

    def test_a_grant_with_no_filter_is_refused(self):
        with pytest.raises(DslError, match="affects_spells"):
            compile_card(self._card(affects_spells=None))

    def test_a_grant_with_no_price_is_refused(self):
        with pytest.raises(DslError, match="evoke_cost"):
            compile_card(self._card(evoke_cost=None))

    def test_an_x_price_is_refused(self):
        with pytest.raises(DslError, match="X"):
            compile_card(self._card(evoke_cost="{X}"))

    def test_a_filter_that_reads_board_state_is_refused(self):
        with pytest.raises(DslError, match="tapped"):
            compile_card(self._card(affects_spells={"subtypes": ["Elemental"], "tapped": True}))
