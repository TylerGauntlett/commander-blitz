"""Generate ``docs/card-dsl-reference.md`` -- the DSL's vocabulary, held to the engine.

    python scripts/gen_dsl_reference.py --write    rewrite the reference
    python scripts/gen_dsl_reference.py --check    exit 1 if it is stale or the map drifted

``docs/card-dsl.md`` used to open with "139 of them" above a hand-kept op table,
and every one of those numbers was wrong within a release: an op registered by
``/extend-dsl`` lands in ``OPS`` and nowhere else, so the prose kept describing a
smaller language than the one that shipped. The same drift hit every other
family -- selectors, values, conditions, statics -- each with its own count and
its own list, none of them checked.

So the **names** here are read off the engine's own registries and enums, and
only the **descriptions** are written by hand, in the maps below. The two are
held together in both directions: a name the engine knows that has no
description fails ``--check`` (and ``tests/cards/test_dsl_reference.py``), and
so does a description for a name the engine no longer has. Adding an op means
adding one line to ``OPS`` here and regenerating; forgetting either is a red
build rather than a stale page.

Links in the third column point at the heading that defines each item. The
heading *text* is what is curated; which file it lives in (``card-dsl.md`` or
``card-dsl-cookbook.md``) is looked up at generation time, so the reference
survives the cookbook split without a rewrite. A heading found in neither file
is an error under ``--check`` and a warning under ``--write``.

The pattern is ``tests/cards/test_keyword_census.py`` (docs held to enums) and
``scripts/report_gaps.py`` (a doc regenerated wholesale, never appended).
"""

from __future__ import annotations

import argparse
import difflib
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from commanderblitz.cards.authoring.packet import (
    CARD_LEVEL_COST_KEYS,
    CARD_LEVEL_FACE_KEYS,
    CARD_LEVEL_RIDER_KEYS,
)
from commanderblitz.cards.loader.vocabulary import (
    COST_REDUCTION_FILTER_KEYS,
    COST_REDUCTION_KEYS,
    COST_REDUCTION_REFUSED_FILTER_KEYS,
    DELAYED_TRIGGER_KEYS,
    GRANTABLE_STATIC_EFFECTS,
    KEYWORD_ALIASES,
    MANA_RIDER_OPS,
    PLAYER_WIDE_STATIC_EFFECTS,
    SPELL_COST_REDUCTION_FILTER_KEYS,
    SPELL_FILTER_KEYS,
    STATIC_AFFECTS_FILTER_KEYS,
    STATIC_CONDITION_HEADS,
    STATIC_EFFECTS,
    STATIC_VALUE_KEYS,
)
from commanderblitz.cards.schema import CostModel
from commanderblitz.engine.effects import known_ops
from commanderblitz.engine.effects.conditions import CONDITION_KEYS
from commanderblitz.engine.effects.registry import RECORDING_OPS
from commanderblitz.engine.effects.selectors import (
    PLAYER_SPEC_NAMES,
    SELECTOR_KEYS,
)
from commanderblitz.engine.effects.values import VALUE_KEYS
from commanderblitz.engine.enums import (
    CardType,
    DecisionKind,
    Keyword,
    Supertype,
)
from commanderblitz.engine.events import EventType
from commanderblitz.engine.objects import PLAYABLE_DURATIONS
from commanderblitz.engine.triggers import (
    TRIGGER_EVENTS,
    TRIGGER_FILTER_KEYS,
)

DOCS = ROOT / "docs"
OUTPUT = DOCS / "card-dsl-reference.md"
#: The files a heading may live in, searched in this order.
SOURCE_DOCS = ("card-dsl.md", "card-dsl-cookbook.md")

# --------------------------------------------------------------------------
# Curated descriptions.  Names come from the engine; only this text is by hand.
#
# Each entry is ``name: (description, heading)`` where ``heading`` is the exact
# text of the heading in card-dsl.md / card-dsl-cookbook.md that defines the
# item, or ``None`` to link to the family's main section.  Ops carry a group
# first.  Keep the description to one line; the heading is where the prose goes.
# --------------------------------------------------------------------------

Entry = tuple[str, str | None]

#: The op table's groups, in the order the original hand-written table used.
OP_GROUPS = (
    "Cards",
    "Board",
    "Modify",
    "Life & damage",
    "Players",
    "Mana",
    "Stack",
    "Turn structure",
    "Combat decisions",
    "Dice",
    "Control flow",
)

H_EFFECT_OPS = "Effect ops"
H_SELECTORS = 'Selectors — "which objects"'
H_VALUES = "Value expressions"
H_CONDITIONS = "Conditions"
H_TRIGGERS = "Triggers"
H_COSTS = "Costs"
H_PLAYER_SPECS = "Player specs"
H_STATICS = "Static abilities"
H_PLAYER_WIDE = "Player-wide statics"
H_COST_REDUCTION = "Cost reduction"
H_ALT_PLAY = "Alternative ways to play a card"
H_SHAPE = "The shape of a card"
H_KEYWORDS = "Which mechanism a printed keyword lands on"
H_PLAYABLE = 'How long "you may play it" lasts'
H_DELAYED = "`delayed_trigger` — an ability that watches an event"
H_MANA_RIDER = "A mana ability with a rider — the painland's drawback"
H_AS_LONG_AS = '"As long as…"'
H_STATIC_MAGNITUDE = '"+1/+1 for each charge counter on this artifact"'
H_RECORDING = 'Recording what an op consumed or produced — "this way", "the token"'
H_MONARCH = "The monarch"
H_LOSE_GAME_INSTEAD = '"If you would lose the game, instead exile it and your life total becomes 1"'
H_GIFT = "Gift — a promise made to one opponent, for nothing"
H_BATCHED = '"Whenever **one or more** …" — `batched`'
H_SPREE = 'Spree — "choose **one or more** additional costs"'
H_TIERED = "Tiered, and reading back which price was paid"
H_DREDGE = "Dredge, madness and miracle — replacements that stop to ask"
H_SECOND_FACE = "A second castable face — adventure, aftermath and split cards"
H_MELD = "Meld — mutate's merged permanent, with the pair fixed by the card"
H_MORPH = "Face-down permanents — morph, megamorph and manifest"
H_DISGUISE = "Disguise — morph whose shell has ward {2}"
H_ATTACKED = "Which creatures attacked this turn, and how many"
H_ENTERED = "Which permanents entered the battlefield this turn"
H_LEDGER = "Counting an event rather than the board"
H_PER_PLAYER = "Counting one player at a time"
H_CHEAPER = "An activated ability that gets cheaper"
H_EXERTED = '"If this creature hasn\'t been exerted this turn"'
H_CASTING_FROM_GY = "Casting from the graveyard"
H_UNTAP_NONE = "Not untapping at all"
H_LANDWALK = "Landwalk, and global attack prohibitions"
H_CANT_CAST_ZONES = '"Can\'t cast spells from anywhere other than their hands"'
H_CAST_CARD = '"You may cast that card" — a paid cast during resolution'
H_FLOOR = "Damage can't take you below 1"
H_COUNTER_TO_EXILE = '"If that spell is countered this way, exile it instead"'
H_CANT_COUNTER = '"This spell can\'t be countered"'
H_CHOOSE_PERMANENTS = "`choose_permanents` — marking without acting"
H_ROLL = "Rolling dice"
H_CASCADE = "Cascade, ripple and `reveal_until` — walking a library"
H_MONSTROSITY = "Monstrosity, and holding creatures down"
H_CLASSES = "Classes"
H_CASES = "Cases"
H_GAIN_CONTROL = "Gaining control of a permanent"
H_FIGHT = "`fight`"

OPS: dict[str, tuple[str, str, str | None]] = {
    # ---- Cards -----------------------------------------------------------
    "draw": ("Cards", "A player draws N cards; `as` records who drew.",
             "`draw`'s `as` — \"each opponent who drew a card this way\""),
    "discard": ("Cards", "A player discards N cards, chosen or at random, from the hand or only the "
                "cards in it matching `selector`; `as` records them.",
                "`discard`: `up_to`, `selector` and `as`"),
    "mill": ("Cards", "Put the top N cards of a library into its graveyard.", None),
    "search_library": ("Cards", "Search a library for cards matching a selector, then shuffle; `may_destination` (gated by `may_destination_if`) offers the found card onto the battlefield; `rest_to` sends one found card to `destination` and the rest elsewhere; `searcher: \"you\"` has the resolving player search another player's library.",
                       None),
    "search_zones": ("Cards", "One search over the union of two or more of your own zones.", None),
    "look_at_top": ("Cards", "Look at the top N cards of any library; you take some (`chooser` says otherwise), onto the battlefield under `controller: you` if named, send the rest somewhere; `cast_free` or `cast_paying` casts the pick, free or at its mana cost; `total_mana_value` caps the picks' summed mana value.", None),
    "look_at_hand": ("Cards", "Look at a player's hand (private: only you see it).", None),
    "return_to_hand": ("Cards", "Return objects to their owners' hands.", None),
    "return_from_graveyard": ("Cards", "Return cards from a graveyard to hand or the battlefield; an Aura chooses its host as it enters (among those matching `aura_host`, when given), or enters on the host `host_named` names if it can enchant it; `link` records the card as returned with this source; `face_down` (`true` or `\"choose\"`) returns it face down as a 2/2; `total_mana_value` caps the returned cards' summed mana value, picked on resolution; `controller` (`you`, `owner` or a one-seat player spec) is whom a card returned to the battlefield enters under.",
                              "Returned face down — `face_down` on `return_from_graveyard`"),
    "reveal": ("Cards", "Reveal cards to the table; `as` records them.", None),
    "behold": ("Cards", "Choose a matching permanent you control or reveal a matching card from hand; `effects` is \"if you do\".",
               "behold — choose a permanent or reveal a card"),
    "scry": ("Cards", "Scry N; `chooser` separate from `player` is fateseal.", None),
    "surveil": ("Cards", "Surveil N: look at the top cards, graveyard any of them; each surveiling player fires `surveils` once.",
                "Surveil — the `surveil` op and the `surveils` trigger"),
    "shuffle": ("Cards", "Shuffle a library.", None),
    "put_exiled_into_graveyard": ("Cards", "Put cards from exile into their owners' graveyards, `count` over every exile the selector walks; `as` records the ones that arrived.",
                                  '"Put a card exiled with it into its owner\'s graveyard" — `put_exiled_into_graveyard`'),
    "link_exiled": ("Cards", "Link cards in exile to the permanent bound under `to`, so its own `exiled_with: \"self\"` finds them (607.2a).",
                    '"Return the exiled card" from a token — `link_exiled`'),
    "put_on_top": ("Cards", "Put objects on top (or bottom) of their owners' libraries; `from_top` is the depth; `any_order` lets the owner arrange them, `random_order` shuffles only them.",
                   None),
    "two_piles": ("Cards", "Separate cards into two piles; an opponent chooses one. `to`/`other` name where each pile goes; `any_order` lets the owner arrange a bottomed pile.", "Two piles"),
    "explore": ("Cards", "Explore: reveal the top card, land to hand or a +1/+1 counter.",
                "Explore"),
    "connive": ("Cards", "Connive: draw, discard, +1/+1 counter if a nonland was discarded.",
                "Connive"),
    "clash": ("Cards", "Clash with an opponent (or one from the `opponent` pool, e.g. the defending player); the result is bound for a later `if`, and each clashing player fires `wins_clash` if they win.", "Clash"),
    "cascade": ("Cards", "Cascade: exile from the top until a cheaper nonland, cast it free.",
                H_CASCADE),
    "discover": ("Cards", "Discover N: exile until a nonland of mana value N or less; cast it free or take it.",
                 "Discover — cascade's walk, N or less, cast or hand"),
    "exile_until": ("Cards", "Exile from the top of a player's library until a card matches; the rest stay exiled or, with `rest_to_bottom`, go to that library's bottom in a random order; the hit may be cast free by you, a creature with a `creature_cast_gains` rider.",
                    "exile_until — a walk that leaves its cards in exile"),
    "suspend": ("Cards", "Exile a card (if it is not already in exile) with N time counters; it is suspended, its owner's to tick and cast.",
                '"It gains suspend" — suspending a card from an effect'),
    "ripple": ("Cards", "Ripple N: reveal the top N, cast any with the same name free.",
               H_CASCADE),
    "reveal_until": ("Cards", "Reveal from the top until `amount` cards match (default one), move them together (under `controller: you` if named), or offer one onto the battlefield with `destination` as the fallback (`may_destination`); bottom or shuffle the rest; `revealed_as` binds every card revealed.",
                     H_CASCADE),
    "hideaway": ("Cards", "Hideaway: look at the top N, exile one face down, the rest to the bottom.",
                 'Hideaway — "that one, from there"'),
    "play_exiled": ("Cards", "Cast the exiled card without paying its mana cost; `exiles` exiles the spell instead of putting it into a graveyard; `as` records what was cast.",
                    '"You may play the exiled card this turn" — impulse draw'),
    "grant_playable": ("Cards", "Permit playing cards from a zone that normally forbids it, for a duration; `as_adventure` narrows it to the card's Adventure half; `playable_cost_reduction` discounts the casts made under it; `playable_pay_life_instead` prices them in life equal to their mana value instead; `limit` caps one resolution's cards at that many plays; `playable_cast_only` narrows it to casting, so no land is played; `playable_exiles` exiles the spell cast under it instead of putting it into a graveyard; `playable_cast_trigger` names a reflexive ability fired when a spell is cast under it.",
                       H_PLAYABLE),
    "grant_graveyard_cast": ("Cards", "Permit casting matching spells from graveyards until end of turn; `max_per_turn` caps the casts, `grants_flashback` exiles each, `unmetered` declares neither; `escape` grants them escape instead, at that cost only.",
                             "Casting out of every graveyard, until end of turn"),
    "cast_from_hand": ("Cards", "Cast a spell from hand (or listed zones, or a named pool once per owner) without paying its mana cost, or with `pay_life_instead` for life equal to its mana value; `exiles` exiles the spell instead of putting it into a graveyard; `as` records what was cast, accumulating.",
                       None),
    "cast_card": ("Cards", "Cast a named card during resolution, paying its mana cost; `exiles` exiles the spell instead of putting it into a graveyard; `as` records what was cast.",
                  H_CAST_CARD),
    "return_to_origin": ("Cards", "Return an exiled card to the zone it came from.",
                         '"…until this permanent leaves the battlefield" — giving it back'),
    "return_to_command_zone": ("Cards", "Return a commander from wherever it is to the command zone.",
                               '"Return it to the command zone" — `return_to_command_zone`'),
    # ---- Board -----------------------------------------------------------
    "destroy": ("Board", "Destroy permanents; `no_regeneration` forbids regeneration; `as` records what was destroyed.", None),
    "exile": ("Board", "Exile objects, or a spell a `{\"target\": …}` selector names off the stack without countering it; `link`/`playable` tie them to the source or a permission; `playable_condition` shuts that permission on some turns; `playable_cast_only` narrows it to casting; `playable_exiles` exiles the spell cast under it instead of putting it into a graveyard; `playable_by: \"owner\"` hands a `while_exiled` permission to each card's owner.",
              None),
    "sacrifice": ("Board", "A player sacrifices permanents; `snapshot` remembers what they had; `players` is \"each player sacrifices\", every choice made in APNAP order and then sacrificed at once, `snapshot` then a list.",
                  '"Each player sacrifices" — `sacrifice`\'s `players`'),
    "put_onto_battlefield": ("Board", "Put cards onto the battlefield, optionally tapped, attacking (`same_as` a returned creature for ninjutsu) or with counters; an Aura chooses its host as it enters (among those matching `aura_host`, when given), or enters on the host `host_named` names if it can enchant it; `controller` (`you`, `owner` or a one-seat player spec) is whom it enters under; `as` binds what arrived.",
                             None),
    "create_token": ("Board", "Create N tokens by id; `as` records them; `power`/`toughness` size an X/X token; `counters` (kind to value) are what each token enters with.",
                     'An X/X token — "create an X/X blue Shark creature token"'),
    "add_counters": ("Board", "Put N counters of a kind on permanents (`objects`), or of a bound kind on players (`player`); `counter: {\"binding\": \"counter\"}` on a `counter_placed` trigger is the kind that placement put, and any other `{\"binding\": …}` a kind `choose_counter_kind` or `for_each_counter_kind` bound. `as` binds the number of counters that actually arrived (after replacements; none where they can't be put), read back with `{\"binding\": …}` -- Guinan's \"two or more counters this way\".",
                     None),
    "multiply_token_creation": ("Board", "Until end of turn, tokens created under a player are multiplied (twice that many); outlives its source.",
                                'Until end of turn, "twice that many of those tokens"'),
    "empower": ("Board", "Empower Jace N: N loyalty on a Jace token you control, creating one first if none.",
                '`empower` — "Empower Jace N"'),
    "amass": ("Board", "Amass [subtype] N: N +1/+1 counters on an Army creature you control, creating a 0/0 black Army token first if none; it becomes that subtype too.",
              '`amass` — "Amass Zombies N"'),
    "incubate": ("Board", "Incubate N: create a double-faced Incubator artifact token with N +1/+1 counters on it, which transforms for {2} into a 0/0 Phyrexian artifact creature.",
                 '`incubate` — "Incubate N"'),
    "investigate": ("Board", "Investigate N times: each investigation creates a Clue token for `player` and fires `investigates` once.",
                    "Investigate — the `investigate` op and the `investigates` trigger"),
    "remove_counters": ("Board", "Remove N counters of a kind; with `any_kind`, of whichever kinds the controller picks, one at a time, and `up_to` makes N a ceiling; with `all_kinds`, every counter of every kind. `as` binds the total removed.",
                        "Removing counters of any kind — `any_kind`"),
    "remove_counters_from_among": ("Board", "Remove counters of any kinds, or of the one `counter` names, from among a pool of permanents, one at a time; `as` records how many.",
                                   "Removing counters from among permanents — the `remove_counters_from_among` op"),
    "tap": ("Board", "Tap permanents.", None),
    "untap": ("Board", "Untap permanents.", "Untapping on somebody else's turn"),
    "attach": ("Board", "Attach an Aura, Equipment or Fortification to a permanent; with `player`, move this Aura onto one player (701.3).",
               "Auras and Equipment"),
    "become_aura": ("Board", "This enchantment becomes an Aura for as long as it is on the battlefield (Necromancy).",
                    "A permanent that becomes an Aura — Necromancy"),
    "unattach": ("Board", "Unattach the source (reconfigure).", "Reconfigure — taking it off again"),
    "lock_abilities": ("Board", "Its activated abilities can't be activated this turn.",
                       '"Its activated abilities can\'t be activated this turn"'),
    "monstrosity": ("Board", "Monstrosity N: become monstrous with N +1/+1 counters.", H_MONSTROSITY),
    "freeze": ("Board", "Tap and it doesn't untap during its controller's next untap step.", None),
    "copy_permanent": ("Board", "Create a token copy of a permanent; `as` records the copies.",
                       "Token copies"),
    "grant_ability": ("Board", "Give permanents, or cards in a graveyard, one of the card's "
                      "`grantable_abilities`.",
                      "Granting an ability"),
    "gain_activated_abilities": ("Board", "Permanents gain every activated ability of the card `from` "
                                 "names, read as the op resolves, until end of turn.",
                                 "`gain_activated_abilities` — every activated ability of another card"),
    "skip_untap": ("Board", "It doesn't untap during its controller's next untap step.",
                   H_UNTAP_NONE),
    "must_attack": ("Board", "Creatures attack this turn if able.", "Attack requirements"),
    "must_attack_planeswalker": ("Board", "Creatures attack a planeswalker this turn if able.",
                                 '"…creatures that player controls attack Gideon Jura if able"'),
    "must_attack_player": ("Board", "Creatures attack a named player each combat if able, until the end of your next turn or this turn.",
                           '"…attacks that player each combat if able"'),
    "must_block": ("Board", "Creatures block this turn if able.", None),
    "must_block_any": ("Board", "Creatures block (any attacker) in every combat this turn if able.",
                       "Block requirements"),
    "cant_attack_player": ("Board", "Creatures (a player's, or named `objects`) can't attack a player (or only their walkers of a subtype) until a duration ends.",
                           '"That player can\'t attack you"'),
    "attack_tax": ("Board", "Until your next turn (or this turn), creatures can't attack you unless their controller pays a mana cost for each (the timed form of the static).",
                   "Pricing an attack rather than forbidding it"),
    "goad": ("Board", "Goad creatures until your next turn, or for the rest of the game; "
             "`goaded: false` lays the two requirements without goading.", "Goad"),
    "ungoad": ("Board", "End every goad on creatures, any goader and any clock; a `goaded` static still applies.",
               '"…is no longer goaded" — `ungoad`'),
    "redirect_attack": ("Board", "Reselect what an attacking creature attacks; nothing is declared.",
                        "Reselecting an attack — `redirect_attack`"),
    "remove_from_combat": ("Board", "Remove creatures from combat (506.4); what they fought stays blocked or blocking.",
                           "Removing a creature from combat — `remove_from_combat`"),
    "cant_block": ("Board", "Creatures can't block this turn.",
                   "The `cant_block` **op** — the same sentence with a clock"),
    "unblockable": ("Board", "Creatures can't be blocked this turn (optionally except by blockers matching a filter, or only by opponents' creatures with `by_opponents`).",
                    "The `unblockable` op — the same wire, read from the attacker's end"),
    "cant_sacrifice": ("Board", "Permanents can't be sacrificed for a duration.",
                       "The `cant_sacrifice` op — a prohibition on a *game action*, not a zone change"),
    "attack_despite_defender": ("Board", "Until end of turn, creatures can attack as though they didn't have defender, keeping the keyword.",
                                "Attacking as though it didn't have defender"),
    "combat_damage_by_toughness": ("Board", "Until end of turn, creatures assign combat damage equal to their toughness rather than their power.",
                                   "Combat damage equal to toughness"),
    "move_counters": ("Board", "Move counters from one permanent to another: one named kind, every kind (`all_kinds`, from a leave trigger's or a sacrifice cost's record with `from_had_counters`), N counters of kinds the controller picks (`any_kind`), or with `any_number` as many of each kind as the controller chooses.",
                      "Moving a counter of any kind — `move_counters` with `any_kind`"),
    "set_flag": ("Board", "Write a word on the source for the game (renowned, …).", H_EXERTED),
    "proliferate": ("Board", "Proliferate: choose permanents and players, add one of each counter; `as` binds the permanents that received one.",
                    "Proliferate — a choice over permanents and players"),
    "time_travel": ("Board", "Time travel (701.55a): for each permanent you control and each suspended card you own with a time counter, put one on, take one off or leave it; a suspended card's last counter casts it free. `amount` is how many times.",
                    "Time travel — one time counter on or off, per object"),
    "double_counters": ("Board", "Double the counters of a kind on a permanent.",
                        "Doubling the counters on a permanent"),
    "distribute_counters": ("Board", "Distribute N counters among targets as the player chooses.",
                            "Distributing counters among targets"),
    "distribute_moved_counters": ("Board", "Move any number of this permanent's counters of a kind onto permanents from a pool, chosen on resolution one counter at a time, each share placed once.",
                                  "Moving counters off this permanent among others — `distribute_moved_counters`"),
    "detain": ("Board", "Detain permanents until your next turn.", None),
    "distribute_control_among_opponents": ("Board", "For each permanent, choose a different opponent; each gains control of theirs.",
                                           "Each opponent gains control of the one chosen for them"),
    "gain_control": ("Board", "Gain control of permanents, for a duration (`as_long_as_you_control_source` and `while_source_on_battlefield` included) or for good.",
                     H_GAIN_CONTROL),
    "rotate_control": ("Board", "Pass permanents around the table to the left or right.",
                       '"Choose left or right" — passing the board around the table'),
    "haunt": ("Board", "Exile the source haunting a creature.",
              "Haunt — the exile link pointing the other way"),
    "pair": ("Board", "Soulbond: pair the source with another creature.",
             "Soulbond — a relationship that is not attachment"),
    "aura_swap": ("Board", "Exchange the source for an Aura card in hand.",
                  "Aura swap — an exchange, not two moves"),
    "encode": ("Board", "Cipher: exile the spell encoded on a creature.",
               "Cipher — the third direction an exile link can point"),
    "cast_copy": ("Board", "Cast a copy of an encoded or linked card, free or for a `cost` instead.",
                  "Casting a copy for a printed price"),
    "manifest": ("Board", "Manifest the top card of a library face down as a 2/2; `controller: \"you\"` "
                 "manifests another player's under yours.", H_MORPH),
    "manifest_dread": ("Board", "Manifest dread: look at the top two cards, manifest one, put the other "
                       "into the graveyard; `as` records the manifest.", "Manifest dread"),
    "turn_face_up": ("Board", "Turn face-down permanents face up without paying a cost; no megamorph "
                     "counter, a face-up one untouched.", H_MORPH),
    "meld": ("Board", "Meld the source with its named partner into one permanent.", H_MELD),
    "phase_out": ("Board", "Permanents phase out.", '"Target creature phases out"'),
    "regenerate": ("Board", "Regenerate permanents (a shield for the turn).",
                   '"It can\'t be regenerated."'),
    "replace_deaths": ("Board", "If it would die this turn, exile (or another zone) instead.",
                       '"If it would die this turn, exile it instead"'),
    "set_turn_flag": ("Board", "Write a word on the source for the turn (exerted, …).", H_EXERTED),
    "replace_leaves_battlefield": ("Board", "If it would leave the battlefield this turn, do something else.",
                                   None),
    "become_copy": ("Board", "A permanent becomes a copy of another.",
                    "A permanent that enters as a copy"),
    "exile_and_return": ("Board", "Exile permanents, then return them (transformed, under an owner).",
                         '"Exile it, then return it transformed under its owner\'s control"'),
    "become_prepared": ("Board", "Prepare the source so it may cast a copy of its `prepared_face`.",
                        "Prepared"),
    "phase_in": ("Board", "Phased-out permanents phase in.",
                 'Phasing — "does not exist", said by not being in a list'),
    "airbend": ("Board", "Airbend: exile and let owners cast for {2}; `as` records the pool.",
                'Airbend — "exile them, and their owners may cast them for {2}"'),
    "exchange_control": ("Board", "Exchange control of two permanents.", "Exchanging control"),
    # ---- Modify ----------------------------------------------------------
    "pump": ("Modify", "+N/+M until end of turn (or a duration, `as_long_as_you_control_source` included).",
             '"For as long as you control" this'),
    "grant_keyword": ("Modify", "Permanents gain keywords for a duration; `as_long_as_you_control_source` lasts while you control the source. `player` gives players hexproof until end of turn.",
                      "How long a granted keyword lasts"),
    "grant_protection": ("Modify", "Permanents or players gain protection for a duration.",
                         "Granting protection"),
    "set_pt": ("Modify", "Set base power and toughness for a duration.", None),
    "animate": ("Modify", "A permanent becomes a creature, or another type (types, P/T, colors), for a duration; `exact` replaces, `keep_colors` keeps the colours, a non-creature animation may omit P/T, `keep_pt` keeps a Vehicle's own size (on itself, or on a target or selector narrowed to Vehicles).",
                "Creature-lands"),
    "add_subtype": ("Modify", "Permanents gain a subtype in addition to their others, "
                    "for good, for a duration, or `while_counter` (with `counter`) for as long "
                    "as a counter of that kind stays on it; `\"subtypes\": \"all_creature_types\"` "
                    "is every creature type.",
                    '"It becomes a Vampire in addition to its other types"'),
    "add_color": ("Modify", "Permanents gain a colour in addition to their others, for as long "
                  "as they stay on the battlefield; no duration, no type or size.",
                  '"It\'s a black Zombie in addition to its other colors and types"'),
    "change_text": ("Modify", "Replace one creature type or color word with another in its text.",
                    '`change_text` — "replacing all instances of one creature type"'),
    "transform": ("Modify", "Transform a double-faced permanent.", "Transforming double-faced cards"),
    "become_level": ("Modify", "A Class becomes level N.", H_CLASSES),
    "solve": ("Modify", "A Case becomes solved; supplied by the loader on a `to_solve` line.",
              H_CASES),
    "lose_all_abilities": ("Modify", "Permanents lose all abilities: for good, or with "
                           "`duration` until end of turn, your next turn or "
                           "`while_source_on_battlefield`.",
                           "Losing all abilities because an effect said so"),
    "lose_keyword": ("Modify", "Permanents found as it resolves lose keywords and can't have "
                     "them until end of turn.",
                     "The `lose_keyword` op — the same prohibition, until end of turn"),
    "lose_keyword_timestamped": ("Modify", "Permanents found as it resolves lose keywords until end "
                                 "of turn; a grant newer than the removal gives one back (613.7).",
                                 "The `lose_keyword_timestamped` op — \"loses indestructible until end of turn\""),
    "rename": ("Modify", "A permanent's name becomes the chosen or given name.",
               "Changing a permanent's name"),
    # ---- Life & damage ---------------------------------------------------
    "gain_life": ("Life & damage", "A player gains N life.", None),
    "lose_life": ("Life & damage", "A player loses N life; `as` records how much.", None),
    "damage": ("Life & damage", "A source deals N damage to objects or players; `excess_to` spills over; "
               "`defender_of` hits what a creature is attacking; `divided` splits it among a target spec "
               "as the spell is cast or the trigger is put on the stack; `as` records how much was actually dealt.",
               "`damage`'s `excess_to`"),
    "fight": ("Life & damage", "Two creatures fight.", H_FIGHT),
    "add_poison": ("Life & damage", "A player gets N poison counters.", None),
    "add_energy": ("Life & damage", "A player gets N energy counters ({E}).", "Energy"),
    "lose_all_player_counters": ("Life & damage", "Each named player loses every counter of every kind.",
                                 "A player losing all counters"),
    "double_player_counters": ("Life & damage", "Each named player gets as many more of each kind of counter they have.",
                               "Doubling a player's counters"),
    "prevent_damage": ("Life & damage", "Prevent damage to a player this turn; `combat_only` narrows it to combat damage, `effects` runs each time it prevents (\"prevented this way\").",
                       "Preventing all damage to a player for the turn"),
    "prevent_combat_damage": ("Life & damage", "Prevent combat damage this turn, optionally only from sources matching `by`.",
                              "Fog — combat damage prevented by its source"),
    "redirect_damage": ("Life & damage", "Damage to a player and to permanents matching `permanents` is dealt to `to` instead this turn.",
                        "Damage dealt to the chosen creature instead"),
    "prevent_damage_permanent": ("Life & damage", "Prevent damage dealt to or by a permanent for a duration; `combat_only` narrows it to combat damage, `effects` runs each time it prevents (\"prevented this way\").",
                                 "Preventing all damage to or by a **permanent**, for a while"),
    "exchange_life_total": ("Life & damage", "Exchange a player's life total with the source creature's toughness (701.12), in full or not at all.",
                            "Exchanging a life total with a toughness"),
    "set_life_total": ("Life & damage", "A player's life total becomes N, by gaining or losing the difference (119.5).",
                       '"Your life total becomes N"'),
    "lock_life_total": ("Life & damage", "A player's life total can't change for a duration.",
                        '"Your life total can\'t change"'),
    "damage_life_floor": ("Life & damage", "Damage can't reduce a player's life below N this turn.",
                          H_FLOOR),
    "cant_lose_the_game": ("Life & damage", "A player can't lose and opponents can't win, for a duration.",
                           None),
    # ---- Players ---------------------------------------------------------
    "become_monarch": ("Players", "A player becomes the monarch.", H_MONARCH),
    "extra_loyalty_activation": ("Players", "A player may activate loyalty abilities an extra time this turn.",
                                 None),
    "grant_flash_permission": ("Players", "A player may cast matching spells (or, with `next_spell`, the next one) as though they had flash.",
                               None),
    "next_spell_cost_reduction": ("Players", "A player's next spell of the given types this turn (or, with `every_spell`, each of them) costs N less, N read as it resolves.",
                                  "The next spell costs less"),
    "win_game": ("Players", "A player wins the game.", '"You win the game"'),
    "no_maximum_hand_size": ("Players", "A player has no maximum hand size for the rest of the game.",
                             '"No maximum hand size for the rest of the game"'),
    "emblem": ("Players", "A player gets an emblem with the given abilities.",
               'Emblems — "Target opponent gets an emblem with …"'),
    "cant_cast_spells_from_zones": ("Players", "A player can't cast spells from the listed zones.",
                                    H_CANT_CAST_ZONES),
    "cant_cast_spells": ("Players", "A player can't cast spells for a duration (the timed form of the static).",
                         H_CAST_CARD),
    "lose_game": ("Players", "A player loses the game.", '"That player loses the game"'),
    # ---- Mana ------------------------------------------------------------
    "add_mana": ("Mana", "Add mana to a player's pool.", "Mana abilities"),
    "add_mana_per": ("Mana", "Add one mana of a color for each object a selector finds.",
                     '"Add {G} for each …"'),
    "extra_land_drop": ("Mana", "A player may play an additional land this turn.", None),
    # ---- Stack -----------------------------------------------------------
    "counter": ("Stack", "Counter a spell or ability; `exiles` sends a spell it countered to exile instead of its owner's graveyard, `as` binds the cards it countered.",
                H_COUNTER_TO_EXILE),
    "uncounterable_this_turn": ("Stack", "Until end of turn, the controller's spells matching `affects_spells` (`cast`: only ones they cast; `next_spell`: only the next one) can't be countered; outlives its source.",
                                '"Creature spells you cast this turn can\'t be countered"'),
    "next_spell_gains_cascade": ("Stack", "The `player`'s (default you) next spell this turn matching `affects_spells` has cascade: the rules' cascade trigger, on the spell itself.",
                                 "A spell given cascade — `next_spell_gains_cascade`"),
    "copy_spell": ("Stack", "Copy a spell, or with `spells` each spell in a pool, or with `this_spell` the spell resolving; `new_targets` lets the copy be re-aimed; `except_` rewrites the copy's copiable values in `copy_permanent`'s vocabulary.",
                   '"You may choose new targets for the copy"'),
    "grant_plot": ("Stack", "Plot a card: exile it, castable free on a later turn.", "Plot"),
    "exile_spell_on_resolution": ("Stack", "A spell is exiled as it resolves instead of binned, linked to this source.", "Plot"),
    "return_self_to_hand_on_resolution": ("Stack", "The resolving instant or sorcery is put into its owner's hand as it finishes resolving instead of its graveyard.", '"Return <this card> to its owner\'s hand." -- return_self_to_hand_on_resolution'),
    "grant_rebound": ("Stack", "Give a spell rebound as it resolves.",
                      "Granting rebound to a spell that does not print it"),
    "spell_enters_with_counters": ("Stack", "Promise a spell's permanent counters it enters with.",
                                   "Promising counters to the permanent a spell becomes"),
    "grant_bloodthirst": ("Stack", "Give a spell bloodthirst N, judged as its permanent enters.",
                          "Granting bloodthirst to a spell"),
    "return_spell_to_hand": ("Stack", "Return a spell from the stack to its owner's hand.",
                             "Doing something to a spell that is not countering it"),
    "reflexive_trigger": ("Stack", "\"When you do\": queue a trigger off the preceding effect.",
                          '"When you do" — reflexive triggered abilities'),
    "copy_ability": ("Stack", "Copy an activated or triggered ability, by `target` or by `sid` (\"copy that ability\"); `new_targets` re-aims it.",
                     None),
    "choose_new_targets": ("Stack", "Choose new targets for a spell or ability already on the stack (115.7).",
                           '"You may choose new targets for target spell" — retargeting the original'),
    # ---- Turn structure --------------------------------------------------
    "extra_combat": ("Turn structure", "An additional combat phase (and main phase) this turn.",
                     "An additional combat phase"),
    "extra_beginning_phase": ("Turn structure", "An additional beginning phase (untap, upkeep, draw) after this phase.",
                              "An additional beginning phase"),
    "extra_turn": ("Turn structure", "A player takes an extra turn after this one.", "An extra turn"),
    # ---- Combat decisions ------------------------------------------------
    "choose_blockers": ("Combat decisions", "Decide blocks on another player's behalf.", None),
    # ---- Dice ------------------------------------------------------------
    "flip_coin": ("Dice", "Flip a coin (705); `effects` on a win, `else` on a loss.",
                  "`flip_coin` — won or lost"),
    "roll_dice": ("Dice", "Roll N dice with F faces; `as` records the results.", H_ROLL),
    # ---- Control flow ----------------------------------------------------
    "if": ("Control flow", "Run `then` effects if a condition holds, else `else`.", None),
    "for_each": ("Control flow", "Run effects once per object a selector finds, bound as the loop value.",
                 None),
    "for_each_counter_kind": ("Control flow", "Run effects once per kind of counter on the permanents `objects` finds and the players `players` names, read before the body runs; `as` binds the kind, `count_as` how many of it.",
                              '"For each kind of counter on…" — `for_each_counter_kind`'),
    "for_each_player": ("Control flow", "Run effects once per player of a spec, in seat order; "
                        "`starting_with: \"you\"` walks turn order from the controller.",
                        '"Each opponent sacrifices…" — a loop over players'),
    "may": ("Control flow", "Optional effects, with an optional `pay`; `as` records who said yes.",
            "`may`'s `as`, and `except` on a player spec"),
    "choose_mode": ("Control flow", "Choose one or more modes and run them; `repeatable` lets one mode be "
                    "chosen more than once, each instance with its own targets.", "Modal spells with a target"),
    "choose_type": ("Control flow", "Choose a creature, permanent or card type (`of`), readable later.",
                    '"Choose a creature type"'),
    "choose_color": ("Control flow", "Choose a color, readable later; `except_colors` removes colors from the offer.",
                     '"Choose a color"'),
    "choose_card_name": ("Control flow", "Choose a card name; `as` records it.", '"Choose a card name"'),
    "choose_counter_kind": ("Control flow", "Choose a counter on a permanent `from` finds; `as` records its kind, `holder_as` the permanent it is on.",
                            '"Choose a kind of counter" — `choose_counter_kind`'),
    "choose_number": ("Control flow", "Choose an integer in a printed range on resolution; `as` records it.",
                      '"Choose a number"'),
    "choose_player": ("Control flow", "Choose a player; `as` records the seat; `remember: true` keeps it on the source for `{\"chosen_player_of\": \"self\"}`; `random: true` draws it at random, asking nobody.",
                      '"Choose a player at random" — `choose_player` with `random`'),
    "choose_permanents": ("Control flow", "Mark permanents without acting on them; `as` records them; `max_total_power` caps the chosen set's total power.",
                          H_CHOOSE_PERMANENTS),
    "repeat": ("Control flow", "Run effects N times.", None),
    "repeat_while": ("Control flow", "Run effects while a condition holds.", None),
    "snapshot": ("Control flow", "Remember what an object or a target spell is now, for a later value or spec.",
                 "`sacrifice`'s `snapshot` — what the creature *had*"),
    "noop": ("Control flow", "Do nothing (a placeholder for text with no effect).", None),
    "delay": ("Control flow", "Run effects at the beginning of a named later step.",
              'Delayed triggers — "at the beginning of the next …"'),
    "delayed_trigger": ("Control flow", "Create a trigger that watches an event for a `duration` (the rest of the turn by default, or this combat).",
                        H_DELAYED),
    "join_forces": ("Control flow", "Each player may pay into one shared X.",
                    "Join forces — the one cost the whole table pays"),
}

SELECTORS: dict[str, Entry] = {
    "any_of": ("A union of whole selectors: any one may match.", None),
    "any_types": ("Any one of these card types is enough.", None),
    "ability_kind": ("On an `ability_on_stack` target only: `triggered` or `activated`.",
                     "Copying an ability on the stack"),
    "ability_source": ("On an `ability_on_stack` target only: a selector over the ability's source (characteristics, `exclude_self`, `is_commander`, `is_token`), read as it last existed once it has left.",
                       "Copying an ability on the stack"),
    "that_targets": ("On a `spell`, `ability_on_stack` or `spell_or_ability` target only: the object targets a `player` spec or a `permanent` matching a selector.",
                     "`that_targets` — a spell or ability by what it targets"),
    "attached": ("Attached to the named object (\"self\", a binding, a target).", None),
    "attached_to": ("Attached to a permanent matching this filter (`{\"self_only\": true}`: to the source).",
                    '"Attached to a creature" — `attached_to`'),
    "attacked_this_turn": ("Attacked this turn (read after combat).", H_ATTACKED),
    "attacking": ("Is attacking.", None),
    "attacking_player": ("Attacking this player (`you`/`opponent`/`any`/`most_life`, a `binding`'s seat, or on a static `{\"chosen_player_of\": \"self\"}`), not their planeswalkers.",
                         '"Attacks **you**" is not "attacks you and/or your planeswalkers"'),
    "base_power": ("A comparison on base power (layer 7a/7b).",
                   "`power` / `toughness` — a *derived* characteristic, read at a fixed layer"),
    "base_toughness": ("A comparison on base toughness.",
                       "`power` / `toughness` — a *derived* characteristic, read at a fixed layer"),
    "binding": ("Exactly the objects a named `as` recorded.", H_RECORDING),
    "blocked": ("An attacker that is blocked (or unblocked) once blockers are declared (509.1h); neither before, nor for a non-attacker.", None),
    "blocking": ("Is blocking.", None),
    "chooser": ("Who picks: `controller`, `owner`, `none` or a player spec; on a triggered ability's one target spec, the player who declares the target.",
                "`chooser` — when somebody else picks the mode"),
    "colors": ("Has one of these colors.", None),
    "controller": ("Controlled by `you`/`opponent`/`any` or a player spec (on a static, `{\"chosen_player_of\": \"self\"}`: the seat its source remembered).", None),
    "convoked": ("The creatures that convoked the resolving spell (702.51c); true only.",
                 "Convoke, improvise and delve"),
    "count": ("How many: an int or value, `all`, or `any`.", None),
    "created_with": ("Tokens created with the named permanent.",
                     'Tokens "created with this creature" — `created_with`'),
    "damaged": ("Was dealt damage this turn.", None),
    "damaged_by": ("Was dealt damage this turn by the named object.",
                   '"…dealt damage by this creature this turn"'),
    "drawn_this_turn": ("Cards drawn this turn (hand only).", "Cards in a hand drawn this turn"),
    "surveilled_this_turn": ("Cards a surveil put into a graveyard this turn, as the same object.",
                             "Cards in a graveyard surveilled this turn"),
    "graveyard_arrival_this_turn": ("Cards that reached a graveyard this turn in one of a list of ways: `discarded`, `milled`, `from_<zone>`.",
                                    "Cards in a graveyard by how they arrived this turn"),
    "enchanted_by": ("Has an Aura attached (`true`/`false`), or one whose controller is `you`/`opponent`.",
                     '"Enchanted creatures" — `enchanted_by`'),
    "equipped": ("Has one or more Equipment attached, anybody's (`true`/`false`).",
                 '"Equipped creatures" — `equipped`'),
    "encoded_by": ("Cards encoded on the named creature (cipher).",
                   "Cipher — the third direction an exile link can point"),
    "entered_this_turn": ("Entered the battlefield this turn.",
                          "`entered_this_turn` — the same fact asked of **one** permanent"),
    "exclude_binding": ("Everything except the objects under a binding (\"each other\").", H_RECORDING),
    "exclude_self": ("Not this permanent (\"other\").", None),
    "exiled_with": ("Exiled with the named source.", "Targeting a card in exile"),
    "was_attached_to": ("Attached, as the same object, to the permanent a sacrifice cost's `as` recorded, when it was paid (608.2h).",
                        "Zack Fair — what a sacrificed source had"),
    "extreme": ("The greatest/least of power, toughness or mana value in the pool.", None),
    "granter": ("The permanent that granted the resolving ability (`self` there is the recipient); true only, and only in a granted trigger's or activated ability's effects.",
                '"…fight Grothama" — `granter`'),
    "goaded": ("Is (or is not) goaded, by anyone (701.38).",
               '"Goaded creatures" — `goaded`'),
    "face_down": ("A permanent that is face down (`true`) or face up (`false`), 708.2; "
                  "not in a static's filters, nor on a departure trigger.",
                  '"Face-down creatures" — `face_down`'),
    "has_counters": ("Has counters on it: `true` any kind, or one named kind.", "`has_counters` — \"with counters on them\""),
    "suspended": ("A suspended card (702.62b): in exile, has suspend, has a time counter; true only, and searches exile when no zone is written.",
                  '"A suspended card you own" — `suspended`'),
    "haunted_by": ("Haunted by the named card.", "Haunt — the exile link pointing the other way"),
    "is_commander": ("Is (or is not) a commander.", None),
    "is_token": ("Is (or is not) a token.", None),
    "has_mana_ability": ("Has (or has no) mana ability right now, granted ones included and lost ones not (605.1a).",
                         '"Artifacts without mana abilities" — `has_mana_ability: false`'),
    "keywords": ("Has all of these keywords.", None),
    "mana_cost": ("Printed mana cost is one of these.", None),
    "mana_value": ("A comparison on mana value, or its `parity`.", "Odd or even — `parity`"),
    "min_colors": ("Has at least N colors (\"multicolored\").", '"Multicolored" — `min_colors`'),
    "colorless": ("Has no colors (105.2c); true only.", '"Colorless" — `colorless`'),
    "modified": ("Is modified (equipped, enchanted by you, or has counters).", None),
    "name": ("Named exactly this, or the name under a binding.", None),
    "not_colors": ("Has none of these colors.", None),
    "not_keywords": ("Has none of these keywords.", None),
    "not_name": ("Not named this (a list for two or more).", None),
    "not_subtypes": ("Has none of these subtypes.", None),
    "not_supertypes": ("Has none of these supertypes (\"nonbasic\").", None),
    "not_types": ("Has none of these card types (\"noncreature\").", None),
    "object_kind": ("Restrict to cards, tokens, spells or abilities.", None),
    "optional": ("Exactly N, or none at all (\"you may\").", None),
    "one_of_each_card_type": ("Beside `count: \"any\"`: up to one card of each card type, a multi-typed card filling one type of the chooser's assignment; never on a declared target.",
                              "One card of each card type — `one_of_each_card_type`"),
    "or_planeswalkers": ("With `attacking_player`: also a creature attacking a planeswalker that player controls (never a battle).",
                         '"Attacks **you**" is not "attacks you and/or your planeswalkers"'),
    "owner": ("Owned by `you`/`opponent`/`any` or a player spec.", None),
    "paid_by": ("A spell paid with mana from the named source.",
                '"When that mana is spent to cast…"'),
    "phased_out_with": ("Phased out by the named source.",
                        '"…phases out until this enchantment leaves the battlefield"'),
    "player": ("Whose zone to walk (for hand, library, graveyard, exile).", None),
    "returned_with": ("Put onto the battlefield by the named source's linked return.",
                      "An Aura that enchants a card in a graveyard — Animate Dead"),
    "power": ("A comparison on live power, or its `parity` (`{\"parity\": \"even\"}`, zero even).",
              "`power` / `toughness` — a *derived* characteristic, read at a fixed layer"),
    "random": ("Pick at random rather than by choice; on a triggered or reflexive ability's one target spec, the target is drawn at random.",
               '"Target … chosen at random"'),
    "self_only": ("This permanent only.", None),
    "shares_a_color_with": ("Shares a color with the named object.",
                            "Describing objects relative to *another* object"),
    "shares_a_creature_type_with": ("Shares a creature type with the named object.",
                                    '"…that shares a creature type with this creature"'),
    "shares_a_name_with": ("Has the same name as the named object.",
                           "Describing objects relative to *another* object"),
    "shares_a_type_with": ("Shares a card type with the named object.",
                           "Describing objects relative to *another* object"),
    "shares_a_type_with_commander": ("Shares a creature type with your commander.",
                                     '"…that shares a creature type with your commander"'),
    "shares_permanent_type_with": ("Shares a permanent type with the named object.",
                                   "Describing objects relative to *another* object"),
    "subtypes": ("Has one of these subtypes.", None),
    "supertypes": ("Has one of these supertypes.", None),
    "tapped": ("Is (or is not) tapped.", None),
    "target": ("The objects a target id chose.", None),
    "toughness": ("A comparison on live toughness, or its `parity`.",
                  "`power` / `toughness` — a *derived* characteristic, read at a fixed layer"),
    "types": ("Has all of these card types.", None),
    "union": ("One pool made of several zones' selectors.", "One choice across two zones — `union`"),
    "x_in_mana_cost": ("Has {X} in its printed mana cost.",
                       "A restriction that is not a name — `mana_value`, `x_in_mana_cost`"),
    "zone": ("Which zone to look in.", None),
}

#: Keys a static's `affects` filter answers that the effect-side selector does not.
STATIC_FILTER_EXTRAS: dict[str, Entry] = {
    "any_of": ("A union of whole static filters, each with its own `exclude_self`; `affects` and a "
               "static value's `count` only.",
               "`any_of` — a union of static filters"),
    "attached_to_host": ("Attached to the static's own source (\"equipped creature\").", None),
    "derived_types": ("`true`, on a `buff`: its type clauses read the types layer 4 left, not the "
                      "printed face.",
                      "`derived_types` — an anthem reads the types layer 4 left"),
    "modified": ("Is modified: a counter, an Equipment by its printed face, or your Aura (`true` only).",
                 "Selectors — \"which objects\""),
    "paired": ("Is paired (soulbond).", "Soulbond — a relationship that is not attachment"),
    "paired_with_source": ("Paired with the static's own source.",
                           "Soulbond — a relationship that is not attachment"),
}

PLAYER_SPECS: dict[str, Entry] = {
    "you": ("The ability's controller.", None),
    "opponent": ("An opponent (each of them, at a pod).", None),
    "each_opponent": ("Every opponent.", None),
    "each_player": ("Every player.", None),
    "all": ("Every player (a tally over the whole table).", None),
    "controller": ("The controller of the object in question.", None),
    "active_player": ("Whose turn it is.", None),
    "enchanted_player": ("The player the source Aura is attached to.", "An Aura that enchants a player"),
    "gift_recipient": ("The opponent promised a gift as this spell was cast.", H_GIFT),
    "monarch": ("Whoever holds the crown now (nobody while unclaimed); also a selector's "
                "`controller`/`owner`.", H_MONARCH),
}

VALUES: dict[str, Entry] = {
    "additional_paid": ("Whether (or how often) an additional cost was paid; as a spell's target "
                        "`count`, the targets each cast line declares.",
                        "Targets sized by an additional cost"),
    "attacked_this_turn": ("1 if the player attacked this turn, else 0 (raid).", H_ATTACKED),
    "attack_power_this_combat": ("Total power of the player's attackers as declared this combat (pack tactics).",
                                 "Pack tactics — attackers' total power as declared"),
    "attackers_this_turn": ("How many creatures the player attacked with this turn.", H_ATTACKED),
    "creatures_dealt_combat_damage_to_player_this_turn": ("How many distinct creatures the player controlled that dealt combat damage to a player this turn, kept past death and re-entry.",
                                                          "Which creatures dealt combat damage to a player this turn"),
    "auras_had": ("The Auras attached to the departed permanent as it left (`true`), or those whose controller was `you`/`opponent`.",
                  '"For each Aura that was attached to it" — `auras_had`'),
    "binding": ("A number a trigger or an `as` carried.", H_RECORDING),
    "cards_drawn_this_turn": ("Cards the player drew this turn.", H_LEDGER),
    "cards_discarded_this_turn": ("Cards the player discarded this turn, wherever they went after.", H_LEDGER),
    "energy_spent_this_turn": ("Energy ({E}) the player paid or lost this turn.", H_LEDGER),
    "cards_from_graveyard_this_turn": ("Cards that left the player's graveyard this turn; or `{player, filter}` "
                                       "for cards of a type, matched on the printed face as it left.", H_LEDGER),
    "descended_this_turn": ("Permanent cards put into the player's own graveyard from anywhere this turn: how many times they descended.", H_LEDGER),
    "cards_in_hand": ("Cards in the player's hand.", None),
    "cards_to_graveyard_this_turn": ("Cards put into any graveyard from anywhere this turn; tokens excluded.", H_LEDGER),
    "colors_of_mana_spent": ("Colors of mana spent to cast this (sunburst, converge).",
                             "Counting the mana that was actually spent"),
    "combats_this_turn": ("Which combat phase of the turn this is.",
                          "Which combat phase of the turn this is"),
    "commander_color_identity": ("Colors in your commander's color identity.",
                                 'Commander-identity mana — "any color in your commander\'s color identity"'),
    "command_zone_casts_of": ("Times one commander has been cast from the command zone this game, off its owner's 903.8 tally.",
                              'Mana that triggers when it is spent — `mana_spent_trigger`'),
    "commander_casts_this_game": ("Times the player has cast their commanders from the command zone this game (903.8's tally).",
                                  "Copying a spell for each commander cast"),
    "greatest_commander_mana_value": ("The greatest printed mana value among the player's commanders, wherever "
                                      "they are; 0 with none. Read as the effect resolves.", None),
    "const": ("A literal number.", None),
    "count": ("How many objects a selector finds.", None),
    "counters_had": ("Counters of a kind (or \"any\", every kind) the permanent that just left had.", None),
    "counters_on": ("Counters of a kind (or \"any\", every kind, or in an effect a `{\"binding\": …}` kind `choose_counter_kind` or `for_each_counter_kind` bound) on the objects a selector finds.", None),
    "creatures_died_this_turn": ("Creatures that died this turn (morbid).", H_LEDGER),
    "modified_creatures_died_this_turn": ("Creatures that died this turn while modified (700.9).", H_LEDGER),
    "nontoken_creatures_died_this_turn": ("Nontoken creatures that died this turn.", H_LEDGER),
    "creatures_you_control": ("Creatures the player controls.", None),
    "damage_taken_this_turn": ("Damage the player was dealt this turn, summed over a plural spec (bloodthirst).", H_LEDGER),
    "damage_dealt_to_this_turn": ("Damage dealt this turn to one permanent (`to`, an object reference), by sources a player spec (`by`) controlled as it was dealt; readable after the permanent has left.",
                                  '"…damage dealt to Grothama this turn by sources they controlled"'),
    "most_sharing_a_name": ("The largest group in a pool sharing one name.", "Value expressions"),
    "distinct": ("Distinct values of a quality among a pool (domain, coven, delirium, colors, kinds of counters, names).",
                 "Counting different values rather than objects"),
    "extreme_value": ("The greatest/least of a quality in a pool, as one number.", None),
    "greatest_discarded_by_a_player": ("The greatest number of cards one player discarded this way.",
                                       "Discarding a whole hand, and reading the greatest that went"),
    "half": ("Half of a value, rounded `up` or `down`.", None),
    "fraction": ("A value divided by a literal `divisor` of 3 or more, rounded `up` or `down` (a third, a tenth).", None),
    "lands_you_control": ("Lands the player controls.", None),
    "life_gained_this_turn": ("Life the player gained this turn.", H_LEDGER),
    "counters_put_this_turn": ("Counters the player put on permanents this turn, by recipient types, kind or one recipient (`on`).", H_LEDGER),
    "life_lost_this_turn": ("Life the player lost this turn (spectacle).", H_LEDGER),
    "life_of": ("A player's life total (summed over a plural spec).", None),
    "loop_value": ("The current item of an enclosing `for_each`.", None),
    "graveyard_plays_this_turn": ("Spells the player cast from a graveyard plus abilities of cards in a graveyard they activated, this turn.", H_LEDGER),
    "loyalty_activations_this_turn": ("Loyalty abilities the player activated this turn.", H_LEDGER),
    "mana_spent_of": ("Total mana actually spent to cast an object, every color and colorless.",
                      "`mana_spent_of` — what was paid, not what is printed"),
    "mana_spent_of_color": ("Units of one color (`W`/`U`/`B`/`R`/`G`) spent to cast this, generic part included (\"if {G}{G} was spent\").",
                            "`mana_spent_of_color` — how much of one color was spent"),
    "mana_spent_from": ("Units of mana spent to cast this whose source matched a `paid_by`-style filter (\"for each mana from a Desert\").",
                        "`mana_spent_from` — how much of the payment came from a kind of permanent"),
    "mana_symbols": ("Pips of a color, or of any of a list of colors, among a pool's mana costs (chroma, devotion).", "Counting mana symbols"),
    "mana_value_of": ("Mana value of an object (summed over a pool).", None),
    "max": ("The greatest of several values.", None),
    "max_count_of": ("The most objects any one player of a spec has.", H_PER_PLAYER),
    "max_damage_taken_this_turn": ("The most damage any one of a spec's players was dealt this turn.", H_LEDGER),
    "max_life_lost_this_turn": ("The most life any one of a spec's players lost this turn.", H_LEDGER),
    "max_life_of": ("The highest life total among a spec's players.", None),
    "max_poison_of": ("The most poison counters on any one of a spec's players (corrupted).",
                      'Corrupted — "an opponent has three or more poison counters"'),
    "min": ("The least of several values.", None),
    "player_count": ("How many players still in the game a player spec names (\"the number of opponents you have\"; with `dealt_combat_damage_by`, \"the number of your opponents who were dealt combat damage by …\", and with its `\"any\"` subject \"each player who was dealt combat damage this turn\"); with `player`, `objects`, `cmp` and `than`, how many of a spec's players each have a count passing a comparison (\"the number of opponents who control more creatures than you\").",
                     None),
    "players_with_poison": ("How many of a spec's players each have at least `at_least` poison counters (\"the number of opponents who have three or more poison counters\").",
                            'Poison across the table — "each poison counter your opponents have"'),
    "times_tapped_this_turn": ("Times one object has become tapped this turn, counting every tap since the turn began.",
                               "How many times a permanent has become tapped this turn"),
    "total_poison_of": ("Every poison counter a spec's players have, summed.",
                        'Poison across the table — "each poison counter your opponents have"'),
    "unspent_mana_count": ("The unspent mana in a spec's players' mana pools.",
                           '"For each unspent mana you have"'),
    "min_count_of": ("The fewest objects any one player of a spec has.", H_PER_PLAYER),
    "min_life_of": ("The lowest life total among a spec's players.", None),
    "opponents_attacked_this_combat": ("How many opponents the player declared attackers against this combat, "
                                       "a planeswalker's or battle's controller included (melee).", "Melee"),
    "opponents_attacked_this_turn": ("How many opponents the player attacked this turn, across every combat; "
                                     "an attack on a planeswalker or battle is not one on its controller (battlefront).",
                                     "Battlefront"),
    "minus": ("a - b.", None),
    "permanents_entered_this_turn": ("How many matching permanents entered this turn.", H_ENTERED),
    "permanents_to_graveyard_this_turn": ("Permanents, tokens included, put into any graveyard from the battlefield this turn (gravestorm).",
                                          "Gravestorm — permanents put into a graveyard from the battlefield"),
    "power_had": ("The power the dying creature had.", None),
    "keywords_had": ("1 if the departed permanent had a keyword (derived) as it left, else 0.",
                     '"Without flying", asked of a creature that died — `keywords_had`'),
    "power_of": ("An object's power; over a list of snapshots, their total.", None),
    "targets_of_spell": ("How many of the triggering spell's targets are, as asked, of the listed kinds "
                         "(`permanent` on the battlefield, `player` in the game); 0 once the spell has left the stack.",
                         "What the cast spell targets — `spell_target_count` and `targets_of_spell`"),
    "resolutions_this_turn": ("Times this ability has resolved this turn.", None),
    "rolled": ("Dice results under a binding: count, by face, parity or total.", H_ROLL),
    "spells_cast_this_game": ("Spells the player has cast this game, by filter.",
                              "Counting the spells you cast, by type"),
    "spells_cast_this_turn": ("Spells cast this turn (storm).", H_LEDGER),
    "starting_life_of": ("The life total a player began with.",
                         '"At least 7 life more than your starting life total"'),
    "sum": ("a + b + ….", None),
    "times": ("a * b.", None),
    "toughness_had": ("The toughness the dying creature had.", None),
    "toughness_of": ("An object's toughness.", None),
    "x": ("The X paid when this was cast or activated; on a `spell_cast` trigger, the X the cast spell was cast with.", None),
}

CONDITIONS: dict[str, Entry] = {
    "all": ("Every listed condition holds.", None),
    "any": ("At least one listed condition holds.", None),
    "attacked_you_last_turn": ("One of these players attacked you (not your planeswalker or battle) during their last completed turn.",
                               None),
    "cast_at_sorcery_timing": ("This life of the object was cast at a time a sorcery could have been (307.1); false both ways if not cast.",
                               '"If you cast it any time a sorcery couldn\'t have been cast"'),
    "cast_during": ("The phase this spell was cast in (addendum).",
                    "Addendum — the phase a spell was cast in"),
    "cast_from_graveyard": ("This spell was cast from a graveyard.", None),
    "cast_from_hand": ("This spell was cast from hand.", None),
    "cast_from_exile": ("This spell was cast from exile (foretell, plot or any exile play permission).", None),
    "foretold": ("This spell was a foretold card when it was cast from exile (702.143), whatever cost was paid.",
                 '"If this spell was foretold"'),
    "cmp": ("Compare `left` and `right` values with `op`.", None),
    "combat_damage_by": ("A player was dealt combat damage this turn by one of these subtypes (prowl).",
                         None),
    "cost_option": ("Which of the tiered additional costs was paid.", H_TIERED),
    "entered_from": ("The source entered from the named zone.", None),
    "evoked": ("The source was cast with evoke.", None),
    "escaped": ("The source was cast for its escape cost (702.138c-d), or resolved from that spell.",
                "Casting from the graveyard"),
    "embalmed": ("The source is a token an embalm ability created (702.128a), stamped by "
                 "`copy_permanent`'s `embalm`.", "An embalmed token that enters as a copy"),
    "impending": ("The permanent was cast for its impending cost (the rule's own reads).",
                  "Impending — a creature that is not one until it counts down"),
    "exists": ("A selector finds at least one object.", None),
    "solved": ("The source is a solved Case (719.3d).", H_CASES),
    "gift_promised": ("A gift was promised as this spell was cast.", H_GIFT),
    "has_city_s_blessing": ("The player has the city's blessing (ascend).", "Ascend"),
    "has_flag": ("The source carries a word written by `set_flag`.", H_EXERTED),
    "came_under_control_since_last_upkeep": ("The source came under its controller's control (arrived, or changed controller) "
                                             "since the beginning of their last upkeep — the one before, during it (echo, 702.30a).",
                                             "Echo — pay for it once, the upkeep after it arrives"),
    "has_turn_flag": ("The source carries a word written by `set_turn_flag` this turn.", H_EXERTED),
    "is_active_player": ("It is the given player's turn (\"during their turn\").",
                         '"During their turn" — whose turn a trigger means'),
    "is_monarch": ("The given player is the monarch.", H_MONARCH),
    "is_your_turn": ("It is the controller's turn.", None),
    "kicked": ("This spell was kicked.", "A permanent's own enters trigger can read it"),
    "left": ("`cmp`'s left operand.", None),
    "no_monarch": ("Nobody is the monarch.", H_MONARCH),
    "not": ("The condition does not hold.", None),
    "of": ("Which spell the cast-mode conditions ask about.", None),
    "overloaded": ("This spell was cast for its overload cost.", "Overload"),
    "right": ("`cmp`'s right operand.", None),
    "spree_mode": ("The given spree mode was bought.", H_SPREE),
    "step_is": ("The step the game is in now (\"during the declare attackers step\").", None),
    "two_share_a_color": ("Two cards in a pool share a color.",
                          '"Two cards that share a color" — `two_share_a_color`'),
    "was_cast": ("This arrival was a resolving spell (603.6e).", '"If it was cast" — 603.6e'),
    "zone_is": ("The source is in the named zone.", None),
}

#: Static-only value leaves, which the effect-side `VALUES` does not have.
#: Static-side entries, read before `VALUES`: a leaf in both languages whose
#: static reading is narrower or documented apart is described here.
STATIC_VALUE_EXTRAS: dict[str, Entry] = {
    "count": ("How many objects a counting filter matches; on the battlefield it may be an `any_of` "
              "union, each object counted once.",
              "`any_of` in a `count` — \"base power or toughness 1\""),
    "distinct": ("The number of card types among a counting filter's pool off the battlefield "
                 "(delirium); `of: \"card_type\"` only.",
                 "Counting different values rather than objects"),
    "cards_drawn_this_turn": ("Cards a player spec's players have drawn this turn, re-read as each "
                              "card is drawn; the bare player spec only.", None),
    "life_gained_this_turn": ("Life a player spec's players have gained this turn, re-read as each "
                              "gain happens; the bare player spec only.", None),
    "life_lost_this_turn": ("Life a player spec's players have lost this turn, summed and re-read as "
                            "each loss happens; the bare player spec only.", None),
    "commander_casts_this_game": ("Times you have cast your commanders from the command zone this game "
                                  "(903.8's tally); `\"you\"` only.",
                                  "An anthem for each commander cast"),
    "extreme_value": ("The greatest/least printed mana value among a counting filter's pool, or a `union` of them.",
                      None),
    "greatest_commander_mana_value": (
        "The greatest printed mana value among your commanders, wherever they are.", None),
    "exiled_card_power": ("The power of the card this permanent exiled, while it stays in exile; "
                          "`\"self\"` only, 0 with none.",
                          "A size read off the card this permanent exiled"),
    "greatest_noted_exile_mana_value": ("The greatest mana value this permanent's `note_exiled_mana_value` "
                                        "static noted this turn; `\"self\"` only, 0 with none.",
                                        "A size read off the mana values noted as cards are exiled"),
    "spells_cast_this_turn": ("Spells a player spec's players have cast this turn; or `{player, filter}` "
                              "for spells of a type, matched on printed faces.",
                              '"As long as an opponent has cast a spell this turn"'),
}

STATIC_CONDITION_EXTRAS: dict[str, Entry] = {
    "counters": ("The source has (or lacks) counters of a kind.", None),
    "exists_derived": ("A permanent with these current characteristics exists "
                       "(cant_attack, cant_block, cast_as_though_flash only).",
                       None),
    "is_attached": ("The source is attached to something.", None),
    "is_monstrous": ("The source is monstrous (701.37b).", H_MONSTROSITY),
    "top_of_library": ("The top card of a library matches a filter.",
                       '"The top card of your library is black"'),
}

TRIGGER_EVENT_DESCRIPTIONS: dict[str, Entry] = {
    "ability_activated": ("An ability is activated; binds `sid` (that ability) and `life_paid` (the life its own cost took).", None),
    "attacks": ("A creature attacks.", None),
    "attacks_unblocked": ("An attacking creature goes unblocked; `batched` fires once per block declaration.",
                          H_BATCHED),
    "becomes_attached": ("An Aura, Equipment or Fortification becomes attached to a permanent or player; the subject is the attachment, and the filter's `attached_to` asks the host.",
                         '"Whenever an Aura you control becomes attached to a creature you control"'),
    "becomes_blocked": ("An attacking creature becomes blocked.", None),
    "becomes_unattached": ("An Aura or Equipment stops being attached to a permanent, however it came off, its own departure included; the subject is the attachment, and `{\"binding\": \"host\"}` the permanent it came off.",
                           '"Whenever this Equipment becomes unattached from a permanent, sacrifice that permanent"'),
    "becomes_level": ("A Class reaches a level.", '"When this Class becomes level N"'),
    "becomes_crewed": ("A crew ability of a Vehicle resolves (702.122d); the subject is the Vehicle.",
                       "Whenever this Vehicle becomes crewed"),
    "becomes_monarch": ("A player becomes the monarch.", H_MONARCH),
    "becomes_monstrous": ("A creature becomes monstrous.", H_MONSTROSITY),
    "becomes_tapped": ("A permanent becomes tapped; `attack_declaration: false` drops the tap of being declared as an attacker.", None),
    "becomes_target": ("A permanent or player becomes the target of a spell or ability; `targeted_by` narrows it to a spell, an ability or an activated ability.", None),
    "becomes_untapped": ("A permanent becomes untapped.", None),
    "begin_combat": ("At the beginning of combat.", None),
    "blocks": ("A creature blocks.", None),
    "chapter": ("A Saga reaches a chapter (supplied by rule, never written).", "Sagas"),
    "connives": ("A permanent connives, once per connive after it completes; the subject is the conniver.",
                 '"Whenever a creature you control connives"'),
    "counter_placed": ("Counters are put on a permanent or player; with `counter` and `nth`, the placement that puts the Nth counter of that kind on it.",
                       None),
    "counter_removed": ("Counters are removed from a permanent or card, once per counter; `counter` names the kind and `removed_by: \"you\"` requires you to be the remover.",
                        '"Whenever you remove a time counter" — `counter_removed`'),
    "creature_dies": ("A creature dies.", None),
    "creatures_attack_player": ("One or more creatures attack a player.",
                                '"Whenever one or more creatures attack one of your opponents"'),
    "creatures_deal_combat_damage": ("One or more creatures deal combat damage to one or more players.",
                                     '"One or more creatures … one or more players"'),
    "cycle": ("A card is cycled.", '"When you cycle this card…"'),
    "damage_prevented": ("Damage is prevented.", None),
    "deals_combat_damage": ("A creature deals combat damage to anything.",
                            '"…deals combat damage", to anything — `deals_combat_damage`'),
    "deals_combat_damage_to_planeswalker": ("A creature deals combat damage to a planeswalker.",
                                            '"…deals combat damage to a player or planeswalker"'),
    "deals_combat_damage_to_player": ("A creature deals combat damage to a player.", None),
    "deals_damage": ("A source deals any damage to anything, combat or noncombat; once per damage event (a combat damage step or one effect), `amount` its total; the subject is the dealer.",
                     '"Whenever this creature deals damage" — `deals_damage`'),
    "deals_damage_to_player": ("A source deals any damage to a player; `batched` fires once per combat damage step or effect op, with `damaged_players` the seats it hit.",
                               H_BATCHED),
    "dealt_damage": ("A permanent is dealt damage; `batched` fires once per simultaneous damage event, `amount` its total.",
                     H_BATCHED),
    "dies": ("A permanent dies.", None),
    "discard": ("A player discards a card; `batched` fires once per discard, however many cards it takes.",
                H_BATCHED),
    "draw": ("A player draws a card.", None),
    "draw_step": ("At the beginning of the draw step.", None),
    "end_step": ("At the beginning of the end step.", None),
    "expend": ("You expend N (`nth`): the spell payment that takes your mana spent to cast spells this turn to N or more.",
               'Expend — "Whenever you expend N"'),
    "explores": ("A permanent explores, once per explore after it completes, even of an empty library; the subject is the explorer.",
                 '"Whenever a creature you control explores"'),
    "explores_land": ("A permanent explores and reveals a land card; the subject is the explorer.",
                      '"Whenever a creature you control explores"'),
    "explores_nonland": ("A permanent explores and reveals a nonland card; the subject is the explorer.",
                         '"Whenever a creature you control explores"'),
    "fights": ("A creature fights, once per creature in each fight that happens; the subject is the creature that fought.",
               '"Whenever a creature you control fights"'),
    "gives_gift": ("A player gives a gift (702.174): a spell with a promised gift resolves, or a permanent's gift trigger does; `gift_to` binds the recipient.",
                   '"Whenever you give a gift"'),
    "land_played": ("A land is played.", None),
    "last_counter_removed": ("The last counter of the `counter` kind is removed from a permanent, by anything.",
                             "Vanishing — a permanent that counts itself out"),
    "leaves_battlefield": ("A permanent leaves the battlefield.", None),
    "leaves_graveyard": ("A card leaves a graveyard.", None),
    "lose_control": ("You lose control of this permanent; the ability is the former "
                     "controller's (603.10a).", "When you lose control of it"),
    "life_lost": ("A player loses life; with `nth`, that player's Nth separate loss this turn; `batched` fires once per simultaneous loss, however many players it reaches.",
                  '"Whenever an opponent loses life"'),
    "investigates": ("A player investigates, once per investigation; `nth` counts that player's investigations this turn.",
                     "Investigate — the `investigate` op and the `investigates` trigger"),
    "reveals_first_draw": ("The player reveals the first card they draw this turn under this permanent's `reveal_first_draw` static (\"this way\"); the subject is the revealed card.",
                           "`reveal_first_draw` — the first card of the turn, revealed as it is drawn"),
    "surveils": ("A player surveils, once per surveil after its cards are placed (never for surveil 0); `nth` counts that player's surveils this turn.",
                 "Surveil — the `surveil` op and the `surveils` trigger"),
    "mutates": ("A creature mutates.", '"Whenever this creature mutates…"'),
    "permanent_enters": ("A permanent enters the battlefield.", None),
    "postcombat_main": ("At the beginning of the postcombat main phase.", None),
    "precombat_main": ("At the beginning of the precombat main phase.", None),
    "put_into_graveyard": ("A card is put into a graveyard from another zone; `from_zones` narrows where from, `batched` fires once per simultaneous move with `moved` its matching cards, and `nth` counts those moves this turn.",
                           '"…put into your graveyard from anywhere" — `put_into_graveyard`'),
    "sacrificed": ("A permanent is sacrificed.", None),
    "searches_library": ("A player searches a library.", None),
    "self_enters": ("This permanent enters the battlefield.", None),
    "spell_cast": ("A spell is cast.", None),
    "state": ("A state holds (603.8): the trigger's `state` condition; no event.",
              "`state` — \"When there are four or more page counters on this artifact\""),
    "spell_copied": ("A spell is copied (magecraft's other half).",
                     "`spell_copied`, and why magecraft is two abilities"),
    "token_created": ("A token is created.", None),
    "turned_face_up": ("A face-down permanent is turned face up; the subject is that permanent, face up.",
                       '"When this creature is turned face up"'),
    "transforms": ("A permanent transforms in place (701.28); the subject is that permanent, showing the face it turned to.",
                   '`transforms` — "Whenever this creature transforms into …"'),
    "upkeep": ("At the beginning of the upkeep.", None),
    "wins_clash": ("A clashing player wins a clash (701.23b), whatever made it; a lost or tied clash fires nothing.",
                   "Clash"),
    "wins_coin_flip": ("A player wins a coin flip (705); a lost flip fires nothing.",
                       '"Whenever you win a coin flip"'),
    "you_attack": ("You attack with one or more creatures.", '"Whenever you attack"'),
    "you_gain_life": ("You gain life.", None),
}

STATICS: dict[str, Entry] = {
    "ability_cost_increase": ("Activated abilities of a class (`equip`, or `any` beside `targeting`) cost more generic mana (`cost.mana`); `activated_by` names the activator, `targeting` is read against the chosen targets.",
                              "…and on activated abilities"),
    "ability_cost_reduction": ("Activated abilities of a class (`equip`, or `any` beside `targeting`, `first_each_turn` or `from_graveyard`) cost less; `first_during_your_turn` limits it to your first matching activation of your turn; `first_each_turn` to your first activation each turn of an ability whose source matches `affects`, mana abilities included; `from_graveyard` to abilities of cards in your graveyard; `mana_floor` stops its cut where the cost keeps that many mana.",
                               "A static that discounts another permanent's activated ability"),
    "activate_loyalty_as_though_instant": ("The player may activate loyalty abilities any time they could cast an instant.",
                                           None),
    "add_mana_on_tap": ("Whenever a matching permanent is tapped for mana, add extra mana.", None),
    "add_subtype": ("Matching permanents have an extra subtype; a printed one with "
                    "`off_battlefield` also reaches matching spells you control and cards "
                    "you own in every other zone; `\"subtypes\": \"all_creature_types\"` is "
                    "every creature type (changeling).",
                    '"…is the chosen type in addition to its other types"'),
    "attack_tax": ("Matching creatures can't attack unless their controller pays "
                   "(`x_per_attacker`: {X} read off each attacker).",
                   "Pricing an attack rather than forbidding it"),
    "attack_despite_defender": ("Matching creatures can attack as though they didn't have "
                                "defender (`defending`: only the players it names).",
                                "Attacking as though it didn't have defender"),
    "attacks_if_able": ("Matching creatures attack each combat if able "
                        "(`defending`: only a named player obeys it).", "The continuous form"),
    "black_mana_as_phyrexian": ("The player may pay life for each {B} in a cost.",
                                '`black_mana_as_phyrexian` — K\'rrik\'s "For each {B} in a cost"'),
    "blocks_if_able": ("Matching creatures block each combat if able (any attacker obeys it).",
                       "Block requirements"),
    "lure": ("All creatures able to block a matching attacker do so (`blockers`: only those).",
             "Block requirements"),
    "block_restriction": ("Matching creatures can't block, or can only block under a rule.",
                          "Block restrictions"),
    "block_tax": ("Matching creatures can't block unless their controller pays.",
                  "Pricing a block rather than forbidding it"),
    "buff": ("Matching permanents get +N/+M.", H_STATIC_MAGNITUDE),
    "cant_activate_abilities": ("The player can't activate matching abilities.", None),
    "cant_attack": ("Matching creatures can't attack.", H_LANDWALK),
    "cant_attack_alone": ("Matching creatures can't attack alone.", "Can't attack or block **alone**"),
    "cant_attack_you": ("Matching creatures can't attack you or your planeswalkers "
                        "(`player_only`: you alone).",
                        "Forbidding an attack on you rather than pricing it"),
    "cant_attack_attacked_players": ("Matching creatures can't attack a player they already "
                                     "attacked this turn (their planeswalkers stay open).",
                                     "Not the same player twice in a turn"),
    "cant_block": ("Matching creatures can't block.", H_LANDWALK),
    "can_block_only": ("Matching creatures can block only attackers matching `attackers`.",
                       "Can block only creatures with …"),
    "assign_damage_as_though_unblocked": ("Matching creatures' controller may have each, when "
                                          "blocked, assign all its combat damage as though it "
                                          "weren't blocked.",
                                          "Combat damage as though it weren't blocked"),
    "combat_damage_by_toughness": ("Matching creatures assign combat damage equal to their "
                                   "toughness rather than their power.",
                                   "Combat damage equal to toughness"),
    "cant_block_alone": ("Matching creatures can't block alone.", "Can't attack or block **alone**"),
    "cant_cast_spells": ("The player can't cast matching spells.", None),
    "cant_cast_spells_from_zones": ("The player can't cast spells from the listed zones.",
                                    H_CANT_CAST_ZONES),
    "cant_gain_life": ("The player can't gain life.", '"Your opponents can\'t gain life"'),
    "cant_have_counters": ("Matching permanents can't have counters of the kind put on them.",
                           "`cant_have_counters` — a placement that doesn't happen"),
    "cant_lose_the_game": ("The player can't lose the game.", None),
    "cant_sacrifice": ("Matching permanents can't be sacrificed.", "Forbidding a sacrifice, continuously"),
    "cant_search_library": ("The player can't search libraries.",
                            '"Can\'t cause their controller to search their library"'),
    "damage_cant_be_prevented": ("No damage can be prevented: every prevention effect is skipped.",
                                 '"Damage can\'t be prevented"'),
    "all_damage_wither": ("All damage to creatures, from every source, is dealt as -1/-1 counters.",
                          '"All damage is dealt as though its source had wither"'),
    "cant_win_the_game": ("The player can't win the game.", None),
    "cast_as_though_flash": ("The player may cast matching spells as though they had flash.", None),
    "cast_from_graveyard": ("The player may cast matching spells from their graveyard, narrowed to "
                            "cards surveilled this turn by `surveilled_this_turn`, for life equal "
                            "to their mana value with `pay_life_instead`, for an escape "
                            "cost with `escape`, or with retrace's land discard on top with "
                            "`grants_retrace`; metered once per permanent type, the type a "
                            "multi-type card is billed as named by its cast line, with "
                            "`per_permanent_type`; with "
                            "`active_zones: [\"graveyard\"]`, the card may cast itself from there.",
                            H_CASTING_FROM_GY),
    "cast_from_library_top": ("The player may cast spells from the top of their library: for life "
                              "with `pay_life_instead`, or matching `affects_spells` at the printed "
                              "cost, granting `cast_gains_keywords` to what is cast that way.",
                              None),
    "cast_only_at_sorcery_speed": ("The player may cast matching spells only at sorcery speed.", None),
    "control": ("The `controller` seat (`you`, `monarch`) controls the enchanted permanent while it applies.",
                "\"You control enchanted creature\" — the `control` static"),
    "crew_power_bonus": ("Matching creatures crew as though their power were N greater.",
                         "Crews Vehicles as though its power were N greater"),
    "damage_life_floor": ("Damage can't reduce the player's life below N.", H_FLOOR),
    "damage_doesnt_cause_life_loss": ("Damage dealt to the player causes no life loss; it is still dealt.",
                                      H_FLOOR),
    "double_land_mana": ("Lands the player taps for mana add twice as much.", None),
    "double_land_triggers": ("The player's landfall-style triggers fire twice.", None),
    "double_nonland_mana": ("Nonland permanents the player taps for mana add twice as much.", None),
    "double_triggers": ("Matching permanents' triggered abilities trigger an additional time.",
                        "`double_triggers`, and its two axes"),
    "draw_limit": ("The player can't draw more than N cards each turn.",
                   '"Can\'t draw more than one card each turn"'),
    "enters_tapped": ("Matching permanents enter tapped.", None),
    "enters_untapped": ("Matching permanents enter untapped, over anything that would tap them.", None),
    "enters_with_additional_counters": ("Matching permanents enter with additional counters.",
                                        "`enters_with_additional_counters` — a static about other arrivals"),
    "extra_land_drops": ("The player may play N additional lands each turn.", None),
    "free_cast_permission": ("The player may cast matching spells without paying their mana cost.",
                             "`free_cast_permission` — Dracogenesis' standing free cast"),
    "freeze_opponent_lands": ("The player's lands don't untap during their untap step.", None),
    "goaded": ("Matching creatures are goaded by the static's controller while it applies.",
               "Goaded for as long as a static applies"),
    "grant_ability": ("Matching permanents have one of the card's `grantable_abilities`.",
                      "`grant_ability` as a static, and where the line now runs"),
    "grant_exiled_abilities": ("Matching permanents have every activated ability of the cards of `types` exiled with this permanent.",
                               "`grant_exiled_abilities` — abilities lent by the cards exiled with a permanent"),
    "grant_graveyard_abilities": ("Matching permanents have every activated ability of the cards of `types` in the controller's graveyard.",
                                  "`grant_graveyard_abilities` — abilities lent by the cards in your graveyard"),
    "grant_keyword": ("Matching permanents have keywords.", None),
    "granted_alternative_cost": ("The player may pay `cost` (energy or life) instead of matching spells' mana cost.",
                                 "`granted_alternative_cost` — paying energy instead of a spell's mana cost"),
    "grant_warp": ("Matching spells the player casts have warp for a price.",
                   "`grant_warp` — a card-level price handed to somebody else's cards"),
    "grant_blitz": ("Matching creature spells the player casts have blitz at their own mana cost.",
                    "`grant_blitz` — blitz at a spell's own mana cost"),
    "grant_evoke": ("Matching spells the player casts from hand have evoke for a price.",
                    "`grant_evoke` — evoke for a price handed to spells you cast from hand"),
    "grant_miracle": ("Matching cards in the player's hand have miracle for a price.",
                      "`grant_miracle` — miracle handed to cards in your hand"),
    "grant_pay_generic_with": ("Matching spells the player casts have convoke, improvise or delve.",
                               "`grant_pay_generic_with` — \"spells you cast have improvise\""),
    "legend_rule_exemption": ("The legend rule doesn't apply to matching permanents.",
                              "`legend_rule_exemption` — the legend rule doesn't apply"),
    "look_at_library_top": ("The player may look at the top card of their library any time.", None),
    "lose_all_abilities": ("Matching permanents lose all abilities.",
                           "`lose_all_abilities`, and why `abilities_of` exists"),
    "imprint_characteristics": ("This creature has the power, toughness and creature types of the last creature card exiled with it.",
                                "`imprint_characteristics` — Duplicant's size from a card in exile"),
    "lose_keyword": ("Matching permanents lose keywords and can't have or gain them.",
                     "`lose_keyword` — the other kind of removal, at the other end of the pipeline"),
    "lose_keyword_timestamped": ("Matching permanents lose keywords; a grant newer than the removal gives one back (613.7).",
                                 "`lose_keyword_timestamped` — \"loses flying\", with no \"can't have\""),
    "mana_retention": ("The player doesn't lose unspent mana of the listed symbols as steps and phases end.",
                       "Player-wide statics"),
    "mana_becomes_colorless": ("Unspent mana the player would lose becomes colorless instead.",
                               "Player-wide statics"),
    "must_attack_with_at_least_one_creature": ("The player must attack with at least one creature each combat if able.",
                                               '"…must attack with at least one creature" — a requirement on a player'),
    "no_hand_limit": ("The player has no maximum hand size.", None),
    "maximum_hand_size": ("The player's maximum hand size is N; the newest hand-size effect wins.",
                          "Player-wide statics"),
    "player_hexproof": ("The player has hexproof: opponents' spells and abilities can't target them.",
                        "Player-wide statics"),
    "player_protection": ("The player has protection from a quality: damage, targeting and enchanting by it.",
                          "Protection"),
    "opponents_cant_force_discard_or_sacrifice": ("Opponents' spells and abilities can't make the player discard or sacrifice.",
                                                  '"Can\'t cause you to discard cards or sacrifice permanents"'),
    "play_lands_from_graveyard": ("The player may play lands from their graveyard: every land, or "
                                  "only those whose printed face matches `affects_spells`, or "
                                  "those surveilled this turn with `surveilled_this_turn`; "
                                  "one a turn, as the land type's use, with `per_permanent_type`.",
                                  H_CASTING_FROM_GY),
    "play_lands_from_library_top": ("The player may play lands from the top of their library.", None),
    "plot_cost_reduction": ("Plotting a card from the player's hand costs N less generic mana.", "Plot"),
    "blitz_cost_reduction": ("Blitz costs the player pays cost N less generic mana.",
                             "`grant_blitz` — blitz at a spell's own mana cost"),
    "prevent_all_but": ("Prevent all but N of each instance of damage to matching permanents.",
                        "Prevent all but N of that damage"),
    "prevent_damage": ("Prevent damage dealt to matching permanents (absorb N, all of it, all of it as that many +1/+1 counters, all of it at the cost of N +1/+1 counters, or all of it and then `effects`) or N of each damage to a seat from a matching dealer; `combat_only` or `noncombat_only` narrows it to combat or noncombat damage.",
                       "Absorb, which is not protection with a number"),
    "protection": ("Matching permanents have protection from a quality.", "Protection"),
    "replace_counters": ("Counters put on matching permanents are replaced (doubled, redirected).",
                         "Counters replaced on the way in"),
    "replace_damage": ("Damage dealt by or to matching permanents is multiplied, increased by N or redirected.",
                       "Damage multiplied on the way out"),
    "note_exiled_mana_value": ("This permanent notes the mana value of each card put into exile while "
                               "it is on the battlefield; read back by `greatest_noted_exile_mana_value`.",
                               "A size read off the mana values noted as cards are exiled"),
    "replace_dies": ("If a matching permanent would die, exile it instead, optionally creating tokens.",
                     '"If a nontoken creature an opponent controls would die, instead exile that card"'),
    "replace_draw": ("If the player would draw a card, draw more instead.",
                     '"If you would draw a card, draw two cards instead"'),
    "replace_empty_draw": ("If the player would draw from an empty library, they win instead, or its `effects` happen instead.",
                           '"If you would draw a card while your library has no cards in it"'),
    "replace_graveyard": ("If a matching card would go to a graveyard, it goes elsewhere.", None),
    "replace_life_gain": ("If the player would gain life, they gain more, or lose that much, instead.",
                          '"If you would gain life, you gain twice that much life instead"'),
    "replace_life_loss": ("If the player would lose life, they lose more instead.",
                          '"If a player would lose life, they lose twice that much instead"'),
    "replace_lose_game": ("If the controller would lose the game, `effects` happen instead "
                          "(exiling this permanent, setting the life total).",
                          H_LOSE_GAME_INSTEAD),
    "replace_mill": ("If the player would mill, they mill more instead.", "Doubling a mill"),
    "replace_surveil": ("Each time the player surveils, they look at more cards; `surveil_optional` makes each static a \"may\".",
                        "Looking at more cards when you surveil"),
    "replace_proliferate": ("If the player would proliferate, they proliferate again.",
                            "Proliferating twice"),
    "replace_explore": ("If a matching permanent would explore, it explores, then explores again.",
                        "Exploring twice"),
    "replace_token_creation": ("If the player would create tokens, create more, different or additional ones instead; `copy_instead` asks whether to make that many copies of a chosen creature instead, `first_during_your_turn` only on the first creation of your turn.",
                               '"If you would create a … token, instead …"'),
    "reveal_first_draw": ("The player reveals the first card they draw each turn as they draw it; `reveal_optional` makes it a \"may\".",
                          "`reveal_first_draw` — the first card of the turn, revealed as it is drawn"),
    "reveal_library_top": ("The player plays with the top card of their library revealed.", None),
    "set_colors": ("Matching permanents are the given colors.", "`set_colors`"),
    "set_creature_types": ("Matching permanents' creature types are exactly the given ones; other subtypes and types stay.",
                           "`set_creature_types` — \"it loses all other creature types\""),
    "set_pt": ("Matching permanents have base P/T N/M.", None),
    "set_types": ("Matching permanents are the given card types and lose the others.",
                  "`set_types` now strips orphaned subtypes"),
    "skip_draw_step": ("The player skips their draw step.", None),
    "skip_extra_turn": ("The player skips extra turns.", None),
    "skip_untap_step": ("Matching permanents don't untap during their controller's untap step.",
                        H_UNTAP_NONE),
    "spell_cost_increase": ("Matching spells cost more (mana or life) to cast.",
                            "Making *other* spells cost more, in life"),
    "spell_cost_reduction": ("Matching spells cost less to cast.", "Making *other* spells cheaper"),
    "spells_cant_be_countered": ("Matching spells can't be countered.", H_CANT_COUNTER),
    "spells_have_cascade": ("Matching spells you cast (`affects_spells`, with its origin zone) with mana value `max_mana_value` or less have cascade.",
                            "Spells a static gives cascade — `spells_have_cascade`"),
    "spend_mana_as_any_color": ("The player may spend mana as though it were any color.",
                                "`spend_mana_as_any_color` — Chromatic Orrery's colour waiver"),
    "untap_during_each_untap_step": ("Matching permanents untap during each other player's untap step too.",
                                     "Untapping on somebody else's turn"),
    "untap_limit": ("The player untaps at most N permanents during their untap step.", H_UNTAP_NONE),
    "ward": ("Matching permanents have ward with a cost.", "Ward with a cost"),
}

COST_REDUCTION: dict[str, Entry] = {
    "amount": ("Costs N less (usually gated on a `condition`).", H_CHEAPER),
    "count": ("Costs {1} less for each object a filter finds.", H_CHEAPER),
    "creatures_died_this_turn": ("Costs {1} less for each creature that died this turn "
                                 "under the named players.",
                                 "A reduction that reads the turn's dead"),
    "distinct_mana_values": ("…for each different printed mana value among a filter's objects.",
                             "A reduction that counts mana values"),
    "energy_spent_this_turn": ("Costs {1} less for each {E} a player paid or lost this turn.",
                               "A reduction that reads energy paid or lost"),
    "opponents_attacked_this_turn": ("Costs {1} less for each opponent the named players attacked this turn.",
                                     "Battlefront"),
    "greatest_count": ("…for the greatest number any one player has.",
                       "A reduction that maximises a per-player tally"),
    "greatest_mana_value": ("…by the greatest mana value among a filter's objects.",
                            "…by the greatest mana value of a commander you own"),
    "total_mana_value": ("…by the total mana value of a filter's objects.",
                         "A reduction that sums mana values"),
    "total_power": ("…by the total power of a filter's objects.", None),
}

COST_REDUCTION_FILTER: dict[str, Entry] = {
    "any_of": ("Count an *or* of characteristics.", "A reduction that counts an *or* of characteristics"),
    "modified": ("A counter, an Equipment, or an Aura you control on it (700.9).",
                 "A reduction that counts modified creatures"),
    "zone": ("Count in a zone other than the battlefield.", "Counting filters, and the `zone` key"),
}

#: Keys only a `spell_cost_reduction`'s `affects_spells` takes, beyond `SPELL_FILTER_KEYS`.
SPELL_COST_REDUCTION_FILTER: dict[str, Entry] = {
    "exclude_self": ("Not this card (\"other\" Dragon spells) -- the eminence case.",
                     "Eminence — a static that works from the command zone"),
    "from_zone": ("Cast from this zone, or one of a list (\"from your graveyard\").",
                  "A discount that asks where the spell is cast from"),
    "not_from_zone": ("Not cast from this zone or list (\"other than your hand\").",
                      "A discount that asks where the spell is cast from"),
    "not_owned": ("The caster does not own the spell (\"spells you cast but don't own\").",
                  "A discount that asks who owns the spell"),
    "power": ("The spell's power as cast: printed, or a `*/*`'s CDA.",
              "`power` / `toughness` — a *derived* characteristic, read at a fixed layer"),
}

ABILITY_COSTS: dict[str, Entry] = {
    "blight": ("Blight N: the payer puts N -1/-1 counters on a creature they control.",
               "`blight` — -1/-1 counters on a creature the payer chooses"),
    "discard": ("Discard N cards.", None),
    "discard_selector": ("…matching this selector.", None),
    "discard_self": ("Discard this card (cycling).", "Cycling"),
    "discard_hand": ("Discard your hand: every card in it, no choice; an empty hand pays it.",
                     "`discard_hand` — discard your hand as a cost"),
    "discard_x": ("Discard X cards, X announced and bounded by the hand.",
                  "`discard_x` — discard X cards, X announced"),
    "exert": ("Exert the source.", "`exert` — the keyword as a cost"),
    "exile_from_graveyard": ("Exile matching cards from your graveyard; `as` names them for the effects, `link` exiles them with the permanent.",
                             "Coin of Fate — an exile-from-graveyard cost that names what it exiled"),
    "exile_from_hand": ("Exile a matching card from your hand (a pitch cost).",
                        "`exile_from_hand` — the pitch cost, and why it is not a discard"),
    "behold": ("Behold: choose matching permanents you control or reveal matching cards from hand.",
               "behold — choose a permanent or reveal a card"),
    "reveal_from_hand": ("Reveal matching cards from your own hand; nothing moves.",
                         "behold — choose a permanent or reveal a card"),
    "choose_type": ("`\"creature_type\"`: choose a creature type as the cost is paid, then `behold` creatures of it; the spell reads it as `{\"chosen_type_of\": \"self\"}`. Spell additional costs only.",
                    "behold — choose a permanent or reveal a card"),
    "exile_self": ("Exile the source.", None),
    "exile_self_from_hand": ("Exile this card from your hand.", None),
    "tuck_self": ("Put the source on the bottom of its owner's library.",
                  "`tuck_self` — the source to the bottom of its owner's library"),
    "loyalty": ("A loyalty cost (+N / -N).", "Planeswalkers"),
    # The heading prints a real minus sign (U+2212), and the slug keeps the
    # difference from a hyphen, so the glyph is load-bearing.
    "loyalty_x": ("A -X loyalty cost.", "`loyalty_x` — a −X loyalty cost"),  # noqa: RUF001
    "mana": ("A mana cost.", None),
    "mana_reduction": ("A reduction applied to this ability's mana cost.", H_CHEAPER),
    "mill": ("Mill N cards off your own library.", "`mill` — a cost, and never an effect"),
    "pay_energy": ("Pay N energy ({E}); inside `may`, a value expression, or 1 counted by `any_amount`.",
                   '"You may pay one or more {E}" — a variable energy payment'),
    "pay_life": ("Pay N life, or a value expression (inside `may`, read with the effect's bindings).",
                 '"You may pay that much life. If you do…"'),
    "pay_life_x": ("Pay X life, X announced.", None),
    "process": ("Put N cards opponents own from exile into their owners' graveyards (the Eldrazi processors).",
                "`process` — cards an opponent owns, from exile to a graveyard"),
    "put_counters": ("Put N counters of a kind on the source.",
                     "`put_counters` — counters on the source, paid on activation"),
    "remove_counters": ("Remove N counters of a kind from the source.", None),
    "remove_counters_from_among": ("Remove N counters of any kinds, or of the one `counter` names, from among permanents the payer picks.",
                                   "`remove_counters_from_among` — counters off permanents the payer picks"),
    "remove_counters_x": ("Remove X counters (of the named kind) from the source, or all from one permanent `from` picks; X announced and bounded by them.",
                          "`remove_counters_x` — remove X counters, X announced"),
    "return_to_hand": ("Return a matching permanent to hand; `as` names it, and whom it was attacking, for the effects.",
                       "Ninjutsu — swapping into a combat already under way"),
    "sacrifice": ("Sacrifice a matching permanent (or `count` of them); `as` names it for the effects; a list of selectors is several parts, each paid by different permanents.",
                  "Ghoulcaller Gisa — a sacrifice cost that names what it sacrificed"),
    "sacrifice_x": ("Sacrifice X matching permanents, X announced and bounded by them.",
                    "`sacrifice_x` — sacrifice X permanents, X announced"),
    "tap": ("{T}: tap the source.", None),
    "tap_permanents": ("Tap N other permanents, or `total_power` of them (crew).",
                       "Crew — a tap cost measured in power"),
    "tap_x": ("Tap X matching untapped permanents, X announced and bounded by them.",
              "`tap_x` — tap X untapped permanents, X announced"),
    "times": ("Pay the whole cost that many times (cumulative upkeep).", None),
    "untap": ("{Q}: untap the source.", None),
    "untap_permanents": ("Untap N other permanents.", None),
    "x_value": ("X fixed by the card rather than announced.",
                "`x_value` — an X the card fixes, not the player"),
    "x_minimum": ("The least X an activated ability may announce (\"X can't be 0\").",
                  "`x_minimum` — X can't be 0"),
}

CARD_LEVEL_COSTS: dict[str, Entry] = {
    "additional_cost": ("A non-mana additional cost.", "An additional cost that is not mana"),
    "additional_cost_options": ("A choice between prices; tiered when each buys a different effect.",
                                H_TIERED),
    "additional_optional": ("An optional additional cost (kicker-like, non-mana).", None),
    "additional_repeatable": ("An additional cost that may be paid any number of times.", None),
    "alternative_cost": ("A non-mana alternative cost.", "An *alternative* cost that is not mana"),
    "ascend": ("Ascend (a state trigger, not a price).", "Ascend"),
    "bestow": ("Bestow cost.", "Bestow — the alternative cost that changes what the spell points at"),
    "buyback": ("Buyback cost.", None),
    "cost_reduction": ("This spell costs less to cast.", H_COST_REDUCTION),
    "dredge": ("Dredge N.", H_DREDGE),
    "emerge": ("Emerge cost.", None),
    "offering": ("Offering: a selector for the sacrificed permanent; the printed cost less its mana cost, colour included, at instant timing.",
                 "Offering"),
    "evoke": ("Evoke cost (mana or a full cost, as a pitch evoke); the cast is evoked.", None),
    "impending": ("Impending N and its cost.", "Impending — a creature that is not one until it counts down"),
    "flashback": ("Flashback cost.", "Flashback"),
    "foretell": ("Foretell cost.", "Foretell"),
    "gift": ("The gift promised (a noun phrase).", H_GIFT),
    "kicker": ("Kicker cost, `{X}` allowed.", "Kicker"),
    "x_minimum": ("The least X the spell may be cast for, on any line whose cost has `{X}` (\"X can't be 0\").",
                  "`x_minimum` — X can't be 0"),
    "madness": ("Madness cost.", H_DREDGE),
    "mayhem": ("Mayhem cost: castable from the graveyard if discarded this turn.", "Mayhem"),
    "morph": ("Morph cost.", H_MORPH),
    "disguise": ("Disguise cost: morph's face-down cast, and the shell has ward {2}; on any permanent card.",
                 H_DISGUISE),
    "multikicker": ("Multikicker cost.", "Multikicker"),
    "escalate": ("Escalate cost (mana or a full cost), paid once per mode beyond the first.", "Escalate"),
    "mutate": ("Mutate cost.", "Mutate — two cards, one permanent, and one synthesised `CardDef`"),
    "overload": ("Overload cost.", "Overload"),
    "plot": ("Plot cost: pay it to exile this from hand, then cast it free on a later turn.", "Plot"),
    "pay_generic_with": ("Convoke, improvise or delve: what may pay generic mana.",
                         "Convoke, improvise and delve"),
    "retrace": ("Retrace.", 'Retrace and "by discarding a card"'),
    "graveyard_additional_cost": ("Castable from the graveyard at the printed price plus this cost (retrace's slot).",
                                  'Retrace and "by discarding a card"'),
    "splice": ("Splice cost.", "Splice"),
    "spree": ("Spree: priced modes, a non-empty subset bought on cast; a target spec's `spree_mode` is declared only when its mode is bought.", H_SPREE),
    "strive": ("Strive: more per target beyond the first.", "Strive"),
    "suspend": ("Suspend N and its cost.", None),
    "warp": ("Warp cost.", None),
}

FACE_KEYS: dict[str, Entry] = {
    "back_face": ("The face a transforming permanent turns over to.", "Transforming double-faced cards"),
    "second_face": ("A second spell the same card may be cast as.", H_SECOND_FACE),
    "second_face_zone": ("Where the second face is cast from: `hand` or `graveyard`.", H_SECOND_FACE),
    "prepared_face": ("The spell a prepared permanent may cast a copy of.", "Prepared"),
    "fuse": ("Both halves may be cast as one spell.", "Fuse — the case where the answer is *both* faces"),
    "adventure": ("The second face exiles and the front is cast from exile.", H_SECOND_FACE),
}

RIDER_KEYS: dict[str, Entry] = {
    "exiles_itself": ("Exile this card as it resolves.", '"Exile <this card>." -- a spell that exiles itself'),
    "tucks_itself": (
        "Put this card Nth from the top, on the bottom, or shuffled into its owner's library as it resolves.",
        "\"Put <this card> into its owner's library\" -- tucks_itself",
    ),
    "suspends_itself": (
        "Exile this card with N time counters on it, suspended, as it resolves.",
        '"Exile <this card> with N time counters on it." -- suspends_itself',
    ),
    "uncounterable": ("This spell can't be countered.", H_CANT_COUNTER),
    "rebound": ("Rebound.", "Rebound"),
    "split_second": ("Split second.", None),
    "epic": ("Epic.", "Epic"),
    "miracle": ("Miracle cost.", H_DREDGE),
    "graveyard_cast": ("Castable from a graveyard on its own say-so.", H_CASTING_FROM_GY),
    "graveyard_cost": ("…and what that costs.", H_CASTING_FROM_GY),
    "graveyard_cast_transformed": ("Disturb: cast from the graveyard onto the back face.", "Disturb"),
    "splice_onto": ("What this card may be spliced onto.", "Splice"),
    "melds_with": ("The card this one melds with.", H_MELD),
    "melds_into": ("The permanent the pair melds into.", H_MELD),
    "as_though_flash": ("May be cast as though it had flash; the card does not have flash.",
                        '"If you cast it any time a sorcery couldn\'t have been cast"'),
    "flash_cost": ("May be cast as though it had flash by also paying this cost; at sorcery timing it is not paid.",
                   "Flash for a price"),
    "flash_if_targets": ("May be cast as though it had flash only at a target matching this filter; at sorcery timing it aims anywhere.",
                         "Flash if it targets"),
    "cant_cast_first_turns": ("Can't be cast during its controller's first N turns of the game.",
                              "Narrowing when a spell may be cast"),
    "cast_only_during": ("Castable only on whose turn (`turn`) and in which `steps` or `phase` it names, by any route.",
                         "Narrowing when a spell may be cast"),
    "toxic": ("Toxic N: the N, beside `toxic` in `keywords`.", "Toxic N"),
    "annihilator": ("Annihilator N: the N, beside `annihilator` in `keywords`.", "Annihilator N"),
    "vanishing": ("Vanishing N: the time counters it enters with; the upkeep tick and the sacrifice are supplied.",
                  "Vanishing — a permanent that counts itself out"),
    "companion": ("Companion: the printed deckbuilding condition, verbatim; inert in a game (702.139a).",
                  "Companion — a keyword that works outside the game"),
    "morph_counter": ("Megamorph: turns face up with a +1/+1 counter, beside `morph`.", H_MORPH),
    "as_cast": ("Named values fixed as the spell is cast, read by `spell_effects` as `{\"binding\": name}`.",
                '"As you cast this spell" — a value fixed at cast time'),
}

DELAYED_TRIGGER: dict[str, Entry] = {
    "event": ("The trigger event to watch.", None),
    "controller": ("Whose action must it be.", None),
    "condition": ("An intervening if, checked on arming and on resolution.", None),
    "subject": ("Scope the watch to one chosen object; a watch on its own departure looks back (603.10a).",
                "A delayed trigger scoped to one chosen object"),
    "recipient": ("The permanent being hit, for damage events.", "`recipient` — the permanent being hit"),
}

KEYWORDS: dict[str, Entry] = {
    "annihilator": ("Annihilator; N is the card-level `annihilator` field, or a "
                    "`grant_keyword` static's `annihilator` key.", "Annihilator N"),
    "banding": ("Banding.", "Banding"),
    "choose_a_background": ("Choose a Background (inert; deck-building only).",
                            "The inert keywords — partner, choose a Background and Doctor's companion"),
    "compleated": ("Compleated.", "`compleated` — the keyword"),
    "doctors_companion": ("Doctor's companion (inert; deck-building only).",
                          "The inert keywords — partner, choose a Background and Doctor's companion"),
    "daybound": ("Daybound.", "Daybound and nightbound — one field for the whole table"),
    "decayed": ("Decayed: can't block; sacrificed at end of the combat it attacks in.", "Decayed"),
    "deathtouch": ("Deathtouch.", None),
    "desertwalk": ("Desertwalk.", H_LANDWALK),
    "defender": ("Defender.", None),
    "double_strike": ("Double strike.", None),
    "dethrone": ("Dethrone.", "Dethrone"),
    "exalted": ("Exalted.", "Exalted"),
    "fear": ("Fear.", "Fear, intimidate, horsemanship, shadow and nonbasic landwalk"),
    "first_strike": ("First strike.", None),
    "flanking": ("Flanking.", "Flanking"),
    "flash": ("Flash.", None),
    "flying": ("Flying.", None),
    "forestwalk": ("Forestwalk.", H_LANDWALK),
    "haste": ("Haste.", None),
    "hexproof": ("Hexproof.", None),
    "horsemanship": ("Horsemanship.", "Fear, intimidate, horsemanship, shadow and nonbasic landwalk"),
    "indestructible": ("Indestructible.", None),
    "infect": ("Infect.", "Wither and infect"),
    "intimidate": ("Intimidate.", "Fear, intimidate, horsemanship, shadow and nonbasic landwalk"),
    "islandwalk": ("Islandwalk.", H_LANDWALK),
    "lifelink": ("Lifelink.", None),
    "melee": ("Melee.", "Melee"),
    "menace": ("Menace.", None),
    "mountainwalk": ("Mountainwalk.", H_LANDWALK),
    "nightbound": ("Nightbound.", "Daybound and nightbound — one field for the whole table"),
    "nonbasic_landwalk": ("Nonbasic landwalk.", "Fear, intimidate, horsemanship, shadow and nonbasic landwalk"),
    "partner": ("Partner (inert; deck-building only).",
                "The inert keywords — partner, choose a Background and Doctor's companion"),
    "phasing": ("Phasing.", 'Phasing — "does not exist", said by not being in a list'),
    "plainswalk": ("Plainswalk.", H_LANDWALK),
    "reach": ("Reach.", None),
    "read_ahead": ("Read ahead; a Saga's starting chapter, chosen as it enters.", "Read ahead"),
    "riot": ("Riot.", "Riot"),
    "shadow": ("Shadow.", "Fear, intimidate, horsemanship, shadow and nonbasic landwalk"),
    "shroud": ("Shroud.", "Shroud, which is the third member of that family"),
    "skulk": ("Skulk.", "Skulk"),
    "swampwalk": ("Swampwalk.", H_LANDWALK),
    "totem_armor": ("Totem armor (umbra armor).", None),
    "toxic": ("Toxic; N is the card-level `toxic` field. Never granted.", "Toxic N"),
    "trample": ("Trample.", None),
    "vigilance": ("Vigilance.", None),
    "wither": ("Wither.", "Wither and infect"),
}

CARD_TYPES: dict[str, Entry] = {
    "Land": ("A land.", None),
    "Creature": ("A creature.", None),
    "Artifact": ("An artifact.", None),
    "Enchantment": ("An enchantment.", None),
    "Instant": ("An instant.", None),
    "Sorcery": ("A sorcery.", None),
    "Planeswalker": ("A planeswalker.", "Planeswalkers"),
    "Battle": ("A battle.", "Battles"),
    "Kindred": ("Kindred (308): beside another card type; its subtypes are creature types.", "Kindred"),
    "Basic": ("Supertype: basic.", None),
    "Legendary": ("Supertype: legendary.", None),
    "Snow": ("Supertype: snow.", None),
}

DURATIONS: dict[str, Entry] = {
    "this_turn": ("Until this turn ends.", None),
    "your_next_end_step": ("Until your next end step begins.", None),
    "end_of_your_next_turn": ("Until the end of your next turn.", None),
    "later_turns": ("On a later turn only (plot, warp).", "Plot"),
    "while_exiled": ("For as long as it remains exiled.", None),
    "until_next_exile_by_source": (
        "Until the granting object exiles another card, or while exiled once it is gone.",
        None,
    ),
}

DECISIONS: dict[str, Entry] = {
    "priority": ("A player holds priority: pass, cast, activate, play a land.", None),
    "declare_attackers": ("Declare attackers.", None),
    "declare_blockers": ("Declare blockers.", None),
    "mulligan": ("Keep or mulligan an opening hand.", None),
    "discard_to_hand_size": ("Discard down to maximum hand size at cleanup.", None),
    "choose_objects": ("Choose objects from a pool (targets, searches, sacrifices).", None),
    "choose_mode": ("Choose a mode.", None),
    "choose_x": ("Announce X.", None),
    "may": ("Yes or no.", None),
    "choose_player": ("Choose a player.", None),
    "commander_zone_change": ("Send a commander to the command zone, or let it go.", None),
}

# --------------------------------------------------------------------------
# Families: a title, where the family is defined, the engine's names, and the
# curated map those names are held to.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Family:
    title: str  #: the exact `## ` heading in the generated file
    home: str | None  #: heading text of the family's main section in the source docs
    names: tuple[str, ...]  #: from the engine, in display order
    lookup: Callable[[str], Entry | None]  #: name -> (description, heading) or None
    intro: str
    #: The curated map held to ``names`` in the reverse direction, or None for a
    #: family that borrows another's descriptions (a subset cannot be checked
    #: for extras against its parent's map).
    own: dict[str, Entry] | None = None
    #: Extra columns: (header, cell function).
    columns: tuple[tuple[str, Callable[[str], str]], ...] = ()


def _yes(flag: bool) -> str:
    return "yes" if flag else ""


def _event_listeners() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for trigger, event in TRIGGER_EVENTS.items():
        out.setdefault(event, []).append(trigger)
    return out


def families() -> list[Family]:
    """Every family, in the order the reference prints them."""
    statics_lookup = STATICS.get
    listeners = _event_listeners()

    def selector_or_static(name: str) -> Entry | None:
        # The static entry first: `any_of` is in both languages and means a
        # different branch rule in each.
        return STATIC_FILTER_EXTRAS.get(name) or SELECTORS.get(name)

    def condition_or_static(name: str) -> Entry | None:
        return CONDITIONS.get(name) or STATIC_CONDITION_EXTRAS.get(name)

    def op_lookup(name: str) -> Entry | None:
        row = OPS.get(name)
        return None if row is None else (row[1], row[2])

    ops_sorted = tuple(
        sorted(known_ops(), key=lambda n: (OP_GROUPS.index(OPS[n][0]) if n in OPS else 99, n))
    )

    return [
        Family(
            "Effect ops", H_EFFECT_OPS, ops_sorted, op_lookup,
            "Every `op` an `effects` list may name. Each takes a spec dict; the common "
            "fields are `objects` (a selector), `player` (a player spec) and `amount` "
            "(a value expression). *Records `as`* marks the ops that write a binding "
            "when given an `as` name; the loader refuses `as` on any other.",
            own=OPS,  # type: ignore[arg-type]
            columns=(
                ("Group", lambda n: OPS[n][0] if n in OPS else ""),
                ("Records `as`", lambda n: _yes(n in RECORDING_OPS)),
            ),
        ),
        Family(
            "Selectors", H_SELECTORS, tuple(sorted(SELECTOR_KEYS)), SELECTORS.get,
            "Every key a selector (\"which objects\") may carry. All present keys must match.",
            own=SELECTORS,
        ),
        Family(
            "Player specs", H_PLAYER_SPECS, tuple(sorted(PLAYER_SPEC_NAMES)), PLAYER_SPECS.get,
            "The named player specs. The structured forms -- `{\"target\": …}`, "
            "`{\"controller_of_target\": …}`, `{\"controller_of\": …}`, `{\"owner_of\": …}`, "
            "`{\"binding\": …}`, `{\"not\": …}`, `{\"attacked_by\": …}`, "
            "`{\"dealt_combat_damage_by\": …}` (subject `\"self\"`, `\"any\"`, `subtypes` or `any_of`) -- are described "
            "under the same heading.",
            own=PLAYER_SPECS,
        ),
        Family(
            "Values", H_VALUES, tuple(sorted(VALUE_KEYS)), VALUES.get,
            "Every head a value expression may have, anywhere a number is expected.",
            own=VALUES,
        ),
        Family(
            "Conditions", H_CONDITIONS, tuple(sorted(CONDITION_KEYS)), CONDITIONS.get,
            "Every head a condition may have: an effect's `if`, a trigger's intervening "
            "`condition`, a `may`'s guard.",
            own=CONDITIONS,
        ),
        Family(
            "Trigger events", H_TRIGGERS, tuple(sorted(TRIGGER_EVENTS)), TRIGGER_EVENT_DESCRIPTIONS.get,
            "Every `event` a trigger may name, and the engine event each one listens to.",
            own=TRIGGER_EVENT_DESCRIPTIONS,
            columns=(("Engine event", lambda n: f"`{TRIGGER_EVENTS[n]}`"),),
        ),
        Family(
            "Trigger filters", H_TRIGGERS, tuple(sorted(TRIGGER_FILTER_KEYS)), SELECTORS.get,
            "The subset of the selector language a trigger's `filter` may use. The loader "
            "refuses any other selector key there.",
        ),
        Family(
            "Static effects", H_STATICS, tuple(sorted(STATIC_EFFECTS)), statics_lookup,
            "Every `effect` a `kind: \"static\"` ability may name. *Player-wide* ones take "
            "`affects_player` instead of `affects`; *grantable* ones may be handed to "
            "another permanent by a `grant_ability` static.",
            own=STATICS,
            columns=(
                ("Player-wide", lambda n: _yes(n in PLAYER_WIDE_STATIC_EFFECTS)),
                ("Grantable", lambda n: _yes(n in GRANTABLE_STATIC_EFFECTS)),
            ),
        ),
        Family(
            "Player-wide statics", H_PLAYER_WIDE, tuple(sorted(PLAYER_WIDE_STATIC_EFFECTS)),
            statics_lookup,
            "The static effects that describe the *player* rather than a characteristic, "
            "and so take `affects_player`.",
        ),
        Family(
            "Grantable statics", "`grant_ability` as a static, and where the line now runs",
            tuple(sorted(GRANTABLE_STATIC_EFFECTS)), statics_lookup,
            "The static effects a `grant_ability` static may hand to another permanent.",
        ),
        Family(
            "Cost reduction", H_COST_REDUCTION, tuple(sorted(COST_REDUCTION_KEYS)), COST_REDUCTION.get,
            "The arithmetic heads a card-level `cost_reduction`, a `spell_cost_reduction` "
            "static or an ability's `mana_reduction` may use. The filter beside them is "
            "the static filter plus the keys under *Cost-reduction filter keys* below, "
            "minus the refused ones.",
            own=COST_REDUCTION,
        ),
        Family(
            "Ability costs", H_COSTS, tuple(sorted(CostModel.model_fields)), ABILITY_COSTS.get,
            "Every field an activated ability's `cost` (or a `may`'s `pay`) may carry -- "
            "the fields of `CostModel`.",
            own=ABILITY_COSTS,
        ),
        Family(
            "Card-level costs", H_ALT_PLAY, tuple(CARD_LEVEL_COST_KEYS), CARD_LEVEL_COSTS.get,
            "The alternative and additional costs that live on the *card* rather than "
            "inside an ability's `cost`. Each is a bare mana cost unless noted.",
            own=CARD_LEVEL_COSTS,
        ),
        Family(
            "Keywords", H_KEYWORDS, tuple(sorted(k.value for k in Keyword)), KEYWORDS.get,
            "Every keyword the `keywords` list may carry -- the engine's `Keyword` enum. "
            "Aliases the loader accepts: "
            + ", ".join(f"`{a}` → `{k}`" for a, k in sorted(KEYWORD_ALIASES.items()))
            + ". The full census of printed keywords, shipped or not, is "
            "[keywords.md](keywords.md).",
            own=KEYWORDS,
        ),
        Family(
            "Card types and supertypes", H_SHAPE,
            tuple(t.value for t in CardType) + tuple(s.value for s in Supertype), CARD_TYPES.get,
            "The `types` and `supertypes` a card may print -- the engine's `CardType` and "
            "`Supertype` enums.",
            own=CARD_TYPES,
        ),
        Family(
            "Durations", H_PLAYABLE, tuple(PLAYABLE_DURATIONS), DURATIONS.get,
            "The values `playable` takes on `exile`, `look_at_top` and `grant_playable` -- "
            "how long \"you may play it\" lasts.",
            own=DURATIONS,
        ),
        Family(
            "Decision kinds", None, tuple(d.value for d in DecisionKind), DECISIONS.get,
            "Every question the engine can stop and ask a seat -- the `DecisionKind` enum. "
            "Not card vocabulary: a card never names one, but every `ask_*` an op makes "
            "becomes one of these on the wire.",
            own=DECISIONS,
        ),
        # ---- extra families ------------------------------------------------
        Family(
            "Static filter keys", H_STATICS, tuple(sorted(STATIC_AFFECTS_FILTER_KEYS)),
            selector_or_static,
            "The subset of the selector language a static's `affects` may use -- printed "
            "characteristics only, plus three relations to the static's own source.",
        ),
        Family(
            "Static conditions", H_AS_LONG_AS, tuple(sorted(STATIC_CONDITION_HEADS)),
            condition_or_static,
            "What a static's \"as long as …\" `condition` may ask.",
        ),
        Family(
            "Static values", H_STATIC_MAGNITUDE, tuple(sorted(STATIC_VALUE_KEYS)),
            lambda name: STATIC_VALUE_EXTRAS.get(name) or VALUES.get(name),
            "The subset of the value language a static's magnitude (`power`, `amount`, …) "
            "may use.",
        ),
        Family(
            "Spell filter keys", "What the filter may say", tuple(sorted(SPELL_FILTER_KEYS)),
            SELECTORS.get,
            "The keys an `affects_spells` filter may use.",
        ),
        Family(
            "Spell cost-reduction filter keys", H_COST_REDUCTION,
            tuple(sorted(SPELL_COST_REDUCTION_FILTER_KEYS - SPELL_FILTER_KEYS)),
            SPELL_COST_REDUCTION_FILTER.get,
            "Keys a `spell_cost_reduction`'s `affects_spells` accepts beyond the spell "
            "filter keys: the ones only a price acts on.",
            own=SPELL_COST_REDUCTION_FILTER,
        ),
        Family(
            "Cost-reduction filter keys", H_COST_REDUCTION,
            tuple(sorted(COST_REDUCTION_FILTER_KEYS)), COST_REDUCTION_FILTER.get,
            "Keys a cost-reduction filter accepts beyond the static filter. Refused there: "
            + ", ".join(f"`{k}`" for k in sorted(COST_REDUCTION_REFUSED_FILTER_KEYS))
            + " -- a count cannot mean anything by them.",
            own=COST_REDUCTION_FILTER,
        ),
        Family(
            "Mana rider ops", H_MANA_RIDER, tuple(sorted(MANA_RIDER_OPS)), op_lookup,
            "The ops a mana ability may carry beside `add_mana` -- the painland's drawback.",
        ),
        Family(
            "Delayed-trigger keys", H_DELAYED, tuple(sorted(DELAYED_TRIGGER_KEYS)), DELAYED_TRIGGER.get,
            "What a `delayed_trigger`'s `trigger` object may carry.",
            own=DELAYED_TRIGGER,
        ),
        Family(
            "Card-level face keys", H_SHAPE, tuple(CARD_LEVEL_FACE_KEYS), FACE_KEYS.get,
            "The card-level fields that join two printed faces into one card entry.",
            own=FACE_KEYS,
        ),
        Family(
            "Card-level rider keys", H_ALT_PLAY, tuple(CARD_LEVEL_RIDER_KEYS), RIDER_KEYS.get,
            "Things a card says about itself that are neither a price nor a second face.",
            own=RIDER_KEYS,
        ),
        Family(
            "Engine events", H_TRIGGERS,
            tuple(sorted(v for k, v in vars(EventType).items() if k.isupper())),
            lambda n: ("", None),
            "Every `EventType` the engine emits, and which trigger events listen to it. "
            "An event nothing listens to is engine-internal (or waiting for a card).",
            columns=(
                ("Trigger events", lambda n: " ".join(f"`{t}`" for t in listeners.get(n, []))),
            ),
        ),
    ]


# --------------------------------------------------------------------------
# Headings and links.
# --------------------------------------------------------------------------

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def slugify(text: str) -> str:
    """GitHub's anchor rule: lowercase, drop punctuation but `-` and `_`, spaces to `-`."""
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s", "-", text)


def headings_in(path: Path) -> dict[str, str]:
    """``slug -> heading text`` for one markdown file, numbering duplicates as GitHub does."""
    out: dict[str, str] = {}
    seen: dict[str, int] = {}
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not (m := _HEADING.match(line)):
            continue
        text = m.group(2)
        slug = slugify(text)
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        out[f"{slug}-{n}" if n else slug] = text
    return out


def heading_index(docs: Path = DOCS) -> dict[str, tuple[str, str]]:
    """``slug -> (file, heading text)`` over every source doc that exists.

    The first file wins a slug both define, in ``SOURCE_DOCS`` order.
    """
    index: dict[str, tuple[str, str]] = {}
    for name in SOURCE_DOCS:
        path = docs / name
        if not path.exists():
            continue
        for slug, text in headings_in(path).items():
            index.setdefault(slug, (name, text))
    return index


def resolve(heading: str, index: dict[str, tuple[str, str]]) -> str | None:
    """A markdown link to ``heading`` in whichever source doc holds it, else None."""
    slug = slugify(heading)
    found = index.get(slug)
    if found is None:
        return None
    file, text = found
    label = text.replace("`", "").replace("*", "").replace("|", "\\|")
    return f"[{label}]({file}#{slug})"


# --------------------------------------------------------------------------
# Generation.
# --------------------------------------------------------------------------


def coverage_problems(fam: Family) -> list[str]:
    """The names the engine has that the map lacks, and the reverse."""
    problems: list[str] = []
    missing = [n for n in fam.names if fam.lookup(n) is None]
    if missing:
        problems.append(
            f"{fam.title}: the engine has {missing} but the script has no description for "
            f"them -- add them to the map in scripts/gen_dsl_reference.py"
        )
    if fam.own is not None:
        extra = sorted(set(fam.own) - set(fam.names))
        if extra:
            problems.append(
                f"{fam.title}: the script describes {extra} but the engine no longer has "
                f"them -- remove them from scripts/gen_dsl_reference.py"
            )
    return problems


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _table(header: Iterable[str], rows: Iterable[Iterable[str]]) -> list[str]:
    head = list(header)
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out.extend("| " + " | ".join(_cell(c) for c in row) + " |" for row in rows)
    return out


def _op_keys_section(index: dict[str, tuple[str, str]]) -> list[str]:
    """Where the per-op key lists live, and why they are not reproduced here.

    ``packet._op_options`` unions the keys an op's source reads with the keys the
    shipped pool writes, so a table of them would change with every card pull
    request; the authoring packet already hands that list to a worker at
    authoring time, which is the moment it is needed.
    """
    home = resolve(H_EFFECT_OPS, index) or "Effect ops"
    return [
        "## Effect op keys",
        "",
        f"The keys each op reads beside its `op` name are not tabulated here: that list "
        f"is derived from the op's source *and* from what the shipped pool writes, so it "
        f"would move with every card. `cards.authoring.packet.reference()` builds it for "
        f"the authoring packet, which is where a worker reads it. See {home}.",
        "",
    ]


def generate(docs: Path = DOCS) -> tuple[str, list[str], list[str]]:
    """The reference text, the coverage errors, and the unresolved-heading warnings.

    Errors mean the curated maps and the engine disagree. Warnings mean a curated
    heading was found in none of ``SOURCE_DOCS``; ``--check`` promotes them.
    """
    index = heading_index(docs)
    errors: list[str] = []
    warnings: list[str] = []
    fams = families()

    lines = [
        "<!-- GENERATED by scripts/gen_dsl_reference.py from the engine's own registries.",
        "     Do not hand-edit: change the maps in that script and run",
        "         python scripts/gen_dsl_reference.py --write",
        "     `--check` and tests/cards/test_dsl_reference.py fail when this file or the",
        "     script's descriptions drift from the engine. -->",
        "",
        "# Card DSL reference",
        "",
        "The vocabulary of the card DSL, one table per family, with the names read off "
        "the engine so the counts cannot go stale. The prose that explains each item "
        "lives in [card-dsl.md](card-dsl.md)"
        + (" and [card-dsl-cookbook.md](card-dsl-cookbook.md)" if (docs / SOURCE_DOCS[1]).exists() else "")
        + "; the last column links to the heading that defines it, or to the family's "
        "main section when it has no heading of its own.",
        "",
        "| Family | Count |",
        "|---|---|",
    ]
    lines.extend(f"| [{f.title}](#{slugify(f.title)}) | {len(f.names)} |" for f in fams)
    lines.append("")

    for fam in fams:
        errors.extend(coverage_problems(fam))
        home_link = resolve(fam.home, index) if fam.home else None
        if fam.home and home_link is None:
            warnings.append(f"{fam.title}: main-section heading {fam.home!r} is in no source doc")
        lines.append(f"## {fam.title}")
        lines.append("")
        intro = fam.intro
        if home_link:
            intro += f" Defined under {home_link}."
        lines.append(intro)
        lines.append("")
        rows = []
        for name in fam.names:
            entry = fam.lookup(name) or ("", None)
            description, heading = entry
            link = ""
            if heading:
                link = resolve(heading, index) or ""
                if not link:
                    warnings.append(
                        f"{fam.title}: {name!r} links to heading {heading!r}, which is in "
                        f"no source doc"
                    )
            if not link and home_link:
                link = home_link
            row = [f"`{name}`"]
            row.extend(fn(name) for _, fn in fam.columns)
            row.extend([description, link or "—"])
            rows.append(row)
        header = ["Name", *(h for h, _ in fam.columns), "Description", "Defined in"]
        lines.extend(_table(header, rows))
        lines.append("")

    lines.extend(_op_keys_section(index))
    text = "\n".join(lines).rstrip("\n") + "\n"
    return text, errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help=f"rewrite {OUTPUT.relative_to(ROOT)}")
    mode.add_argument(
        "--check", action="store_true",
        help="exit 1 if the committed file is stale, a map disagrees with the engine, "
        "or a curated heading is missing",
    )
    args = parser.parse_args(argv)

    text, errors, warnings = generate()
    for e in errors:
        print(f"error: {e}", file=sys.stderr)
    for w in warnings:
        print(f"{'error' if args.check else 'warning'}: {w}", file=sys.stderr)

    if args.write:
        if errors:
            return 1
        OUTPUT.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {OUTPUT.relative_to(ROOT)}")
        return 0

    status = 1 if errors or warnings else 0
    current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
    if current != text:
        status = 1
        diff = list(
            difflib.unified_diff(
                current.splitlines(), text.splitlines(),
                fromfile=str(OUTPUT.relative_to(ROOT)), tofile="generated", lineterm="", n=0,
            )
        )
        changed = sum(1 for d in diff if d[:1] in "+-" and not d.startswith(("+++", "---")))
        print(
            f"error: {OUTPUT.relative_to(ROOT)} is stale ({changed} lines differ); "
            f"run `python scripts/gen_dsl_reference.py --write`",
            file=sys.stderr,
        )
        for d in diff[:40]:
            print(f"  {d}", file=sys.stderr)
        if len(diff) > 40:
            print(f"  … {len(diff) - 40} more", file=sys.stderr)
    if status == 0:
        print("ok: docs/card-dsl-reference.md matches the engine")
    return status


if __name__ == "__main__":
    sys.exit(main())
