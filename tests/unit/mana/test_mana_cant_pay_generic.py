""""This mana can't be spent to pay generic mana costs."

Jegantha, the Wellspring. Every other mana restriction narrows *what the mana
pays for* -- a spell, an ability, another payment -- and `_permits` answers it
before the solver sees a single pip. This one narrows *which pip it pays*, so
it has to live where pips are allocated: `satisfies` and `assign_hybrid` plan
against the mana that can't pay generic as a count of its own, and
`ManaPool.spend` takes it first for every non-generic pip and never for the
generic part.

Rule 107.4e and Jegantha's rulings decide the hybrid edges. Both halves of a
two-colour hybrid pip are coloured, so the mana pays either. A ``{2/W}`` pip is
paid with one white mana *or* two generic mana: the mana pays it the white way
and never the ``{2}`` way. A Phyrexian pip paid with mana is a coloured pip.

Without this, dropping the sentence makes a five-mana rock that casts anything
-- a strictly better card than the printed one. With the restriction only on
the purpose side there was no spelling at all, which is why Jegantha's mana
line was a gap.

``t_jegantha_font`` is Jegantha's line on an artifact, so it can tap the turn it
is on the battlefield; every spell gains 1 life, so only its cost decides.
"""

from __future__ import annotations

import pytest

from commanderblitz.cards.loader import compile_card
from commanderblitz.cards.proxy import _mana_rider
from commanderblitz.cards.schema import CardModel
from commanderblitz.engine.costs import mana_sources
from commanderblitz.engine.enums import ActionKind, Step
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.mana import (
    CAST,
    SYMBOL_INDEX,
    ManaCost,
    ManaPool,
    ManaSource,
    SpendPurpose,
    compile_restriction,
    solve_payment,
)
from tests.conftest import only_oid, pass_until, settle

FONT = "t_jegantha_font"
WUBRG = "t_wellspring_wubrg"  # {W}{U}{B}{R}{G}
GENERIC = "t_wellspring_generic"  # {5}
ONE_G = "t_wellspring_one_g"  # {1}{G}
HYBRID = "t_wellspring_hybrid"  # {G/W}{U/B}
MONO = "t_wellspring_mono"  # {2/W}
MONO_TWO = "t_wellspring_mono_two"  # {2/W}{2/W}

LOCKED = compile_restriction({"generic": False}, "test")
SORCERY = SpendPurpose(CAST, frozenset({"sorcery"}))


def position(builder, hand, board=()):
    """The font and whatever else is named, and nothing else that makes mana.

    The opponent's single Plains keeps the turn structure working; player 0's
    board is starved so a cast is offered only if the font itself pays for it.
    """
    game = (
        builder(players=2)
        .battlefield(0, [FONT, *board])
        .battlefield(1, ["plains"])
        .library(0, ["forest"] * 10)
        .hand(0, list(hand))
        .step(Step.PRECOMBAT_MAIN)
        .build(advance=False)
    )
    game._advance()
    pass_until(game, lambda g: g.pending() is not None)
    return game


def cast_of(game, card_id: str):
    return next(
        (
            a
            for a in game.legal_actions()
            if a.kind is ActionKind.CAST and game.state.objects[a.source].def_id == card_id
        ),
        None,
    )


def req(text: str):
    return ManaCost.parse(text).with_x(0)


def locked_pool(symbols: str = "WUBRG", plain: str = "") -> ManaPool:
    """A pool holding ``symbols`` of Jegantha's mana and ``plain`` ordinary mana."""
    pool = ManaPool()
    for symbol in plain:
        pool.add(symbol)
    for symbol in symbols:
        pool.add(symbol, restriction=LOCKED)
    return pool


class TestInAGame:
    """Legality and payment, through `Game.apply`, on the cost shapes that decide it."""

    @pytest.mark.parametrize(
        "spell",
        [WUBRG, HYBRID, MONO],
        ids=["five-coloured-pips", "two-colour-hybrid", "monohybrid-as-white"],
    )
    def test_it_pays_every_pip_that_is_not_generic(self, builder, spell):
        game = position(builder, [spell])
        action = cast_of(game, spell)
        assert action is not None, f"{spell} went unfunded"
        life = game.state.players[0].life
        game.apply(action)
        settle(game)
        assert game.state.players[0].life == life + 1
        assert game.state.objects[only_oid(game, FONT)].tapped

    @pytest.mark.parametrize(
        "spell",
        [GENERIC, ONE_G, MONO_TWO],
        ids=["all-generic", "generic-beside-green", "second-monohybrid-needs-two"],
    )
    def test_it_is_not_offered_for_a_cost_with_generic_left(self, builder, spell):
        """The strictly better card: five mana that casts anything.

        ``{2/W}{2/W}`` is the sharp one. The font makes one white, so the second
        pip is owed as ``{2}`` -- generic mana the other four colours may not pay.
        """
        game = position(builder, [spell])
        assert cast_of(game, spell) is None

    def test_ordinary_mana_beside_it_pays_the_generic_part(self, builder):
        """``{1}{G}`` with a Wastes: the font's green pays ``{G}``, the Wastes ``{1}``."""
        game = position(builder, [ONE_G], board=["wastes"])
        action = cast_of(game, ONE_G)
        assert action is not None
        game.apply(action)
        settle(game)
        assert game.state.objects[only_oid(game, FONT)].tapped
        assert game.state.objects[only_oid(game, "wastes")].tapped

    def test_it_is_offered_with_no_purpose_in_mind(self, builder):
        """The restriction forbids no payment, so `None` -- the AI's count -- keeps it."""
        game = position(builder, [])
        font = only_oid(game, FONT)
        assert any(s.oid == font for s in mana_sources(game.state, 0, purpose=None))


class TestTheSolver:
    """`solve_payment` on a source and on a pool, apart from any game."""

    def font(self) -> ManaSource:
        return ManaSource(
            oid=1, ability_index=0, options=((1, 1, 1, 1, 1, 0),), restriction=LOCKED
        )

    def wastes(self, oid: int = 2) -> ManaSource:
        return ManaSource(oid=oid, ability_index=0, options=((0, 0, 0, 0, 0, 1),))

    @pytest.mark.parametrize(
        ("cost", "payable"),
        [
            ("{W}{U}{B}{R}{G}", True),
            ("{G/W}{G/W}", True),
            ("{2/W}", True),
            ("{G/P}", True),
            ("{1}", False),
            ("{W}{1}", False),
            ("{2/W}{2/W}", False),
            ("{C}", False),
        ],
    )
    def test_the_font_alone(self, cost, payable):
        assert (solve_payment(req(cost), (0,) * 6, [self.font()]) is not None) is payable

    def test_one_ordinary_mana_beside_it_pays_one_generic(self):
        assert solve_payment(req("{W}{U}{1}"), (0,) * 6, [self.font(), self.wastes()])
        assert solve_payment(req("{W}{2}"), (0,) * 6, [self.font(), self.wastes()]) is None

    def test_a_monohybrid_pip_paid_as_two_from_ordinary_mana(self):
        """The ``{2}`` half is still payable -- just not by the font."""
        sources = [self.font(), self.wastes(2), self.wastes(3)]
        assert solve_payment(req("{2/W}{2/W}"), (0,) * 6, sources) is not None

    def test_the_pool_side_reads_the_same(self):
        pool = locked_pool()
        assert solve_payment(req("{W}{U}{B}{R}{G}"), pool.spendable(SORCERY), []) is not None
        assert solve_payment(req("{1}"), pool.spendable(SORCERY), []) is None
        assert solve_payment(req("{1}"), pool, []) is None, "a pool handed over whole"

    def test_a_locked_pip_pays_its_colour_and_frees_an_ordinary_one(self):
        """``{1}{G}`` from one ordinary green and one of Jegantha's: payable only
        if the locked green takes the ``{G}``."""
        pool = locked_pool("G", plain="G")
        assert solve_payment(req("{1}{G}"), pool.spendable(SORCERY), []) is not None


class TestThePool:
    """The restriction rides the pip: it outlives the step and the source."""

    def test_spendable_counts_it_apart(self):
        spendable = locked_pool(plain="C").spendable(SORCERY)
        assert tuple(spendable) == (1, 1, 1, 1, 1, 1)
        assert spendable.locked == (1, 1, 1, 1, 1, 0)

    def test_an_ordinary_pool_carries_no_lock(self):
        assert locked_pool("", plain="GC").spendable(SORCERY).locked is None

    def test_spend_takes_the_locked_pip_for_the_coloured_one(self):
        pool = locked_pool("G", plain="G")
        pool.spend(req("{1}{G}"), SORCERY)
        assert pool.total() == 0

    def test_spend_never_takes_it_for_generic(self):
        pool = locked_pool("WUBRG")
        with pytest.raises(ValueError, match="generic"):
            pool.spend(req("{1}"), SORCERY)

    def test_spend_pays_a_monohybrid_pip_the_white_way(self):
        pool = locked_pool("W", plain="CC")
        pool.spend(req("{2/W}"), SORCERY)
        assert pool.to_dict() == {"C": 2}

    def test_mana_that_becomes_colorless_keeps_the_lock(self):
        """Kruphix: the pip moves to ``{C}`` whole, rider and all. It pays a
        ``{C}`` pip and still never generic."""
        pool = locked_pool("G")
        pool.clear(colorless_instead=True)
        assert pool.to_dict() == {"C": 1}
        assert solve_payment(req("{1}"), pool.spendable(SORCERY), []) is None
        assert solve_payment(req("{C}"), pool.spendable(SORCERY), []) is not None

    def test_mana_kept_through_the_turn_keeps_the_lock(self):
        pool = locked_pool("R")
        pool.clear(keep_symbols=frozenset({"R"}))
        assert pool.spendable(SORCERY).locked[SYMBOL_INDEX["R"]] == 1


class TestTheLoader:
    def card(self, restriction):
        return {
            "id": "t_probe_generic",
            "name": "Probe Generic",
            "mana_cost": "{2}",
            "types": ["Artifact"],
            "abilities": [
                {
                    "kind": "activated",
                    "text": "{T}: Add {G}.",
                    "cost": {"tap": True},
                    "is_mana_ability": True,
                    "mana_restriction": restriction,
                    "effects": [{"op": "add_mana", "mana": "{G}", "player": "you"}],
                }
            ],
        }

    def compiled(self, restriction):
        card = compile_card(CardModel.model_validate(self.card(restriction)))
        return card.abilities[0].mana_restriction

    def test_alone_it_forbids_no_payment(self):
        restriction = self.compiled({"generic": False})
        assert not restriction.generic and restriction.purpose_free

    def test_beside_a_half_the_halves_mean_what_they_always_mean(self):
        restriction = self.compiled({"cast": ["creature"], "generic": False})
        assert not restriction.generic and not restriction.purpose_free
        assert restriction.activate == ()

    @pytest.mark.parametrize("value", [True, "no"])
    def test_only_false_is_accepted(self, value):
        with pytest.raises(DslError, match="takes only false"):
            self.compiled({"generic": value})

    def test_a_falsy_number_is_not_false(self):
        """Asked of the compiler directly, past the schema's own coercion."""
        with pytest.raises(DslError, match="takes only false"):
            compile_restriction({"generic": 0}, "add_mana")

    def test_on_an_add_mana_effect(self):
        assert not compile_restriction({"generic": False}, "add_mana").generic


class TestTheProxyReadsTheSentence:
    """The template tier writes the restriction rather than dropping the line."""

    LINE = "{T}: Add {W}{U}{B}{R}{G}. This mana can't be spent to pay generic mana costs."

    def test_the_rider_becomes_the_restriction(self):
        assert _mana_rider(self.LINE, "Jegantha, the Wellspring") == (
            [],
            {"mana_restriction": {"generic": False}},
            None,
        )

    def test_a_longer_tail_is_still_refused(self):
        _, keys, note = _mana_rider(self.LINE + " Draw a card.", "Probe")
        assert note is not None and keys is None
