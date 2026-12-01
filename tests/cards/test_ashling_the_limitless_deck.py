"""The Ashling, the Limitless deck, card by card, doing what it prints.

`test_ashling_the_limitless_import.py` pins that every card in the list resolves
`native`, and each of those cards cleared the six authoring gates. Gate 5 -- the
behaviour gate -- casts a card once, in one fixed sandbox, and reads the board.
In this deck that leaves most of the printed text unread:

- **It casts a card the one way.** Evoke, foretell, a paid optional behold and a
  hybrid pip paid one colour or the other are each a different cast with a
  different outcome, and the sandbox takes the first line it is offered.
- **It never sees a later trigger.** Ashling's copy is made when an Elemental is
  sacrificed and its price is asked at the next end step; Twinflame Travelers
  doubles a trigger another card has. Nothing in a one-cast sandbox does either.
- **It never activates an ability**, and never plays the land it is testing.

So each class below is one card, and asserts the printed sentence the gate could
not reach together with its near miss: the sentence that would read wrong if the
card were written a little differently.
"""

from __future__ import annotations

from commanderblitz.engine.characteristics import chars
from commanderblitz.engine.enums import ActionKind, DecisionKind, Step, Zone
from commanderblitz.engine.zones import sacrifice
from tests.conftest import (
    _default_answer,
    action_for_card,
    activations,
    battlefield_ids,
    declare_targets,
    hand_ids,
    keywords,
    oids_of,
    only_oid,
    pass_until,
)

ASHLING = "ashling_the_limitless"
SHINESTRIKER = "shinestriker"  # {4}{U}{U} Elemental: Vivid, draw a card per colour
JENOVA = "jenova_ancient_calamity"  # {2}{B}{G} Alien: the non-Elemental control
FLAMEBRAIDER = "flamebraider"  # {1}{R} Elemental with no trigger: a clean thing to copy
OMNI = "omni_changeling"
FLASH = "riptide_turtle"  # {1}{U} 0/3 flash creature: castable on any turn, if at all
WALL = "t_dd_wall"  # a 0/6 test creature: survives any share of Fury's four

#: Nine lands: an evoke {4} and then the {W}{U}{B}{R}{G} Ashling asks at the end
#: step, from one board. The solver pays the {4} with Forests and keeps one of
#: each colour back; a second Island would be tapped for nothing and leave the
#: price unpayable.
RAINBOW = ["plains", "island", "swamp", "mountain"] + ["forest"] * 5


def casts(game, card_id: str, pid: int = 0) -> list:
    """Every cast line offered for ``card_id``, wherever the card is."""
    return [
        a
        for a in game.legal_actions()
        if a.kind is ActionKind.CAST
        and a.source is not None
        and game.state.objects[a.source].def_id == card_id
        and game.state.objects[a.source].owner == pid
    ]


def resolve(game, answer=None) -> None:
    """Pass until the stack and the trigger queue are empty, at priority.

    ``answer(game, pending)`` is asked first at every decision that is not
    priority and may return the action to take; anything it leaves alone gets
    the most passive legal answer, which declines every "may".
    """
    for _ in range(400):
        pending = game.pending()
        if pending is None or game.over:
            return
        if (
            pending.kind is DecisionKind.PRIORITY
            and not game.state.stack
            and not game.state.pending_triggers
        ):
            return
        action = answer(game, pending) if answer is not None else None
        game.apply(action or _default_answer(game, pending))
    raise AssertionError("the stack never settled")


def say(yes: bool):
    """An ``answer`` that takes every "may" one way."""

    def answer(game, pending):
        if pending.kind is DecisionKind.MAY:
            want = ActionKind.YES if yes else ActionKind.NO
            return next(a for a in game.legal_actions() if a.kind is want)
        return None

    return answer


def finish_turn(game, answer=None, *, turns: int = 1) -> None:
    """Play out the rest of this turn and ``turns - 1`` more, through each end
    step and cleanup, with ``answer`` asked first as in `resolve`."""
    until = game.state.turn + turns
    for _ in range(400 * turns):
        pending = game.pending()
        if pending is None or game.over or game.state.turn >= until:
            return
        action = answer(game, pending) if answer is not None else None
        game.apply(action or _default_answer(game, pending))
    raise AssertionError("the turn never ended")


def tokens(game, card_id: str | None = None, pid: int = 0) -> list[int]:
    return [
        o.oid
        for o in game.state.battlefield_objects(pid)
        if o.is_token and (card_id is None or o.def_id == card_id)
    ]


def name_of(game, oid: int) -> str:
    return game.state.card_of(game.state.objects[oid]).name


def graveyard_ids(game, pid: int = 0) -> list[str]:
    return [game.state.objects[o].def_id for o in game.state.players[pid].graveyard]


def exile_ids(game, pid: int = 0) -> list[str]:
    return [game.state.objects[o].def_id for o in game.state.players[pid].exile]


class TestAshlingTheLimitless:
    """"Elemental permanent spells you cast from your hand gain evoke {4} as you
    cast them. … Whenever you sacrifice a nontoken Elemental, create a token
    that's a copy of it. The token gains haste until end of turn. At the
    beginning of your next end step, sacrifice it unless you pay {W}{U}{B}{R}{G}."

    Gate 5 cast Ashling and read a 2/3. Both sentences act on *other* cards.
    """

    def position(self, builder, hand, *, lands=RAINBOW, board=()):
        """Ashling out, ``hand`` beside an unplayed Forest that keeps player 0
        holding priority, and a Forest in the opponent's hand for theirs."""
        return (
            builder(players=2)
            .battlefield(0, [ASHLING, *lands, *board])
            .hand(0, [*hand, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )

    def evoke(self, game, card_id: str, answer=None) -> int:
        line = next(a for a in casts(game, card_id) if a.granted_evoke is not None)
        game.apply(line)
        resolve(game, answer)
        return line.source

    # -- the grant ---------------------------------------------------------

    def test_an_elemental_in_hand_gains_an_evoke_line(self, builder):
        """Beside the printed line: a second Island pays its {4}{U}{U}."""
        game = self.position(builder, [SHINESTRIKER], lands=[*RAINBOW, "island"])
        lines = casts(game, SHINESTRIKER)
        assert sorted(a.granted_evoke or "" for a in lines) == ["", "{4}"]
        assert any("(evoke {4})" in a.base_label for a in lines)

    def test_a_non_elemental_does_not(self, builder):
        game = self.position(builder, [JENOVA])
        lines = casts(game, JENOVA)
        assert lines, "the premise: Jenova is castable on this board"
        assert all(a.granted_evoke is None for a in lines)

    def test_the_command_zone_is_not_the_hand(self, builder):
        """"…cast **from your hand**": an Elemental commander gains nothing."""
        game = (
            builder(players=2)
            .commander(0, [SHINESTRIKER])
            .battlefield(0, [ASHLING, *RAINBOW, "island"])
            .hand(0, ["forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        lines = casts(game, SHINESTRIKER)
        assert lines, "the premise: the commander is castable"
        assert all(a.granted_evoke is None for a in lines)

    def test_four_lands_cast_a_six_drop_evoked_and_no_other_way(self, builder):
        game = self.position(builder, [SHINESTRIKER], lands=["island"] * 4)
        assert [a.granted_evoke for a in casts(game, SHINESTRIKER)] == ["{4}"]

    # -- the evoke ---------------------------------------------------------

    def test_evoked_it_is_sacrificed_and_its_enters_trigger_still_fires(self, builder):
        game = self.position(builder, [SHINESTRIKER])
        library = len(game.state.players[0].library)
        card = self.evoke(game, SHINESTRIKER)

        assert game.state.objects[card].zone is Zone.GRAVEYARD
        assert game.state.objects[card].cast_evoked is True
        # Vivid counted two colours (Ashling's red, Shinestriker's blue) for the
        # card, and two again for Ashling's token of it as that entered.
        assert len(game.state.players[0].library) == library - 4

    # -- the copy ----------------------------------------------------------

    def test_sacrificing_a_nontoken_elemental_makes_a_hasty_token_copy(self, builder):
        game = self.position(builder, [SHINESTRIKER])
        self.evoke(game, SHINESTRIKER)

        (token,) = tokens(game, SHINESTRIKER)
        assert name_of(game, token) == "Shinestriker"
        assert "haste" in keywords(game, token)
        assert "flying" in keywords(game, token), "a copy, so the printed flying too"
        assert game.state.objects[token].controller == 0

    def test_sacrificing_a_non_elemental_makes_nothing(self, builder):
        game = self.position(builder, [], board=[JENOVA])
        sacrifice(game.state, only_oid(game, JENOVA), by=0)
        resolve(game)
        assert tokens(game) == []

    def test_unpaid_at_the_end_step_the_token_is_sacrificed(self, builder):
        game = self.position(builder, [SHINESTRIKER])
        self.evoke(game, SHINESTRIKER)
        assert tokens(game, SHINESTRIKER)

        finish_turn(game, say(False))

        assert SHINESTRIKER not in battlefield_ids(game, 0)

    def test_a_sacrificed_token_is_not_copied_again(self, builder):
        """"…a **nontoken** Elemental": the token's own sacrifice would
        otherwise loop a fresh hasty copy into every end step."""
        game = self.position(builder, [SHINESTRIKER])
        self.evoke(game, SHINESTRIKER)
        finish_turn(game, say(False))

        assert tokens(game) == []

    def test_paid_at_the_end_step_the_token_stays_and_its_haste_ends(self, builder):
        game = self.position(builder, [SHINESTRIKER])
        self.evoke(game, SHINESTRIKER)
        (token,) = tokens(game, SHINESTRIKER)
        asked = []

        def pay(g, pending):
            if pending.kind is DecisionKind.MAY:
                asked.append(pending.prompt)
            return say(True)(g, pending)

        finish_turn(game, pay)

        assert asked == ["Pay {W}{U}{B}{R}{G} to keep the token?"]
        assert game.state.objects[token].zone is Zone.BATTLEFIELD
        assert "haste" not in keywords(game, token), "haste until end of turn, not for good"
        lands = [o for o in game.state.battlefield_objects(0) if game.state.card_of(o).is_land]
        assert all(o.tapped for o in lands), "evoke {4} and WUBRG: all nine lands"

    def test_the_price_is_asked_once_only(self, builder):
        """"…your **next** end step": a kept token is not asked again."""
        game = self.position(builder, [SHINESTRIKER])
        self.evoke(game, SHINESTRIKER)
        (token,) = tokens(game, SHINESTRIKER)
        finish_turn(game, say(True))
        asked = []

        def watch(g, pending):
            if pending.kind is DecisionKind.MAY:
                asked.append(pending.prompt)
            return None

        finish_turn(game, watch, turns=2)  # the opponent's turn, then ours
        assert game.state.active_player == 1, "the premise: our next end step has passed"

        assert asked == []
        assert game.state.objects[token].zone is Zone.BATTLEFIELD

    # -- Omni-Changeling evoked through Ashling ----------------------------

    def omni_as(self, copy_id: str):
        """Answer Omni-Changeling's cast: convoke nothing, and enter as ``copy_id``."""

        def answer(game, pending):
            if pending.kind is DecisionKind.MAY:
                return next(a for a in game.legal_actions() if a.kind is ActionKind.YES)
            if (
                pending.kind is DecisionKind.CHOOSE_OBJECTS
                and pending.context.get("purpose") == "enters_as_copy"
            ):
                return next(
                    a
                    for a in game.legal_actions()
                    if a.kind is ActionKind.CHOOSE
                    and game.state.objects[a.targets[0].id].def_id == copy_id
                )
            return None

        return answer

    def test_omni_changeling_evoked_leaves_a_copy_of_what_it_copied(self, builder):
        """The deck's key interaction, and three mechanics deep.

        Omni-Changeling is an Elemental in hand (changeling), so Ashling grants
        it evoke {4}. It enters as a copy of Flamebraider, keeping changeling,
        and the evoke sacrifices it. Ashling copies "it" -- the permanent as it
        last existed, a Flamebraider with every creature type -- and not the
        printed 0/0 Omni-Changeling, which would die to state-based actions.
        """
        game = self.position(builder, [OMNI], lands=["island"] * 4, board=[FLAMEBRAIDER])
        card = self.evoke(game, OMNI, self.omni_as(FLAMEBRAIDER))

        assert game.state.objects[card].zone is Zone.GRAVEYARD, "evoked, so sacrificed"
        (token,) = tokens(game)
        assert name_of(game, token) == "Flamebraider"
        c = chars(game.state, token)
        assert (c.power, c.toughness) == (2, 2), "a Flamebraider, not a 0/0"
        subtypes = {str(s) for s in c.subtypes}
        assert {"Elemental", "Bard", "Goblin", "Wizard"} <= subtypes, "with changeling"
        assert "haste" in keywords(game, token)

    def test_the_token_is_not_asked_omni_changelings_question(self, builder):
        """A copy of a Flamebraider has no "enter as a copy" clause to offer."""
        game = self.position(builder, [OMNI], lands=["island"] * 4, board=[FLAMEBRAIDER])
        asked = []
        answer = self.omni_as(FLAMEBRAIDER)

        def watch(g, pending):
            if pending.context.get("purpose") == "enters_as_copy":
                asked.append(pending.prompt)
            return answer(g, pending)

        self.evoke(game, OMNI, watch)

        assert asked == ["Copy which permanent for Omni-Changeling?"], "the card's, only"


class TestFury:
    """"When this creature enters, it deals 4 damage divided as you choose among
    any number of target creatures and/or planeswalkers. Evoke—Exile a red card
    from your hand."

    The gate answers the division with its first legal split. The split being
    the player's, and the evoke being a card rather than mana, are not read.
    """

    def position(self, builder, hand, *, lands=()):
        return (
            builder(players=2)
            .battlefield(0, list(lands))
            .battlefield(1, [WALL, WALL])
            .hand(0, ["fury", *hand, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )

    def split_one_and_three(self, game, line) -> list[int]:
        walls = oids_of(game, WALL, 1)
        game.apply(line)
        pass_until(
            game,
            lambda g: (p := g.pending()) is not None
            and p.kind is DecisionKind.CHOOSE_OBJECTS
            and p.context.get("purpose") == "target",
        )
        declare_targets(game, *walls)
        for _ in range(2):
            assert game.pending().context.get("purpose") == "divide_damage"
            game.apply(
                next(
                    a
                    for a in game.legal_actions()
                    if a.kind is ActionKind.CHOOSE and a.targets[0].id == walls[1]
                )
            )
        resolve(game)
        return walls

    def test_the_four_are_divided_as_you_choose(self, builder):
        game = self.position(builder, [], lands=["mountain"] * 5)
        line = next(a for a in casts(game, "fury") if not a.evoked)
        walls = self.split_one_and_three(game, line)

        assert [game.state.objects[w].damage for w in walls] == [1, 3]
        assert game.state.objects[only_oid(game, "fury")].zone is Zone.BATTLEFIELD

    def test_evoke_is_offered_for_a_red_card_and_no_mana(self, builder):
        game = self.position(builder, ["lightning_bolt"])
        assert [a.evoked for a in casts(game, "fury")] == [True]

    def test_a_land_is_not_a_red_card(self, builder):
        """The near miss: a Mountain is colourless, and pays no pitch."""
        game = self.position(builder, ["mountain"])
        assert casts(game, "fury") == []

    def test_evoked_it_exiles_the_card_deals_its_damage_and_is_sacrificed(self, builder):
        game = self.position(builder, ["lightning_bolt"])
        fury = next(o for o in game.state.players[0].hand if game.state.objects[o].def_id == "fury")
        line = next(a for a in casts(game, "fury") if a.evoked)
        walls = self.split_one_and_three(game, line)

        assert exile_ids(game) == ["lightning_bolt"]
        assert [game.state.objects[w].damage for w in walls] == [1, 3]
        assert game.state.objects[fury].zone is Zone.GRAVEYARD


class TestWistfulness:
    """"When this creature enters, if {G}{G} was spent to cast it, exile target
    artifact or enchantment an opponent controls. When this creature enters, if
    {U}{U} was spent to cast it, draw two cards, then discard a card."

    `{3}{G/U}{G/U}`: which colour paid the hybrid pips is the whole card, and the
    gate cast it once with whatever its lands were.
    """

    def cast_with(self, builder, lands, *, evoked: bool = False):
        game = (
            builder(players=2)
            .battlefield(0, list(lands))
            .battlefield(1, ["sol_ring"])
            .hand(0, ["wistfulness", "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        library = len(game.state.players[0].library)
        card = next(a for a in casts(game, "wistfulness") if a.evoked is evoked)
        game.apply(card)
        resolve(game)
        return game, card.source, library - len(game.state.players[0].library)

    def test_green_green_exiles_and_draws_nothing(self, builder):
        game, card, drawn = self.cast_with(builder, ["forest"] * 2 + ["plains"] * 3)
        assert battlefield_ids(game, 1) == []
        assert exile_ids(game, 1) == ["sol_ring"]
        assert drawn == 0
        assert game.state.objects[card].zone is Zone.BATTLEFIELD

    def test_blue_blue_draws_two_discards_one_and_exiles_nothing(self, builder):
        game, _card, drawn = self.cast_with(builder, ["island"] * 2 + ["plains"] * 3)
        assert battlefield_ids(game, 1) == ["sol_ring"]
        assert drawn == 2
        assert hand_ids(game) == ["forest", "forest"], "one Forest kept, two drawn, one discarded"
        assert graveyard_ids(game) == ["forest"]

    def test_one_of_each_does_neither(self, builder):
        """The near miss: "{G}{G} was spent", not "green was spent"."""
        game, _card, drawn = self.cast_with(builder, ["forest", "island"] + ["plains"] * 3)
        assert battlefield_ids(game, 1) == ["sol_ring"]
        assert drawn == 0

    def test_evoked_for_green_green_it_exiles_and_is_sacrificed(self, builder):
        """Evoke {G/U}{G/U} paid {G}{G}: two mana for the exile, the deck's line."""
        game, card, _drawn = self.cast_with(builder, ["forest"] * 2, evoked=True)
        assert exile_ids(game, 1) == ["sol_ring"]
        assert game.state.objects[card].zone is Zone.GRAVEYARD


def choose_type(type_name: str):
    """An ``answer`` that names ``type_name`` wherever a creature type is asked."""

    def answer(game, pending):
        if pending.kind is DecisionKind.CHOOSE_MODE:
            index = next((o.value for o in pending.options if o.label == type_name), None)
            if index is not None:
                return next(
                    a
                    for a in game.legal_actions()
                    if a.kind is ActionKind.CHOOSE and a.choice == index
                )
        return None

    return answer


class TestHauntingVoyage:
    """"Choose a creature type. Return up to two creature cards of that type from
    your graveyard to the battlefield. If this spell was foretold, return all
    creature cards of that type from your graveyard to the battlefield instead."

    The gate casts it from hand, so the "instead" -- the half its foretell cost
    pays for -- is never read.
    """

    def position(self, builder):
        """Three Elementals and a Bear in our graveyard, an Elemental in theirs."""
        return (
            builder(players=2)
            .battlefield(0, ["swamp"] * 7)
            .hand(0, ["haunting_voyage"])
            .graveyard(0, [FLAMEBRAIDER] * 3 + ["t_bear"])
            .graveyard(1, [FLAMEBRAIDER])
            .library(0, ["swamp"] * 20)
            .library(1, ["swamp"] * 20)
            .build()
        )

    def to_my_main(self, game, turn: int) -> None:
        pass_until(
            game,
            lambda g: g.state.turn >= turn
            and g.state.step is Step.PRECOMBAT_MAIN
            and (p := g.pending()) is not None
            and p.player == 0,
        )

    def take_every_card(self, game, pending):
        """"Up to two": take as many as the question allows."""
        if pending.kind is DecisionKind.CHOOSE_OBJECTS:
            return next((a for a in game.legal_actions() if a.kind is ActionKind.CHOOSE), None)
        return choose_type("Elemental")(game, pending)

    def test_cast_from_hand_it_returns_two(self, builder):
        game = self.position(builder)
        voyage = game.state.players[0].hand[0]
        game.apply(next(a for a in casts(game, "haunting_voyage") if not a.foretold))
        resolve(game, self.take_every_card)

        assert game.state.objects[voyage].cast_foretold is False
        assert battlefield_ids(game, 0).count(FLAMEBRAIDER) == 2
        assert graveyard_ids(game).count(FLAMEBRAIDER) == 1

    def test_foretold_it_returns_every_one_of_the_type(self, builder):
        game = self.position(builder)
        self.to_my_main(game, 1)
        game.apply(next(a for a in game.legal_actions() if a.kind is ActionKind.SUSPEND))
        assert exile_ids(game) == ["haunting_voyage"], "foretold: exiled face down for {2}"
        self.to_my_main(game, 3)
        line = next(a for a in casts(game, "haunting_voyage") if a.foretold)
        game.apply(line)
        resolve(game, self.take_every_card)

        assert battlefield_ids(game, 0).count(FLAMEBRAIDER) == 3

    def test_foretold_all_is_only_the_chosen_type_and_only_yours(self, builder):
        """The near misses of "all": not the Bear, and not the opponent's Elemental."""
        game = self.position(builder)
        self.to_my_main(game, 1)
        game.apply(next(a for a in game.legal_actions() if a.kind is ActionKind.SUSPEND))
        self.to_my_main(game, 3)
        game.apply(next(a for a in casts(game, "haunting_voyage") if a.foretold))
        resolve(game, self.take_every_card)

        assert "t_bear" in graveyard_ids(game)
        assert graveyard_ids(game, 1) == [FLAMEBRAIDER]
        assert battlefield_ids(game, 1) == []


class TestCelestialReunion:
    """"As an additional cost to cast this spell, you may choose a creature type
    and behold two creatures of that type. Search your library for a creature
    card with mana value X or less … put it into your hand … If this spell's
    additional cost was paid and the revealed card is the chosen type, put that
    card onto the battlefield instead."

    The gate casts the first line, which is the unpaid one.
    """

    def position(self, builder, board=(FLAMEBRAIDER, FLAMEBRAIDER)):
        """Two Elementals to behold, and an Elemental and a Bear to find, both MV 2."""
        return (
            builder(players=2)
            .battlefield(0, ["forest"] * 3 + list(board))
            .hand(0, ["celestial_reunion", "forest"])
            .hand(1, ["forest"])
            .library(0, [FLAMEBRAIDER, "t_bear"] + ["forest"] * 10)
            .library(1, ["forest"] * 20)
            .build()
        )

    def cast_and_find(self, game, find: str, *, behold: bool) -> None:
        def answer(g, pending):
            if (
                pending.kind is DecisionKind.CHOOSE_OBJECTS
                and pending.context.get("purpose") == "search"
            ):
                return next(
                    a
                    for a in g.legal_actions()
                    if a.kind is ActionKind.CHOOSE
                    and g.state.objects[a.targets[0].id].def_id == find
                )
            return choose_type("Elemental")(g, pending)

        line = next(
            a for a in casts(game, "celestial_reunion") if bool(a.additional_times) is behold
        )
        game.apply(line)
        resolve(game, answer)

    def test_beheld_the_chosen_type_goes_onto_the_battlefield(self, builder):
        game = self.position(builder)
        self.cast_and_find(game, FLAMEBRAIDER, behold=True)
        assert battlefield_ids(game, 0).count(FLAMEBRAIDER) == 3
        assert FLAMEBRAIDER not in hand_ids(game)

    def test_unbeheld_it_goes_to_hand(self, builder):
        game = self.position(builder)
        self.cast_and_find(game, FLAMEBRAIDER, behold=False)
        assert battlefield_ids(game, 0).count(FLAMEBRAIDER) == 2
        assert FLAMEBRAIDER in hand_ids(game)

    def test_beheld_another_type_still_goes_to_hand(self, builder):
        """"…and the revealed card **is the chosen type**"."""
        game = self.position(builder)
        self.cast_and_find(game, "t_bear", behold=True)
        assert "t_bear" not in battlefield_ids(game, 0)
        assert "t_bear" in hand_ids(game)

    def test_the_behold_is_not_offered_without_two_of_a_type(self, builder):
        """"…behold **two** creatures of that type": one Elemental is not enough."""
        game = self.position(builder, board=(FLAMEBRAIDER, "t_bear"))
        lines = casts(game, "celestial_reunion")
        assert lines, "the premise: the unpaid line is castable"
        assert all(not a.additional_times for a in lines)


class TestMuldrothaTheGravetide:
    """"During each of your turns, you may play a land and cast a permanent spell
    of each permanent type from your graveyard."

    A static that reads a graveyard the gate's sandbox fills with creatures only,
    and meters itself per type, which one cast cannot show.
    """

    def position(self, builder, *, active: int = 0):
        return (
            builder(players=2)
            .battlefield(0, ["muldrotha_the_gravetide"] + ["mountain"] * 4 + ["island"] * 6)
            .battlefield(1, ["plains"])
            .graveyard(0, [FLAMEBRAIDER, SHINESTRIKER, "sol_ring", "forest", FLASH])
            .hand(0, ["lightning_bolt"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .active(active)
            .step(Step.PRECOMBAT_MAIN)
            .build()
        )

    def buried(self, game, card_id: str) -> int:
        return next(
            o for o in game.state.players[0].graveyard if game.state.objects[o].def_id == card_id
        )

    def offered(self, game, card_id: str) -> list:
        oid = self.buried(game, card_id)
        return [
            a
            for a in game.legal_actions()
            if a.kind in (ActionKind.CAST, ActionKind.PLAY_LAND) and a.source == oid
        ]

    def play(self, game, card_id: str) -> None:
        game.apply(self.offered(game, card_id)[0])
        resolve(game)
        assert (game.state.active_player, game.state.step) == (0, Step.PRECOMBAT_MAIN)

    def test_a_land_a_creature_and_an_artifact_in_one_turn(self, builder):
        game = self.position(builder)
        for card_id in ("forest", FLAMEBRAIDER, "sol_ring"):
            self.play(game, card_id)

        assert {"forest", FLAMEBRAIDER, "sol_ring"} <= set(battlefield_ids(game, 0))

    def test_a_second_creature_is_not_offered(self, builder):
        """"…a permanent spell of **each** permanent type": one creature a turn."""
        game = self.position(builder)
        assert self.offered(game, SHINESTRIKER), "the premise: either creature, first"
        self.play(game, FLAMEBRAIDER)

        assert self.offered(game, SHINESTRIKER) == []
        assert self.offered(game, "sol_ring"), "the artifact use is its own"

    def test_a_flash_creature_is_offered_on_your_turn(self, builder):
        """The control for the test below: the Turtle is castable from there."""
        game = self.position(builder)
        assert [a.graveyard_type for a in self.offered(game, FLASH)] == ["Creature"]

    def test_nothing_on_an_opponents_turn(self, builder):
        """"During each of **your** turns." Flash is what makes this a claim: a
        sorcery-speed card is not castable on their turn from any zone."""
        game = self.position(builder)
        pass_until(
            game,
            lambda g: g.state.active_player == 1
            and (p := g.pending()) is not None
            and p.kind is DecisionKind.PRIORITY
            and p.player == 0,
        )
        assert any(
            a.kind is ActionKind.CAST and game.state.objects[a.source].def_id == "lightning_bolt"
            for a in game.legal_actions()
        ), "the premise: player 0 holds priority and may cast at instant speed"
        assert self.offered(game, FLASH) == []


def castable(game, card_id: str) -> bool:
    return bool(casts(game, card_id))


class TestJeganthaTheWellspring:
    """"{T}: Add {W}{U}{B}{R}{G}. This mana can't be spent to pay generic mana costs."

    The gate never taps it. Five mana is the card's ceiling; the rider is what
    keeps it from being a five-mana rock.
    """

    def position(self, builder, hand):
        """Jegantha and nothing else that makes mana."""
        return (
            builder(players=2)
            .battlefield(0, ["jegantha_the_wellspring"])
            .hand(0, [*hand, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )

    def test_it_pays_five_coloured_pips(self, builder):
        game = self.position(builder, ["horde_of_notions"])
        game.apply(casts(game, "horde_of_notions")[0])
        resolve(game)
        assert "horde_of_notions" in battlefield_ids(game, 0)
        assert game.state.objects[only_oid(game, "jegantha_the_wellspring")].tapped

    def test_it_pays_red_green(self, builder):
        game = self.position(builder, ["scarwood_goblins"])
        assert castable(game, "scarwood_goblins")

    def test_it_cannot_pay_a_generic_cost(self, builder):
        """The near miss: a {3} artifact, and five mana that may not touch it."""
        game = self.position(builder, ["chromatic_lantern", "sol_ring"])
        assert not castable(game, "chromatic_lantern")
        assert not castable(game, "sol_ring"), "not even {1}"


class TestPrimalBeyond:
    """"As this land enters, you may reveal an Elemental card from your hand. If
    you don't, this land enters tapped. … {T}: Add one mana of any color. Spend
    this mana only to cast an Elemental spell or activate an ability of an
    Elemental."

    The gate never plays a land from hand, so the reveal is unread; and it never
    asks what the restricted mana may not buy.
    """

    def played_with(self, builder, hand) -> bool:
        """Play Primal Beyond beside ``hand``; is it tapped?"""
        game = (
            builder(players=2)
            .hand(0, ["primal_beyond", *hand])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        game.apply(action_for_card(game, ActionKind.PLAY_LAND, "primal_beyond"))
        resolve(game)
        return game.state.objects[only_oid(game, "primal_beyond")].tapped

    def test_an_elemental_in_hand_lets_it_enter_untapped(self, builder):
        assert self.played_with(builder, [FLAMEBRAIDER]) is False

    def test_without_one_it_enters_tapped(self, builder):
        assert self.played_with(builder, [JENOVA]) is True

    def board(self, builder, hand):
        """Primal Beyond and a Wastes: one restricted colour, one colourless."""
        return (
            builder(players=2)
            .battlefield(0, ["primal_beyond", "wastes"])
            .hand(0, [*hand, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )

    def test_its_colour_casts_an_elemental(self, builder):
        game = self.board(builder, [FLAMEBRAIDER])
        assert castable(game, FLAMEBRAIDER), "{1}{R}: red from it, {1} from the Wastes"

    def test_its_colour_does_not_cast_anything_else(self, builder):
        """The near miss: Lightning Bolt's {R} is the same pip, on a non-Elemental."""
        game = self.board(builder, ["lightning_bolt"])
        assert not castable(game, "lightning_bolt")

    def test_its_colourless_is_unrestricted(self, builder):
        """"{T}: Add {C}." carries no rider: Sol Ring is castable off it."""
        game = (
            builder(players=2)
            .battlefield(0, ["primal_beyond"])
            .hand(0, ["sol_ring", "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        assert castable(game, "sol_ring")


class TestFlamekinVillage:
    """"As this land enters, you may reveal an Elemental card from your hand. If
    you don't, this land enters tapped. … {R}, {T}: Target creature gains haste
    until end of turn."""

    def played_with(self, builder, hand):
        game = (
            builder(players=2)
            .battlefield(0, ["mountain"])
            .hand(0, ["flamekin_village", *hand])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        game.apply(action_for_card(game, ActionKind.PLAY_LAND, "flamekin_village"))
        resolve(game)
        return game, only_oid(game, "flamekin_village")

    def test_an_elemental_in_hand_lets_it_enter_untapped(self, builder):
        game, village = self.played_with(builder, [FLAMEBRAIDER])
        assert game.state.objects[village].tapped is False

    def test_without_one_it_enters_tapped(self, builder):
        game, village = self.played_with(builder, [JENOVA])
        assert game.state.objects[village].tapped is True

    def test_it_gives_a_summoning_sick_creature_haste(self, builder):
        game = (
            builder(players=2)
            .battlefield(0, ["flamekin_village", "mountain"])
            .battlefield(0, [FLAMEBRAIDER], sick=True)
            .hand(0, ["forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        village, creature = only_oid(game, "flamekin_village"), only_oid(game, FLAMEBRAIDER)
        assert "haste" not in keywords(game, creature)
        (line,) = [a for a in activations(game, village) if a.targets]
        assert [t.id for t in line.targets] == [creature]
        game.apply(line)
        resolve(game)
        assert "haste" in keywords(game, creature)


class TestOmniChangeling:
    """"Changeling (This card is every creature type.)" -- in every zone (604.3).

    The gate saw it on the battlefield. Two cards in this deck ask about it
    elsewhere: Primal Beyond reveals it from the hand, and Ashling grants evoke
    to it as a spell.
    """

    def test_in_hand_it_is_the_elemental_primal_beyond_reveals(self, builder):
        assert TestPrimalBeyond().played_with(builder, [OMNI]) is False

    def test_as_a_spell_from_hand_it_is_granted_ashlings_evoke(self, builder):
        game = TestAshlingTheLimitless().position(builder, [OMNI])
        assert [a.granted_evoke for a in casts(game, OMNI) if a.granted_evoke] == ["{4}"]

    def test_it_may_enter_as_a_copy_and_keeps_changeling(self, builder):
        game = (
            builder(players=2)
            .battlefield(0, ["island"] * 5 + [JENOVA])
            .hand(0, [OMNI, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        line = next(a for a in casts(game, OMNI) if a.granted_evoke is None)
        game.apply(line)
        resolve(game, TestAshlingTheLimitless().omni_as(JENOVA))

        copy = line.source
        assert name_of(game, copy) == "Jenova, Ancient Calamity"
        subtypes = {str(s) for s in chars(game.state, copy).subtypes}
        assert {"Alien", "Elemental"} <= subtypes, "Jenova's Alien, and every type besides"


class TestReplicator:
    """"When this artifact enters, create a Food token. {2}, {T}: Create a tapped
    token that's a copy of target token you control."

    The gate reads the Food; the copy is an activation."""

    def position(self, builder):
        """Cast Replicator off two of four Wastes, beside an opponent's Food."""
        game = (
            builder(players=2)
            .battlefield(0, ["wastes"] * 4)
            .battlefield(1, ["food_token"])
            .hand(0, ["replicator", "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        game.state.objects[only_oid(game, "food_token", 1)].is_token = True
        game.apply(action_for_card(game, ActionKind.CAST, "replicator"))
        resolve(game)
        return game, only_oid(game, "replicator")

    def test_it_copies_its_own_food_tapped(self, builder):
        game, replicator = self.position(builder)
        (food,) = tokens(game, "food_token")
        (line,) = activations(game, replicator)
        assert [t.id for t in line.targets] == [food]
        game.apply(line)
        resolve(game)

        made = [t for t in tokens(game, "food_token") if t != food]
        assert len(made) == 1
        assert game.state.objects[made[0]].tapped, "a **tapped** token"
        assert game.state.objects[food].tapped is False

    def test_an_opponents_token_is_not_a_target(self, builder):
        """"…target token **you control**"."""
        game, replicator = self.position(builder)
        theirs = only_oid(game, "food_token", 1)
        targets = {t.id for a in activations(game, replicator) for t in a.targets}
        assert theirs not in targets
        assert targets, "the premise: our own Food is a target"


class TestTwinflameTravelers:
    """"If a triggered ability of another Elemental you control triggers, it
    triggers an additional time."

    A replacement on *other* cards' triggers: the gate cast Twinflame onto a
    board with nothing to double.
    """

    def drawn_by_casting(self, builder, card_id: str, lands) -> int:
        game = (
            builder(players=2)
            .battlefield(0, ["twinflame_travelers", *lands])
            .hand(0, [card_id, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        library = len(game.state.players[0].library)
        line = next(a for a in casts(game, card_id) if not a.evoked)
        game.apply(line)
        resolve(game)
        return library - len(game.state.players[0].library)

    def test_another_elementals_trigger_triggers_twice(self, builder):
        """Mulldrifter's "draw two cards", twice."""
        assert self.drawn_by_casting(builder, "mulldrifter", ["island"] * 5) == 4

    def test_a_non_elementals_trigger_triggers_once(self, builder):
        """The near miss: an Elf's "draw a card" is not an Elemental's."""
        assert self.drawn_by_casting(builder, "elvish_visionary", ["forest"] * 2) == 1

    def test_ashlings_copy_triggers_twice(self, builder):
        """The deck's reason to run it: Ashling is an Elemental too, so one
        evoked Elemental leaves two hasty copies."""
        ashling = TestAshlingTheLimitless()
        game = ashling.position(
            builder, [FLAMEBRAIDER], lands=["mountain"] * 4, board=["twinflame_travelers"]
        )
        ashling.evoke(game, FLAMEBRAIDER)
        assert len(tokens(game, FLAMEBRAIDER)) == 2

    def test_an_opponents_twinflame_doubles_nothing_of_yours(self, builder):
        """"…another Elemental **you control**"."""
        game = (
            builder(players=2)
            .battlefield(0, [ASHLING] + ["mountain"] * 4)
            .battlefield(1, ["twinflame_travelers"])
            .hand(0, [FLAMEBRAIDER, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        TestAshlingTheLimitless().evoke(game, FLAMEBRAIDER)
        assert len(tokens(game, FLAMEBRAIDER)) == 1


class TestCollectiveInferno:
    """"As this enchantment enters, choose a creature type. Double all damage
    that sources you control of the chosen type would deal."

    The gate resolves it and names the first type offered; nothing then deals
    damage.
    """

    def with_inferno(self, builder, type_name: str, hand):
        game = (
            builder(players=2)
            .battlefield(0, ["mountain"] * 11)
            .battlefield(1, [WALL])
            .hand(0, ["collective_inferno", *hand, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        game.apply(casts(game, "collective_inferno")[0])
        resolve(game, choose_type(type_name))
        return game, only_oid(game, WALL, 1)

    def fury_hits_the_wall(self, game, wall) -> None:
        game.apply(next(a for a in casts(game, "fury") if not a.evoked))
        pass_until(
            game,
            lambda g: (p := g.pending()) is not None
            and p.kind is DecisionKind.CHOOSE_OBJECTS
            and p.context.get("purpose") == "target",
        )
        declare_targets(game, wall)
        resolve(game)

    def tarfire_the_wall(self, game, wall) -> None:
        game.apply(
            next(
                a
                for a in casts(game, "tarfire")
                if [t.id for t in a.targets] == [wall]
            )
        )
        resolve(game)

    def test_a_creature_of_the_chosen_type_deals_double(self, builder):
        """Fury's four, doubled, kill a 0/6."""
        game, wall = self.with_inferno(builder, "Elemental", ["fury"])
        self.fury_hits_the_wall(game, wall)
        assert game.state.objects[wall].zone is Zone.GRAVEYARD

    def test_a_creature_of_another_type_does_not(self, builder):
        game, wall = self.with_inferno(builder, "Goblin", ["fury"])
        self.fury_hits_the_wall(game, wall)
        assert game.state.objects[wall].zone is Zone.BATTLEFIELD
        assert game.state.objects[wall].damage == 4

    def test_a_kindred_spell_of_the_chosen_type_deals_double(self, builder):
        """Tarfire is a Kindred Goblin instant: a source of the type off the battlefield."""
        game, wall = self.with_inferno(builder, "Goblin", ["tarfire"])
        self.tarfire_the_wall(game, wall)
        assert game.state.objects[wall].damage == 4

    def test_a_kindred_spell_of_another_type_does_not(self, builder):
        game, wall = self.with_inferno(builder, "Elemental", ["tarfire"])
        self.tarfire_the_wall(game, wall)
        assert game.state.objects[wall].damage == 2


class TestGardenize:
    """"Whenever a creature you control dies, put a charge counter on this
    enchantment. At the beginning of your first main phase, add {G} for each
    charge counter on this enchantment."

    Both sentences wait on something that never happens in a one-cast sandbox.
    """

    def test_your_creatures_dying_charge_it_and_theirs_do_not(self, builder):
        from commanderblitz.engine.zones import destroy

        game = (
            builder(players=2)
            .battlefield(0, ["gardenize", "t_bear", "t_bear"])
            .battlefield(1, ["t_bear"])
            .hand(0, ["forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        garden = only_oid(game, "gardenize")
        for bear in [*oids_of(game, "t_bear", 0), only_oid(game, "t_bear", 1)]:
            destroy(game.state, bear)
            resolve(game)
        assert game.state.objects[garden].counters.get("charge") == 2

        # Read the events, not the pool: the pool empties as the step ends.
        # Nobody has a land, so every mana_added from here on is Gardenize's.
        mark = len(game.state.events)
        finish_turn(game, turns=2)
        pass_until(
            game,
            lambda g: g.state.active_player == 0 and g.state.step is Step.PRECOMBAT_MAIN,
        )
        resolve(game)
        added = [e.data["mana"] for e in game.state.events[mark:] if e.type == "mana_added"]
        assert added == ["{G}{G}"], "one {G} per charge counter, not one {G}"


class TestJenovaAncientCalamity:
    """"At the beginning of combat on your turn, put a number of +1/+1 counters
    equal to Jenova's power on up to one other target creature. That creature
    becomes a Mutant … Whenever a Mutant you control dies during your turn, you
    draw cards equal to its power."
    """

    def position(self, builder):
        game = (
            builder(players=2)
            .battlefield(0, [JENOVA, "t_bear"])
            .hand(0, ["forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        bear = only_oid(game, "t_bear")

        def the_bear(g, pending):
            if pending.kind is DecisionKind.CHOOSE_OBJECTS:
                return next(
                    (
                        a
                        for a in g.legal_actions()
                        if a.kind is ActionKind.CHOOSE and a.targets and a.targets[0].id == bear
                    ),
                    None,
                )
            return None

        pass_until(
            game,
            lambda g: g.state.step is Step.BEGIN_COMBAT
            and (g.state.stack or g.state.pending_triggers or g.pending().kind is not DecisionKind.PRIORITY),
        )
        resolve(game, the_bear)
        return game, bear

    def test_the_other_creature_grows_and_becomes_a_mutant(self, builder):
        game, bear = self.position(builder)
        c = chars(game.state, bear)
        assert (c.power, c.toughness) == (3, 3), "Jenova's power is 1: one counter"
        assert {"Bear", "Mutant"} <= {str(s) for s in c.subtypes}

    def test_a_mutant_dying_on_your_turn_draws_its_power(self, builder):
        from commanderblitz.engine.zones import destroy

        game, bear = self.position(builder)
        library = len(game.state.players[0].library)
        destroy(game.state, bear)
        resolve(game)
        assert len(game.state.players[0].library) == library - 3

    def test_on_an_opponents_turn_it_draws_nothing(self, builder):
        """"…dies **during your turn**"."""
        from commanderblitz.engine.zones import destroy

        game, bear = self.position(builder)
        pass_until(game, lambda g: g.state.active_player == 1 and g.pending() is not None)
        library = len(game.state.players[0].library)
        destroy(game.state, bear)
        resolve(game)
        assert len(game.state.players[0].library) == library


class TestShinestriker:
    """"Vivid — When this creature enters, draw cards equal to the number of
    colors among permanents you control."""

    def test_it_counts_the_colours_of_your_permanents(self, builder):
        """Itself blue, Jenova black and green: three. The Islands are colourless,
        and the opponent's red Ashling is not yours."""
        game = (
            builder(players=2)
            .battlefield(0, ["island"] * 6 + [JENOVA])
            .battlefield(1, [ASHLING])
            .hand(0, [SHINESTRIKER, "forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .build()
        )
        library = len(game.state.players[0].library)
        game.apply(casts(game, SHINESTRIKER)[0])
        resolve(game)
        assert len(game.state.players[0].library) == library - 3


class TestAshlingRekindled:
    """Ashling, Rekindled // Ashling, Rimebound -- a transforming commander.

    Front: "Whenever this creature enters or transforms into Ashling, Rekindled,
    you may discard a card. If you do, draw a card. At the beginning of your
    first main phase, you may pay {U}. If you do, transform Ashling."
    Back: "Whenever this creature transforms into Ashling, Rimebound and at the
    beginning of your first main phase, add two mana of any one color. Spend
    this mana only to cast spells with mana value 4 or greater. At the beginning
    of your first main phase, you may pay {R}. If you do, transform Ashling."

    The gate cast the front face and declined the loot; it never reached a main
    phase with Ashling already out.
    """

    CARD = "ashling_rekindled_ashling_rimebound"

    def position(self, builder):
        return (
            builder(players=2)
            .battlefield(0, [self.CARD, "island", "mountain"])
            .hand(0, ["forest"])
            .hand(1, ["forest"])
            .library(0, ["forest"] * 20)
            .library(1, ["forest"] * 20)
            .step(Step.UPKEEP)
            .build()
        )

    def face(self, game, oid: int) -> str:
        """The face up: the front answers with the card's full two-face name."""
        return name_of(game, oid).split(" // ")[0]

    def events(self, game, mark: int, kind: str, turn: int) -> list[dict]:
        return [e.data for e in game.state.events[mark:] if e.type == kind and e.turn == turn]

    def test_paying_blue_transforms_it_and_the_back_adds_two(self, builder):
        game = self.position(builder)
        ashling = only_oid(game, self.CARD)
        mark = len(game.state.events)
        asked = []

        def pay(g, pending):
            if pending.kind is DecisionKind.MAY:
                asked.append(pending.prompt)
            return say(True)(g, pending)

        finish_turn(game, pay)

        assert asked == ["Pay {U} to transform Ashling?"], "Rimebound's own first main has passed"
        assert self.face(game, ashling) == "Ashling, Rimebound"
        added = [e["mana"] for e in self.events(game, mark, "mana_added", 1)]
        assert added[0] == "{U}", "the Island, paying"
        (two,) = added[1:]
        assert len(two) == 6 and two[:3] == two[3:], "two mana of any one colour"

    def test_declined_it_stays_rekindled(self, builder):
        game = self.position(builder)
        ashling = only_oid(game, self.CARD)
        finish_turn(game, say(False))
        assert self.face(game, ashling) == "Ashling, Rekindled"

    def test_paying_red_turns_it_back_and_the_front_loots(self, builder):
        """The next turn, as Rimebound: two first-main triggers, both its own.

        The near miss is the engine's, not the card's. The {R} trigger resolves
        first and turns the permanent over, and the mana trigger below it then
        resolved as whatever the *front* printed at its index -- a second loot,
        and no mana. A trigger resolves as the ability that triggered (113.7a).
        """
        game = self.position(builder)
        ashling = only_oid(game, self.CARD)
        finish_turn(game, say(True), turns=2)
        assert self.face(game, ashling) == "Ashling, Rimebound"
        mark = len(game.state.events)
        asked = []

        def pay(g, pending):
            if pending.kind is DecisionKind.MAY:
                asked.append(pending.prompt)
            return say(True)(g, pending)

        finish_turn(game, pay)

        turn = game.state.turn - 1
        assert self.face(game, ashling) == "Ashling, Rekindled"
        assert asked == ["Pay {R} to transform Ashling?", "Discard a card to draw a card?"]
        assert len(self.events(game, mark, "discard", turn)) == 1
        added = [e["mana"] for e in self.events(game, mark, "mana_added", turn)]
        assert added[0] == "{R}", "the Mountain, paying"
        (two,) = added[1:]
        assert len(two) == 6, "Rimebound's first-main mana, already triggered, still resolves"
