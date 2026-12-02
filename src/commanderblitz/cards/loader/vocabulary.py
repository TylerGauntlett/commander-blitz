"""The DSL's vocabulary: every name a card file may use, as sets.

Membership in these is what ``compile_card`` checks a card against. They are
imported by the authoring packet (so a worker sees the same words the loader
accepts) and pinned by ``tests/cards/test_golden_pool.py``.
"""

from __future__ import annotations

from commanderblitz.engine.characteristics import ABILITY_STATICS, AFFECTED_CONTROLLER
from commanderblitz.engine.cost_reduction import REDUCTION_ZONES
from commanderblitz.engine.effects.values import (
    PER_PLAYER_COUNT_KEYS,
)
from commanderblitz.engine.enums import (
    NUMBER_CARRYING_GRANTS,
    NUMBERED_KEYWORDS,
    CardType,
    Color,
    Keyword,
    Supertype,
)
from commanderblitz.engine.errors import DslError

#: Trigger events whose payload carries a defending player, and therefore the
#: only ones a ``defending`` clause can be asked of. The per-creature `attacks`
#: and the per-declaration-per-seat `creatures_attack_player`; `you_attack` is
#: deliberately absent, because it is fired once for the whole declaration and
#: has no one player to compare against.
#:
#: `deals_damage_to_player` is the third, and it is the one that is not about
#: combat: "whenever enchanted creature deals damage to **an opponent**"
#: (Curiosity) asks who took the damage, and `controller` cannot answer it --
#: that clause is about whose *creature* dealt it. `damage_player` carries the
#: damaged seat as `defender` for exactly this comparison. Two-player play hides
#: the difference; a pod does not, and neither does a creature you control that
#: somehow damages you.
DEFENDING_TRIGGERS = frozenset(
    {"attacks", "creatures_attack_player", "deals_damage_to_player", "creatures_deal_combat_damage"}
)

#: Cost keys that charge the **source permanent**, and so may not appear on a
#: card-level `alternative_cost`.
#:
#: The source of a cast-time cost is the spell itself, on its way from hand to
#: stack -- there is no permanent to tap, no loyalty to spend, and the card the
#: self-costs would take is the one being cast. `costs.can_pay` refuses every
#: one of them in that position, so a card written this way loads clean and is
#: never once offered the line: the silently inert card, which is worse than a
#: load error. `x_value` is here for the neighbouring reason -- only
#: `costs.ability_mana` reads it, and a cast variant is never priced through it.
#: `x_minimum` likewise: only an activation reads a cost's floor, and a spell's
#: "X can't be 0" is the card-level `x_minimum`.
NOT_A_CAST_TIME_COST = frozenset(
    {
        "tap",
        "untap",
        "loyalty",
        "loyalty_x",
        "remove_counters",
        "exile_self",
        "exile_self_from_hand",
        "tuck_self",
        "discard_self",
        "discard_hand",
        "discard_x",
        "sacrifice_x",
        "tap_x",
        "remove_counters_x",
        "pay_life_x",
        "x_value",
        "x_minimum",
    }
)

KNOWN_TYPES = frozenset(t.value for t in CardType)
KNOWN_SUPERTYPES = frozenset(s.value for s in Supertype)
KNOWN_KEYWORDS = frozenset(k.value for k in Keyword)
KNOWN_COLORS = frozenset(c.value for c in Color)

#: Printed spellings of a keyword the engine already has under another word.
#:
#: Rule 702.88 is *totem armor*, and the Rise of the Eldrazi Umbra cycle prints
#: the identical ability as "Umbra armor" -- one mechanic with two names on real
#: cardboard, and Scryfall's ``keywords`` array repeats the printed one. Without
#: this the replacement is fully implemented (``zones.destroy`` reads
#: ``Keyword.TOTEM_ARMOR``) and yet no Umbra can ship, because the printed line
#: folds to a word that is in no vocabulary and the residual gate reports it
#: unclaimed.
#:
#: An alias, deliberately, rather than a second ``Keyword`` member: two enum
#: values for one ability would need every reader to check both, and the one
#: that forgot would be a card that quietly loses its totem armor.
#:
#: Doctor's companion is the other entry, for punctuation rather than a second
#: name: the printed line folds to ``doctor's_companion``, and the engine's word
#: carries no apostrophe.
KEYWORD_ALIASES = {
    "umbra_armor": Keyword.TOTEM_ARMOR.value,
    "doctor's_companion": Keyword.DOCTORS_COMPANION.value,
}


#: The keywords a card may print with their number but nothing may grant --
#: `enums.NUMBERED_KEYWORDS`, as the strings the loader compares.
UNGRANTABLE_KEYWORDS = frozenset(k.value for k in NUMBERED_KEYWORDS)


#: `enums.NUMBER_CARRYING_GRANTS`, as strings: the numbered keywords a
#: `grant_keyword` static may grant, with the N in a key of the keyword's name.
NUMBER_CARRYING_GRANT_KEYWORDS = frozenset(k.value for k in NUMBER_CARRYING_GRANTS)


def refuse_numbered_grant(
    keywords: object, where: str, carried: frozenset[str] = frozenset()
) -> None:
    """Refuse a grant of a keyword whose number lives on the card (toxic N,
    annihilator N).

    Called by every spelling of "gains/has <keyword>" the loader accepts. A
    grant is a bare word, so "gains toxic 1" written as ``["toxic"]`` would make
    a creature that filters as toxic and gives no poison -- a weaker card that
    loads clean, which is the failure this pass exists to refuse.

    ``carried`` names the ones this grant spelling *does* carry a number for --
    a `grant_keyword` static's ``annihilator`` key -- which its caller has
    already checked is present.
    """
    for k in keywords or ():
        if k in UNGRANTABLE_KEYWORDS and k not in carried:
            if k in NUMBER_CARRYING_GRANT_KEYWORDS:
                raise DslError(
                    f"{where}: {k!r} carries a number ({k} N) that this grant has "
                    f"no place for; it is printed -- 'keywords' plus the card-level "
                    f"{k!r} field -- or granted only by a grant_keyword static with "
                    f"its N in an {k!r} key"
                )
            raise DslError(
                f"{where}: {k!r} carries a number (toxic N) that a grant has no "
                f"place for, so it may only be printed -- 'keywords' plus the "
                f"card-level {k!r} field -- and never granted"
            )


def normalize_keyword(word: str) -> str:
    """A printed keyword folded to the word the engine knows it by.

    Applied wherever printed text or Scryfall's array becomes a keyword, so the
    two spellings of one ability meet before anything compares them.
    """
    return KEYWORD_ALIASES.get(word, word)

#: The keys `add_mana_on_tap`'s `tapped_permanent` may carry: what the tapped
#: permanent *is*. Crypt Ghast's "a Swamp", Leyline of Abundance's "a creature",
#: Vernal Bloom's "a Forest". Read against the permanent's current
#: characteristics, so a land Urborg makes a Swamp counts.
#:
#: `attached` is the one key that is not a characteristic: it names *the* permanent
#: this static's source is attached to, rather than a class of permanent. Wild
#: Growth and Utopia Sprawl print the Vernal Bloom sentence about one enchanted
#: land, and every other key here is a description that would also match the
#: thirty other lands on the table.
#:
#: `produced` is the other key that is not a characteristic: it describes the
#: *tap*, not the permanent. Forsaken Monument's "whenever you tap a permanent
#: **for {C}**" is ``{"produced": "{C}"}`` -- one mana symbol the tap must have
#: made at least one of, so a painland tapped for {R} does not count and one
#: tapped for {C} does. It may instead be ``{"chosen_color_of": "self"}``,
#: Caged Sun's "mana **of the chosen color**", read off the source.
#:
#: `any_mana_ability` widens "tapped for mana" to every mana ability of the
#: permanent, tapping or not: Caged Sun's "whenever **a land's ability causes you
#: to add** mana" counts Molten Slagheap's remove-counters ability. ``true`` or
#: absent, like `attached`.
TAPPED_PERMANENT_KEYS = frozenset(
    {"types", "subtypes", "supertypes", "attached", "produced", "any_mana_ability"}
)

#: Static ability effects the characteristics pipeline understands.
STATIC_EFFECTS = frozenset(
    {
        "buff",
        "grant_keyword",
        # Archetype of Courage and its cycle: "Creatures your opponents control
        # lose first strike and **can't have or gain** first strike."  The
        # subtractive twin of `grant_keyword`, and the *last* step of the
        # keyword pipeline rather than an early one -- "can't have or gain" is a
        # standing prohibition, so it has to outrank every adder, where
        # `lose_all_abilities` at layer 1 is deliberately early because 613.1b
        # keeps whatever is added after a removal. Named keywords only, which is
        # what separates it from `lose_all_abilities`: that one would also take
        # the opponents' flying and their triggered and activated abilities.
        "lose_keyword",
        # Colossus Hammer: "Equipped creature gets +10/+10 and **loses
        # flying**." The plain removal, with no "can't have": layer 6 in
        # timestamp order (613.7), so a grant newer than the removal -- Jump,
        # an anthem that arrived later, a flying counter put on afterwards --
        # gives the keyword back, where `lose_keyword` outranks every grant.
        # Applied after the grants by `characteristics._compute`, which compares
        # each grant's timestamp with the removal's (`static_timestamp`).
        "lose_keyword_timestamped",
        # Authority of the Consuls; Imposing Sovereign; Kismet; Frozen
        # Aether; Loxodon Gatekeeper; Root Maze; Orb of Dreams; Thalia,
        # Heretic Cathar.  "<permanents> your opponents control enter
        # tapped."  The one thing a card's own `replacements` can never say:
        # that list is a closed `self_*` Literal read off the ARRIVING card,
        # so `self_enters_tapped` on Authority taps the enchantment and
        # leaves the opponents alone. Read in `zones._enter_battlefield`,
        # where `obj.tapped` is decided, so it catches every arrival --
        # cast, put onto the battlefield, a token, or returned from a
        # graveyard. `affects` is required: the filter is the printed clause
        # and it defaults to your own side.
        "enters_tapped",
        # Archelos, Lagoon Mystic: "As long as Archelos is untapped, other
        # permanents enter untapped." Horizon Explorer: "Lands you control
        # enter untapped." `enters_tapped`'s mirror, read in
        # `zones._enter_battlefield` after every way an arrival is made tapped
        # (the moving effect, a board `enters_tapped`, the card's own
        # replacement), so it has the last word over all of them -- the order
        # the arriving permanent's controller would choose (616.1). Takes
        # `affects`, required for `enters_tapped`'s reason, and an optional
        # `condition`.
        "enters_untapped",
        # Oath of Gideon: "Each planeswalker you control enters with an
        # additional loyalty counter on it."  `enters_tapped`'s shape with a
        # quantity: a static on one permanent about other permanents'
        # arrivals, read in `zones._enter_battlefield` after the arriving
        # card's own replacements.  Not `replace_counters` with an addend,
        # which reaches every placement -- a +1 loyalty cost too -- and the
        # printed card touches only the arrival.  Takes `affects`, `counter`
        # and `amount`.
        "enters_with_additional_counters",
        # Darksteel Angel, Melira, Sylvok Outcast: "Creatures you control can't
        # have -1/-1 counters put on them."  A prohibition, not a
        # `replace_counters` with a multiplier of 0 (refused there as a
        # different sentence): asked before every replacement by
        # `player_statics.counters_prohibited`, from `primitives.add_counters`,
        # `zones._entering_counters` and `costs.can_pay`, so effects, wither and
        # infect damage, "enters with" counters and costs all find nothing put
        # on.  Takes `affects` and `counter`, both required.
        "cant_have_counters",
        # Council of Reeds: "The \"legend rule\" doesn't apply to creatures you
        # control." Matching permanents are left out of 704.5j's grouping, read
        # by `player_statics.legend_rule_exempt` from `sba._legend_rule`. Takes
        # `affects`, required: the filter is the printed clause.
        "legend_rule_exemption",
        # Winter Orb: "As long as this artifact is untapped, players can't
        # untap more than one land during their untap steps."  A **count**,
        # which is the whole difference from `skip_untap_step` next door: that
        # one marks each matching permanent and skips every one of them, an
        # all-or-nothing hold with no number and nobody choosing, so Winter
        # Orb written with it is Rising Waters. Read by
        # `player_statics.untap_caps`, and the untapping player picks which
        # permanents untap -- asked in `turn._untap_step`, the first question
        # the untap step has ever put to anybody.
        "untap_limit",
        # Rest in Peace; Leyline of the Void; Planar Void.  "If a card or
        # token would be put into a graveyard from anywhere, exile it
        # instead."  The FIFTH named hook on the enters/leaves replacement
        # whitelist, and not the start of a rule-616 system -- see
        # docs/rules-coverage.md. Read in `zones.move_object`, gated on the
        # destination alone so the printed "from anywhere" really is
        # anywhere, and ordered after the commander replacement so a
        # commander still reaches its command zone.
        "replace_graveyard",
        # Kalitas, Traitor of Ghet.  "If a nontoken creature an opponent
        # controls would die, instead exile that card and create a 2/2 black
        # Zombie creature token."  The battlefield-to-graveyard half of the
        # hook above, filtered by `affects` on the dying permanent (its
        # controller, token-ness, type) rather than by the graveyard's owner,
        # and carrying `and_create`, tokens its controller creates as part of
        # the replacement. Read in `zones.move_object` before the commander
        # replacement, so a commander is exiled, makes the Zombie and then
        # goes home, as 903.9a reads.
        "replace_dies",
        # Bell Borca, Spectral Sergeant.  "Note the mana value of each card as
        # it's put into exile."  A record, not a layer: every object put into
        # exile while this permanent is on the battlefield adds its mana value
        # to `TurnLedger.exile_mana_values_noted` under the permanent's oid,
        # written by `zones.note_exiled_mana_value` from `zones.move_object`.
        # Read back by the static value `greatest_noted_exile_mana_value`.
        # Takes nothing but its `text`.
        "note_exiled_mana_value",
        "set_pt",
        "add_subtype",
        # "As long as Arixmethes has a slumber counter on it, it's a land."
        # Replaces the printed types rather than adding to them, which is the
        # whole point: the parenthetical says "it's not a creature".
        "set_types",
        # "Enchanted permanent is a **colorless** land..." Replaces the printed
        # colours, and it is `set_types`' other half: a card that changes what a
        # permanent *is* almost always changes both.
        "set_colors",
        # Duplicant: "…has the power, toughness, and creature types of the
        # last creature card exiled with it. It's still a Shapeshifter." Reads
        # the source's ordered `exiled_cards` link; applied first in
        # `characteristics._compute`, a 7b size and a layer-4 type replacement.
        "imprint_characteristics",
        # "...is a Dragon ... (It loses all other creature types.)" Goddric,
        # Cloaked Reveler; Kenrith's Transformation. Replaces the creature
        # types with its literal `subtypes` and leaves every other subtype,
        # card type and supertype alone -- `set_types` keeps creature types
        # while Creature stays, and `add_subtype` only adds.
        "set_creature_types",
        # "...and loses all other card types and abilities." The only effect in
        # the engine that takes an ability away rather than adding one, which is
        # why `characteristics.abilities_of` exists at all -- before it, every
        # reader walked the printed list and there was nowhere for this to bite.
        "lose_all_abilities",
        # "...is a colorless land **with \"{T}: Add {C}\"**." The continuous
        # counterpart of the `grant_ability` op: that one is a one-shot whose
        # grants only `triggers` reads, and this one has to reach `legality` and
        # the payment solver, because a granted mana ability nobody can tap is
        # not a mana ability.
        "grant_ability",
        # Hazel's Brewmaster: "Foods you control have all activated abilities
        # of all creature cards exiled with this creature." Lends every
        # activated ability printed on the cards linked to the source by its
        # own exiles (`exiled_cards`) whose printed card types meet `types`;
        # collected off printed faces with `grant_ability`
        # (`characteristics.ABILITY_STATICS`).
        "grant_exiled_abilities",
        # Trazyn the Infinite: "...it has all activated abilities of all
        # artifact cards in your graveyard." The same lending as
        # `grant_exiled_abilities`, read off the cards of `types` in the
        # source's controller's graveyard rather than off its linked exiles.
        "grant_graveyard_abilities",
        "extra_land_drops",
        # Player-wide, like `extra_land_drops`: a fact about the player rather
        # than a characteristic, with no object for it to attach to.
        "no_hand_limit",
        # "Your maximum hand size is twenty." (Twenty-Toed Toad.) Sets the
        # number 514.1 trims to; `amount` is that number and is required.
        # Ordered against `no_hand_limit` and the one-shot by timestamp in
        # `player_statics.maximum_hand_size` (613.11).
        "maximum_hand_size",
        # "You have hexproof." (Metropolis Reformer, Leyline of Sanctity) --
        # 702.11d, read by `targeting._player_allowed`. Not `grant_protection`
        # on a player: protection also prevents damage and stops everyone
        # targeting, the player's own spells included.
        "player_hexproof",
        # "You have protection from the chosen card type." (Serra's Emissary)
        # -- 702.16, the static twin of the timed `PlayerProtection` Teferi's
        # Protection installs, and read through the same
        # `characteristics.player_protection_from`, so damage, targeting and
        # "can't be enchanted" all see it. Its qualities are the `protection`
        # static's keys.
        "player_protection",
        # "Skip your draw step." Necropotence, and the fourteen other cards that
        # print exactly this sentence. Player-wide for `no_hand_limit`'s reason,
        # and read by `turn._draw_step`, which is the only place a turn-based
        # draw happens.
        #
        # Named for the one printed sentence rather than parameterised on a step
        # name, which is the house call every static here makes: the catalogue
        # prints "skip your draw step" 15 times and every other step-skip once
        # or twice apiece, across three different steps *and* two different
        # durations -- "skip your **next** untap step" is a one-shot like
        # `skip_untap`, not a continuous effect, so a shared `step:` parameter
        # would still not have carried it.
        "skip_draw_step",
        # "If an opponent would begin an extra turn, that player skips that turn
        # instead." Trouble in Pairs. Player-wide, and a *replacement*: read by
        # `turn._take_extra_turn` as a scheduled extra turn would begin (614.10),
        # never at scheduling time, so a turn queued before the permanent arrived
        # is still skipped. Only extra turns -- the ordinary order has no reader.
        "skip_extra_turn",
        # "Each opponent must attack with at least one creature each combat if
        # able." Seeker of Slaanesh. A requirement on a *player's* declaration
        # rather than on any creature (508.1d), so it is not `attacks_if_able`
        # with an `affects`: that compels every creature it matches. Read by
        # `combat.attack_with_one_unmet`, which withholds "Done attacking" from
        # an empty declaration while some creature could attack for free.
        "must_attack_with_at_least_one_creature",
        # "You may play lands from your graveyard." Crucible of Worlds; with an
        # optional `affects_spells` on the printed face, "You may play
        # **Desert** lands from your graveyard" (Hazezon, Shaper of Sand). Read
        # per card by `graveyard_land_play_allows`, only by the land drop.
        "play_lands_from_graveyard",
        # "Once during each of your turns, you may cast an artifact spell from
        # your graveyard." Edgar, Master Machinist. Player-wide like
        # `play_lands_from_graveyard` and strictly wider than it: that one is
        # read only by the land drop and carries no per-turn count. Filters the spells it permits with
        # `affects_spells`, the same filter `spell_cost_reduction` matches a
        # card in hand with, and counts its uses per granting permanent.
        "cast_from_graveyard",
        # "You may play lands and **cast spells** from the top of your library.
        # If you cast a spell this way, pay life equal to its mana value rather
        # than pay its mana cost." Bolas's Citadel. The casting twin of
        # `play_lands_from_library_top`, which is lands only and grants nothing
        # for a nonland spell.
        #
        # The life price belongs to the same static rather than a second one:
        # the permission without it is every spell in the deck castable off the
        # top at its printed cost, which is a different and much stronger card.
        "cast_from_library_top",
        # "You may cast Dragon spells without paying their mana costs."
        # Dracogenesis; Omniscience narrowed by a filter. The third casting
        # permission beside the two above and the only one that changes the
        # **price** rather than the zone: those two say where a spell may be
        # cast from and leave the cost alone, and `spell_cost_reduction` is
        # clamped to the generic part so it can never reach a coloured pip.
        # 601.2b's "without paying its mana cost" is not a reduction to zero --
        # the difference shows on an X spell, where X is 0 (107.3b) -- so this
        # prices the cast on `casting.FREE_COST` instead. `affects_spells`, the
        # same printed-face filter `spell_cost_reduction` and
        # `cast_from_graveyard` take, is what carries "Dragon"; the permission
        # is optional, so the printed line is still offered beside it.
        "free_cast_permission",
        # "Artifact cards and red creature cards in your hand have warp
        # {2}{R}." Tannuk, Steadfast Second. The fourth casting permission, and
        # the only one that hands over a **price** somebody else's card did not
        # print: the three above say where a spell may be cast from or that it
        # costs nothing, and this one adds a second, separate cost beside the
        # printed one.
        #
        # Not `grant_keyword`, which knows only the ability keywords and of
        # which warp is not one -- and warp is a cost rather than an ability
        # even if the word existed. Not `grant_ability` either: a cost is not a
        # triggered, activated or static ability, and a granted ability reaches
        # the battlefield while this grant must be live on cards sitting in a
        # hand. `spell_cost_reduction` is the only other static that touches
        # what a spell costs and it can only discount the printed price.
        #
        # `affects_spells` carries the filter and `warp_cost` the price. Read
        # by `player_statics.granted_warp_cost` at every cast, so a card drawn
        # after the granter arrived is covered.
        "grant_warp",
        # "Each creature spell you cast with mana value 4 or greater has
        # blitz. The blitz cost is equal to its mana cost." Henzie "Toolbox"
        # Torre. `grant_warp`'s shape with no price to write -- each spell's
        # blitz cost is its own mana cost -- and riders the rule supplies:
        # haste, "When this creature dies, draw a card." and a sacrifice at
        # the next end step (`stack._place_after_resolution`). Read by
        # `player_statics.granted_blitz` at every cast, from any zone.
        "grant_blitz",
        # "Elemental permanent spells you cast from your hand gain evoke {4}
        # as you cast them." Ashling, the Limitless. `grant_warp`'s shape with
        # evoke's rider: `affects_spells` names the spells and `evoke_cost`
        # the price, offered from the hand beside the printed line, and the
        # permanent is sacrificed as it enters (the rules' `EVOKE_SACRIFICE`).
        # Read by `player_statics.granted_evoke_cost` at every cast.
        "grant_evoke",
        # "Nonland cards in your hand have miracle {0}." Molecule Man.
        # `grant_warp`'s shape for the draw-time price: `affects_spells` names
        # the cards and `miracle_cost` the price. Not `grant_warp` or
        # `granted_alternative_cost`, which are prices offered at any cast; a
        # miracle cost is offered once, as the card is drawn as the first card
        # this turn. Read by `player_statics.granted_miracle_cost` from
        # `replacements._miracle`, with the card already in hand.
        "grant_miracle",
        # "Nonartifact spells you cast have improvise." Inspiring Statuary.
        # `pay_generic_with` names the currency -- convoke, improvise or delve,
        # the card-level field's three values -- and `affects_spells` the
        # spells. Not a price like `grant_warp`: the spell keeps its mana cost
        # and gains another way to pay its generic part. Read by
        # `player_statics.granted_pay_generic_with`, which
        # `casting.pay_generic_currencies` unions with the printed field.
        "grant_pay_generic_with",
        # "You may pay eight {E} rather than pay the mana cost for permanent
        # spells you cast." Nissa, Worldsoul Speaker. `grant_warp`'s shape for
        # a price paid in something other than mana: `affects_spells` names the
        # spells and `cost` the price, and `free_cast_permission` cannot stand
        # in -- that one waives the cost, and this one replaces it. Read by
        # `player_statics.granted_alternative_cost` at every cast.
        "granted_alternative_cost",
        # "For each {B} in a cost, you may pay 2 life rather than pay that
        # mana." K'rrik, Son of Yawgmoth. Player-wide: it changes how the
        # player *pays*, in every cost, so there is no object to attach it to.
        # Read by the cast line and by `costs.can_pay` / `costs.pay`, each of
        # which reads a black pip as a Phyrexian one while it is on.
        "black_mana_as_phyrexian",
        # "You may spend mana as though it were mana of any color." Chromatic
        # Orrery. Player-wide for `black_mana_as_phyrexian`'s reason and read in
        # the same places: it loosens which mana pays a coloured pip in *every*
        # cost the player pays, spells and activated abilities alike, so there
        # is no object for it to attach to. Distinct from the `any_color` flag
        # on `exile` / `grant_playable`, which is the same waiver granted for
        # one named card.
        "spend_mana_as_any_color",
        # "You don't lose unspent red mana as steps and phases end." Leyline
        # Tyrant, Omnath, Locus of Mana, Upwelling. Player-wide: the pool is the
        # player's, so there is no object to attach it to. `colors` names the
        # mana symbols kept; read by `player_statics.retained_mana_by_player`
        # where every pool empties as a step ends (500.4), and nowhere else.
        "mana_retention",
        # "If you would lose unspent mana, that mana becomes colorless
        # instead." Kruphix, God of Horizons, Horizon Stone, Omnath, Locus of
        # the Void. Player-wide for `mana_retention`'s reason and read at the
        # same place, `player_statics.colorless_instead_players`: the mana is
        # kept as {C} rather than in its own colours, so it is a separate
        # effect and not a `colors` value of that one.
        "mana_becomes_colorless",
        "play_lands_from_library_top",
        # "Play with the top card of your library revealed." Player-wide, and
        # the only static here that changes nothing about the rules: it grants
        # no permission and moves no card, it makes one card public. Read by
        # `serialize`, and by nothing else.
        "reveal_library_top",
        # "You may reveal the first card you draw each turn as you draw it."
        # Inquisitor Eisenhorn; Primitive Etchings without the "may". Player-
        # wide, and nothing but a reveal: the draw is unchanged. It exists for
        # the `reveals_first_draw` trigger printed beside it ("whenever you
        # reveal an instant or sorcery card **this way**"), which is why the
        # loader refuses one without the other. `reveal_optional` is the
        # printed "may", asked as the card is drawn. Read by
        # `player_statics.first_draw_reveals` from
        # `replacements._reveal_first_draw`, miracle's seam -- not
        # `reveal_library_top`, which makes a card public before it is drawn.
        "reveal_first_draw",
        # "You may look at the top card of your library any time." The private
        # counterpart of the line above, and the difference is the whole of it:
        # revealed is public and goes to every seat, looked-at goes to the one
        # seat entitled to it. Read by `serialize`, and by nothing else.
        "look_at_library_top",
        # Parameterised, so it cannot be a keyword: "protection from Wizards"
        # names a quality, and four separate rules (damage, enchant/equip,
        # block, target) ask about it.
        "protection",
        # Absorb (702.63a): "If a source would deal damage to this creature,
        # prevent N of that damage." Parameterised on N, so a static and not a
        # keyword -- and *not* protection, which prevents all of it and three
        # other things besides. Read by `damage_permanent`; with
        # `affects_player` it is the same N over a seat -- "if a creature would
        # deal damage to you, prevent 1 of that damage" (Orbs of Warding) --
        # narrowed by `damage_source` and read by `damage_player`.
        "prevent_damage",
        # "This creature crews Vehicles as though its power were 2 greater." --
        # Hotshot Mechanic, and the Pilot token Shorikai, Reckoner Bankbuster
        # and a dozen others make. Parameterised on N, so a static and not a
        # keyword -- and *not* `buff`, which changes the creature's real power:
        # the Pilot stays a 1/1 in combat, for `power_of`, and for every other
        # sum on the board. Read by `costs._crew_power` alone, the one sum a
        # crew cost takes, and by nothing in the characteristics pipeline.
        "crew_power_bonus",
        # Ancient Greenwarden.  A fact about the *player*, like the two above:
        # it is read by `triggers.collect` rather than by the characteristics
        # pipeline, and there is no object for it to attach to.
        "double_land_triggers",
        # "That ability triggers an additional time" scoped to a permanent
        # (Harmonic Prodigy) or to a cause (Veyran). Distinct from
        # `double_land_triggers`, which is player-wide and land-only.
        "double_triggers",
        # "Spells can't be countered" -- Lier. A claim about EVERY spell every
        # player casts, which the card-level `uncounterable` flag cannot make:
        # that one is a card saying it about itself.
        "spells_cant_be_countered",
        # "Spells you cast from your hand with mana value X or less have
        # cascade" -- Abaddon the Despoiler. Read by `triggers.collect` off a
        # spell on the stack, through `player_statics.static_cascade_instances`,
        # rather than by the characteristics pipeline: what it grants is the
        # rules' cascade trigger, and a spell is not a permanent.
        "spells_have_cascade",
        # Vorinclex's two halves.  Both are read at the mana choke point rather
        # than as triggers, because tapping for mana happens inside payment
        # where nothing can go on the stack.
        "double_land_mana",
        # Kinnan, Bonder Prodigy: "Whenever you tap a **nonland** permanent for
        # mana, add one mana of any type that permanent produced." The line
        # above with one printed word changed, and read at the same choke point
        # for the same reason. Two effect names rather than one with an
        # author-written filter: the printed class is what names the card, and
        # no permanent is both, so they can never both apply to one tap.
        "double_nonland_mana",
        "freeze_opponent_lands",
        # Crypt Ghast: "Whenever you tap a Swamp for mana, add an additional
        # {B}." A triggered mana ability (605.1b), which resolves immediately,
        # so it is read at the mana choke point beside `double_land_mana` rather
        # than queued: `tapped_permanent` says what was tapped, `add_mana` the
        # fixed mana added.
        "add_mana_on_tap",
        # "This creature can't be blocked by Humans", and Tromokratis'
        # "can't be blocked unless all creatures defending player controls
        # block it".  Read by `combat`, not by the characteristics pipeline.
        "block_restriction",
        # Murkfiend Liege.  Read by `turn._untap_step`, not by the
        # characteristics pipeline: it is a fact about when a set of
        # permanents untaps, which no characteristic can carry.
        "untap_during_each_untap_step",
        # Mana Vault ("This artifact doesn't untap during your untap step"),
        # Back to Basics, Intruder Alarm, Winter Orb.  The exact inverse of the
        # line above and read in the same place, `primitives.untap_all`, for the
        # same reason.  Its `affects` routinely names permanents its controller
        # does not control -- both printed sentences say "their controllers'
        # untap steps" -- so like `cant_attack` it is not a fact about one side.
        "skip_untap_step",
        # Stormtide Leviathan.  Read by `combat.can_attack`.  A global
        # prohibition, so unlike every other static here its `affects`
        # routinely names creatures its own controller does not control.
        "cant_attack",
        # Felothar: "creatures you control can attack as though they didn't have
        # defender", and Weathered Sentinels' per-defender form (`defending`).
        # Read by `combat.can_attack` and `attack_target_forbidden`. Not
        # `lose_keyword`: the creature keeps defender for every other reader.
        "attack_despite_defender",
        # Doran, Assault Formation, Felothar, Baldin: "each creature you control
        # assigns combat damage equal to its toughness rather than its power"
        # (510.1a). Read by `player_statics.assigns_damage_by_toughness` from
        # `combat.combat_damage_amount`, not by the characteristics pipeline:
        # power itself is unchanged for every other reader, so `buff` and
        # `set_pt` would print a different card.
        "combat_damage_by_toughness",
        # Thorn Elemental, Lone Wolf, Siege Behemoth, Indomitable Might: "you
        # may have it assign its combat damage as though it weren't blocked"
        # (510.1c-d). Read by `player_statics.assigns_damage_as_though_unblocked`
        # from `combat.deal_combat_damage`, which asks the creature's controller.
        # Not a keyword: the option is where damage goes, not a characteristic.
        "assign_damage_as_though_unblocked",
        # Unleash, and the "can't block" printed on aggressive commons. The
        # mirror of `cant_attack`, read by `combat.can_block`, and a static
        # rather than a keyword for the same reason `block_restriction` is: a
        # keyword is a characteristic and this is a permission.
        "cant_block",
        # Brazen Borrower: "this creature can block only creatures with
        # flying." `cant_block` narrowed by an `attackers` filter, and the
        # mirror of `block_restriction`: that one sits on the attacker and
        # filters blockers, this one sits on the blocker and filters attackers.
        # Read by `player_statics.block_only_refused` from `combat.can_block`.
        "can_block_only",
        # "This creature can't attack or block alone" -- Toby's Beast token, and
        # the two halves it is spelled from, each of which is also printed on
        # its own. Separate effects from `cant_attack`/`cant_block` rather than
        # a flag on them, because they answer a different question: those two
        # are absolute per-creature prohibitions read by `can_attack`/
        # `can_block`, and these are restrictions on the *declaration as a
        # whole* (508.1c, 509.1b), read by `combat.attacks_valid` and
        # `combat.blocks_valid` beside menace. Written into `cant_attack` as a
        # flag, every existing caller would have read the flagless `True` and
        # stopped the creature attacking at all -- strictly stronger than the
        # printed card, and invisible on screen.
        "cant_attack_alone",
        "cant_block_alone",
        # Marauding Maulhorn.  The obligation to `cant_attack`'s prohibition,
        # read by `combat.attack_required` at the same enforcement point the
        # `must_attack` op uses.  A static rather than that op because a
        # printed "attacks each combat if able" is true again every turn, where
        # the op writes a one-shot flag that is spent on declaration.
        "attacks_if_able",
        # Khârn the Betrayer's "attacks or blocks each combat if able", the
        # blocking half (the attacking half is `attacks_if_able` beside it):
        # the continuous twin of the `must_block_any` op, read live by
        # `player_statics.block_compelled` at the op's enforcement point,
        # `combat.block_any_required`. A static rather than the op because the
        # printed line binds every combat for as long as it applies, where the
        # op records one turn.
        "blocks_if_able",
        # Treeshaker Chimera, Marble Priest: "All creatures able to block this
        # creature do so" (509.1c). The requirement that sits on the
        # *attacker*: `affects` names the luring attacker, an optional
        # `blockers` filter (Marble Priest's Walls) the creatures it binds.
        # Read live by `characteristics.lures` at `combat.unmet_block_requirements`.
        # Not the `must_block` op, which is one-shot and needs a trigger an
        # attacker put onto the battlefield attacking never fires, nor
        # `blocks_if_able`, which any attacker obeys.
        "lure",
        # Coercive Impetus and the Impetus cycle: "Enchanted creature … is
        # goaded." Goad held as a continuous effect (701.38), read by
        # `player_statics.goaders` beside the `goad` op's mark. Neither
        # near miss will do: the op's mark has a clock and would outlive the
        # Aura, and `attacks_if_able` plus `cant_attack_you` forbids attacking
        # the goader outright where goad only steers away "if able", and names
        # no goader for the `goaded` filter.
        "goaded",
        # Control Magic, Become the Pilot, Fealty to the Realm: "**You** control
        # enchanted creature" and "**The monarch** controls enchanted creature."
        # A layer-2 control effect (613.1b) held for as long as the static
        # applies, with `controller` naming the seat (`STATIC_CONTROL_PLAYERS`).
        # Not read by `chars`: `GameObject.controller` is a field, so
        # `primitives.reconcile_static_control` moves it where state-based
        # actions are checked (docs/adr/0030). The `gain_control` op is the near
        # miss: one-shot, so it neither ends when the Aura moves nor follows the
        # crown.
        "control",
        # Propaganda, and the pillowfort family behind it. Parameterised on a
        # `cost` like `ward`, and for the same reason it cannot be a keyword.
        # Read by `characteristics.attack_tax` at declare-attackers, where it
        # prices an attack against the permanent's own controller rather than
        # forbidding one: `cant_attack` and the `cant_attack_player` op are both
        # absolute, so a card built on either is a lock rather than a tax --
        # strictly stronger than what is printed.
        "attack_tax",
        # Archangel of Tithes: "creatures can't block unless their controller
        # pays {1} for each of those creatures."  `attack_tax`'s twin at
        # declare-blockers (509.1d), read by `characteristics.block_tax`.  The
        # blocking near misses are all absolute -- `cant_block` forbids and
        # `block_restriction` refuses by filter with no payment path -- so a card
        # built on either would be a lock rather than a toll.
        "block_tax",
        # Combat Calligrapher: "Inklings can't attack you or planeswalkers you
        # control."  `attack_tax` with the price taken out, and read at the same
        # moment by `characteristics.attack_defender_forbidden` through
        # `combat.attack_target_forbidden`: `affects` says which creatures are
        # stopped and the permanent's own controller is the seat they may not
        # attack.  Neither absolute cousin will do -- `cant_attack` takes no
        # defender, so an Inkling under it could not attack anybody, and the
        # `cant_attack_player` op is a resolving one-shot keyed on a pair of
        # seats with no creature filter.  Unlike that op, this one **does** reach
        # the defender's planeswalkers, because this sentence names them.
        "cant_attack_you",
        # Port Razer: "This creature can't attack a player it has already
        # attacked this turn." Read by `player_statics.attacked_player_forbidden`
        # through `combat.attack_target_forbidden`, off the turn ledger's
        # `players_attacked_by`. Not the `cant_attack_player` op driven from an
        # `attacks` trigger: that is a triggered emulation of a static, which
        # can be countered and misses an attack while it is pending.
        "cant_attack_attacked_players",
        # "Equipped creature ... can't be sacrificed" (Assault Suit, 701.17b).
        # The continuous half of the `cant_sacrifice` op, and it has to be a
        # second mechanism for the reason `cant_attack_you` is not the
        # `cant_attack_player` op: that one records a *set* of permanents named
        # when a spell resolved, and an Equipment's prohibition must end when it
        # is unequipped and move when it is equipped elsewhere -- neither of
        # which a recorded set can do. Read at `temp_effects.sacrifice_forbidden`,
        # the one seam both roads to a sacrifice already go through.
        "cant_sacrifice",
        # Ward. Parameterised on a *cost*, so it cannot be a keyword for the
        # reason `protection` cannot: `KNOWN_KEYWORDS` is a set of bare strings
        # and there is nowhere in one to put the `{1}`. Read by
        # `triggers._candidate_abilities` rather than by the characteristics
        # pipeline, because what it hands out is a triggered ability -- and it
        # hands it to the *warded* permanent, so killing the granter in response
        # does not escape the tax.
        "ward",
        # Warden of Evos Isle.  Read by `cost_reduction.cost_reduction`, not by the
        # characteristics pipeline: it prices a card that is still in hand, so
        # its filter (`affects_spells`) matches a printed face rather than a
        # permanent, and is a different list from `affects`.
        "spell_cost_reduction",
        # Terror of the Peaks. "Spells your opponents cast that target this
        # creature cost an additional 3 life to cast." An additional cost
        # (601.2f) imposed on somebody *else's* spell, and it is not the line
        # above pointing the other way: `spell_cost_reduction` is mana
        # arithmetic, subtracted and clamped at zero by `cost_reduction.cost_reduction`,
        # so a negative `amount` there could only round away to "costs nothing
        # extra" -- which is why the loader now refuses one. This carries a
        # `cost` node instead, the way `ward` and `attack_tax` do, and the
        # loader holds it to `pay_life`: life is the one resource a caster can
        # be made to spend on a stranger's terms without the payment solver
        # having anything to say about it.
        "spell_cost_increase",
        # Strong Back. "Equip abilities you activate … cost {3} less to
        # activate." The mirror of the line above, for activated abilities
        # instead of spells, and read by `costs.ability_mana` -- the one
        # function `can_pay` and `pay` both reach, so an ability offered at the
        # reduced price is charged at it.
        #
        # `Cost.mana_reduction` is the near miss and is a different sentence: it
        # lives inside the ability's own cost node, so only the card printing
        # the ability could discount it. Strong Back is an Aura discounting
        # somebody else's Equipment.
        "ability_cost_reduction",
        # Kopala, Warden of Waves. "Abilities your opponents activate that
        # target a Merfolk you control cost {2} more to activate." The line
        # above pointing the other way, as `spell_cost_increase` is the
        # reduction's: a `cost` node held to generic mana, netted into
        # `costs.ability_mana` as a negative discount by
        # `player_statics.ability_mana_tax`, its `targeting` read meanly at the
        # pre-target gate and exactly per tuple.
        "ability_cost_increase",
        # Doc Aurlock, Grizzled Genius. "Plotting cards from your hand costs
        # {2} less." The third member of the family, for the one price neither
        # line above reaches: plot (702.171a) is a special action (116.2k),
        # neither a spell nor an activated ability. Player-wide, read by
        # `suspend.plot_price` -- the one function the plot offer in
        # `legality` and the payment in `suspend.plot_card` both reach.
        "plot_cost_reduction",
        # Henzie "Toolbox" Torre. "Blitz costs you pay cost {1} less for each
        # time you've cast your commander from the command zone this game."
        # `plot_cost_reduction`'s shape for a price a *spell* line pays, and
        # the reason `spell_cost_reduction` cannot say it: that one filters
        # spells by what they are, and this one by which cost is being paid --
        # a granted blitz (`Action.blitzed`) or a printed one (the evoke slot
        # under `evoke_label: "blitz"`). Read by `casting._cast_variant` and
        # `Game._cast` through `player_statics.blitz_cost_reduction`.
        "blitz_cost_reduction",
        # Academy Manufactor, Divine Visitation.  "If you would create a Clue,
        # Food, or Treasure token, instead create one of each."  Read by
        # `primitives.create_token`, which is the only moment a token creation
        # can still be intercepted -- a `replacements` entry could not, because
        # every one of those modifies a permanent that is already arriving, and
        # a `token_created` trigger fires after the token exists and would add
        # tokens alongside rather than instead.  Narrow on purpose: see
        # `docs/rules-coverage.md`, which records that there is no general
        # rule-616 replacement system and that this is not the start of one.
        "replace_token_creation",
        # High Score, Hardened Scales, Doubling Season, Corpsejack Menace. "If
        # one or more +1/+1 counters would be put on a creature you control,
        # that many plus one +1/+1 counters are put on it instead." Read by
        # `primitives.add_counters`, which is the single funnel every placement
        # comes through -- the `add_counters` op, `move_counters`, `proliferate`,
        # the `counters` key on `put_onto_battlefield` and entering with
        # counters -- so the replacement applies once per batch and before the
        # `counter_placed` event or any Saga chapter comparison reads the new
        # total.
        #
        # Unlike the five replacements above it, this one is about an *object*
        # rather than a player, so it takes `affects` and no `affects_player`:
        # every printed card names what the counters would be put on.
        #
        # A `counter_placed` trigger is the wrong sentence twice over: it uses
        # the stack, so the extra counter arrives after state-based actions and
        # after anything else that read the count, and its own `add_counters`
        # fires `counter_placed` again, so it retriggers itself.
        "replace_counters",
        # Topography Tracker.  "If a creature you control would explore,
        # instead it explores, then it explores again."  A replacement of an
        # *action*, as `replace_proliferate` is, but about the exploring
        # **object** rather than a player, so it takes `affects` (required) and
        # no `affects_player`.  Read by the `explore` op through
        # `player_statics.explore_times`, the one place every explore passes:
        # each repetition is a whole explore with its own reveal and its own
        # EXPLORED.  Two compound to four (616.1).  An `explores` trigger is the
        # near miss: it would explore again *after* the first resolved, on the
        # stack, and hear its own explore.
        "replace_explore",
        # Inquisitor's Flail, Furnace of Rath, Gratuitous Violence, Fiery
        # Emancipation. "If equipped creature would deal combat damage, it deals
        # double that damage instead." Read by `primitives.damage_permanent` and
        # `primitives.damage_player`, the two points every damage in the game
        # passes through, after prevention and before the number is marked -- so
        # deathtouch, lifelink, infect, the damage ledger, the commander tally
        # and `DAMAGE_DEALT` all see the doubled figure, which is what makes it
        # a replacement rather than a second helping of damage.
        #
        # Filtered on **both ends**, which is why it is not one of the five
        # player-wide multipliers above: `damage_source` is "if <this> would
        # deal", `affects` is "…to <this>". The Flail prints one line of each.
        # `replace_life_loss` is the near miss and is genuinely a different
        # sentence: damage is not life loss -- it is marked on creatures, feeds
        # deathtouch and infect, and only incidentally reduces a life total --
        # so doubling the loss leaves a doubled hit on a creature undoubled.
        "replace_damage",
        # Ajani Steadfast's emblem: "If a source would deal damage to you or a
        # planeswalker you control, prevent all but 1 of that damage." A cap on
        # each damage event, the inverse of absorb N (which prevents N and lets
        # the rest through). Recipient named by `affects` (permanents) and/or
        # `affects_player` (seats), read as a union like `replace_damage`'s.
        # Read by `primitives.damage_permanent` and `primitives.damage_player`
        # through `player_statics.damage_cap`.
        "prevent_all_but",
        # Bloodletter of Aclazotz.  "If an opponent would lose life during your
        # turn, they lose twice that much life instead."  The engine's *second*
        # replacement hook and, like the first, a named one rather than the
        # start of a rule-616 system: `docs/rules-coverage.md` records that a
        # replacement of anything but a token creation is engine work, and this
        # is that work done once, for life loss.  Read by `primitives.lose_life`
        # and by the life-loss half of `primitives.damage_player`, which are
        # the two places a player's life goes down.
        "replace_life_loss",
        # Alhammarret's Archive.  "If you would gain life, you gain twice that
        # much life instead."  The mirror of `replace_life_loss`, read by
        # `primitives.gain_life` -- the one place a life total goes up, which
        # lifelink reaches too.  Not a `you_gain_life` trigger that gains again:
        # that is a second gain on the stack, visible to every life-gain trigger
        # as its own event, and it re-triggers itself.
        "replace_life_gain",
        # Erebos, God of the Dead.  "Your opponents can't gain life."  A
        # prohibition on a *player*, read by `primitives.gain_life` before any
        # replacement of the gain, so an Alhammarret's Archive cannot double a
        # forbidden gain.  Not `lock_life_total`, which is a one-shot op with a
        # duration and forbids a loss as well.
        "cant_gain_life",
        # Everlasting Torment.  "Damage can't be prevented."  Every prevention
        # hook in `primitives.damage_player` and `damage_permanent` is skipped
        # while it is on the battlefield (615.12, 101.2).  Global: no
        # `affects`, no `affects_player`.
        "damage_cant_be_prevented",
        # Everlasting Torment.  "All damage is dealt as though its source had
        # wither."  Read where damage to a creature becomes -1/-1 counters
        # (`primitives.damage_permanent`), for every source, so not a
        # `grant_keyword` static, which reaches only matching permanents.
        "all_damage_wither",
        # Narset, Parter of Veils; Spirit of the Labyrinth.  "Each opponent
        # can't draw more than one card each turn."  A cap on a *player's*
        # draws, counted against `cards_drawn_this_turn` -- every card drawn
        # that turn, including the ones drawn before the static existed.  Not a
        # replacement: a draw past the cap does not happen at all, so it is
        # asked in `replacements._draw_one` *before* dredge, the empty-library
        # win and the doublers, none of which may replace a draw that cannot
        # occur.  `amount` is the cap and is required.
        "draw_limit",
        # Gideon of the Trials' emblem: "As long as you control a Gideon
        # planeswalker, you can't lose the game and your opponents can't win
        # the game." The continuous form of the `cant_lose_the_game` op
        # (Platinum Angel's shape), one static per half of the sentence --
        # each names its players with `affects_player` and both carry the same
        # `condition`. Read by `sba.player_cant_lose` / `player_cant_win`.
        "cant_lose_the_game",
        "cant_win_the_game",
        # The Golden Throne.  "If you would lose the game, instead exile The
        # Golden Throne and your life total becomes 1."  A replacement of the
        # *loss*, every cause of it -- the four state-based reasons and a
        # `lose_game` op -- where `cant_lose_the_game` is a prohibition that
        # runs nothing.  `effects` is what happens instead, run as the static's
        # controller with the static's source, and must move that source off
        # the battlefield, which is what makes it once per permanent.  Read by
        # `sba.replace_loss` through `player_statics.lose_game_replacement`,
        # after the prohibition: an event that cannot happen is not replaced.
        "replace_lose_game",
        # Worship; Serra the Benevolent's emblem.  "If you control a creature,
        # damage that would reduce your life total to less than 1 reduces it to
        # 1 instead."  The continuous form of the `damage_life_floor` op
        # (Angel's Grace's until-end-of-turn shape), as `cant_lose_the_game`
        # is of its op: `amount` is the floor, `affects_player` the protected
        # seats, and the "if you control a creature" is an ordinary static
        # `condition`, asked again at every damage event.  Read by
        # `primitives.damage_player` through `temp_effects.life_floor`, beside
        # the timed table -- damage only, so a `lose_life` walks past it.
        "damage_life_floor",
        # Archon of Coronation.  "As long as you're the monarch, damage doesn't
        # cause you to lose life."  The damage is still dealt -- lifelink,
        # combat-damage triggers and the monarch passing all happen -- and only
        # the loss half of `primitives.damage_player` is skipped, read through
        # `player_statics.damage_causes_no_life_loss`.  Damage only, so a
        # `lose_life` walks past it, as it walks past the floor above.
        "damage_doesnt_cause_life_loss",
        # Ashiok, Dream Render.  "Spells and abilities your opponents control
        # can't cause their controller to search their library."  A player-wide
        # prohibition on one precise search: the named player searching **their
        # own** library because a spell or ability **they** control said so.
        # Read by `ops_cards._search` through `player_statics.search_forbidden`;
        # the library drops out of the pool and the rest of the effect -- the
        # shuffle included -- still happens.
        "cant_search_library",
        # Tamiyo, Collector of Tales.  "Spells and abilities your opponents
        # control can't cause you to discard cards or sacrifice permanents."
        # Keyed on the *cause's controller*, which is the whole difference from
        # `cant_sacrifice`: that one protects a permanent from every sacrifice,
        # your own Altar included, and says nothing of discard.  Read through
        # `player_statics.forced_discard_or_sacrifice_barred` by `op_discard`,
        # connive, `op_sacrifice` and a `may`'s `pay` -- the places a resolving
        # spell or ability makes a player discard or sacrifice.
        "opponents_cant_force_discard_or_sacrifice",
        # Thought Reflection, Bard, King of Dale, Alhammarret's Archive.  "If you
        # would draw a card, draw two cards instead", optionally "except the
        # first one you draw in each of your draw steps".  Read by
        # `replacements.draw`, which every draw after the opening hand goes
        # through one card at a time -- the only place a draw can still be
        # replaced; a `draw` trigger fires after the card is in hand and would
        # add a card alongside rather than instead.
        "replace_draw",
        # Bruvac the Grandiloquent, Fraying Sanity.  "If an opponent would mill
        # one or more cards, they mill twice that many cards instead."  The mill
        # member of the family above, and the shape differs from `replace_draw`
        # in one rules-relevant way: 701.13a makes milling N cards **one** event,
        # not N of them, so this multiplies a count once rather than recursing
        # per card the way `replacements._draw_one` must for 121.2.  Read in
        # `primitives.mill_cards`, the single choke point every mill goes
        # through -- a `mill` op, a `mill` cost and dredge (702.52a) alike --
        # which is what makes it apply to mills the *opponent's* own cards cause.
        # A `mill` trigger could not do it: there is no such trigger event, and
        # one would fire after the cards were already in the graveyard and mill
        # again alongside rather than instead.
        "replace_mill",
        # Enhanced Surveillance.  "You may look at an additional two cards each
        # time you surveil."  Read by the `surveil` op through
        # `player_statics.surveil_additions` -- surveil is a keyword action with
        # no primitive beneath it, so the op is the one place its number lives.
        # An addend on the cards looked at, per surveil, so the extra cards are
        # part of the same surveil (one SURVEILLED, `looked` counting them) and
        # take the same graveyard-or-top choice; a `surveils` trigger would be a
        # second surveil after the first rather than a bigger one.
        # `surveil_optional` is the printed "may", asked before looking.
        "replace_surveil",
        # Jace, Wielder of Mysteries; Laboratory Maniac.  "If you would draw a
        # card while your library has no cards in it, you win the game instead."
        # The one draw-replacement branch `replace_draw` can never reach, since
        # there is no card to multiply -- and it substitutes a different
        # *outcome* rather than a size, which is why it could not be a key on
        # that static, whose only parameter is a number refused below 2.  Read
        # in `replacements._draw_one`, before the doublers, so an empty library
        # wins on the first of a doubled pair rather than after both have failed.
        # With `effects` (Out of the Tombs) the "instead" is those effects, run
        # inside the draw as the static's controller, rather than the win.
        "replace_empty_draw",
        # Tekuthal, Inquiry Dominus.  "If you would proliferate, proliferate
        # twice instead."  A replacement of an *action* rather than a quantity:
        # proliferate has no count to multiply, so each one is performed again,
        # with its own choice.  Read by the `proliferate` op through
        # `player_statics.proliferate_times`; two of them compound to four
        # (616.1), each applying once (614.5).  Key-less beyond
        # `affects_player`, like `replace_empty_draw`: "twice" is the whole
        # printed size and no card says any other.
        "replace_proliferate",
        # Voice of Victory.  "Your opponents can't cast spells during your
        # turn."  A prohibition on a *player*, so it takes `affects_player` and
        # no `affects`, and it is read wherever a spell can be cast rather than
        # by the characteristics pipeline: `casting._cast_actions` withholds the
        # actions, and `suspend.cast_for_free`, `replacements._offer_cast` and
        # `op_cast_copy` refuse the casts a resolving effect would make (101.2).
        # Not `split_second`, which lives on the stack and binds every player,
        # and not `epic`, which is a card-level rider with no seat or duration.
        "cant_cast_spells",
        # Drannith Magistrate.  "Your opponents can't cast spells from anywhere
        # other than their hands."  The *zone-filtered* twin of the static above,
        # which is total or filtered only by the printed spell and so cannot say
        # "from".  The battlefield-bound form of the `cant_cast_spells_from_zones`
        # op (Avatar's Wrath's timed lock), taking the op's `zones` /
        # `except_zones` and read by the op's reader, `primitives.cast_locked_zones`.
        "cant_cast_spells_from_zones",
        # Grand Abolisher; Myrel, Shield of Argive.  "…or activate abilities of
        # artifacts, creatures, or enchantments."  The *other half* of the
        # sentence above, and a separate static because it prohibits a different
        # action: `cant_cast_spells`'s own docstring lists "activating abilities"
        # among the things it deliberately does not stop.
        #
        # Unlike its twin, `affects` is **required** rather than refused. Every
        # printed card in this family names permanent types, so a filterless
        # version would stop opponents' lands and planeswalkers too -- a
        # strictly stronger lock than anything printed. Read in
        # `legality._activate_actions` and in `costs._sources_of`, because 605.1a
        # makes a mana ability an activated ability and a locked permanent that
        # still taps for mana makes the lock worthless.
        "cant_activate_abilities",
        # Tidal Barracuda; Leyline of Anticipation; Vedalken Orrery.  "Any
        # player may cast spells as though they had flash."  The permissive twin
        # of the prohibition above, and the only static that widens a *timing*
        # window rather than a zone one -- read in `casting._timing_ok`, the one
        # seam every cast path asks, whichever zone the spell is coming from.
        # Granting `flash` cannot stand in: `_timing_ok` reads the CardDef's
        # printed keywords and never an object's granted ones, a static's filter
        # has no `zone` with which to name the cards in hand, and the permission
        # has to cover cards drawn after the source arrived.
        "cast_as_though_flash",
        # Teferi, Time Raveler.  "Each opponent can cast spells only any time
        # they could cast a sorcery."  The narrowing twin of the permission
        # above: 307.1's window for every spell those players cast.  Read in
        # `casting._timing_ok` *before* the flash branches (101.2: the "only"
        # beats every "may"), and at each resolution-time cast, which happens
        # with the stack non-empty and so is never sorcery timing.
        "cast_only_at_sorcery_speed",
        # Teferi, Master of Time.  "You may activate loyalty abilities of Teferi
        # on any player's turn any time you could cast an instant."  `affects`
        # says whose loyalty abilities are freed -- `{"self_only": true}` is the
        # printed "of Teferi".  Read in `legality._ability_aims`, which is where
        # `sorcery_speed_only` refuses an ability; the loader forces that flag on
        # for every loyalty ability (`model.sorcery_speed_only or cost.loyalty is
        # not None`), so no card could reach it and the permission had to come
        # from the board.  It lifts the *window* only: 606.3's one-loyalty-
        # ability-per-permanent-per-turn limit is checked separately and stands.
        #
        # Named for loyalty because that is the half that can be answered
        # exactly.  Leonin Shikari's "you may activate equip abilities any time
        # you could cast an instant" wants this seam pointed at equip, and
        # nothing on `Ability` marks an equip ability yet.
        "activate_loyalty_as_though_instant",
    }
)

#: The statics that describe a **player** rather than a characteristic, and so
#: take ``affects_player`` instead of ``affects``.
#:
#: One list rather than a tuple written out at the check site, because two
#: readers now need it: the requirement that they carry `affects_player`, and
#: `GRANTABLE_STATIC_EFFECTS` below, which excludes them. Two copies would be two
#: places to disagree about whether a new player-wide static may be granted.
PLAYER_WIDE_STATIC_EFFECTS = frozenset(
    {
        "extra_land_drops",
        "no_hand_limit",
        "maximum_hand_size",
        "skip_draw_step",
        "skip_extra_turn",
        "must_attack_with_at_least_one_creature",
        "play_lands_from_graveyard",
        "cast_from_graveyard",
        "cast_from_library_top",
        "free_cast_permission",
        "grant_warp",
        "grant_blitz",
        "grant_evoke",
        "grant_miracle",
        "grant_pay_generic_with",
        "granted_alternative_cost",
        "black_mana_as_phyrexian",
        "spend_mana_as_any_color",
        "mana_retention",
        "mana_becomes_colorless",
        "play_lands_from_library_top",
        "reveal_library_top",
        "reveal_first_draw",
        "look_at_library_top",
        "double_land_triggers",
        "double_land_mana",
        "double_nonland_mana",
        "add_mana_on_tap",
        "freeze_opponent_lands",
        "replace_life_loss",
        "replace_life_gain",
        "replace_draw",
        # Bruvac the Grandiloquent, Fraying Sanity. The mill member of the
        # `replace_*` family above, applied in `primitives.mill_cards` -- the
        # one choke point every mill goes through, so a `mill` op, a `mill`
        # cost and dredge are all replaced, whoever caused them.
        "replace_mill",
        "replace_surveil",
        "replace_empty_draw",
        "replace_proliferate",
        "cant_cast_spells",
        "cant_cast_spells_from_zones",
        "cant_activate_abilities",
        "untap_limit",
        "cast_as_though_flash",
        "cast_only_at_sorcery_speed",
        "cant_gain_life",
        "draw_limit",
        "cant_search_library",
        "opponents_cant_force_discard_or_sacrifice",
        "cant_lose_the_game",
        "cant_win_the_game",
        "replace_lose_game",
        "damage_life_floor",
        "damage_doesnt_cause_life_loss",
        "player_hexproof",
        "player_protection",
        "plot_cost_reduction",
        "blitz_cost_reduction",
    }
)

#: Statics whose readers walk **printed** faces, so a granted one would be inert.
#:
#: Two families, and both read the printed list for the same acyclicity reason:
#:
#: * `characteristics.ABILITY_STATICS` -- `grant_ability` and
#:   `lose_all_abilities` are gathered by `_ability_statics`, which *must* read
#:   printed faces, because `_battlefield_statics` reads `abilities_of` and
#:   `abilities_of` reads them. Granting one is therefore both the recursion the
#:   fixed order exists to avoid and, as the code stands, a silent no-op.
#: * the player-wide ones, plus `replace_token_creation` -- all read through
#:   `characteristics._active_player_statics`, which walks printed faces and
#:   never sees an appended granted ability.
#:
#: And one that would not be inert but wrong: `lose_keyword_timestamped` is a
#: timestamp comparison, and a granted static is read with its holder's
#: timestamp rather than the grant's.
#:
#: Refused by name rather than left to load, because every one of them would
#: produce a card that loads clean, prints a line of quoted text and does
#: nothing -- which is the exact failure the whole validation pass exists to
#: stop.
UNGRANTABLE_STATIC_EFFECTS = (
    PLAYER_WIDE_STATIC_EFFECTS
    | {"replace_token_creation", "damage_cant_be_prevented", "all_damage_wither"}
    # `zones.note_exiled_mana_value` finds noters by their printed faces before
    # it walks the statics, so a granted one would note nothing.
    | {"note_exiled_mana_value"}
    | frozenset(ABILITY_STATICS)
    # A granted static is read with its holder's timestamp, not the grant's
    # (`characteristics.static_timestamp`), and this one is nothing but a
    # timestamp comparison.
    | {"lose_keyword_timestamped"}
    # A granted control static would be sourced on its recipient, so "you"
    # would be the stolen creature's controller and `attached` would point at
    # whatever the recipient is attached to. No printed card grants one.
    | {"control"}
)

#: Statics a `grant_ability` static may hand to another permanent.
#:
#: Derived rather than listed, and the subtraction is the definition: everything
#: read through `characteristics._battlefield_statics`, which walks `abilities_of`
#: and so finds a granted static sourced on its **recipient**. Nothing else in
#: this file needs to know which layer a given effect lands in.
#:
#: Inspiring Leader is the card: "Commander creatures you own have "Creature
#: tokens you control get +2/+2."" -- a `buff` in `grantable_abilities`, handed
#: over by a `grant_ability` static whose `affects` reads
#: ``{"types": ["Creature"], "is_commander": true, "owner": "you"}``.
GRANTABLE_STATIC_EFFECTS = STATIC_EFFECTS - UNGRANTABLE_STATIC_EFFECTS

#: Keys a ``replace_token_creation`` static's ``affects_token`` filter may use.
#:
#: The printed face of a token definition, and nothing else.  Not
#: `SPELL_FILTER_KEYS`, which carries `controller`: the token being asked about
#: has not been created, so it has no controller of its own, and *whose* token
#: it is has already been decided before the filter is asked -- these
#: replacements are their controller's own ("if you would create…", "under your
#: control"), so a `controller` key here could only restate that or contradict
#: it.
TOKEN_FILTER_KEYS = frozenset(
    {
        "types",
        "not_types",
        "subtypes",
        "supertypes",
        "colors",
        "keywords",
        "not_keywords",
        "name",
    }
)

#: Keys a ``spell_cost_reduction`` static's ``affects_spells`` filter may use.
#:
#: Deliberately not `STATIC_FILTER_KEYS`: that list describes *permanents* and
#: carries board state (`tapped`, `attacking`, `attached`) which a card in hand
#: does not have.  These are the printed face plus who is casting it, which is
#: all `characteristics._matches_printed` reads.
SPELL_FILTER_KEYS = frozenset(
    {
        "controller",
        "types",
        # The or-of-types question. `types` is a conjunction, so "instant and
        # sorcery spells you cast cost {1} less" cannot be said with it -- a
        # spell is never both at once.
        "any_types",
        "not_types",
        "subtypes",
        "supertypes",
        "colors",
        # "Whenever you cast a **multicolored** instant or sorcery spell" --
        # Lilah, Undefeated Slickshot. Two or more colors, any two, which
        # `colors` cannot say: it is a membership test, so `["U","R"]` matches a
        # mono-blue spell, and `require_all` would mean exactly those colours
        # and no others. Written as a number rather than a `multicolored`
        # boolean because the number is what the rules say (202.2b) and reads
        # the same on the rarer "three or more colors".
        "min_colors",
        "keywords",
        "not_keywords",
        "name",
        # "…spells with mana cost {X}". Printed, so `_matches_printed` reads it.
        "mana_cost",
    }
)

#: `SPELL_FILTER_KEYS` plus the one word only a *price* can act on.
#:
#: "**Other** Dragon spells you cast cost {1} less" -- The Ur-Dragon. Read by
#: `player_statics.spell_cost_reduction` itself rather than by
#: `_matches_printed`, which is handed a card face and has no source to compare
#: it against, and kept out of the shared set so `cast_from_graveyard` -- whose
#: permission is offered from a zone its own source is never in -- still refuses
#: a word that would do nothing there.
#:
#: Unsayable before eminence, and unnecessary too: a permanent's own spell is
#: never on the stack while that permanent is on the battlefield. A commander's
#: is, because the command zone its eminence static is gathered from is the very
#: zone it is cast out of.
#:
#: ``power`` is the other: "Creature spells you cast **with power 4 or greater**
#: cost {2} less" (Goreclaw). The spell's power as it is cast -- printed, or a
#: `*/*`'s CDA -- read by `player_statics.spell_cost_reduction` too.
#:
#: ``from_zone`` and ``not_from_zone`` read the zone the spell is cast **from**:
#: "Spells you cast from your graveyard cost {2} less" (Emet-Selch of the Third
#: Seat), "…from anywhere other than your hand" (Advanced Reconstruction). One
#: zone name or a list, out of `CAST_ORIGIN_ZONES`; matched by
#: `player_statics.cast_zone_matches` with the zone every pricer hands down.
#:
#: ``not_owned`` is "spells you cast **but don't own**" (Gonti, Canny
#: Acquisitor): the spell's owner (108.3) is not its caster. Only ``true``; read
#: by `player_statics.spell_cost_reduction` off the owner every pricer hands
#: down beside the zone, never off the printed face, which has no owner.
SPELL_COST_REDUCTION_FILTER_KEYS = SPELL_FILTER_KEYS | {
    "exclude_self",
    "power",
    "from_zone",
    "not_from_zone",
    "not_owned",
}

#: The zones a card can be cast or played **from** -- what a ``from_zone`` /
#: ``not_from_zone`` spell filter and a trigger's ``from_zones`` may name.
CAST_ORIGIN_ZONES = frozenset({"library", "hand", "graveyard", "exile", "command"})

#: What a ``put_into_graveyard`` trigger's ``from_zones`` may name: every zone a
#: card can be put into a graveyard *from* -- "from anywhere other than the
#: battlefield" is all of these but one. Not the graveyard itself, which
#: `zones.move_object` never reports as an arrival.
GRAVEYARD_ORIGIN_ZONES = frozenset(
    {"library", "hand", "battlefield", "stack", "exile", "command"}
)

#: What a ``cant_cast_spells`` static's ``affects_spells`` filter may use.
#:
#: `SPELL_FILTER_KEYS` without `controller` -- `affects_player` already names
#: the caster -- and with ``mana_value``: "Your opponents can't cast spells with
#: **mana value 3 or less**" (Brisela, Voice of Nightmares), written
#: ``{"op": "<=", "value": 3}``. Only this filter takes it, because only this
#: reader knows the X the spell is being cast for (202.3e) -- see
#: `player_statics.cast_lock_min_x`. Every other spell filter matches a card
#: face at a moment when X means something else or nothing.
CAST_LOCK_FILTER_KEYS = (SPELL_FILTER_KEYS - {"controller"}) | {"mana_value"}

#: What a ``grant_blitz`` static's ``affects_spells`` filter may use.
#:
#: `SPELL_FILTER_KEYS` with Brisela's literal ``mana_value``: "each creature
#: spell you cast **with mana value 4 or greater** has blitz" (Henzie
#: "Toolbox" Torre). Safe without the X the lock reads, because
#: `casting.blitz_granted` never offers the grant on a card with X in its
#: cost, so the face's mana value is the spell's.
BLITZ_GRANT_FILTER_KEYS = SPELL_FILTER_KEYS | {"mana_value"}

#: `SPELL_FILTER_KEYS` plus the zone a free cast is offered from.
#:
#: "You may cast spells **from your hand** without paying their mana costs" --
#: Tamiyo, Field Researcher's emblem, and Omniscience. `free_cast_permission` is
#: asked by every cast lane (hand, command zone, graveyard and exile
#: permissions), so without this it frees a commander and every flashback-style
#: cast too. Read by `player_statics.free_cast_permission` itself, with the zone
#: the spell is being cast from, and kept out of the shared set for
#: `exclude_self`'s reason. The only value is "hand": no printing names another.
FREE_CAST_FILTER_KEYS = SPELL_FILTER_KEYS | {"from_zone"}

#: `SPELL_FILTER_KEYS` plus the one word a **union of two printed shapes** needs.
#:
#: "**Artifact cards and red creature cards** in your hand have warp {2}{R}" --
#: Tannuk, Steadfast Second. Every other key in a printed-face filter is ANDed,
#: so the sentence is unsayable without a disjunction: ``{"types":
#: ["Artifact", "Creature"], "colors": ["R"]}`` matches only a red artifact
#: creature, and ``any_types`` is an or over *types* alone -- it would let a
#: blue creature card through, which is exactly the scope this grant must not
#: have.
#:
#: Spelled as the effect-side selector and `COST_REDUCTION_FILTER_KEYS` already
#: spell it, so one printed word has one spelling wherever it is written; read
#: by `characteristics._matches_printed`, which recurses into the branches.
#: Kept off `SPELL_FILTER_KEYS` itself rather than widened into it, because
#: that set is shared with three statics whose readers were written before the
#: word existed and would walk past it -- a silent over-grant.
WARP_GRANT_FILTER_KEYS = SPELL_FILTER_KEYS | {"any_of"}

#: What a ``cast_from_library_top`` static's ``affects_spells`` filter may use.
#:
#: `SPELL_FILTER_KEYS` without `controller` -- `affects_player` already names
#: the caster -- and with ``power`` and ``toughness``: "You may cast creature
#: spells **with power 4 or greater** from the top of your library" (Thundermane
#: Dragon), a comparison in `walk._check_pt_keys`' shape. Only this filter takes
#: them, because only this reader matches an *object* rather than a card face:
#: `player_statics.library_top_cast_permissions` measures the top card where it
#: sits, its characteristic-defining abilities applied (604.3), and a `*/*`
#: answered off the printed face would be a 0 in every zone.
#:
#: ``colorless`` and ``any_of`` are Mystic Forge's: "You may cast **artifact
#: spells and colorless spells** from the top of your library" is a union of
#: two printed shapes, and "colorless" is zero colours (105.2c), which neither
#: `colors` (a membership test) nor `min_colors` (a floor) can say. Both are
#: read by `characteristics._matches_printed`, which the reader asks first.
#: A branch of ``any_of`` takes `LIBRARY_TOP_CAST_BRANCH_KEYS`.
LIBRARY_TOP_CAST_FILTER_KEYS = (SPELL_FILTER_KEYS - {"controller"}) | {
    "power",
    "toughness",
    "colorless",
    "any_of",
}

#: What one branch of a ``cast_from_library_top`` filter's ``any_of`` may use:
#: the printed keys only. `player_statics.library_top_cast_permissions` measures
#: ``power`` and ``toughness`` on the object at the top level and hands the
#: branches to `_matches_printed`, which does not read them -- so a size in a
#: branch would load and be ignored, a silently wider permission.
LIBRARY_TOP_CAST_BRANCH_KEYS = LIBRARY_TOP_CAST_FILTER_KEYS - {"power", "toughness"}

#: Keys a *static* ability's filter may use.  Deliberately smaller than the full
#: selector language: static filters are matched against printed characteristics
#: so that no static can depend on another static's output.
#:
#: ``face_down`` is not here, though no layer writes it. These filters read a
#: face-down permanent's printed face -- the hidden card -- so beside `types` it
#: would answer about the card and not the 2/2 shell (708.2); and `chars`
#: returns the shell before any static applies, so an `affects` naming
#: face-down permanents would load and reach none. Admitting it means reading
#: the shell in `characteristics._matches` and every reader below first.
STATIC_FILTER_KEYS = frozenset(
    {
        "exclude_self",
        "self_only",
        "controller",
        "types",
        "any_types",
        "not_types",
        "subtypes",
        # "Each other **non-Human** creature you control…" (Grumgully, the
        # Generous). The negation of `subtypes`, which the effect-side selector
        # language always had; read off the same printed-plus-recorded set, so
        # it is as safe here as `subtypes` is.
        "not_subtypes",
        "supertypes",
        "colors",
        # "**Colorless** creatures you control get +2/+2" (Forsaken Monument).
        # Zero printed colours, 105.2c; `true` only. Printed for `colors`'
        # reason, so it is as safe here as `colors` is.
        "colorless",
        "keywords",
        # "Creatures **without** flying or islandwalk can't attack."  The
        # negated form, which the effect-side selector language always had
        # and the static one did not.
        "not_keywords",
        # "**Nonbasic** lands don't untap during their controllers' untap
        # steps" (Back to Basics). The negation of `supertypes` above, added
        # for `not_keywords`' reason: the effect-side selector language always
        # had it and the static one did not. Not the same as a `not_types`
        # complement, which would be every permanent that is not a land.
        "not_supertypes",
        # "…with mana cost {0} or {1}". The printed cost, which no layer moves,
        # so it is as safe here as `types` is. See `mana.printed_cost_is`.
        "mana_cost",
        "tapped",
        # "Permanents you control **with counters on them** have ward {1}"
        # (Innkeeper's Talent). Board state no layer writes -- no static puts a
        # counter on anything -- so it is an input for `tapped`'s reason.
        "has_counters",
        "is_commander",
        # "Commander creatures you **own**."  903.3 makes ownership the relation
        # the commander rules use, and it is the one place where the printed
        # word is "own" rather than "control" on a *permanent* filter: a
        # commander an opponent has stolen is still one you own, and one you
        # have stolen is not one you own. Board state that no layer can touch --
        # `owner` is written when the object is made and `change_control` leaves
        # it alone -- so it is safe here for exactly the reason `controller` is.
        #
        # Writing `owner` **replaces** the defaulted `controller: "you"` rather
        # than adding to it; `characteristics._matches` says why, and
        # `costs._reduction_matches` has read the word that way all along.
        "owner",
        "is_token",
        "attacking",
        "blocking",
        # "Enchanted creature gets +2/+2".  Reads `attached_to`, which is board
        # state rather than a derived characteristic, so it cannot depend on
        # another static's output and belongs in this list rather than outside it.
        "attached",
        # The other end of the same relationship: "…as long as two or more
        # Equipment are **attached to it**" (Brass Knuckles), "+2/+2 for each
        # Aura and Equipment **attached to it**" (Strong Back). `attached` names
        # the host; this names the host's *other* attachments. The same board
        # state read the other way round, so it is safe here for `attached`'s
        # reason.
        "attached_to_host",
        # "Each creature that's **enchanted by an Aura you control** can't
        # attack you" (Eriette of the Charmed Apple). Whether any Aura -- or,
        # with `{"controller": ...}`, whose -- is attached to the permanent:
        # `attached_to` read from the host's end, and every half of the answer
        # is board state or a printed face, so it is safe here for `attached`'s
        # reason. `characteristics.enchanted_by` is the one reader.
        "enchanted_by",
        # "…for each Aura you control **that's attached to a creature**"
        # (Sage's Reverie), "+2/+2 for each Aura **attached to it**" (Kor
        # Spiritdancer): `enchanted_by` from the attachment's end, a filter in
        # this same language on the permanent it is attached to. `attached_to`
        # is board state no layer writes, and the host filter is held to this
        # list, so it is safe here for `attached`'s reason.
        "attached_to",
        # Soulbond: "as long as this creature is paired, **both** creatures
        # have…". `paired: true` matches the source while it has a partner, and
        # `paired_with_source: true` matches the partner. Board state like
        # `attached`, and safe for the same reason.
        "paired",
        "paired_with_source",
        # "Zurgo and Ojutai has hexproof as long as **it entered this turn**";
        # "If a creature you control **that entered this turn** would deal
        # damage, it deals twice that much damage instead" (Neriv, Heart of the
        # Storm). The one clause in this list that is not a characteristic and
        # not a *current* relationship but a fact about the turn behind the
        # permanent -- and it is admissible here for the reason
        # `permanents_entered_this_turn` is admissible in `STATIC_VALUE_KEYS`,
        # one step more safely than `tapped` is. An arrival is written into
        # `TurnLedger.permanents_entered` once, by `GameState.emit` folding
        # ENTERS_BATTLEFIELD, and no layer of the characteristics pipeline can
        # write to it; so it is a pipeline **input** exactly as `owner` and
        # `controller` are, and reading it cannot make one static depend on
        # another's output. Power is the contrast: it is an *output*, rewritten
        # by four of the layers, so it could never be let in on these terms --
        # and the entry below lets it in on quite different ones.
        #
        # "Printed characteristics" was always shorthand for "printed
        # characteristics plus board state no layer touches" -- `tapped`,
        # `attacking`, `is_token`, `owner` are all already here on that footing.
        # This is that same licence pointed at the turn ledger.
        "entered_this_turn",
        # "…for each creature you control **with power 4 or greater**" (Temur
        # Battlecrier), and the whole ferocious family beside it -- "as long as
        # you control a creature with power 4 or greater", "creatures with
        # toughness 2 or less". The only **derived** characteristic in this
        # list, and it is here under a restriction rather than as an exception.
        #
        # `entered_this_turn` one entry up got in by being an *input* no layer
        # writes; power cannot get in on those terms, because four layers
        # rewrite it and a static that read another static's P/T output is
        # exactly the cycle `check_static_constraints` exists to forbid. The
        # answer is not to widen the rule but to name a **fixed, earlier**
        # reading of power that no static can move:
        # `characteristics._base_pt` -- printed P/T, a copy exception's
        # replacement of it (707.9b), bestow's 0/0, and a face-down permanent's
        # 2/2 (707.2). No `animate`, no `set_pt`, no anthem, no +1/+1 counter,
        # no pump. The fixed order stays exactly as acyclic as it was, and
        # `_compute` opens by calling the same function, so the filter's answer
        # cannot drift from the pipeline's starting point.
        #
        # The cost is one sentence, and it is a sentence `keywords` in this list
        # already carries: a 3/3 pumped to 4 power by an anthem is not "a
        # creature with power 4 or greater" to a static, exactly as a creature
        # granted flying by Levitation does not have flying to one. The two
        # readers of this language that run *outside* the pipeline --
        # `triggers.matches_card_filter` and `cost_reduction._object_matches` --
        # read the fully derived number, as they already do for types and
        # keywords.
        "power",
        # The twin. One reader, one restriction, one set of tests: splitting
        # them would be two spellings of one clause and one of them untested.
        "toughness",
    }
)

#: Keys a static's ``affects`` may use: `STATIC_FILTER_KEYS` plus ``any_of``, a
#: union of whole static filters. "Skeletons you control and **other** Zombies
#: you control get +1/+1" (Death Baron) is two descriptions with `exclude_self`
#: on one of them only, and two statics would pump a creature that is both
#: twice. Each branch is matched by `characteristics._matches_wherever` as the
#: outer filter with the branch's keys added, so `exclude_self` is scoped to its
#: branch. Kept off `STATIC_FILTER_KEYS` itself, which also validates
#: `blockers`, `targeting`, `damage_source` and the counting filters -- readers
#: that would each need the recursion argued separately.
#:
#: And ``modified``: "Other **modified** creatures you control have vigilance
#: and trample" (Red XIII, Proud Warrior) -- a counter, an Equipment told by its
#: printed face, or an Aura the static's controller controls, all pipeline
#: inputs (`characteristics.is_modified_printed`). Affects only, because the
#: matcher behind `affects` is the one that answers it; the cost-reduction,
#: trigger and spell filters that share `STATIC_FILTER_KEYS` have their own.
#: ``mana_value`` is affects-only: "each artifact you control **with mana value
#: 4 or greater**" (Bello, Bard of the Brambles). The printed mana value with X
#: as 0 (202.3e), which no layer moves -- as printed as `mana_cost` -- written
#: as the cast lock's literal comparison, because a face matched alone has no
#: context to evaluate a value spec against.
#:
#: ``attacking_player`` is affects-only too: "Creatures **attacking your
#: opponents** have double strike" (Blast-Furnace Hellkite), "Each creature
#: that's attacking one of your opponents has trample" (Oviya, Automech
#: Artisan). The selector language's word for whom an attacker attacks --
#: ``"you"``, ``"opponent"``, ``"any"`` or ``"most_life"``, relative to the
#: static's controller, and always a *player*, never a planeswalker or battle
#: (506.2) -- read off `combat.attackers` and `combat.attacking_permanent`,
#: board state no layer writes, so it is a pipeline input for `attacking`'s
#: reason. Not its ``or_planeswalkers`` widening, which asks the walker's
#: derived types and so would read the pipeline's own output; and not the
#: ``{"binding": name}`` form, since a static binds nothing.
#:
#: ``derived_types`` is affects-only and `buff`-only: "**Nonartifact**
#: creatures get -1/-1" (The Flesh Is Weak). `true` makes the filter's type
#: clauses read the types layer 4 left rather than the printed face -- an
#: ordered read across layers, never a 613.8 dependency, handed to the anthem
#: step from `characteristics._compute`'s own working sets (ADR 0031). No
#: other static's reader holds those sets, so the loader refuses it elsewhere.
#:
#: ``min_colors`` is affects-only: "Other **multicolored** creatures you
#: control get +1/+0" (Rienne, Angel of Rebirth). Two or more colours, 202.2b,
#: which `colors` cannot say -- it is a membership test, so ``["W", "U"]``
#: matches a mono-white creature. Read by `characteristics._matches_printed`
#: off the same printed-plus-recorded colours `colors` reads, so it is as safe
#: here as `colors` is; kept off `STATIC_FILTER_KEYS`, whose other readers
#: (blockers, targeting, the counting filters) do not all answer it.
STATIC_AFFECTS_FILTER_KEYS = STATIC_FILTER_KEYS | {
    "any_of",
    "modified",
    "mana_value",
    "attacking_player",
    "derived_types",
    "min_colors",
}

#: The clauses `derived_types` changes the reading of: a filter carrying the
#: key and none of these would be a flag nothing reads.
DERIVED_TYPE_CLAUSES = frozenset(
    {"types", "any_types", "not_types", "subtypes", "not_subtypes", "supertypes", "not_supertypes"}
)

#: Who a filter's ``owner`` (or ``controller``) may name, relative to the source.
_FILTER_PLAYERS = ("you", "opponent")


#: The two "of the chosen …" substitutions a static filter may carry.
_CHOSEN_QUALITY_KEYS = ("chosen_type_of", "chosen_color_of")


#: Ops that take an object out of the zone an ability was activated from.
#: Unearth's `put_onto_battlefield`, and the three other destinations a card
#: could plausibly be sent to by its own ability.
SOURCE_MOVING_OPS = frozenset({"put_onto_battlefield", "exile", "return_to_hand", "put_on_top"})

#: The ops a `replace_lose_game` static's `effects` may run.
#:
#: The replacement is applied inside the state-based actions and inside the
#: `lose_game` op's `sba.declare_loss`, and neither can suspend for a decision:
#: so only ops that never ask one, and `exile` only of the source itself
#: (`_compile_static` checks that). A card whose replacement does more -- Lich's
#: Mirror's shuffle and draw -- widens this when it is built.
REPLACE_LOSE_GAME_OPS = frozenset({"exile", "set_life_total"})


#: Which trigger a ``{"was_cast": …}`` clause may hang from.
#:
#: 603.6e's "if it was cast" is a fact about the arrival of the permanent the
#: ability is *on*, and the condition is evaluated with the ability's own source
#: (`triggers._matches` passes ``source=obj.oid``). Every other home for it is a
#: card that loads clean and plays wrong, in one of two directions:
#:
#: * on ``permanent_enters`` -- "whenever **another** creature enters, if it was
#:   cast" -- it answers about the trigger's own permanent, not the one that
#:   entered, so the clause reads a fact about an unrelated object;
#: * anywhere else (a spell's own effects, an activated ability, a dies trigger)
#:   it asks a permanent that has not entered anything on this trip, and reads a
#:   flat ``False`` for ever.
WAS_CAST_TRIGGERS = frozenset({"self_enters"})


#: Ways a card may say how much less it costs.  ``count`` is "{1} less for each
#: X"; ``total_power`` is Ghalta's "the total power of creatures you control";
#: ``amount`` is a flat "{3} less", which only means anything gated on a
#: ``condition`` -- an ungated flat reduction is a smaller printed cost;
#: ``greatest_mana_value`` is Visions of Glory's "the greatest mana value of a
#: commander you own", a **maximum** rather than a sum and so its own key --
#: written as a `count` or a `total_power` it would add two partners' mana
#: values together and quietly hand out a bigger discount than the card says.
#: ``greatest_count`` is Cavern-Hoard Dragon's "the greatest number of artifacts
#: **an opponent** controls" -- what `count` is to `greatest_mana_value`'s
#: `total_mana_value`, one axis over: the tally is taken per player and
#: maximised, because a reduction filter's ``controller: "opponent"`` names
#: every opponent at once and so `count` is their **sum**. Its own key for the
#: sharpest reason on this list: at a pod of four, three opponents with two
#: artifacts each read {6} where the card says {2}, and in a two-player game
#: the two numbers are identical -- so the wrong key is invisible until a pod.
#: ``energy_spent_this_turn`` is Blaster Hulk's "{1} less for each {E} you've
#: paid or lost this turn": not a board count at all but the per-turn ledger the
#: value leaf of the same name reads, taking a player spec rather than a
#: filter. A ledger is answerable at pricing time -- it is written only by
#: `GameState._tally`, never by anything on the stack.
#: ``creatures_died_this_turn`` is Blood for the Blood God!'s "{1} less for
#: each creature that died this turn": the same per-turn ledger the value leaf
#: of the same name reads (keyed by the creature's controller as it died), so
#: it takes a player spec -- ``"all"`` for any controller. `count` is the near
#: miss and cannot say it: a dead creature is no longer on the battlefield.
#: ``opponents_attacked_this_turn`` is Battlefront's "{1} less to cast for each
#: opponent you attacked this turn" (Own the Day): the value leaf of the same
#: name, off `TurnLedger.seats_attacked`, so it takes a player spec. A ledger
#: written by attack declarations, never by anything on the stack.
#: ``distinct_mana_values`` is Eris, Roar of the Storm's "for each **different**
#: mana value among instant and sorcery cards in your graveyard": a count of
#: printed mana values rather than of cards, so two instants of mana value 2
#: are one, where `count` would read two.
COST_REDUCTION_KEYS = frozenset(
    {
        "count",
        "creatures_died_this_turn",
        "distinct_mana_values",
        "energy_spent_this_turn",
        "greatest_count",
        "opponents_attacked_this_turn",
        "total_power",
        "amount",
        "greatest_mana_value",
        "total_mana_value",
    }
)

#: Zones a cost reduction's filter may count.  **Imported** from
#: `costs.REDUCTION_ZONES`, which is what actually walks them, rather than
#: restated here: this was a hand-copied mirror, and a mirror of a list is a list
#: that will one day disagree with the code it mirrors -- a zone this file
#: accepted and `_reduction_zone_oids` did not walk would load and match nothing.
#: `total_power` is battlefield-only whatever this says -- see below.
COST_REDUCTION_ZONES = REDUCTION_ZONES

#: "Costs **{2}** less for each …": the generic each unit of a counting head is
#: worth, beside that head. Omitted, a unit is {1}.
COST_REDUCTION_EACH = "each"

#: "This spell costs {2} less to cast **if it targets** an attacking creature"
#: (Ephara's Dispersal): a second gate beside ``condition``, a reduction filter
#: matched against the objects the cast chose as targets (601.2f -- the total
#: cost is determined after targets are announced). A card-level
#: `cost_reduction` only; an ability's or a graveyard cast's `mana_reduction` is
#: priced by readers that never see a target tuple.
COST_REDUCTION_TARGETING = "targeting"

#: "This ability costs {2} less to activate if it targets **two creatures you
#: control**" -- Wayta, Trainer Prodigy. The ``targeting`` gate asked of
#: **every** object target rather than any one: the first of Wayta's two
#: targets is always a creature you control, so the any-match reading would
#: discount every activation. On an activated ability's `mana_reduction` only,
#: which `costs.ability_mana` prices with the activation's targets.
COST_REDUCTION_TARGETING_EACH = "targeting_each"

#: The filter keys a reduction's ``targeting`` clause refuses. ``zone`` because
#: the pool is the target tuple, not a zone; ``self_only`` and ``exclude_self``
#: because a spell never targets itself (115.5); and ``any_of`` is accepted, the
#: same disjunction the counting filters use.
COST_REDUCTION_TARGETING_REFUSED_KEYS = frozenset({"zone", "self_only", "exclude_self"})

#: Extra filter keys a cost reduction accepts on top of `STATIC_FILTER_KEYS`.
#:
#: ``zone`` is the only one left. ``owner`` was here alone, on the grounds that a
#: static applies to permanents "where control is the question" -- and Inspiring
#: Leader is the card that showed that reasoning was about *most* statics rather
#: than all of them. "Commander creatures you own have …" is a permanent filter
#: whose printed word is "own", and 903.3 is why: on a commander, ownership is
#: the relation the rules use. So ``owner`` moved into `STATIC_FILTER_KEYS` and
#: is listed here no longer; it is still spelled and read the same way, which is
#: what made the move a one-line change rather than a second dialect.
#:
#: What a reduction kept is the *reason* it wanted the word first: reading the
#: command zone, where "a commander you own on the battlefield or in the command
#: zone" still counts the commander an opponent stole from you.
#: ``any_of`` is the second, and it is a *disjunction* rather than a
#: characteristic: "the total mana value of **historic** permanents you control.
#: (Artifacts, legendaries, and Sagas are historic.)" -- Excalibur, Sword of
#: Eden. Every other key in a reduction filter is ANDed, so historic is
#: unsayable without it -- ``{"types": ["Artifact"], "supertypes":
#: ["Legendary"], "subtypes": ["Saga"]}`` matches only a permanent that is all
#: three at once, which nothing is. ``any_types`` is an or over *types* alone
#: and reaches neither a supertype nor a subtype.
#:
#: Spelled as the effect-side selector language already spells it (Lost to
#: Legend's target line is exactly this shape), so one printed word has one
#: spelling wherever it is written.
#:
#: ``modified`` is the third: "for each **modified** creature you control"
#: (Walking Skyscraper). 700.9 is a disjunction over three relations -- a
#: counter, an Equipment, an Aura you control -- and `has_counters` and
#: `enchanted_by` reach only two of them, so an `any_of` of those would leave
#: the Equipped creature uncounted. Read by `cost_reduction._object_matches`
#: through `is_modified_printed`, the static filter's own reader.
COST_REDUCTION_FILTER_KEYS = frozenset({"zone", "any_of", "modified"})

#: Filter keys a cost reduction *refuses*, though a static ability accepts them.
#:
#: Each names a relation to one particular permanent -- the thing the source is
#: attached to, or its soulbond partner -- and a reduction counts a board. On a
#: static's `affects` that relation is the whole point ("enchanted creature gets
#: +2/+2"); in a `count` it asks how many permanents are the one permanent, an
#: answer of nought or one that no printed reduction is about. They were
#: accepted and silently ignored before `costs._reduction_matches` learned to
#: read the rest of the list, and being refused is the safer half of that fix:
#: a key that means nothing here should say so at load time rather than price
#: an ability off a filter nobody honoured.
#:
#: `attached_to_host` and `attached_to` join them for the near reason rather
#: than the same one: counting a permanent's attachments *is* a number a
#: reduction could price off, but `costs._reduction_matches` does not read the
#: keys, so one written there would load and be ignored -- the quiet failure
#: this list exists to convert into a load-time refusal. They belong here until
#: a printed card asks for one and `_reduction_matches` is taught the word.
COST_REDUCTION_REFUSED_FILTER_KEYS = frozenset(
    {"attached", "attached_to_host", "attached_to", "paired", "paired_with_source"}
)

#: Condition heads a *cost* reduction may use.
#:
#: A reduction is evaluated while deciding what is castable or activatable --
#: before the spell is on the stack and before any cost is paid -- so the four
#: cast-variant flags (`kicked`, `evoked`, `overloaded`, `cast_from_graveyard`)
#: are not merely useless here, they read ``False`` every time and would give a
#: card a discount clause that can never fire.  Refused rather than allowed to
#: load, because nothing on a board would ever say so.
#:
#: `cast_during` is the fifth and the worst of them, so it is absent for both
#: reasons at once: the phase stamp is written as the spell goes on the stack,
#: which has not happened yet, and a card being priced for its *second* cast
#: still carries the stamp from its first -- so this one would not read a
#: harmless ``False``, it would read a stale ``True``.
COST_CONDITION_HEADS = frozenset(
    {
        "all",
        "any",
        "not",
        "cmp",
        "left",
        "right",
        "exists",
        "is_your_turn",
        "has_city_s_blessing",
        "is_monarch",
        "no_monarch",
        "combat_damage_by",
        # Avenge. Player state kept across turns by the cleanup step, so it
        # needs nothing on the stack and reads the same offered and charged.
        "attacked_you_last_turn",
        # Both read the reduction's own source, which is a real object at
        # pricing time: the permanent whose ability is being activated, or the
        # card in the graveyard being cast.
        "zone_is",
        "has_flag",
    }
)


#: Comparisons a static's "as long as..." clause may use.
STATIC_CONDITION_OPS = frozenset({">=", "<=", ">", "<", "=", "==", "!="})

#: The forms a static's condition may take, one per node.
STATIC_CONDITION_HEADS = (
    "counters",
    "all",
    "any",
    "not",
    "exists",
    "is_your_turn",
    "has_city_s_blessing",
    "cmp",
    # "Attached permanents with reconfigure aren't creatures" (702.151d).
    # `attached_to` is a field the `attach` primitive writes, so it is a
    # pipeline input like a counter and no layer can change it. Distinct from
    # the `attached` *filter* key, which points the other way -- at the
    # permanent this one is attached to.
    "is_attached",
    # "As long as this creature is monstrous, it has hexproof and
    # indestructible" (Fleecemane Lion). `GameObject.monstrous` is a field only
    # the `monstrosity` op writes (bumping `char_version`) and only a zone
    # change clears, so it is a pipeline input like a counter. Not `has_flag`:
    # monstrous is deliberately its own field, outside `flags`.
    "is_monstrous",
    # "As long as the top card of your library is black". A pipeline *input*
    # for the same reason a zone count is -- nothing in the characteristics
    # pipeline can change what is on top of a library -- but a strictly
    # sharper question than `exists` over the library, which asks whether any
    # black card is anywhere in ninety-nine and is nearly always true.
    "top_of_library",
    # "Unless that player is the monarch" (Fall from Favor). `GameState.monarch`
    # is player state, a pipeline input exactly as the city's blessing is, and
    # the designation moving bumps `char_version`. Takes a player spec, and
    # `AFFECTED_CONTROLLER` among them -- see `characteristics`.
    "is_monarch",
    # "Rhonas can't attack or block unless you control another creature with
    # power 4 or greater." `exists` over the board's **current** characteristics
    # -- not a pipeline input, so admitted only on the rule-modifying statics
    # in `STATIC_DERIVED_CONDITION_EFFECTS`, read outside the pipeline.
    "exists_derived",
    # "As this enters, choose Mardu or Jeskai. • Mardu — <static>" (Windcrag
    # Siege). The word `set_flag` wrote on the static's own source. A pipeline
    # *input* exactly as a counter is: `GameObject.flags` is object state that
    # only `set_flag` writes and only a zone change clears, and nothing in the
    # characteristics pipeline reads or writes it, so no static can come to
    # depend on another static's output through it.
    "has_flag",
    # "During each opponent's end step, you may cast spells as though they had
    # flash" (Final-Word Phantom). `GameState.step` is turn state, a pipeline
    # input exactly as whose turn it is: no layer writes it, and `turn.advance`
    # bumps `char_version` as it moves, so a cached answer cannot outlive the
    # step. The effect-level leaf of the same name and spelling, `STEP_NAMES`.
    "step_is",
)

#: The static effects whose condition may read *derived* characteristics
#: (`exists_derived`). Their readers -- `player_statics.attack_forbidden` and
#: `block_forbidden` at declaration, one creature at a time, and
#: `player_casts_as_though_flash` at cast legality -- ask outside the
#: characteristics pipeline, so the derived board is finished when they look at
#: it. A layered static reading it would read another static's output, which
#: ADR 0001 refuses.
STATIC_DERIVED_CONDITION_EFFECTS = frozenset({"cant_attack", "cant_block", "cast_as_though_flash"})

#: Each word a static's ``defending`` may take, and the one effect it is a
#: clause of. Read relative to the static's controller by
#: `player_statics._defending_seats`.
DEFENDING_WORDS = {
    "opponent_most_life": "attacks_if_able",
    "attacked_you_last_turn": "attack_despite_defender",
}

#: The static effects whose reader evaluates the condition once per affected
#: permanent, and so may carry the `AFFECTED_CONTROLLER` player spec. Anywhere
#: else the condition is asked once per static with no permanent in hand, so the
#: loader refuses it rather than let it load and mean nothing.
STATIC_AFFECTED_CONDITION_EFFECTS = frozenset({"skip_untap_step"})

#: Player specs a static's `is_monarch` leaf may name.
STATIC_MONARCH_PLAYERS = frozenset(
    {"you", "opponent", "each_opponent", "each_player", "all", AFFECTED_CONTROLLER}
)

#: Player specs a `control` static's `controller` may name: ``"you"`` is the
#: static's controller (Control Magic), ``"monarch"`` whoever holds
#: `GameState.monarch` as the static is read (Fealty to the Realm).
STATIC_CONTROL_PLAYERS = frozenset({"you", "monarch"})

#: Zones a static's *counting* filter may name.  The stack is absent: a static
#: is read while the pipeline computes characteristics, including for objects
#: that are themselves resolving, and "how many spells are on the stack" would
#: change under a card mid-resolution.
STATIC_COUNT_ZONES = frozenset({"battlefield", "graveyard", "hand", "exile", "library", "command"})

#: Keys a static's *counting* filter may use -- the selection keys, plus the
#: zone.  ``affects`` and ``blockers`` deliberately do not get ``zone``: they
#: pick out permanents the static applies to, and there are no permanents
#: outside the battlefield, so a zone there would load and match nothing.
#: ``name`` is here and deliberately *not* in ``STATIC_FILTER_KEYS``. "…unless
#: you control a creature named Advocate of the Beast" is a question the
#: condition asks about the board; "each creature named X gets +1/+1" is not a
#: card, so `affects` has no use for it and allowing it there would only invite
#: one.
STATIC_COUNT_FILTER_KEYS = STATIC_FILTER_KEYS | {"zone", "name"}

#: Keys a static *magnitude's* ``{"count": …}`` may use: the counting filter
#: plus ``any_of``, a union of whole counting filters. "+1/+1 for each creature
#: you control with **base power or toughness 1**" (Sword of the Squeak) is
#: an *or* across two keys, and a creature that is both is one creature: two
#: counts summed would count a 1/1 twice, and the language has no subtraction
#: to take the overlap back out. Each branch is matched as the outer filter
#: with the branch's keys added, by the same `characteristics._matches_wherever`
#: recursion `affects` already uses, so a branch reads exactly what the outer
#: filter could -- base P/T included -- and nothing else.
#:
#: Battlefield only, and the `count` leaf only: the other counting positions
#: (`exists`, `counters_on`, `mana_symbols`, the per-player counts, an entering
#: count) keep `STATIC_COUNT_FILTER_KEYS`, because their readers would each need
#: the recursion argued separately. `STATIC_FILTER_KEYS` is untouched, so no
#: static gains a way to read another static's output.
STATIC_VALUE_COUNT_FILTER_KEYS = STATIC_COUNT_FILTER_KEYS | {"any_of"}

#: ...and once it names a zone other than the battlefield, only these.  A card
#: in a graveyard has a printed face and an owner; it is not tapped, attacking,
#: attached to anything or a token, so those keys are refused here rather than
#: loading and silently matching nothing.
STATIC_ZONE_FILTER_KEYS = frozenset(
    {
        "zone",
        "controller",
        # A card in a graveyard has no board state, but it does have a name.
        "name",
        "types",
        # The or-of-types question, for the same reason `SPELL_FILTER_KEYS` has
        # it: Glamdring's "+1/+0 for each instant **and** sorcery card in your
        # graveyard" counts two types, and `types` is a conjunction that would
        # have counted zero. Without this the card can only be written as two
        # statics summed, which is correct arithmetic (no card is both) and one
        # more ability than the printed line has.
        "any_types",
        "not_types",
        "subtypes",
        "supertypes",
        "colors",
        "keywords",
        "not_keywords",
        # A card in a graveyard has a printed cost, too.
        "mana_cost",
    }
)


#: Player specs a static's per-player life leaf may name.  Smaller than the
#: effect-side list: `active_player` and the binding forms read something that
#: is not settled while characteristics are being computed.
STATIC_LIFE_PLAYERS = frozenset({"you", "opponent", "each_opponent", "each_player", "all"})

#: The per-player life leaves.  Safe inside a static for the same reason a zone
#: count is: a life total is a pipeline *input*, and nothing in the fixed-order
#: characteristics pipeline can change one.
STATIC_LIFE_KEYS = frozenset({"min_life_of", "max_life_of"})

#: The per-player poison leaf -- corrupted, "as long as an opponent has three or
#: more poison counters". A poison count is an input for a life total's reason,
#: and takes the same player specs.
STATIC_POISON_KEYS = frozenset({"max_poison_of", "total_poison_of"})

#: The poison headcount -- "+1/+1 for each opponent who has three or more poison
#: counters". Each player is measured alone against ``at_least``, so it is a
#: mapping, not a bare player spec, and takes the life leaves' players in it.
STATIC_POISONED_PLAYERS_KEYS = frozenset({"players_with_poison"})

#: The mana-pool leaf -- Omnath, Locus of the Void's "+1/+1 for each unspent
#: mana you have". The pool is player state like a poison count: only mana
#: being added, spent or emptied writes it, never a layer, and each of those
#: funnels bumps `char_version`. Takes the life leaves' player specs.
STATIC_MANA_POOL_KEYS = frozenset({"unspent_mana_count"})

#: The per-turn cast leaf -- Captain Mar-Vell, Space-Born's "as long as an
#: opponent has cast a spell this turn, you may cast spells as though they had
#: flash". `TurnLedger.spells_cast` is written only by `GameState._tally`
#: folding SPELL_CAST and emptied only by the cleanup step, never by a layer,
#: and both funnels bump `char_version`, so it is a pipeline input on a poison
#: count's terms. Takes the life leaves' bare player specs, or the effect side's
#: typed `{"player", "filter"}` form -- Lyse Hext's "two or more noncreature
#: spells" -- matched on the printed faces in `TurnLedger.spells_cast_ids`,
#: which the same fold writes beside the count.
STATIC_SPELLS_CAST_KEYS = frozenset({"spells_cast_this_turn"})

#: The per-turn death leaf -- Gorma, the Gullet's "for each creature that died
#: under your control this turn". `TurnLedger.creatures_died` is written only by
#: `GameState._tally` folding DIES, keyed by the creature's controller as it
#: died, and emptied only by the cleanup step, never by a layer, and both
#: funnels bump `char_version`. So it is a pipeline input on
#: `spells_cast_this_turn`'s terms, and takes the same bare player specs.
STATIC_DEATHS_KEYS = frozenset({"creatures_died_this_turn"})

#: The per-turn draw leaf -- Knowledge Is Power's "creatures you control get
#: +X/+X, where X is the number of cards you've drawn this turn".
#: `GameState.cards_drawn_this_turn` is written only by `primitives.draw_cards`
#: and emptied only by the untap step, never by a layer, and both funnels bump
#: `char_version`. So it is a pipeline input on `creatures_died_this_turn`'s
#: terms, and takes the same bare player specs.
STATIC_DRAWS_KEYS = frozenset({"cards_drawn_this_turn"})

#: The per-turn life-gain leaf -- Oathsworn Vampire's "you may cast this card
#: from your graveyard if you gained life this turn", a `cmp` `>` 0.
#: `TurnLedger.life_gained` is written only by `GameState._tally` folding
#: LIFE_GAINED and emptied only by the cleanup step, never by a layer, and both
#: funnels bump `char_version`. So it is a pipeline input on
#: `creatures_died_this_turn`'s terms, and takes the same bare player specs.
STATIC_LIFE_GAINED_KEYS = frozenset({"life_gained_this_turn"})

#: The per-turn life-loss leaf -- Abaddon the Despoiler's "mana value X or less
#: …, where X is the total amount of life your opponents have lost this turn".
#: `TurnLedger.life_lost` is written only by `GameState._tally` folding
#: LIFE_LOST and emptied only by the cleanup step, never by a layer, and both
#: funnels bump `char_version`. So it is a pipeline input on
#: `life_gained_this_turn`'s terms, and takes the same bare player specs.
STATIC_LIFE_LOST_KEYS = frozenset({"life_lost_this_turn"})


#: Every leaf a static ability's magnitude may use -- a `buff`'s `power`, a
#: `set_pt`, a `spell_cost_reduction`'s `amount`, either side of a `cmp`.
#:
#: A **fourth** language, and much smaller than the effect-side `VALUE_KEYS`:
#: every leaf here reads a pipeline *input*, because anything reading a derived
#: characteristic would let one static depend on another's output and the fixed
#: order of layers-lite has no way to resolve that. Named rather than built
#: inline so the authoring packet can show it -- a worker shown `value_keys` and
#: not this one reads the effect-side list as the whole language, which is how
#: Door of Destinies came to be filed as a gap.
#: `times` is the one leaf here that does not *measure* anything: it multiplies
#: the others, for "+2/+2 for each Equipment you control" (Swordsman's Steel) --
#: a count with a step bigger than one. Two `buff` statics are not the
#: alternative they look like, since a static carries no `effects` and so it
#: would be two abilities claiming one printed line, which the residual gate
#: exists to refuse. Same spelling and shape as the effect-side `times`.
#: `starting_life_of` and `sum` arrived together, for Righteous Valkyrie: "as
#: long as you have at least 7 life more than your starting life total" is
#: ``life >= starting + 7``, a comparison against a *sum*, and every printed
#: threshold on a starting life total has that shape. A starting life total is
#: written once when the seat is created, so it is a pipeline input on stronger
#: terms than a life total; `sum` adds leaves that are all inputs, so it is safe
#: for the reason `times` is.
#: `greatest_commander_mana_value` is Tangleweave Armor's "the greatest mana value
#: among your commanders", read off the printed cards wherever they are.
#: `extreme_value` is Dragon Man, Reformed Robot's "the greatest mana value among
#: noncreature permanents you control and noncreature cards in your graveyard":
#: the effect side's leaf held to ``of: "mana_value"``, a printed number, over
#: static counting filters or a `union` of them.
#: `commander_casts_this_game` is Commander's Insignia's "+1/+1 for each time
#: you've cast your commander from the command zone this game": the effect
#: side's 903.8 tally, held to "you". `Player.commander_tax` is written only by
#: a cast from the command zone, never by a layer, so it is a pipeline input.
#: `distinct` is delirium's "four or more card types among cards in your
#: graveyard": the effect side's leaf held to ``of: "card_type"`` over a counting
#: filter off the battlefield, where a card's types are its printed face's and no
#: layer can change them.
#: `exiled_card_power` is Drach'Nyen's "+X/+0, where X is the exiled card's
#: power": the power of the last card linked to this source by its own exile
#: (607.2a, `exiled_cards`) that is still in exile, read off the card there
#: with its characteristic-defining abilities (604.3) as Duplicant's size is.
#: ``"self"`` only. A pipeline input: the link is written by `link_exiled` and
#: the card's characteristics in exile are its printed ones.
#: `greatest_noted_exile_mana_value` is Bell Borca's "power is equal to the
#: greatest number noted for it this turn": the largest mana value this
#: permanent's `note_exiled_mana_value` static noted this turn, 0 with none.
#: ``"self"`` only. A pipeline input: `zones.note_exiled_mana_value` writes it
#: and the cleanup step empties it.
STATIC_VALUE_KEYS = (
    frozenset(
        {
            "const",
            "count",
            "times",
            "sum",
            "mana_symbols",
            "counters_on",
            "permanents_entered_this_turn",
            "starting_life_of",
            "greatest_commander_mana_value",
            "commander_casts_this_game",
            "extreme_value",
            "distinct",
            "exiled_card_power",
            "greatest_noted_exile_mana_value",
        }
    )
    | STATIC_LIFE_KEYS
    | STATIC_POISON_KEYS
    | STATIC_POISONED_PLAYERS_KEYS
    | STATIC_MANA_POOL_KEYS
    | STATIC_SPELLS_CAST_KEYS
    | STATIC_DEATHS_KEYS
    | STATIC_DRAWS_KEYS
    | STATIC_LIFE_GAINED_KEYS
    | STATIC_LIFE_LOST_KEYS
    | PER_PLAYER_COUNT_KEYS
)


#: Ops a mana ability's rider may use -- "this land deals 1 damage to you".
#:
#: A mana ability is activated inside cost payment and **must never stop to
#: ask**: there is no stack to put a decision on and no priority window to
#: answer it in, so an op that yields would hang the payment solver mid-tap.
#: These six change a number and return. Anything else is refused at load, which
#: is the difference between a card that will not compile and a game that locks
#: up the first time somebody taps a Talisman.
#: The classes of activated ability an `ability_cost_reduction` or
#: `ability_cost_increase` may name.
#:
#: Each is a question the engine can actually answer about a compiled
#: `Ability` -- `equip` reads `Ability.is_equip`, `boast` reads
#: `Ability.is_boast` (Dragonkin Berserker), `any` is every activated
#: ability ("the first activated ability you activate", Professor Hojo), and
#: `non_mana` is every activated ability that is not a mana ability, read
#: against `Ability.is_mana_ability` (Tithe Taker's "unless they're mana
#: abilities", 605) -- and a class with no marker behind it would load and
#: match nothing, which is the printed line silently not happening.
ABILITY_CLASS_KEYS = frozenset({"equip", "boast", "any", "non_mana"})

#: The activation restriction every boast ability prints (702.142a), "activate
#: only if this creature attacked this turn"; `once_each_turn` is the other
#: half. An ability declaring `is_boast` carries exactly this `condition`.
BOAST_CONDITION = {
    "exists": {"attacked_this_turn": True, "self_only": True, "zone": "battlefield"}
}

#: The `targeting` keys an `ability_cost_reduction` with
#: `first_during_your_turn` may read. "The **first** activated ability … that
#: targets a creature you control" asks about earlier activations too, whose
#: targets may since have changed or left; each is matched against the
#: snapshot `Game._activate` filed in `TurnLedger.targeted_activations` -- its
#: controller, card types and subtypes as it was targeted -- so only those can
#: be asked. The same keys are all a `first_each_turn` static's `affects` may
#: read, matched on the source snapshots in `TurnLedger.ability_sources`.
FIRST_ACTIVATION_TARGETING_KEYS = frozenset({"controller", "types", "subtypes"})


#: ``delayed_trigger`` asks nothing either: it installs a subscription and
#: returns, and the delayed half goes on the stack later like any other
#: trigger -- Yuna, Grand Summoner's "When you next cast a creature spell this
#: turn…". `_split_mana_rider` refuses the ``subject`` and ``recipient`` that
#: would name an object the activation has none of.
MANA_RIDER_OPS = frozenset(
    {
        "damage",
        "lose_life",
        "gain_life",
        "add_poison",
        "add_counters",
        "remove_counters",
        "delayed_trigger",
    }
)


#: Value forms a mana ability's ``amount`` may NOT use.
#:
#: A mana ability is activated inside cost payment, with nothing on the stack:
#: there is no X, no target, no trigger binding and no enclosing loop. Each of
#: these would evaluate to 0 and make a card that silently produces no mana, so
#: they are refused at load rather than at the table.
MANA_AMOUNT_FORBIDDEN = frozenset({"x", "target", "binding", "loop_value"})


#: The ops that read a ``counters`` map -- "return it to the battlefield **with a
#: -1/-1 counter on it**" (persist), "…**with a vigilance counter and a lifelink
#: counter on it**" (Gilraen).  Both are clauses about a permanent *arriving*,
#: which is why they belong to the ops that put one there and to nothing else.
#: `look_at_top` is the third -- "it enters with three additional +1/+1 counters
#: on it" (Turntimber Symbiosis) -- whose counters are a true enters-with, put
#: on inside the arrival; see `zones.move_object`. `spell_enters_with_counters`
#: is the other true one, promised to a spell on the stack (Yuna, Grand
#: Summoner) and cashed on the same placement. `create_token` is the last --
#: "the token enters with X +1/+1 counters on it" (Printlifter Ooze) -- whose
#: amounts are value expressions handed to the token's own arrival.
COUNTERS_ON_ARRIVAL_OPS = frozenset(
    {
        "create_token",
        "return_from_graveyard",
        "put_onto_battlefield",
        "look_at_top",
        "spell_enters_with_counters",
    }
)


#: The ops that read ``host_named``: "return … to the battlefield **attached to
#: that token**" (Forum Filibuster, Gift of Immortality, Unfinished Business),
#: a selector naming the host, which each arriving Aura must be able to enchant
#: -- `zones.offer_named_host`. Every other arrival of an Aura chooses its host
#: -- `zones.offer_aura_host`.
HOST_NAMED_OPS = frozenset({"return_from_graveyard", "put_onto_battlefield"})

#: The ops that read an effect-level ``total_mana_value``: a cap on the **sum**
#: of the printed mana values an untargeted pick takes, asked one card at a
#: time by `ops_cards._pick_within_total_mana_value`. `look_at_top` is Ao, the
#: Dawn Sky's "any number of nonland permanent cards with total mana value 4 or
#: less from among them"; `return_from_graveyard` is Technomancer's "return any
#: number of artifact creature cards with total mana value 6 or less from your
#: graveyard", chosen on resolution so the cards its own mill binned are
#: eligible. The target key of the same name is the targeted spelling, chosen
#: as the ability is put on the stack.
TOTAL_MANA_VALUE_OPS = frozenset({"look_at_top", "return_from_graveyard"})

#: The keys an arrival's ``aura_host`` filter may use: "Only **creatures** can
#: be enchanted this way" (Retether). It narrows the host an arriving Aura
#: chooses (`zones.offer_aura_host`) to the permanents also matching it, so it
#: is read on the ops in `HOST_NAMED_OPS` and describes a permanent by what it
#: is and who controls it -- nothing about the arrival, a binding or a target,
#: which would make it a named host rather than a restriction on a choice.
AURA_HOST_KEYS = frozenset(
    {
        "controller",
        "types",
        "any_types",
        "not_types",
        "subtypes",
        "not_subtypes",
        "supertypes",
        "colors",
    }
)

#: The one non-string ``counter`` an ``add_counters`` may name: "the same
#: **kind** of counters" (Captain Marvel, Apex Avenger), the kind the
#: triggering placement put. Only `counter_placed` binds a ``counter``, so the
#: loader allows it on that trigger's effects and nowhere else; anywhere else
#: the binding is absent and the op would put nothing, silently.
PLACED_COUNTER_KIND = {"binding": "counter"}


#: Target kinds whose chosen ref can be a **player**, so ``{"target": "t1"}``
#: means something as a player spec. ``"any"`` is here because "any target" is
#: creatures, planeswalkers *and* players (115.4) -- a damage op reads the ref
#: kind and does the right thing with either.
PLAYER_TARGET_KINDS = frozenset({"player", "any"})

#: Target kinds whose chosen ref always has a **controller**, so
#: ``{"controller_of_target": "t1"}`` means something. Disjoint from
#: :data:`PLAYER_TARGET_KINDS`, and deliberately so: exactly one of the two keys
#: is right for any given target spec, which is what makes the pair a checkable
#: choice instead of two ways to be wrong. An ability on the stack has a
#: controller as a spell does (113.8), so the two stack kinds that reach one
#: are here -- "Its controller loses life…" after Deny the Witch counters a
#: spell *or* an ability. `select_players` reads the seat off the stack item,
#: or off `EffectContext.stack_controllers` once the counter has removed it.
CONTROLLED_TARGET_KINDS = frozenset(
    {
        "permanent",
        "spell",
        "card_in_graveyard",
        "card_in_exile",
        "spell_or_ability",
        "ability_on_stack",
    }
)


#: The ops that can put the permanent they make into combat.
ATTACKING_OPS = frozenset({"create_token", "copy_permanent", "put_onto_battlefield"})

#: Player specs that can name **more than one** seat. Fine for "each opponent
#: loses 1 life"; never right for ``attacking``, which is one creature pointed
#: at one player. ``"opponent"`` is here because a pod makes it three of them --
#: the reading that is invisible in a two-player game and wrong everywhere else.
PLURAL_PLAYER_SPEC_NAMES = frozenset({"opponent", "each_opponent", "each_player", "all"})


#: The clauses an *event-watching* delayed ability may carry (603.7).
#:
#: A subset of `TriggerSpec`, and the omissions are the point. Everything left
#: out is answered off the :class:`GameObject` hosting the ability, and a
#: delayed ability has none: `source: "self"` and `filter` are read off the
#: permanent that prints the trigger (`triggers.matches_card_filter` takes it as
#: `ability_source`), and `max_per_turn` is counted per `(permanent, ability
#: index)` by `triggers._queue`, which a delayed ability never reaches. Accepting
#: any of them would load a card whose printed restriction silently does nothing
#: -- the exact failure `_validate_effect` exists to stop.
#:
#: The pure event filters -- `counter`, `nth`, `not_cause`, `mana_ability`,
#: `defending` -- are left out because no card asks for them here, not because
#: they could not work. `_delayed_matches` gains a line each when one does.
DELAYED_TRIGGER_KEYS = frozenset({"event", "controller", "condition", "subject", "recipient"})
