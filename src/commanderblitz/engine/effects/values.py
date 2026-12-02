"""The value-expression DSL.

Any numeric field in a card definition may be a plain integer or one of these
forms::

    {"const": 3}                      a literal
    {"x": true}                       the X chosen when the spell was cast
    {"count": {selector}}             how many objects match
    {"power_of": {"target": "t1"}}    a characteristic of an object or snapshot
    {"life_of": "you"}                a player quantity
    {"cards_drawn_this_turn": "you"}  a per-turn tally of an event
    {"creatures_died_this_turn": "all"}   the rest of that ledger: morbid,
    {"attacked_this_turn": "you"}          raid, bloodthirst, spectacle,
    {"attackers_this_turn": "you"}         storm and gravestorm -- and how
    {"spells_cast_this_turn": "all"}       many creatures attacked, not seats
    {"permanents_to_graveyard_this_turn":  gravestorm: permanents, tokens
        true}                               included, battlefield to graveyard
    {"attack_power_this_combat": "you"}  pack tactics: attackers' total power
                                        as declared, this combat
    {"opponents_attacked_this_combat":  melee: how many opponents they
        "you"}                          declared attackers against, this combat
    {"opponents_attacked_this_turn":    battlefront: how many opponents they
        "you"}                          attacked this turn, every combat
    {"permanents_entered_this_turn":  WHICH permanents entered the battlefield
        {"controller": "you",           this turn, by subtype and by
         "subtypes": ["Human"]}}        controller-at-entry
    {"min_life_of": "each_opponent"}  the lowest of them, one player at a time
    {"max_poison_of": "each_opponent"}  the most poison counters on one of them
    {"total_poison_of": "each_opponent"}  every poison counter they have, summed
    {"players_with_poison": {"player":  how many of them have at least that
        "each_opponent", "at_least": 3}}  many poison counters each
    {"unspent_mana_count": "you"}     the mana in those players' pools
    {"player_count": "each_opponent"}  how many players the spec names
    {"player_count": {"player": …,     how many of them have a count passing
                      "objects": …,     a comparison: "the number of opponents
                      "cmp": ">",       who control more creatures than you"
                      "than": …}}
    {"max_damage_taken_this_turn":    the most damage ONE of them was dealt
        "each_opponent"}                this turn, where the plain tally sums
    {"damage_dealt_to_this_turn":     damage dealt to ONE permanent this
        {"to": {"self": true},          turn, by sources those players
         "by": "you"}}                  controlled as it was dealt
    {"max_life_lost_this_turn":       the most life ONE of them lost this
        "each_player"}                  turn (damage, drains and payments)
    {"starting_life_of": "you"}       the life total one seat began with (103.4)
    {"commander_casts_this_game":     casts of their commanders from the
        "you"}                          command zone this game (903.8's tally)
    {"greatest_commander_mana_value": the greatest printed mana value among
        "you"}                          their commanders, wherever they are
    {"max_count_of": {"player": …,    how many objects the player with the most
                      "objects": …}}    of them has -- one player at a time
    {"sum": [a, b, ...]}              arithmetic
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ..characteristics import (
    _COMPARISONS,
    _compare,
    _matches_printed,
    auras_matching,
    card_in_exile_characteristics,
    chars,
    counters_of_kind,
    greatest_commander_mana_value,
    min_count,
    min_life,
)
from ..enums import COLOR_ORDER, KEYWORD_COUNTERS, Keyword, Zone
from ..errors import DslError
from ..mana import origin_matches
from ..objects import ANY_COUNTER_KIND, FINALITY, PLUS_ONE, SHIELD, STUN
from .context import EffectContext
from .selectors import (
    ENCHANTED_BY_CONTROLLERS,
    ENCHANTED_BY_KEYS,
    KNOWN_TYPES,
    PAID_BY_SELECTOR_KEYS,
    PLAYER_SPEC_NAMES,
    resolve_pool,
    select_players,
    validate_players_with_poison,
    validate_selector,
)

#: A colour letter's place in `GameObject.mana_spent_by_color`, which is in
#: `COLOR_ORDER`. Its keys are what `mana_spent_of_color` accepts.
COLOR_INDEX: dict[str, int] = {color.value: i for i, color in enumerate(COLOR_ORDER)}

#: Every key that may appear at the top level of a value expression.
VALUE_KEYS = frozenset(
    {
        "const",
        "x",
        "count",
        # "…if AN OPPONENT controls more lands than you."  `count` resolves one
        # merged pool, and `controller: "opponent"` means every opponent at once,
        # so it SUMS across the table -- the printed card in a duel and a
        # strictly better one at a pod, where three opponents on two lands each
        # total six and beat your five.  These two ask about ONE player at a time
        # and then aggregate: `max_count_of` is the existential ("an opponent
        # controls more…"), `min_count_of` the universal ("each opponent
        # controls more…").  Exactly the `life_of` / `min_life_of` split above,
        # for exactly the reason recorded there.
        "max_count_of",
        "min_count_of",
        "power_of",
        "toughness_of",
        "mana_value_of",
        "life_of",
        # "…unless an opponent has 10 or less life."  `life_of` SUMS over its
        # player spec, which is the printed card in a duel and a different card
        # at a pod: three opponents at 4 life sum to 12, so a summing test would
        # say nobody is low against a table that is nearly dead.  These two ask
        # about ONE player -- `min_life_of` is the existential ("an opponent
        # has…"), `max_life_of` the universal ("each opponent has…").
        "min_life_of",
        "max_life_of",
        # Corrupted -- "as long as **an opponent has three or more poison
        # counters**" (Skrelv's Hive). The most poison counters on ONE of the
        # spec's players, the existential reading, where a sum would open the
        # threshold at a pod on two opponents with two counters each. Over
        # nobody it is 0, so "an opponent has three or more" is false once no
        # opponent is left. Read off `PlayerState.poison`; a player's counters
        # are not objects, so `counters_on` cannot reach them.
        "max_poison_of",
        # "+1/+1 for each poison counter **your opponents have**" (Mycosynth
        # Fiend). The SUM over the spec's players, where `max_poison_of` is one
        # player's: at a pod on two and three counters the printed card is
        # +5/+5, and the most on one opponent would say +3/+3.
        "total_poison_of",
        # "…where X is **the number of opponents who have three or more poison
        # counters**" (Glissa's Retriever, Wurmquake). A headcount of the spec's
        # players, each measured alone against ``at_least``; neither the sum nor
        # the extreme can say it, and `player_count`'s comparing form counts
        # objects, which a player's counters are not.
        "players_with_poison",
        # "Omnath gets +1/+1 for each **unspent mana you have**" (Omnath, Locus
        # of the Void). Every mana in the named players' pools, restricted pips
        # included, summed. Here as well as in the static language for
        # `max_poison_of`'s reason: the same count arrives as an "as long as"
        # on one card and a resolving comparison on the next.
        "unspent_mana_count",
        # "…where X is **the number of opponents you have**" (Dack Fayden,
        # Helping Hand). How many seats a player spec resolves to, which no
        # other leaf reads: every player value above measures something *about*
        # the players (life, poison, cards, mana) and sums or extremes it, and
        # `count` counts objects. Only players still in the game are counted
        # (800.4a): a seat that has left is nobody's opponent.
        "player_count",
        # "…if you have at least 15 life more than **your starting life
        # total**" -- Angel of Destiny; Righteous Valkyrie asks the same of 7.
        # Rule 103.4: the number the seat began the game with, recorded on
        # `PlayerState.starting_life`. A `const` 40 is the near miss, and it is
        # a format assumption written into a card -- the printed sentence is
        # relative, and it means 27 in a game that started at 20.
        #
        # One seat only: a starting life total is a fact about one player, and
        # summed over a table it measures nothing a card prints. The plural
        # specs are refused at load (`validate_value`).
        "starting_life_of",
        "cards_in_hand",
        # "…for each card you've drawn this turn."  A tally of an event, not a
        # count of objects, and the two stop agreeing the moment anything is
        # played, discarded, or drawn on somebody else's turn.
        "cards_drawn_this_turn",
        # "…if you **discarded a card** this turn" (Typhoid Mary, Fractured).
        # Per discarding seat, off `TurnLedger.cards_discarded`. Not mayhem's
        # per-object record, which forgets a discarded card the moment it
        # leaves the graveyard -- the player still discarded it.
        "cards_discarded_this_turn",
        # "…for each {E} you've **paid or lost** this turn" (Blaster Hulk,
        # Izzet Generatorium). Per player, off `TurnLedger.energy_spent`:
        # every `pay_energy` cost and every removal of a player's energy
        # (`lose_all_player_counters`). Not the energy total, which getting
        # {E} offsets and a payment of nought leaves alone.
        "energy_spent_this_turn",
        # The rest of the per-turn ledger (`structs.TurnLedger`).  All six are
        # values rather than condition leaves, so morbid is an ordinary `cmp`
        # against 1 and nothing new had to be added to the condition language:
        # "did it happen" and "how many times" are the same question asked with
        # a different threshold, and storm needs the number anyway.
        "creatures_died_this_turn",
        # "…if a **modified** creature died under your control this turn"
        # (Intermediate Chirography). The same tally narrowed to the deaths
        # that were modified (700.9) as they happened, off
        # `TurnLedger.modified_creatures_died`. The `modified` selector key is
        # the near miss and cannot answer it: it reads the board, and a dead
        # creature has neither its counters nor its attachments any more.
        "modified_creatures_died_this_turn",
        # "…for each **nontoken** creature that died this turn" (Gadrak, the
        # Crown-Scourge; Vile Redeemer). The same tally without the tokens, off
        # `TurnLedger.nontoken_creatures_died`; `creatures_died_this_turn`
        # counts a dead Scion and would pay for it.
        "nontoken_creatures_died_this_turn",
        "attacked_this_turn",
        # "…if you attacked with **three or more creatures** this turn" --
        # Windbrisk Heights. How many *creatures*, where `attacked_this_turn`
        # above is how many *players*: on a board where you swung with three,
        # that one is 1 and can never reach the printed threshold, and relaxing
        # the comparison to `>= 1` turns a hideaway land into a raid land.
        # Counted off the ledger's oids rather than with `{"count": {...}}` over
        # the battlefield, because an attacker that died in combat still
        # attacked and the board has forgotten it.
        "attackers_this_turn",
        # "Create a Treasure token for each **creature you controlled that
        # dealt combat damage to a player** this turn" -- Indulge // Excess.
        # Creatures, not seats, off `TurnLedger.combat_damagers_by_controller`,
        # keyed by who controlled each as the damage was dealt and kept past
        # death and re-entry (400.7). `player_count` over
        # `dealt_combat_damage_by` is the near miss: it counts the players hit,
        # so two creatures through to one opponent read 1.
        "creatures_dealt_combat_damage_to_player_this_turn",
        # Pack tactics -- "…if you attacked with creatures with **total power 6
        # or greater this combat**" (Minion of the Mighty). The power summed as
        # the attackers were declared and frozen there
        # (`TurnLedger.attack_power_this_combat`), because the rulings read it
        # at the declaration: an attacker killed, bounced or shrunk in response
        # still counts, so the intervening-if recheck on resolution passes.
        # `power_of` over `attacking: true` is the near miss and reads the live
        # board. Per combat, not per turn.
        "attack_power_this_combat",
        # Melee -- "+1/+1 for each **opponent you attacked** with a creature
        # this combat" (702.121). Seats, not creatures, frozen at the
        # declaration (`TurnLedger.opponents_attacked_this_combat`), and a
        # planeswalker's or battle's controller counts (702.121b).
        # `attacked_this_turn` is the near miss: it counts who attacked, not
        # whom, and per turn rather than per combat.
        "opponents_attacked_this_combat",
        # Battlefront -- "where X is the number of **opponents you attacked
        # this turn**" (Kurn, Son of Mogh). Seats across every combat of the
        # turn, off `TurnLedger.seats_attacked`, so an extra combat against a
        # new opponent adds one and the same opponent twice is still one. An
        # attack on a planeswalker or a battle is not an attack on its
        # controller (506.2), which is where this parts from melee's
        # `opponents_attacked_this_combat` beyond the per-combat reset.
        "opponents_attacked_this_turn",
        # "…if another **Human** entered the battlefield under **your control**
        # this turn" -- Éowyn, Shieldmaiden. The one ledger read that takes a
        # filter rather than a player spec, because the printed sentence asks
        # *which* permanents entered and not how many did: a bare per-player
        # tally would fire the trigger off a land drop.
        "permanents_entered_this_turn",
        "damage_taken_this_turn",
        # "…if **an opponent** was dealt 7 or more damage this turn" --
        # Spinerock Knoll. `damage_taken_this_turn` SUMS over its player spec,
        # so at a pod 4 damage to each of two opponents reads 8 and opens a
        # threshold no single opponent reached. This asks about ONE player and
        # takes the greatest -- the existential, `min_life_of`'s argument read
        # off the damage ledger. "Each opponent was dealt…" would be the
        # `min_` twin, which no printed card needs yet.
        "max_damage_taken_this_turn",
        # "…draws cards equal to the amount of damage dealt to **Grothama**
        # this turn by sources **they** controlled" -- Grothama,
        # All-Devouring. Damage to one *permanent*, where the two keys above
        # are damage to players, split by the controller of each source as the
        # damage was dealt: `{"to": <object ref>, "by": <player spec>}`, `by`
        # omitted for all of it. Off `TurnLedger.damage_to_permanents`, which
        # outlives the permanent's marked damage, so the permanent's own
        # leaves-the-battlefield trigger can still read it.
        "damage_dealt_to_this_turn",
        "life_lost_this_turn",
        # "…if **a player** lost 4 or more life this turn" -- Y'shtola, Night's
        # Blessed. The life-loss twin of `max_damage_taken_this_turn`, for the
        # same reason: `life_lost_this_turn` SUMS over its spec, so two players
        # losing 2 each would read 4 and open a threshold nobody reached. Off
        # `TurnLedger.life_lost`, so damage counts (119.3) as do drains and
        # life paid (119.4); infect, which costs no life, does not.
        "max_life_lost_this_turn",
        # "…if you gained life this turn" -- Witch of the Moors. The gain twin
        # of the line above; "did it happen" is a `cmp` against 0.
        "life_gained_this_turn",
        # "…if you put a counter on a creature this turn" -- Lasting Tarfire.
        # Counters the player put (122.6a), optionally only on permanents of
        # some types, of one kind, or on one object (`on`, an object reference:
        # "if a counter was put on Wakka this turn"), off `TurnLedger.counters_put`.
        "counters_put_this_turn",
        # "…if you didn't activate a loyalty ability of a planeswalker this
        # turn" -- The Chain Veil. How many, per activating player; "didn't"
        # is a `cmp` `==` 0. Counted at activation, so a planeswalker that has
        # since died or left still counts.
        "loyalty_activations_this_turn",
        # "…if you've cast a spell from a graveyard or activated an ability of
        # a card in a graveyard this turn" -- Laboratory Drudge. Both halves
        # in one tally per player, off `TurnLedger.graveyard_plays`, so plays
        # made before the watcher entered count; "did it happen" is `> 0`.
        "graveyard_plays_this_turn",
        "spells_cast_this_turn",
        #: Approach of the Second Sun's "this game". The same shape as the key
        #: above over a ledger with no turn boundary on it -- `spells_cast_ids`
        #: is cleared every turn, so it reads empty on the turn that matters.
        #: "Another" is the card's own `> 1`, since this spell is already
        #: recorded by the time its effects run.
        "spells_cast_this_game",
        #: "…copy it for each time you've cast your commander from the command
        #: zone this game" -- Hatut Zeraze Strike Force. The tally rule 903.8
        #: already keeps for commander tax (`Player.commander_tax`), summed
        #: over the player's commanders. `spells_cast_this_game` is the near
        #: miss: it counts every cast from every zone, so a commander cast from
        #: hand or graveyard and every other spell would inflate it.
        "commander_casts_this_game",
        #: "…scry X, where X is the number of times **it**'s been cast from the
        #: command zone this game" -- Study Hall, where "it" is the commander
        #: the mana paid for. One object's 903.8 tally, read off its owner's
        #: `Player.commander_tax`. `commander_casts_this_game` is the near miss:
        #: it sums both partners, so a partner deck would scry for the other's
        #: casts too. Takes an object reference, `times_tapped_this_turn`'s.
        "command_zone_casts_of",
        #: "…becomes an X/X … where X is the greatest mana value among your
        #: commanders" -- Cactus Preserve. The static leaf of the same name
        #: (Tangleweave Armor) read as an effect resolves, through the one
        #: computation both share, `characteristics.greatest_commander_mana_value`.
        #: `extreme_value` over an `is_commander` selector is the near miss: a
        #: selector walks one zone, and the commander is usually in the command
        #: zone, which none reaches.
        "greatest_commander_mana_value",
        # "…if it's the first combat phase of the turn" (Genji Glove). A value
        # rather than a boolean head, so the ordinary `cmp` says it: the printed
        # clause is `== 1`, and "the second combat" or "a later combat" fall out
        # of the same leaf without new vocabulary.
        "combats_this_turn",
        # "…if it's the **first time that creature has become tapped this
        # turn**" (Captain America, Living Legend). How many times one object
        # has become tapped this turn, read off `TurnLedger.taps_by_permanent`,
        # which counts every tap from the start of the turn -- not just the
        # ones some trigger saw. Takes an object reference, not a player spec:
        # `{"binding": "subject"}` for the creature a `becomes_tapped` trigger
        # bound, `{"self": true}`, or `{"target": …}`. The printed clause is a
        # `cmp` `==` 1, which counts the tap that fired the trigger.
        "times_tapped_this_turn",
        "cards_to_graveyard_this_turn",
        # Gravestorm (702.69a) -- "copy it for each **permanent** put into a
        # graveyard from the battlefield this turn". Off
        # `TurnLedger.permanents_to_graveyard`, tokens included. Neither near
        # miss is the count: `cards_to_graveyard_this_turn` above takes
        # discards and mills and skips tokens, and `creatures_died_this_turn`
        # misses every noncreature permanent.
        "permanents_to_graveyard_this_turn",
        "cards_from_graveyard_this_turn",
        # Descend: "if you **descended** this turn" (Enterprising Scallywag),
        # "the number of times you descended this turn". A permanent card put
        # into the player's own graveyard from anywhere, one descent per card,
        # off `TurnLedger.graveyard_arrivals`. Not `cards_to_graveyard_this_turn`
        # (any card, any graveyard) nor `permanents_to_graveyard_this_turn`
        # (the battlefield only, tokens too, any graveyard).
        "descended_this_turn",
        "extreme_value",
        # "…if this is the second time this ability has resolved this turn."
        # Keyed by ability rather than by player, and counting the resolution in
        # progress, so it is the one ledger tally read off the effect context
        # rather than off the ledger -- see `structs.TurnLedger`.
        "resolutions_this_turn",
        "creatures_you_control",
        "lands_you_control",
        "sum",
        "minus",
        "times",
        # "…draws cards equal to **half** the number of cards in their library
        # and loses **half** their life. **Round up** each time." -- Peer into
        # the Abyss. Rule 107.1a: a fractional result is rounded the way the
        # card says, so the direction is part of the node and not a default.
        "half",
        # "…each player loses **a third** of their life, **rounded up**" --
        # Dire Fleet Ravager; "…sacrifices **a tenth** of the creatures they
        # control …, rounded up" -- Legate Lanius. `half` with any printed
        # divisor above 2, the direction required for the same 107.1a reason.
        "fraction",
        "max",
        "min",
        "loop_value",
        "binding",
        # "…draws cards equal to **the greatest number of cards a player
        # discarded this way**" -- Windfall. The binding a `discard` writes
        # accumulates every card every player pitched, so `{"count": {"binding":
        # ...}}` is the TOTAL; this groups the same binding by owner and takes
        # the largest group.
        #
        # No existing leaf comes close, and each near miss is wrong quietly:
        # `cards_in_hand` and `max_count_of` read the board when the `draw`
        # runs, by which point every hand is empty and both are 0, and
        # `cards_to_graveyard_this_turn` is a turn-wide tally over every
        # graveyard that also counts what was there already.
        "greatest_discarded_by_a_player",
        # "…if at least four mana was spent to cast it" -- The Emperor of
        # Palamecia. What was actually PAID, which `mana_value_of` is not: a
        # cost reduction, an alternative cost, a free cast and an additional
        # cost each move one without moving the other.
        "mana_spent_of",
        "counters_on",
        # "…if it had no -1/-1 counters on it" -- persist and undying. Not
        # `counters_on`, which reads a live object: this asks about a creature
        # that has just died, and `reset_permanent_state` emptied its counters
        # on the way to the graveyard. Answered from the dies trigger's
        # `had_counters` binding, snapshotted before the wipe.
        "counters_had",
        # "…create a number of Treasure tokens equal to **its power**" on a
        # `dies` trigger (Goldvein Hydra). `power_of {"self": true}` cannot
        # answer it: the object is a graveyard card by then, so `chars()` gives
        # the printed line and a 0/0 Hydra reads 0. The value comes off the
        # death event, which snapshotted it on the way out -- the explicit-LKI
        # pattern `snapshot` established, in the one place an op cannot reach,
        # because an op runs at resolution and the creature has already left.
        "power_had",
        "toughness_had",
        # "…draw a card for each Aura you controlled that was attached to it"
        # (Hateful Eidolon), on a trigger about a creature that has just left.
        # `count` over the Auras cannot answer it: `_detach_all` unattached them
        # before the event fired, and by resolution they are graveyard cards.
        # Answered from the departure event's `had_auras` snapshot (603.10a).
        "auras_had",
        # "Whenever a creature you control **without flying** dies" (Luminous
        # Broodmoth). 1 if the departed permanent had the keyword as it left,
        # else 0, off the departure event's `had_keywords` snapshot (603.10a).
        # A trigger filter's `keywords` reads the printed face, which a flying
        # counter or an anthem's grant never reaches -- a creature Broodmoth
        # returned would come back for ever.
        "keywords_had",
        # "…copy that spell **if it targets a permanent or player**" (Shiko
        # and Narset, Unified). How many of the triggering spell's targets
        # are, as this is asked, of the named kinds: `"permanent"` an object
        # target on the battlefield, `"player"` a player target still in the
        # game, each counted once per target instance. The spell is the
        # trigger's `sid` binding -- the one `copy_spell` defaults to -- and
        # it is read **live** off the stack, so a spell that has left it
        # targets nothing and reads 0: the "if you don't copy a spell this
        # way" branch is then the one taken. The `spell_targets` binding is
        # the near miss, a cast-time list of object targets only, and
        # `spell_target_count` is the cast-time number of every kind.
        "targets_of_spell",
        # "…for each basic land type among lands you control" (domain), and
        # "three or more creatures with different powers" (coven). A count of
        # *distinct values* over a pool, which no other leaf can be: `count`
        # counts objects, so five Forests are five and not one.
        "distinct",
        # "…if you control three or more lands **with the same name**" --
        # Endless Atlas. The largest group in a pool that shares one name:
        # `distinct` counts the names and `count` the objects, and neither is
        # how many of them are called the same thing.
        "most_sharing_a_name",
        # "…the number of green mana symbols in the mana costs of permanents you
        # control" -- chroma. The one question nothing else asks: every other
        # reader of a cost wants its total or the set of colours in it, and this
        # wants how many times one symbol appears.
        "mana_symbols",
        # "…where X is the number of colors of mana spent to cast this spell" --
        # sunburst and converge. A fact about the *payment*, not the cost: a
        # Sunburst artifact cast for {4} off five different lands enters with
        # five counters, and its printed cost has no coloured pip at all.
        "colors_of_mana_spent",
        # "For each mana from a Desert spent to cast this spell" -- Cataclysmic
        # Prospecting. How many *units* of the payment came from permanents
        # matching a `paid_by`-style filter: `paid_by` itself only says whether
        # any did, over a set that holds one entry per source.
        "mana_spent_from",
        # "When this creature enters, **if {G}{G} was spent to cast it**, …" --
        # Wistfulness, and Shadowmoor's "if {R}{R} was spent" cards. How many
        # units of one colour the cast's payment held, generic part included.
        # `colors_of_mana_spent` reads a set and cannot tell one green from
        # two; `mana_spent_of` is the total of every colour.
        "mana_spent_of_color",
        #: "…the number of colors in your commanders' color identity". A deck
        #: fact rather than a board one, so it is the same number wherever the
        #: commander currently is.
        "commander_color_identity",
        # "…for each creature sacrificed this way" / "copy it for each time you
        # paid" -- casualty and replicate. How many times the card's additional
        # cost was paid, which nothing else records: the sacrificed creatures are
        # in a graveyard among everything else that died, and the mana is gone.
        "additional_paid",
        # "…a tapped Treasure token **for each even result**", and "if you
        # rolled **6 exactly seven times**" -- Luck Bobblehead, twice off one
        # roll. How many of the faces a `roll_dice` threw satisfy a predicate.
        # `count` cannot be it: the binding holds die faces and not objects, and
        # a roll puts nothing on any board to count.
        "rolled",
    }
)

#: Rule 107.1a: "If a spell or ability could generate a fractional number, the
#: spell or ability will tell you whether to round up or down." Both directions
#: are printed -- Peer into the Abyss rounds up, and Heartless Hidetsugu's "half
#: that player's life total, rounded down" is the other.
HALF_ROUNDING = ("up", "down")

#: The two face predicates ``{"rolled": …}` understands, beyond the bare count
#: of dice thrown. `parity` is "for each even result"; `face` is "you rolled 6
#: exactly seven times". A misspelling has to be a load error rather than a
#: silent fall-through to the bare count, which on Luck Bobblehead would read
#: the number of *dice* as the number of *sixes* and win the game off seven
#: Bobbleheads.
ROLL_PREDICATES = ("face", "parity", "total")

#: Rule 705.1 gives a die two halves and no more; "odd" and "even" are the whole
#: of what a card asks about the parity of a face.
ROLL_PARITIES = ("even", "odd")

#: What ``{"distinct": {"of": …}}`` may count. Each has a card behind it: domain
#: counts basic land types, coven counts powers, delirium counts card types.
#: A fourth would be vocabulary with nothing printed asking for it, and a
#: misspelling has to be a load error rather than a silent zero.
#: ``color`` is First Family's "the number of colors among permanents you
#: control and spells you've cast this turn". ``counter_kind`` is Blitzball
#: Stadium's "draw a card for each kind of counter on it" (122.1). ``name`` is
#: Neriv, Crackling Vanguard's "the number of differently named tokens you
#: control": a token's name is the one its definition gives it (111.4).
DISTINCT_OF = ("power", "basic_land_type", "card_type", "color", "counter_kind", "name")

#: The five colors (105.1). Colorless is not a color (105.2c), so a pool of
#: artifacts and lands counts none.
COLORS = frozenset({"W", "U", "B", "R", "G"})

#: Rule 305.6. The five basic land types, which are the whole of domain.
BASIC_LAND_TYPES = frozenset({"Plains", "Island", "Swamp", "Mountain", "Forest"})

#: The two per-player counting leaves, named together because they are validated
#: together and neither is any use without the other: a card says "an opponent
#: controls more X than you" or "each opponent does", and those are the same
#: measurement read off opposite ends.
PER_PLAYER_COUNT_KEYS = frozenset({"max_count_of", "min_count_of"})

#: Player specs a per-player count may name -- the same list ``min_life_of``
#: allows inside a static, and deliberately the same on both sides. The leaf is
#: reachable from an ``if``, from a trigger's intervening-``if``, from an
#: activated ability's ``condition`` and from a static's ``condition``, and a
#: spec legal in one of those and not the others would make the same printed
#: sentence sayable on one card and not on the next.
PER_PLAYER_COUNT_SPECS = frozenset({"you", "opponent", "each_opponent", "each_player", "all"})

#: The binding a per-player count scopes its pool with.
#:
#: The evaluator injects it rather than asking the card author for it, the way
#: ``for_each_player`` injects ``each_player`` -- a condition is not inside a
#: loop, so a card written here has no binding to name. Reserved: an author who
#: writes ``controller`` or ``player`` inside ``objects`` gets a load error
#: rather than a clause this quietly overwrites.
COUNTED_PLAYER = "counted_player"


def evaluate_value(ctx: EffectContext, expr: Any) -> int:
    """Evaluate a value expression to an integer."""
    if expr is None:
        return 0
    if isinstance(expr, bool):
        return int(expr)
    if isinstance(expr, int):
        return expr
    if isinstance(expr, str):
        # "x" and "all" are accepted as bare strings for readability in card files.
        if expr == "x":
            return ctx.x
        raise DslError(f"unparsable value expression {expr!r}")
    if not isinstance(expr, Mapping):
        raise DslError(f"unparsable value expression {expr!r}")

    if "const" in expr:
        return int(expr["const"])
    if "x" in expr:
        return ctx.x
    if "loop_value" in expr:
        return int(ctx.loop_value or 0)
    if "binding" in expr:
        value = ctx.bindings.get(str(expr["binding"]))
        return int(value) if isinstance(value, int) else 0
    if "greatest_discarded_by_a_player" in expr:
        # The binding holds oids, and an oid knows its owner, so the grouping
        # needs nothing recorded that `discard` was not already recording.
        bound = ctx.bindings.get(str(expr["greatest_discarded_by_a_player"]))
        if not isinstance(bound, (list, tuple)):
            return 0
        per_player: dict[int, int] = {}
        for oid in bound:
            obj = ctx.state.objects.get(oid)
            if obj is not None:
                per_player[obj.owner] = per_player.get(obj.owner, 0) + 1
        return max(per_player.values(), default=0)
    if "rolled" in expr:
        return _rolled(ctx, expr["rolled"])
    if "count" in expr:
        return len(resolve_pool(ctx, expr["count"]))
    if "max_count_of" in expr:
        # "…if an opponent controls more lands than you." The existential, so 0
        # over nobody: no land count of yours is below zero, and the clause has
        # to be false at a table with no opponents left.
        return max(_counts_per_player(ctx, expr["max_count_of"]), default=0)
    if "min_count_of" in expr:
        # "…if each opponent controls more lands than you." The universal, so
        # unreachably large over nobody -- see `NO_PLAYERS_COUNT`.
        return min_count(_counts_per_player(ctx, expr["min_count_of"]))
    if "counters_on" in expr:
        # How many counters of a kind sit on an object -- which is what "double
        # the number of +1/+1 counters on this creature" needs, and the one
        # quantity the value language could not previously reach. `"any"` is
        # every kind summed -- Ferrafor's "the number of counters among
        # creatures target player controls".
        spec = expr["counters_on"]
        counter = spec.get("counter", PLUS_ONE)
        if isinstance(counter, Mapping):
            # A kind `choose_counter_kind` bound -- Aven Courier's "if it
            # doesn't have a counter of that kind on it". Nothing chosen is
            # nothing to count.
            bound = ctx.bindings.get(str(counter.get("binding", "")))
            if not (isinstance(bound, str) and bound):
                return 0
            counter = bound
        kind = str(counter)

        objects = spec.get("objects") or {"self_only": True}
        snap = ctx.bindings.get(str(objects["binding"])) if "binding" in objects else None
        if isinstance(snap, Mapping) and "counters" in snap:
            # A snapshot -- a sacrifice cost's `as` -- answers with the counters
            # the object had as it last existed on the battlefield (608.2h),
            # since the object itself lost them as it moved (400.7).
            had = snap["counters"]
            if kind == ANY_COUNTER_KIND:
                return sum(int(n) for n in had.values())
            return int(had.get(kind, 0))
        pool = resolve_pool(ctx, objects)
        return sum(
            counters_of_kind(ctx.state.objects[oid], kind) for oid in pool if oid in ctx.state.objects
        )
    if "additional_paid" in expr:
        # Casualty and replicate. Read off the object being cast, which is what
        # a "when you cast this spell" trigger is sourced to.
        obj = ctx.state.objects.get(ctx.source_oid) if ctx.source_oid is not None else None
        return obj.cast_additional if obj is not None else 0
    if "colors_of_mana_spent" in expr:
        # Sunburst and converge. Read off the object that was cast, which for a
        # spell's own `spell_effects` is `source_oid` and for an artifact's
        # enters trigger is the permanent -- the same object either way, because
        # an oid survives the zone change onto the battlefield.
        obj = ctx.state.objects.get(ctx.source_oid) if ctx.source_oid is not None else None
        return len(obj.colors_spent) if obj is not None else 0
    if "mana_spent_from" in expr:
        # Read off the object that was cast, as `colors_of_mana_spent` is: the
        # spell for its own `spell_effects`, the permanent for its enters
        # trigger. `controller` in the filter is relative to that object's.
        obj = ctx.state.objects.get(ctx.source_oid) if ctx.source_oid is not None else None
        if obj is None:
            return 0
        filt = expr["mana_spent_from"]
        return sum(
            1 for origin in obj.mana_spent_origins
            if origin_matches(origin, filt, obj.controller)
        )
    if "mana_spent_of_color" in expr:
        # Off the object that was cast, as the two leaves above are -- and
        # through the permanent's departure, for an evoked creature whose
        # sacrifice resolved first. See `GameObject.mana_spent_by_color`.
        obj = ctx.state.objects.get(ctx.source_oid) if ctx.source_oid is not None else None
        if obj is None:
            return 0
        return obj.mana_spent_by_color[COLOR_INDEX[expr["mana_spent_of_color"]]]
    if "mana_symbols" in expr:
        # Chroma. Read off the **printed** cost, which is what the keyword says
        # and also what makes it safe inside a static: a mana cost is a pipeline
        # input, and no layer can change one.
        spec = expr["mana_symbols"]

        # A list in `of` is devotion to several colours (700.5a): a hybrid pip
        # of two listed colours is one symbol and counts once.
        colors = spec.get("of", "")
        return sum(
            ctx.state.card_of(obj).mana_cost.symbols_of_any(colors)
            for oid in resolve_pool(ctx, spec.get("objects") or {})
            if (obj := ctx.state.objects.get(oid)) is not None
        )
    if "distinct" in expr:
        # Domain and coven: how many *different* values a pool holds, not how
        # many objects are in it. `count` cannot say it in either direction --
        # five Forests are one basic land type and five objects, and three
        # creatures that are all 2/2 are three objects and one power.
        #
        # Both readings are of **derived** characteristics, deliberately: an
        # anthem changes who counts for coven, and "all lands are Islands"
        # changes what counts for domain. That is also why this leaf is not in
        # the static condition language -- a static reading it would depend on
        # another static's output, which is the one thing layers-lite forbids.
        spec = expr["distinct"]

        pool = resolve_pool(ctx, spec.get("objects") or {})
        of = str(spec.get("of", "power"))
        if of == "power":
            return len({chars(ctx.state, oid).power for oid in pool})
        if of == "card_type":
            # Delirium: "four or more card types among cards in your graveyard".
            # The **printed** face, unlike the other two readings, and not an
            # inconsistency: delirium counts cards in a graveyard, where there
            # are no continuous effects to apply -- the same reason
            # `characteristics._count_matching` reads printed faces off the
            # battlefield. Asking `chars` would be answering a question about a
            # permanent for something that is not one.
            types: set[str] = set()
            for oid in pool:
                obj = ctx.state.objects.get(oid)
                if obj is not None:
                    types |= set(ctx.state.card_of(obj).types)
            return len(types)
        if of == "color":
            # First Family: "the number of colors among permanents you control
            # **and spells you've cast this turn**". The permanents' colors are
            # derived, as domain's land types are; the spells' are the printed
            # colors of the face each cast recorded in `TurnLedger.spells_cast_ids`
            # -- most have left the stack, and a printed face is all a resolved
            # spell still has, the reading `spells_cast_this_turn`'s filter takes.
            colors: set[str] = set()
            for oid in pool:
                colors |= set(chars(ctx.state, oid).colors)
            if (who := spec.get("spells_cast_this_turn")) is not None:
                registry = ctx.state.registry
                for p in _players(ctx, who):
                    for cast_id in ctx.state.turn_ledger.spells_cast_ids.get(p, ()):
                        if cast_id in registry:
                            colors |= set(registry.get(cast_id).colors)
            return len(colors & COLORS)
        if of == "counter_kind":
            # "…for each kind of counter on it" (Blitzball Stadium). Kinds, not
            # counters: three +1/+1 counters and a shield counter are two. Not
            # `counters_on {"counter": "any"}`, which sums them and would read
            # four. A kind with no counters left on the object is not on it.
            kinds: set[str] = set()
            for oid in pool:
                obj = ctx.state.objects.get(oid)
                if obj is not None:
                    kinds |= {kind for kind, n in obj.counters.items() if n > 0}
            return len(kinds)
        if of == "name":
            # "…the number of **differently named** tokens you control"
            # (Neriv, Crackling Vanguard). Read off `card_of(...).name`, as
            # `shares_a_name_with` and `most_sharing_a_name` read it: nothing
            # in the characteristics layer renames an object, and a token's
            # name is the one its definition carries -- its subtypes plus
            # "Token" unless the creating effect names it (111.4), a copy's
            # the copied card's (707.2). A face-down permanent has no name
            # (708.2a), so it adds none.
            named: set[str] = set()
            for oid in pool:
                obj = ctx.state.objects.get(oid)
                if obj is not None and not obj.face_down:
                    named.add(ctx.state.card_of(obj).name)
            return len(named)
        found: set[str] = set()
        for oid in pool:
            found |= BASIC_LAND_TYPES & chars(ctx.state, oid).subtypes
        return len(found)
    if "most_sharing_a_name" in expr:
        # `card_of(...).name`, as `shares_a_name_with` reads it: nothing in the
        # characteristics layer renames an object. A face-down permanent has
        # no name (708.2a), so it shares one with nothing.
        pool = resolve_pool(ctx, expr["most_sharing_a_name"].get("objects") or {})
        names: dict[str, int] = {}
        for oid in pool:
            obj = ctx.state.objects.get(oid)
            if obj is None or obj.face_down:
                continue
            name = ctx.state.card_of(obj).name
            names[name] = names.get(name, 0) + 1
        return max(names.values(), default=0)
    if "creatures_you_control" in expr:
        return len(ctx.state.creatures(ctx.controller))
    if "lands_you_control" in expr:
        return sum(
            1
            for o in ctx.state.battlefield_objects(ctx.controller)
            if "Land" in chars(ctx.state, o.oid).types
        )
    if "power_of" in expr:
        return _characteristic(ctx, expr["power_of"], "power")
    if "toughness_of" in expr:
        return _characteristic(ctx, expr["toughness_of"], "toughness")
    if "mana_value_of" in expr:
        return _characteristic(ctx, expr["mana_value_of"], "mana_value")
    if "mana_spent_of" in expr:
        return _characteristic(ctx, expr["mana_spent_of"], "mana_spent")
    if "life_of" in expr:
        pids = _players(ctx, expr["life_of"])
        return sum(ctx.state.players[p].life for p in pids)
    if "starting_life_of" in expr:
        # At most one seat, by the load-time check; nobody (a target that has
        # left the game) reads 0, the same answer `life_of` gives.
        pids = _players(ctx, expr["starting_life_of"])
        return sum(ctx.state.players[p].starting_life for p in pids)
    if "commander_color_identity" in expr:
        # "Pay life equal to the number of colors in your commanders' color
        # identity." War Room. The union across a player's commanders, so
        # partners count once between them for a colour they share -- which is
        # what "your commanders' color identity" means, singular.
        #
        # Read off the **printed** identity rather than derived colours: colour
        # identity is a deck-construction fact fixed by the card, and it is the
        # same number whether the commander is in the command zone, on the
        # battlefield, or in a graveyard.
        colors: set[str] = set()
        for pid in _players(ctx, expr["commander_color_identity"]):
            for oid in ctx.state.commanders_of(pid):
                obj = ctx.state.objects.get(oid)
                if obj is not None:
                    colors |= set(ctx.state.card_of(obj).color_identity)
        return len(colors)
    if "min_life_of" in expr:
        pids = _players(ctx, expr["min_life_of"])
        return min_life([ctx.state.players[p].life for p in pids])
    if "max_life_of" in expr:
        pids = _players(ctx, expr["max_life_of"])
        return max([ctx.state.players[p].life for p in pids], default=0)
    if "max_poison_of" in expr:
        pids = _players(ctx, expr["max_poison_of"])
        return max((ctx.state.players[p].poison for p in pids), default=0)
    if "total_poison_of" in expr:
        pids = _players(ctx, expr["total_poison_of"])
        return sum(ctx.state.players[p].poison for p in pids)
    if "players_with_poison" in expr:
        spec = expr["players_with_poison"]
        floor = int(spec["at_least"])
        pids = _players(ctx, spec["player"])
        return len(
            {p for p in pids if ctx.state.is_alive(p) and ctx.state.players[p].poison >= floor}
        )
    if "unspent_mana_count" in expr:
        pids = _players(ctx, expr["unspent_mana_count"])
        return sum(ctx.state.players[p].mana_pool.total() for p in pids)
    if "player_count" in expr:
        spec = expr["player_count"]
        if isinstance(spec, Mapping) and "objects" in spec:
            return _players_whose_count_compares(ctx, spec)
        pids = _players(ctx, spec)
        return len({p for p in pids if ctx.state.is_alive(p)})
    if "cards_in_hand" in expr:
        pids = _players(ctx, expr["cards_in_hand"])
        return sum(len(ctx.state.players[p].hand) for p in pids)
    if "counters_had" in expr:
        # The kind, as a bare string: {"counters_had": "-1/-1"}. Or "any",
        # every kind summed -- Angelic Sleuth's "if it had counters on it",
        # where the kinds are open-ended (oil, shield, stun, lore) and no
        # list of them would be the printed card.
        kind = str(expr["counters_had"])
        had = ctx.bindings.get("had_counters")
        if not isinstance(had, Mapping):
            return 0
        if kind == "any":
            return sum(int(n) for n in had.values() if int(n) > 0)
        return int(had.get(kind, 0))
    if "power_had" in expr:
        # No argument: it is always "the creature this trigger is about", the
        # only object the event snapshotted. A trigger that never fired binds
        # nothing and reads 0, which is the same answer `counters_had` gives.
        return int(ctx.bindings.get("had_power") or 0)
    if "toughness_had" in expr:
        return int(ctx.bindings.get("had_toughness") or 0)
    if "auras_had" in expr:
        # `true` is every Aura it wore, anybody's; `{"controller": ...}` is
        # whose, relative to the ability's controller and as each Aura was
        # controlled as it left -- the `enchanted_by` spelling, read off the
        # snapshot. A trigger that never fired binds nothing and reads 0.
        had = ctx.bindings.get("had_auras")
        if not isinstance(had, (list, tuple)):
            return 0
        return auras_matching(had, expr["auras_had"], ctx.controller)
    if "targets_of_spell" in expr:
        return _targets_of_spell(ctx, expr["targets_of_spell"])
    if "keywords_had" in expr:
        # One keyword, as a bare string: {"keywords_had": "flying"}. A trigger
        # that never fired binds nothing and reads 0, as `counters_had` does.
        had = ctx.bindings.get("had_keywords")
        if not isinstance(had, (list, tuple, set, frozenset)):
            return 0
        return 1 if str(expr["keywords_had"]) in had else 0
    if "cards_drawn_this_turn" in expr:
        pids = _players(ctx, expr["cards_drawn_this_turn"])
        return sum(ctx.state.cards_drawn_this_turn.get(p, 0) for p in pids)
    if "resolutions_this_turn" in expr:
        # "If this is the second time this ability has resolved this turn."
        # Read off the context rather than the ledger: only `resolve_top` knows
        # which ability is resolving, and the count has to include this one.
        return ctx.resolutions
    ledger = ctx.state.turn_ledger
    if "creatures_died_this_turn" in expr:
        # Keyed by who controlled the creature, so `"all"` is morbid's "a
        # creature died this turn" and `"you"` is "a creature you controlled".
        pids = _players(ctx, expr["creatures_died_this_turn"])
        return sum(ledger.creatures_died.get(p, 0) for p in pids)
    if "modified_creatures_died_this_turn" in expr:
        pids = _players(ctx, expr["modified_creatures_died_this_turn"])
        return sum(ledger.modified_creatures_died.get(p, 0) for p in pids)
    if "nontoken_creatures_died_this_turn" in expr:
        pids = _players(ctx, expr["nontoken_creatures_died_this_turn"])
        return sum(ledger.nontoken_creatures_died.get(p, 0) for p in pids)
    if "attacked_this_turn" in expr:
        # How many of the named players attacked, which is 0 or 1 for raid's
        # `"you"` and a headcount for "if two opponents attacked this turn".
        pids = _players(ctx, expr["attacked_this_turn"])
        return sum(1 for p in pids if p in ledger.attacked)
    if "attackers_this_turn" in expr:
        # How many *creatures* the named players attacked with -- the clause
        # above counts seats. A union rather than a sum of lengths: the same
        # creature can be declared under two controllers across two combats of
        # one turn (`gain_control` between them), and "you attacked with three
        # or more creatures" counts creatures, not declarations.
        oids: set[int] = set()
        for p in _players(ctx, expr["attackers_this_turn"]):
            oids |= ledger.creatures_attacked.get(p, set())
        return len(oids)
    if "creatures_dealt_combat_damage_to_player_this_turn" in expr:
        # A union, for `attackers_this_turn`'s reason: a creature stolen
        # between two combats can have dealt damage under both controllers,
        # and under `"all"` it is still one creature. A creature that hit two
        # players is one dealer in one set.
        dealers: set[int] = set()
        for p in _players(ctx, expr["creatures_dealt_combat_damage_to_player_this_turn"]):
            dealers |= ledger.combat_damagers_by_controller.get(p, set())
        return len(dealers)
    if "attack_power_this_combat" in expr:
        # Summed per named player: only the active player declares, so "you"
        # is the whole of pack tactics and an opponent's total reads 0.
        totals = ledger.attack_power_this_combat
        return sum(totals.get(p, 0) for p in _players(ctx, expr["attack_power_this_combat"]))
    if "opponents_attacked_this_combat" in expr:
        # Per named player, the distinct seats they declared attackers against
        # -- never themselves, so every one is an opponent. Only the active
        # player declares, so anyone else reads 0.
        seats = ledger.opponents_attacked_this_combat
        return sum(
            len(seats.get(p, set()) - {p})
            for p in _players(ctx, expr["opponents_attacked_this_combat"])
        )
    if "opponents_attacked_this_turn" in expr:
        # Per named player, the distinct seats a creature of theirs attacked
        # this turn. Never themselves, so every one is an opponent.
        seats = ledger.seats_attacked
        return sum(
            len(seats.get(p, set()) - {p})
            for p in _players(ctx, expr["opponents_attacked_this_turn"])
        )
    if "permanents_entered_this_turn" in expr:
        # How many permanents matching the filter have entered the battlefield
        # this turn. Read off the ledger's snapshots rather than the board,
        # which is the whole point: `{"count": {"zone": "battlefield", …}}` is
        # true of a Human that has been there since turn three and false of one
        # that entered this turn and died, so it is wrong in both directions.
        spec = expr["permanents_entered_this_turn"]
        controllers = _players(ctx, spec.get("controller"))
        # "*Another* Human." Éowyn is herself a Human and may well have entered
        # this turn, which is the case the word exists to exclude -- and the
        # entry is matched by oid, so it also excludes her own arrival rather
        # than merely a permanent that looks like her.
        excluded = ctx.source_oid if spec.get("exclude_self") else None
        return sum(
            1
            for entry in ledger.permanents_entered
            if entry.oid != excluded
            and entry.matches(
                controllers=controllers,
                types=spec.get("types") or (),
                not_types=spec.get("not_types") or (),
                subtypes=spec.get("subtypes") or (),
                colors=spec.get("colors") or (),
                is_token=spec.get("is_token"),
            )
        )
    if "damage_taken_this_turn" in expr:
        pids = _players(ctx, expr["damage_taken_this_turn"])
        return sum(ledger.damage_taken.get(p, 0) for p in pids)
    if "max_damage_taken_this_turn" in expr:
        pids = _players(ctx, expr["max_damage_taken_this_turn"])
        return max((ledger.damage_taken.get(p, 0) for p in pids), default=0)
    if "damage_dealt_to_this_turn" in expr:
        # One permanent, by oid -- the source's own oid in its leaves trigger,
        # which survives the zone change while the marked damage does not. A
        # reference that names nobody reads 0.
        spec = expr["damage_dealt_to_this_turn"]
        dealers = set(_players(ctx, spec["by"])) if "by" in spec else None
        return sum(
            amount
            for oid in _referenced_oids(ctx, spec["to"])
            for dealer, amount in ledger.damage_to_permanents.get(oid, {}).items()
            if dealers is None or dealer in dealers
        )
    if "life_lost_this_turn" in expr:
        pids = _players(ctx, expr["life_lost_this_turn"])
        return sum(ledger.life_lost.get(p, 0) for p in pids)
    if "max_life_lost_this_turn" in expr:
        pids = _players(ctx, expr["max_life_lost_this_turn"])
        return max((ledger.life_lost.get(p, 0) for p in pids), default=0)
    if "life_gained_this_turn" in expr:
        pids = _players(ctx, expr["life_gained_this_turn"])
        return sum(ledger.life_gained.get(p, 0) for p in pids)
    if "counters_put_this_turn" in expr:
        # Every placement is remembered with the recipient's types as the
        # counter arrived, so a creature that has since died, or lost the
        # counter, still had one put on it this turn.
        spec = expr["counters_put_this_turn"]
        pids = set(_players(ctx, spec["player"]))
        types = set(spec.get("types") or ())
        kind = str(spec.get("counter", ANY_COUNTER_KIND))
        # "…if a counter was put on Wakka this turn": one recipient, by oid. A
        # reference that names nobody reads 0, and a permanent that left and
        # came back is a new object no counter was put on (400.7).
        on = set(_referenced_oids(ctx, spec["on"])) if "on" in spec else None
        return sum(
            put.amount
            for put in ledger.counters_put
            if put.put_by in pids
            and types <= put.types
            and (kind == ANY_COUNTER_KIND or put.counter == kind)
            and (on is None or (put.oid is not None and put.oid in on))
        )
    if "cards_discarded_this_turn" in expr:
        pids = _players(ctx, expr["cards_discarded_this_turn"])
        return sum(ledger.cards_discarded.get(p, 0) for p in pids)
    if "energy_spent_this_turn" in expr:
        pids = _players(ctx, expr["energy_spent_this_turn"])
        return sum(ledger.energy_spent.get(p, 0) for p in pids)
    if "loyalty_activations_this_turn" in expr:
        pids = _players(ctx, expr["loyalty_activations_this_turn"])
        return sum(ledger.loyalty_activations.get(p, 0) for p in pids)
    if "graveyard_plays_this_turn" in expr:
        pids = _players(ctx, expr["graveyard_plays_this_turn"])
        return sum(ledger.graveyard_plays.get(p, 0) for p in pids)
    if "times_tapped_this_turn" in expr:
        # One object's taps, so a reference that names nobody -- a binding the
        # event did not carry, a target that went away -- reads 0, and a
        # permanent that left and came back reads from nought (400.7).
        taps = ledger.taps_by_permanent
        return sum(taps.get(oid, 0) for oid in _referenced_oids(ctx, expr["times_tapped_this_turn"]))
    if "command_zone_casts_of" in expr:
        # Keyed by the object, which keeps its oid through the zone change from
        # the command zone to the stack, so the spell being cast reads its own
        # tally -- this cast included, since `Game` bumps it as the cast is made.
        # An object that is nobody's commander reads 0.
        total = 0
        for oid in _referenced_oids(ctx, expr["command_zone_casts_of"]):
            obj = ctx.state.objects.get(oid)
            if obj is not None:
                total += ctx.state.players[obj.owner].commander_tax.get(oid, 0)
        return total
    if "combats_this_turn" in expr:
        # Counting the combat in progress, so during the first combat this is 1.
        # `GameState.combat_number` is the near miss and is monotonic for the
        # whole game by design -- a delayed trigger names its combat by that
        # integer -- so it can never answer a question about *this turn*.
        return ctx.state.turn_ledger.combats
    if "spells_cast_this_turn" in expr:
        spec = expr["spells_cast_this_turn"]
        # Either a bare player spec -- storm, and everything written before this
        # -- or `{"player": …, "filter": …}` for the sentences that ask *which*
        # spells. Branching on `filter` rather than on the type, because a player
        # spec is itself sometimes a mapping (`{"except": …}`).
        filt = spec.get("filter") if isinstance(spec, Mapping) and "filter" in spec else None
        who = spec.get("player", "you") if filt is not None else spec
        pids = _players(ctx, who)
        if filt is None:
            return sum(ledger.spells_cast.get(p, 0) for p in pids)
        # "…if you've cast three or more **instant and/or sorcery** spells this
        # turn" (Urabrask). Counted off the recorded ids rather than the flat
        # total, which knows only how many: without this the condition turns on
        # for three creature spells, which is a strictly better card and a
        # silent one.
        #
        # `_matches_printed` is the same matcher `graveyard_cast_allows` uses,
        # and for its reason: a spell that has finished resolving has a printed
        # face and no board state left to ask about.
        registry = ctx.state.registry
        total = 0
        for p in pids:
            for cast_id in ledger.spells_cast_ids.get(p, ()):
                # `in` before `get`, because `get` raises on an id the registry
                # does not know -- a copy put on the stack by an effect is not a
                # card and was never cast, but the guard costs nothing and a
                # crash here would take down an ordinary condition check.
                if cast_id in registry and _matches_printed(registry.get(cast_id), filt):
                    total += 1
        return total
    if "spells_cast_this_game" in expr:
        # "…and you've cast **another spell named Approach of the Second Sun this
        # game**" -- Approach of the Second Sun.
        #
        # The same shape as `spells_cast_this_turn` above and a different ledger,
        # because the per-turn one is cleared at every turn boundary: on the turn
        # that matters it reads empty, and the card could never win. Nothing else
        # keeps cast history -- object flags die with the object on a zone change
        # and `set_turn_flag` is one turn by name.
        #
        # **"Another" is the caller's job**, and deliberately so. This spell has
        # already been recorded by the time its own effects run (`push_spell`
        # fires SPELL_CAST as it goes on the stack), so a card meaning "another"
        # compares `> 1` rather than `> 0`. Subtracting one here would be wrong
        # for every sentence that does *not* say "another", and there is no way
        # from inside this leaf to tell which was meant.
        spec = expr["spells_cast_this_game"]
        filt = spec.get("filter") if isinstance(spec, Mapping) and "filter" in spec else None
        who = spec.get("player", "you") if filt is not None else spec
        pids = _players(ctx, who)
        cast = ctx.state.spells_cast_this_game
        if filt is None:
            return sum(len(cast.get(p, ())) for p in pids)

        registry = ctx.state.registry
        total = 0
        for p in pids:
            for cast_id in cast.get(p, ()):
                # `in` before `get` for the reason the per-turn leaf gives: an id
                # the registry does not know would raise, and a crash here would
                # take down an ordinary condition check.
                if cast_id in registry and _matches_printed(registry.get(cast_id), filt):
                    total += 1
        return total
    if "commander_casts_this_game" in expr:
        # "…copy it for each time you've cast your commander from the command
        # zone this game" -- Hatut Zeraze Strike Force.
        #
        # Rule 903.8 already makes the engine count exactly this: commander tax
        # is {2} "for each previous time the player casting it has cast it from
        # the command zone that game", and `Game` bumps
        # `Player.commander_tax[oid]` once per such cast. Only a commander's
        # owner may cast it from the command zone (903.8), so the owner's tally
        # is "you've cast". Summed over `commanders_of`, because "your
        # commander" with partners means either of them, and keyed by the
        # commander rather than read off every tax entry so nothing that is not
        # the player's commander could ever count.
        #
        # A commander put onto the battlefield by an effect, or cast from any
        # other zone, was not cast from the command zone and is not counted --
        # the same answer the tax gives. A cast in progress has already been
        # tallied by the time a cast trigger resolves, so a commander that
        # carries this text counts its own cast.
        total = 0
        for p in _players(ctx, expr["commander_casts_this_game"]):
            tax = ctx.state.players[p].commander_tax
            total += sum(tax.get(oid, 0) for oid in ctx.state.commanders_of(p))
        return total
    if "greatest_commander_mana_value" in expr:
        # Cactus Preserve. Read once, here, as the effect resolves (608.2h): an
        # `animate` sized by it keeps that size for the turn.
        return greatest_commander_mana_value(
            ctx.state, _players(ctx, expr["greatest_commander_mana_value"])
        )
    if "cards_to_graveyard_this_turn" in expr:
        # Every graveyard, from every zone, cards only, so it takes no player
        # spec. Not gravestorm's count -- that is the key below.
        return ledger.cards_to_graveyard
    if "permanents_to_graveyard_this_turn" in expr:
        # Gravestorm. Every permanent, every controller, tokens included, and
        # only from the battlefield -- so `true` and no player spec, because
        # the printed count is the whole table's.
        return ledger.permanents_to_graveyard
    if "extreme_value" in expr:
        # "…where X is the **greatest** mana value among artifacts you control"
        # -- Edgar, Master Machinist. A single number off a pool, which neither
        # existing piece can give: `mana_value_of` with an `objects` ref *sums*
        # over the pool, and the `extreme` selector key deliberately keeps every
        # object tied for the extremum so `choose_objects` can break the tie.
        # Composing the two therefore reads 2X when two artifacts tie for
        # greatest and 3X when three do -- a silent overcount on an ordinary
        # board, and a bigger Edgar than the card prints.
        spec = expr["extreme_value"]
        which = str(spec.get("of", "mana_value"))
        pick = str(spec.get("pick", "greatest"))
        pool = resolve_pool(ctx, spec.get("objects"))
        values = [_from_oid(ctx, oid, which) for oid in pool]
        if not values:
            # An empty pool is 0, matching every other pool-reading value here:
            # "the greatest mana value among artifacts you control" with no
            # artifacts is +0/+0, not an error.
            return 0
        return max(values) if pick == "greatest" else min(values)
    if "descended_this_turn" in expr:
        # Each arrival is a card (tokens never fire PUT_INTO_GRAVEYARD) in its
        # owner's graveyard, so the owner is who descended. The printed face is
        # what a graveyard card is (the card may have left again since, and
        # the descent still happened).
        pids = set(_players(ctx, expr["descended_this_turn"]))
        registry = ctx.state.registry
        return sum(
            1
            for arrival in ledger.graveyard_arrivals
            if arrival.owner in pids
            and arrival.card in registry
            and registry.get(arrival.card).is_permanent
        )
    if "cards_from_graveyard_this_turn" in expr:
        # The mirror, and it *does* take a player spec: Gau asks about "**your**
        # graveyard", and the one number the engine already kept counts the
        # opposite direction across every yard at the table -- true in exactly
        # the wrong cases. Keyed by the graveyard's owner (400.3), so a card an
        # opponent reanimated out of your yard still counts as having left it.
        #
        # Either a bare player spec (Gau) or `{"player": …, "filter": …}` for
        # the sentences that ask *which* cards -- Syrix, Carrier of the Flame's
        # "if a **creature card** left your graveyard this turn", which a land
        # or an instant leaving must not satisfy. Branching on `filter` as
        # `spells_cast_this_turn` does, because a player spec is itself
        # sometimes a mapping. Matched on the printed face recorded as the
        # card left (`TurnLedger.cards_from_graveyard`), since by now it may be
        # a permanent animated into something else or a card face down in exile.
        spec = expr["cards_from_graveyard_this_turn"]
        filt = spec.get("filter") if isinstance(spec, Mapping) and "filter" in spec else None
        who = spec.get("player", "you") if filt is not None else spec
        pids = _players(ctx, who)
        if filt is None:
            return sum(len(ledger.cards_from_graveyard.get(p, ())) for p in pids)
        registry = ctx.state.registry
        return sum(
            1
            for p in pids
            for card_id in ledger.cards_from_graveyard.get(p, ())
            if card_id in registry and _matches_printed(registry.get(card_id), filt)
        )
    if "sum" in expr:
        return sum(evaluate_value(ctx, e) for e in expr["sum"])
    if "minus" in expr:
        parts = [evaluate_value(ctx, e) for e in expr["minus"]]
        result = parts[0] if parts else 0
        for p in parts[1:]:
            result -= p
        return result
    if "times" in expr:
        result = 1
        for e in expr["times"]:
            result *= evaluate_value(ctx, e)
        return result
    if "half" in expr:
        # Floor division, negated around for the ceiling, so an odd number
        # rounds the printed way and an even one is exact either way. A
        # negative life total halves towards the direction printed too, and the
        # op reading it (a loss of a negative amount) does nothing, which is
        # 107.1b.
        spec = expr["half"]
        return _divided(evaluate_value(ctx, spec.get("of")), 2, spec.get("round"))
    if "fraction" in expr:
        spec = expr["fraction"]
        return _divided(evaluate_value(ctx, spec.get("of")), int(spec["divisor"]), spec.get("round"))
    if "max" in expr:
        return max((evaluate_value(ctx, e) for e in expr["max"]), default=0)
    if "min" in expr:
        return min((evaluate_value(ctx, e) for e in expr["min"]), default=0)

    raise DslError(f"unknown value expression {sorted(expr)}")


def _divided(n: int, divisor: int, direction: Any) -> int:
    """``n / divisor`` rounded the printed way (107.1a), for `half` and `fraction`.

    Floor division, negated around for the ceiling, so a remainder rounds the
    printed way and an exact quotient is exact either way.
    """
    return -(-n // divisor) if direction == "up" else n // divisor


def _rolled(ctx: EffectContext, spec: Any) -> int:
    """How many faces of one `roll_dice` satisfy a predicate.

    ``{"rolled": {"binding": "roll"}}`` is how many dice were thrown;
    ``{"parity": "even"}`` and ``{"face": 6}`` narrow it. Every reading is of the
    **same** binding, which is what lets Luck Bobblehead's two sentences be two
    questions about one roll rather than two rolls.

    A binding nothing wrote reads 0, the way every other binding read does. That
    is the failure the loader's paired guard exists to catch, since 0 is also a
    perfectly ordinary answer.
    """
    if not isinstance(spec, Mapping):
        return 0
    roll = ctx.bindings.get(str(spec.get("binding", "")))
    results = roll.get("results") if isinstance(roll, Mapping) else None
    if not isinstance(results, (list, tuple)):
        return 0
    faces = [f for f in results if isinstance(f, int) and not isinstance(f, bool)]
    if "total" in spec:
        # "…equal to the result" -- the only reading that is not a count of
        # dice. Ancient Copper Dragon rolls one d20 and makes that many
        # Treasures, where every other reading here would answer 1.
        #
        # A sum rather than a lone face on purpose: 705.1 lets a card roll
        # several dice and add them, and one die is the same arithmetic over a
        # list of one. There is no "the face of the single die" leaf, because a
        # card that rolls two and wants one of them says which.
        return sum(faces)
    if "face" in spec:
        want = evaluate_value(ctx, spec["face"])
        return sum(1 for f in faces if f == want)
    if "parity" in spec:
        remainder = 0 if str(spec["parity"]) == "even" else 1
        return sum(1 for f in faces if f % 2 == remainder)
    return len(faces)


def _players(ctx: EffectContext, spec: Any) -> list[int]:
    return select_players(ctx, spec)


def _counts_per_player(ctx: EffectContext, spec: Any) -> list[int]:
    """How many objects match ``spec["objects"]``, once per named player.

    One ``resolve_pool`` per player with the pool scoped to that player alone,
    which is the whole content of the leaf: the selector language can filter to
    "not you" (``controller: "opponent"``) but not to "them, separately", so a
    single pool is the sum and no comparison can get at the individual totals.

    The scope is injected here rather than written on the card, because the two
    zone families take it in different words -- the same split
    ``validate_selector`` already spells out. A battlefield or stack pool is
    *shared*, so a player is a ``controller`` filter over it; a hand, library,
    graveyard or exile *belongs* to somebody, so a player chooses which list to
    walk. Writing one where the other is meant is silently a different question,
    which is why neither is left to the card.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"unparsable per-player count {spec!r}")
    objects = spec.get("objects") or {}
    zone = str(objects.get("zone", "battlefield"))
    shared_zone = zone in ("battlefield", "stack")

    previous = ctx.bindings.get(COUNTED_PLAYER)
    counts: list[int] = []
    try:
        for pid in _players(ctx, spec.get("player", "each_opponent")):
            ctx.bindings[COUNTED_PLAYER] = pid
            scoped = (
                {**objects, "controller": {"binding": COUNTED_PLAYER}}
                if shared_zone
                else {**objects, "player": pid}
            )
            counts.append(len(resolve_pool(ctx, scoped)))
    finally:
        if previous is None:
            ctx.bindings.pop(COUNTED_PLAYER, None)
        else:
            ctx.bindings[COUNTED_PLAYER] = previous
    return counts


def _players_whose_count_compares(ctx: EffectContext, spec: Mapping[str, Any]) -> int:
    """How many of ``spec["player"]``'s players have a count passing ``cmp``.

    "…equal to the number of opponents who control more creatures than you"
    (Heidegger, Shinra Executive). The per-player counts are
    `_counts_per_player`'s, the same measurement `max_count_of` extremes, and
    ``than`` is read **once**, before any of them is compared: the value is the
    amount of one instruction, so the whole headcount is taken at one moment
    and nothing the instruction then does can feed back into it.
    """
    than = evaluate_value(ctx, spec.get("than"))
    op = str(spec["cmp"])
    return sum(1 for n in _counts_per_player(ctx, spec) if _compare(op, n, than))


def _characteristic(ctx: EffectContext, ref: Any, which: str) -> int:
    """Read power/toughness/mana value from a target, binding or snapshot."""
    if isinstance(ref, Mapping) and "var" in ref:
        snap = ctx.bindings.get(str(ref["var"]))
        if isinstance(snap, Mapping):
            return int(snap.get(which, 0))
        if isinstance(snap, int):
            return _from_oid(ctx, snap, which)
        return 0
    if isinstance(ref, Mapping) and "target" in ref:
        oids = ctx.target_oids(str(ref["target"]))
        return sum(_from_oid(ctx, oid, which) for oid in oids)
    if isinstance(ref, Mapping) and "binding" in ref:
        value = ctx.bindings.get(str(ref["binding"]))
        if isinstance(value, Mapping) and "paid_object" in value:
            return _paid_object_value(ctx, value["paid_object"], which)
        if isinstance(value, Mapping):
            return int(value.get(which, 0))
        if isinstance(value, int):
            return _from_oid(ctx, value, which)
        if isinstance(value, list):
            # A list of snapshots -- `sacrifice`'s `snapshot` under `players`,
            # one per permanent -- is "the total power of the creatures
            # sacrificed this way" (Reign of the Pit), summed as the `target`
            # form sums. Only snapshot entries count: an oid in a recorded `as`
            # list now names a graveyard card, whose printed power is not
            # what it had.
            return sum(int(snap.get(which, 0)) for snap in value if isinstance(snap, Mapping))
        return 0
    if isinstance(ref, Mapping) and "self" in ref:
        return _from_oid(ctx, ctx.source_oid, which) if ctx.source_oid else 0
    if isinstance(ref, Mapping) and "objects" in ref:
        # "X is the mana value of **that card**" -- Soul Foundry, naming the card
        # it imprinted with `{"zone": "exile", "exiled_with": "self"}`. The four
        # forms above all reach an object a resolution already has in hand -- a
        # target, a binding, a snapshot, the source itself -- and an activated
        # ability's *cost* has none of them: it is priced before any effect runs,
        # so the only way it can name a card is to go and find it. Summed over
        # the pool, exactly as the `target` form is, so a selector that matches
        # nothing reads 0 rather than raising.
        return sum(_from_oid(ctx, oid, which) for oid in resolve_pool(ctx, ref["objects"]))
    if isinstance(ref, int):
        return _from_oid(ctx, ref, which)
    raise DslError(f"unparsable characteristic reference {ref!r}")


#: The object references ``times_tapped_this_turn`` and ``command_zone_casts_of`` take: one object the
#: context already has in hand. Not a selector, because the printed question is
#: about *that* creature and a selector sums a pool.
OBJECT_REF_KEYS = ("binding", "self", "target")


def _referenced_oids(ctx: EffectContext, ref: Mapping[str, Any]) -> list[int]:
    """The oids an object reference names: a bound oid, the source, a target."""
    if "binding" in ref:
        value = ctx.bindings.get(str(ref["binding"]))
        return [value] if isinstance(value, int) and not isinstance(value, bool) else []
    if "target" in ref:
        return ctx.target_oids(str(ref["target"]))
    return [ctx.source_oid] if ctx.source_oid is not None else []


def validate_object_ref(ref: Any, where: str) -> None:
    """Exactly one of `binding`, `self: true` or `target`, naming one object.

    `true` is the tempting miss -- "the first time it has become tapped" reads
    like a yes/no about the trigger -- and an empty or selector-shaped mapping
    would silently read 0 for ever, a trigger that never fires.
    """
    if not isinstance(ref, Mapping) or len(ref) != 1 or next(iter(ref)) not in OBJECT_REF_KEYS:
        raise DslError(
            f"{where}: needs one object reference -- {{'binding': 'subject'}} for "
            f"the creature a trigger bound, {{'self': true}}, or {{'target': id}} -- "
            f"got {ref!r}"
        )
    key, value = next(iter(ref.items()))
    if key == "self" and value is not True:
        raise DslError(f"{where}.self: must be true, got {value!r}")
    if key != "self" and (not isinstance(value, str) or not value):
        raise DslError(f"{where}.{key}: must name a {key}, got {value!r}")


def _paid_object_value(ctx: EffectContext, key: Any, which: str) -> int:
    """A characteristic of the permanent a cost tapped and named.

    Live while the permanent is still on the battlefield, and the last-known
    number once `zones.move_object` has written one -- Station's "use its power
    as it last existed on the battlefield". See `costs.bind_paid_object`.

    A record that is gone -- its ability already resolved and pruned it -- reads
    0, which is the most a reference with nothing behind it can honestly say.
    """
    record = ctx.state.paid_objects.get(key) if isinstance(key, int) else None
    if record is None:
        return 0
    if record.get(which) is not None:
        return int(record[which])
    obj = ctx.state.objects.get(record["oid"])
    if obj is None or not obj.on_battlefield:
        return 0
    return _from_oid(ctx, record["oid"], which)


def object_mana_value(state: Any, obj: Any) -> int:
    """An object's mana value as it is now -- the one reading `snapshot` shares.

    "…except it's a white Zombie Angel with **no mana cost**." An embalm token's
    def_id is the original card's, so without the override it would still
    report the printed cost's mana value.

    202.3e: a spell on the stack counts the X it was cast with, so "that
    spell's mana value" (Shark Typhoon, Plasm Capture) is 6 for a Fireball cast
    with X = 5. Everywhere else X is 0 and this is the printed number.
    """
    if (overrides := obj.live_copy_overrides) and overrides.get("no_mana_cost"):
        return 0
    card = state.card_of(obj)
    spell_x = next(
        (item.x for item in state.stack if item.kind == "spell" and item.oid == obj.oid),
        0,
    )
    return card.mana_value + spell_x * card.mana_cost.x_count


def _from_oid(ctx: EffectContext, oid: int | None, which: str) -> int:
    if oid is None:
        return 0
    obj = ctx.state.objects.get(oid)
    if obj is None:
        return 0
    if which == "mana_spent":
        return obj.mana_spent
    if which == "mana_value":
        return object_mana_value(ctx.state, obj)
    if obj.zone in (Zone.GRAVEYARD, Zone.EXILE, Zone.HAND, Zone.LIBRARY):
        # A card off the battlefield has its printed power and toughness, with
        # its own characteristic-defining ability applied (604.3): The
        # Mimeoplasm's "equal to the power of the other card" reads a */*
        # card in exile as its CDA's number, not the 0 printed beside the star.
        power, toughness, _ = card_in_exile_characteristics(ctx.state, obj)
        return power if which == "power" else toughness
    c = chars(ctx.state, oid)
    return c.power if which == "power" else c.toughness


def validate_mana_symbols(spec: Any, where: str, *, validate_objects: Any = None) -> None:
    """Shared by the effect-side and static-side value validators.

    Both languages accept ``mana_symbols`` -- Primalcrux reads it in a `set_pt`
    static and the ability-word cards read it as an amount -- and a leaf added to
    one and not the other loads in a card that then quietly reads 0. They differ
    only in which filter language checks ``objects``, so that is the parameter.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: must be an object")
    unknown = set(spec) - {"of", "objects"}
    if unknown:
        raise DslError(f"{where}: unsupported keys {sorted(unknown)}")
    of = spec.get("of")
    colours = ("W", "U", "B", "R", "G")
    if isinstance(of, list):
        # Devotion to two colours (700.5a, Athreos, Shroud-Veiled): a list of
        # distinct colours, each symbol counted once if it is any of them. A
        # list of one is the plain string, and a repeat is a misspelling of a
        # second colour.
        if (
            len(of) < 2
            or not all(isinstance(c, str) and c.upper() in colours for c in of)
            or len({c.upper() for c in of}) != len(of)
        ):
            raise DslError(
                f"{where}.of: a list must name two or more distinct colours "
                f"(W/U/B/R/G), got {of!r}"
            )
    elif not isinstance(of, str) or of.upper() not in colours:
        # Defaulted or misspelled it would count nothing and read 0, which on
        # Primalcrux is a 0/0 that dies to state-based actions on arrival.
        raise DslError(
            f"{where}.of: must name a colour (W/U/B/R/G) or a list of them, got {of!r}"
        )
    if not spec.get("objects"):
        # An empty selector is every permanent in the game, so chroma would
        # count an opponent's board as well as yours.
        raise DslError(f"{where}: needs 'objects' -- an empty selector is every permanent")
    if validate_objects is None:
        validate_objects = validate_selector
    validate_objects(spec["objects"], f"{where}.objects")


def _pt_counter_spelling(kind: str) -> str | None:
    """The canonical spelling of a near-P/T counter kind, or None if it is not one.

    Folds a typographic minus, spaces, a trailing "counter(s)" and a missing
    sign ("0/-1" is "+0/-1") onto the form `objects.PT_COUNTER_RE` reads.
    """
    text = kind.strip().lower().replace("\u2212", "-").replace("\u2013", "-")
    for suffix in (" counters", " counter"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    text = "".join(text.split())
    match = _NEAR_PT_COUNTER_RE.fullmatch(text)
    if match is None:
        return None
    psign, power, tsign, toughness = match.groups()
    return f"{psign or '+'}{power}/{tsign or '+'}{toughness}"


_NEAR_PT_COUNTER_RE = re.compile(r"([+-]?)(\d+)/([+-]?)(\d+)")


def validate_counter_kind(kind: Any, where: str) -> None:
    """Refuse a counter kind that *nearly* names one the engine acts on (122.1c).

    A counter kind is a free string on purpose -- charge, quest, slumber, lore,
    age -- so there is no vocabulary to check it against, with two exceptions.
    A **shield** counter is spent to replace damage and destruction, and a
    **keyword** counter grants its keyword (`enums.KEYWORD_COUNTERS`, read by
    the characteristics pipeline), and the match is exact: `"vigilance"` makes a
    vigilant creature and `"Vigilance"`, `"vigilance counter"` and
    `"first strike"` each make a tally nobody consults, on a card that loads
    clean and reads as printed.

    That is the one failure mode this whole validation pass exists to refuse,
    and unusually it is detectable, because the near miss normalises onto a
    kind the engine implements. A kind that normalises onto nothing is left
    alone -- it is somebody's charge counter, and guessing at typos in an open
    vocabulary would refuse cards that are correct.

    Here rather than in the loader, where it was written, because
    ``counters_on`` names a kind in **both** value languages and the near-miss
    rule has to be the same one in each: a kind spelled ``"vigilance counter"``
    is an inert tally whether the reader is an effect or a static's magnitude.
    """
    if not isinstance(kind, str) or not kind:
        raise DslError(f"{where}: a counter kind must be a non-empty string, got {kind!r}")
    pt_spelling = _pt_counter_spelling(kind)
    if pt_spelling is not None and pt_spelling != kind:
        # A P/T counter (613.4c) is read off its exact spelling by
        # `objects.pt_counter`: "-0/-1 counter", "0/-1" or a typographic minus
        # would be a tally on a Wall of Roots that never shrinks.
        raise DslError(
            f"{where}: write a P/T counter as {pt_spelling!r}, not {kind!r}. A counter "
            f"of the form +X/+Y or -X/-Y changes power and toughness (613.4c) and the "
            f"lookup is exact, with both signs written"
        )
    normalised = kind.strip().lower().replace("-", " ").replace("_", " ")
    for suffix in (" counters", " counter"):
        if normalised.endswith(suffix):
            normalised = normalised[: -len(suffix)]
    normalised = "_".join(normalised.split())
    if normalised != kind and normalised == SHIELD:
        # The same failure with a different consumer. A shield counter is not a
        # keyword -- it grants nothing and is *spent*, by the replacements in
        # `zones.destroy` and `primitives.damage_permanent`, and those read the
        # kind exactly. `"Shield"` on Diamond City would place a counter, show a
        # counter and be moved by `move_counters` like a counter, and the land
        # would still die to the removal it is printed to survive.
        raise DslError(
            f"{where}: write the shield counter as {SHIELD!r}, not {kind!r}. A shield "
            f"counter replaces damage and destruction (122.1c) and the lookup is exact, "
            f"so {kind!r} would be an inert tally on a permanent that never spends it"
        )
    if normalised != kind and normalised == STUN:
        # A stun counter is spent by `primitives.untap_or_stun` (122.1d), which
        # reads the kind exactly; `"Stun"` would leave the creature untapping.
        raise DslError(
            f"{where}: write the stun counter as {STUN!r}, not {kind!r}. A stun "
            f"counter replaces untapping (122.1d) and the lookup is exact"
        )
    if normalised != kind and normalised == FINALITY:
        # Read by `zones.move_object` (122.1g), which compares the kind exactly;
        # `"Finality"` would leave the returned permanent free to die and be
        # returned again, which is the loop the counter exists to close.
        raise DslError(
            f"{where}: write the finality counter as {FINALITY!r}, not {kind!r}. A "
            f"finality counter exiles a permanent that would go to a graveyard "
            f"(122.1g) and the lookup is exact"
        )
    if normalised != kind and normalised in KEYWORD_COUNTERS:
        raise DslError(
            f"{where}: write a keyword counter as the exact keyword name -- "
            f"{normalised!r}, not {kind!r}. A keyword counter grants its keyword "
            f"(122.1c) and the lookup is exact, so {kind!r} would be an inert tally"
        )


def validate_counters_on(
    spec: Any, where: str, *, validate_objects: Any = None, bound_kind: bool = False
) -> None:
    """Shared by the effect-side and static-side value validators.

    Both languages accept ``counters_on`` -- "double the number of +1/+1
    counters on this creature" is an amount, and "+1/+1 for each charge counter
    on this artifact" is a static's magnitude -- and they differ only in which
    filter language checks ``objects``, so that is the parameter. Same shape and
    same reason as :func:`validate_mana_symbols`.

    Three refusals, and each of them is a card that would otherwise load clean
    and read a plausible wrong number:

    ``counter`` is **required**. It defaults to ``+1/+1`` in the evaluator, so a
    Door of Destinies that forgot to say ``charge`` would be an anthem sized by
    a counter kind the artifact never receives -- permanently +0/+0.

    ``objects`` is **required**, for the reason chroma and domain require it: an
    empty selector is not "this permanent", it is every permanent the filter
    language defaults to. On the static side that is everything its controller
    has, so the anthem would silently sum charge counters across the board.

    The kind itself goes through :func:`validate_counter_kind`, so a keyword
    near-miss is refused here exactly as it is on ``add_counters``. The one
    word that is not a kind is ``"any"``: every kind summed (122.1), Ferrafor's
    "the number of counters among creatures target player controls".
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: must be an object")
    unknown = set(spec) - {"counter", "objects"}
    if unknown:
        raise DslError(f"{where}: unsupported keys {sorted(unknown)}")
    if "counter" not in spec:
        raise DslError(
            f"{where}: needs 'counter' -- the kind being counted, which defaults "
            f"to '{PLUS_ONE}' in the evaluator and so would read 0 for ever on a "
            f"permanent that carries some other kind"
        )
    counter = spec["counter"]
    if isinstance(counter, Mapping):
        # ``{"binding": …}``, a kind `choose_counter_kind` bound. Only an
        # effect's value reads bindings (``bound_kind``); a static binds
        # nothing, so there it would count nothing for ever.
        if not bound_kind or set(counter) != {"binding"} or not (
            isinstance(counter["binding"], str) and counter["binding"]
        ):
            raise DslError(
                f"{where}.counter: a counter kind, 'any', or (in an effect) "
                f"{{'binding': …}} naming a kind choose_counter_kind bound; got {counter!r}"
            )
    elif counter != ANY_COUNTER_KIND:
        validate_counter_kind(counter, f"{where}.counter")
    if not spec.get("objects"):
        raise DslError(
            f"{where}: needs 'objects' -- an empty selector is not "
            f'{{"self_only": true}}, it is every permanent the filter defaults to'
        )
    if validate_objects is None:
        validate_objects = validate_selector
    validate_objects(spec["objects"], f"{where}.objects")


def validate_damage_dealt_to_this_turn(spec: Any, where: str) -> None:
    """Load-time check of ``{"damage_dealt_to_this_turn": {...}}``.

    ``to`` is required and is one object reference (`validate_object_ref`):
    the damage is to one permanent, and no default could say which. ``by`` is
    a player spec naming whose sources count -- ``{"binding": "each_player"}``
    inside `for_each_player` for "by sources **they** controlled"; omitted,
    every source counts, a sourceless one included.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: must be an object with 'to' (and optionally 'by')")
    unknown = set(spec) - {"to", "by"}
    if unknown:
        raise DslError(
            f"{where}: unsupported keys {sorted(unknown)} (only 'to', the permanent, "
            f"and 'by', whose sources, are remembered about damage)"
        )
    if "to" not in spec:
        raise DslError(
            f"{where}: needs 'to' -- the permanent damaged, e.g. {{'self': true}}"
        )
    validate_object_ref(spec["to"], f"{where}.to")
    if "by" in spec:
        who = spec["by"]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.by: needs a player spec, e.g. {{'binding': 'each_player'}} "
                f"(whose sources dealt it), got {who!r}"
            )


def validate_energy_spent_this_turn(who: Any, where: str) -> None:
    """Load-time check of ``{"energy_spent_this_turn": <player spec>}``.

    One validator for both readers -- the value leaf and a card-level
    ``cost_reduction``'s head of the same name -- so "whose energy" means the
    same thing in a condition and in a price.
    """
    if not isinstance(who, Mapping) and (
        not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
    ):
        raise DslError(
            f"{where}: needs a player spec, e.g. 'you' (who paid or lost the "
            f"energy), got {who!r}"
        )


def validate_counters_put_this_turn(spec: Any, where: str) -> None:
    """Load-time check of ``{"counters_put_this_turn": {...}}``.

    ``player`` is required: "you put" names the putter, and a default would
    silently be somebody. ``types`` is a list of card types the recipient had
    as the counter arrived, all of them; omitted, any permanent. ``counter`` is
    one kind, through the `add_counters` near-miss check, or ``"any"`` (the
    default) for every kind. ``on`` is one object reference
    (`validate_object_ref`) naming the recipient; omitted, any permanent.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: must be an object with a 'player'")
    unknown = set(spec) - {"player", "types", "counter", "on"}
    if unknown:
        raise DslError(
            f"{where}: unsupported keys {sorted(unknown)} (only 'player', 'types', "
            f"'counter' and 'on' are remembered about a placement)"
        )
    if "on" in spec:
        validate_object_ref(spec["on"], f"{where}.on")
    if "player" not in spec:
        raise DslError(f"{where}: needs 'player' -- who put the counters, e.g. 'you'")
    who = spec["player"]
    if not isinstance(who, Mapping) and (not isinstance(who, str) or who not in PLAYER_SPEC_NAMES):
        raise DslError(f"{where}.player: needs a player spec, e.g. 'you', got {who!r}")
    types = spec.get("types")
    if types is not None and (
        not isinstance(types, list)
        or not types
        or not all(isinstance(t, str) and t in KNOWN_TYPES for t in types)
    ):
        raise DslError(
            f"{where}.types: a non-empty list of card types such as "
            f'["Creature"], got {types!r}'
        )
    kind = spec.get("counter", ANY_COUNTER_KIND)
    if kind != ANY_COUNTER_KIND:
        validate_counter_kind(kind, f"{where}.counter")


#: The keys of `player_count`'s comparing form, beside `validate_per_player_count`'s.
PLAYER_COUNT_WHERE_KEYS = frozenset({"cmp", "than"})


def validate_player_count_where(spec: Mapping[str, Any], where: str) -> None:
    """``{"player_count": {"player", "objects", "cmp", "than"}}``.

    The per-player half is `validate_per_player_count` -- the same spec list,
    the same refusal of an injected ``controller`` -- and both comparison keys
    are required: without ``cmp`` there is no test, and a ``than`` defaulted to
    0 would turn "more creatures than you" into "any creatures".
    """
    validate_per_player_count(
        {k: v for k, v in spec.items() if k not in PLAYER_COUNT_WHERE_KEYS}, where
    )
    op = spec.get("cmp")
    if not isinstance(op, str) or op not in _COMPARISONS:
        raise DslError(f"{where}.cmp: must be one of {sorted(_COMPARISONS)}, got {op!r}")
    if "than" not in spec:
        raise DslError(
            f"{where}: needs 'than' -- what each player's count is compared with"
        )
    validate_value(spec["than"], f"{where}.than")


def validate_per_player_count(spec: Any, where: str, *, validate_objects: Any = None) -> None:
    """Shared by the effect-side and static-side value validators.

    Both languages take the pair -- Knight of the White Orchid asks in a
    trigger's intervening-``if`` and Verge Rangers in a static's ``condition`` --
    and a leaf validated in one and not the other loads in a card that then
    quietly reads 0. Same shape and same reason as
    :func:`validate_mana_symbols`, so they differ only in which filter language
    checks ``objects``.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: must be an object")
    unknown = set(spec) - {"player", "objects"}
    if unknown:
        raise DslError(f"{where}: unsupported keys {sorted(unknown)}")
    who = spec.get("player")
    if not isinstance(who, str) or who not in PER_PLAYER_COUNT_SPECS:
        # Not defaulted. The whole point of the leaf is *which* players are
        # measured separately, and "each_opponent" and "each_player" are
        # different cards -- Knight of the White Orchid looks across the table
        # and a symmetric card includes you. A default would read identically in
        # the card file either way.
        raise DslError(
            f"{where}.player: must name one of {sorted(PER_PLAYER_COUNT_SPECS)}, got {who!r}"
        )
    objects = spec.get("objects")
    if not objects:
        # An empty selector is every permanent that player has, which is a
        # plausible-looking number and never the one printed: "more lands than
        # you" is about lands.
        raise DslError(f"{where}: needs 'objects' -- what is being counted")
    overridden = {"controller", "player"} & set(objects)
    if overridden:
        # The evaluator scopes the pool to one player itself, so a clause written
        # here would be overwritten -- and `controller: "opponent"` is precisely
        # the summing filter this leaf exists to replace, so a card carrying it
        # would look like it had asked for the pooled total and get something
        # else.
        raise DslError(
            f"{where}.objects: {sorted(overridden)} is injected per player; "
            f"say who in {where}.player instead"
        )
    if validate_objects is None:
        validate_objects = validate_selector
    validate_objects(objects, f"{where}.objects")


#: What ``{"permanents_entered_this_turn": {...}}`` may filter on. Every clause
#: is one the snapshot can honestly answer -- `EnteredPermanent` carries exactly
#: these characteristics, taken as the permanent arrived, and whether it was a
#: token.
ENTERED_FILTER_KEYS = frozenset(
    {"controller", "types", "not_types", "subtypes", "colors", "is_token", "exclude_self"}
)


def validate_rolled(spec: Any, where: str) -> None:
    """Load-time check of ``{"rolled": …}``.

    Three refusals, and each of them is a card that would otherwise load, play,
    and be a different card:

    - **No ``binding``.** The leaf would read the empty name, find nothing and
      answer 0 for ever -- "create a Treasure for each even result" makes none.
    - **A misspelled predicate.** Unknown keys fall through to the bare count of
      dice, so ``{"even": true}`` would read the number of *dice* as the number
      of even results and hand out a Treasure per die.
    - **Both predicates at once.** ``total`` and then ``face`` win in the
      evaluator, so the later half would be silently dropped.
    - **``total`` written false.** It is the one predicate that is a bare
      switch rather than a value to match, so ``{"total": false}`` is the
      spelling that reads as "count the dice" while looking like it asks for
      the sum -- on one die those differ by the whole of the card.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: must be an object naming the roll's binding")
    unknown = set(spec) - {"binding", *ROLL_PREDICATES}
    if unknown:
        raise DslError(
            f"{where}: unsupported keys {sorted(unknown)} "
            f"(a roll is read with 'binding' plus at most one of "
            f"{list(ROLL_PREDICATES)})"
        )
    if not (isinstance(spec.get("binding"), str) and spec["binding"]):
        raise DslError(
            f"{where}: needs 'binding' naming the roll_dice 'as' it reads; "
            f"without one it reads 0 however the dice fell"
        )
    present = [key for key in ROLL_PREDICATES if key in spec]
    if len(present) > 1:
        raise DslError(
            f"{where}: {present} are two predicates over one roll and only the "
            f"first is read -- use two separate {{'rolled': …}} values"
        )
    if "parity" in spec and str(spec["parity"]) not in ROLL_PARITIES:
        raise DslError(
            f"{where}.parity: must be one of {list(ROLL_PARITIES)}, got {spec['parity']!r}"
        )
    if "total" in spec and spec["total"] is not True:
        raise DslError(
            f"{where}.total: is a switch and must be true -- a false one reads "
            f"as the number of dice, which on one die is 1 rather than its face"
        )
    if "face" in spec:
        validate_value(spec["face"], f"{where}.face")


def validate_entered_filter(spec: Any, where: str, *, allow_binding: bool = False) -> None:
    """Load-time check of the enters-this-turn filter.

    Stricter than the selector language it is spelled after, in one place:
    ``controller`` is **required**. An omitted clause in a selector narrows
    nothing and the pool is usually still the printed one, but here the omission
    silently counts *the opponents' arrivals too* -- and every printed sentence
    of this shape says whose battlefield it means ("under your control"). A card
    that dropped the word would fire off the opponent's Human, which is a
    strictly better card and a plausible-looking one. ``"all"`` is how a future
    card says it really does mean anybody's.

    With ``allow_binding`` -- the effect side only -- ``controller`` may also be
    ``{"binding": <name>}``, the player a ``for_each_player`` loop is visiting.
    Smuggler's Share: "a Treasure token for each opponent who had two or more
    lands enter the battlefield under their control this turn" asks each
    opponent's own count, which ``each_opponent`` cannot: it sums them, so two
    opponents with one land each would read as one who had two. A static has no
    loop to bind a player, so there the binding would read nobody and 0 for
    ever; it stays refused.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: must be an object -- the filter on what entered")
    unknown = set(spec) - ENTERED_FILTER_KEYS
    if unknown:
        raise DslError(f"{where}: unsupported keys {sorted(unknown)}")

    who = spec.get("controller")
    if allow_binding and isinstance(who, Mapping):
        if set(who) != {"binding"} or not (isinstance(who["binding"], str) and who["binding"]):
            raise DslError(
                f"{where}.controller: a mapping here is {{'binding': <name>}}, the "
                f"player a for_each_player loop is visiting, got {who!r}"
            )
    elif not isinstance(who, str) or who not in PLAYER_SPEC_NAMES:
        raise DslError(
            f"{where}.controller: must name one of {sorted(PLAYER_SPEC_NAMES)} "
            f"-- 'under whose control' is part of the printed sentence, got {who!r}"
        )
    for key in ("types", "not_types", "subtypes", "colors"):
        if key not in spec:
            continue
        names = spec[key]
        if not isinstance(names, (list, tuple)) or not names:
            # An empty list is not "no filter" written out: it reads as a clause
            # the author meant to fill in, and filtering on nothing counts every
            # land drop.
            raise DslError(f"{where}.{key}: takes a non-empty list of names, got {names!r}")
        if not all(isinstance(n, str) and n for n in names):
            raise DslError(f"{where}.{key}: every entry must be a name, got {names!r}")
    if "exclude_self" in spec and not isinstance(spec["exclude_self"], bool):
        # Truthiness would make `"false"` -- a non-empty string -- exclude the
        # source, quietly turning "a Human entered" into "another Human did".
        raise DslError(f"{where}.exclude_self: must be true or false")
    if "is_token" in spec and not isinstance(spec["is_token"], bool):
        # The same trap one key over: `"false"` is truthy, and Gyome's
        # "nontoken creatures" would count only the tokens.
        raise DslError(f"{where}.is_token: must be true or false")


def validate_half(spec: Any, where: str) -> None:
    """``{"half": {"of": <value>, "round": "up" | "down"}}``.

    The direction is required, not defaulted: 107.1a makes the card say which
    way to round, and a default would quietly pick one for the card that printed
    the other -- on Peer into the Abyss a 7-card library draws 4, not 3.
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: half takes an object with 'of' and 'round'")
    if unknown := set(spec) - {"of", "round"}:
        raise DslError(f"{where}: unsupported keys {sorted(unknown)} (half takes 'of' and 'round')")
    if "of" not in spec:
        raise DslError(f"{where}.of: half of what -- a value expression is required")
    if spec.get("round") not in HALF_ROUNDING:
        raise DslError(
            f"{where}.round: must be one of {list(HALF_ROUNDING)} -- the card says which "
            f"way to round (107.1a), got {spec.get('round')!r}"
        )
    validate_value(spec["of"], f"{where}.of")


def validate_fraction(spec: Any, where: str) -> None:
    """``{"fraction": {"of": <value>, "divisor": <int>, "round": "up" | "down"}}``.

    "A third of their life, rounded up" is ``divisor`` 3. The divisor is a
    literal integer of at least 3: no card divides by a computed number, and 2
    is `half`, so a fraction of 2 is refused rather than giving the one quotient
    two spellings. The direction is required for `half`'s reason (107.1a).
    """
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: fraction takes an object with 'of', 'divisor' and 'round'")
    if unknown := set(spec) - {"of", "divisor", "round"}:
        raise DslError(
            f"{where}: unsupported keys {sorted(unknown)} (fraction takes 'of', 'divisor' and 'round')"
        )
    if "of" not in spec:
        raise DslError(f"{where}.of: a fraction of what -- a value expression is required")
    divisor = spec.get("divisor")
    if divisor == 2 and not isinstance(divisor, bool):
        raise DslError(f"{where}.divisor: a divisor of 2 is `half` -- write {{\"half\": {{...}}}}")
    if not isinstance(divisor, int) or isinstance(divisor, bool) or divisor < 3:
        raise DslError(f"{where}.divisor: must be a literal integer of at least 3, got {divisor!r}")
    if spec.get("round") not in HALF_ROUNDING:
        raise DslError(
            f"{where}.round: must be one of {list(HALF_ROUNDING)} -- the card says which "
            f"way to round (107.1a), got {spec.get('round')!r}"
        )
    validate_value(spec["of"], f"{where}.of")


#: The player specs that can name more than one seat. A starting life total is
#: one player's (103.4), so ``starting_life_of`` refuses these: summed over the
#: table it is 160 at a pod and 80 in a duel, which no printed sentence means.
#: The same four words `loader.vocabulary.PLURAL_PLAYER_SPEC_NAMES` lists; the
#: engine cannot import the loader, so the set is spelled here as well.
PLURAL_PLAYER_SPECS = frozenset({"opponent", "each_opponent", "each_player", "all"})


def validate_starting_life_of(who: Any, where: str) -> None:
    """``starting_life_of`` names exactly one seat, never a set of them."""
    if isinstance(who, str) and who in PLURAL_PLAYER_SPECS:
        raise DslError(
            f"{where}: {who!r} can name several players, and a starting life total "
            f"is one player's (rule 103.4) -- name one seat ('you', a target, a binding)"
        )
    if who is None or isinstance(who, bool):
        raise DslError(f"{where}: needs a player spec, e.g. 'you'")


#: What `targets_of_spell` may name: the kinds of thing a spell's target is.
TARGETS_OF_SPELL_KINDS = frozenset({"permanent", "player"})


def _targets_of_spell(ctx: EffectContext, kinds: Any) -> int:
    """How many of the triggering spell's targets are, now, of these kinds.

    The spell is the one the trigger's ``sid`` binding names, looked up on the
    stack as this is asked: gone from the stack, it has no targets and this is
    0. Each `TargetRef` is one target instance, so a player chosen for two
    "target" words counts twice (115.3). ``"permanent"`` is an object target on
    the battlefield -- a creature bounced in response is no longer a permanent
    the spell targets -- and ``"player"`` a player target still in the game.
    """
    sid = ctx.bindings.get("sid")
    item = ctx.state.stack_item(sid) if isinstance(sid, int) else None
    if item is None or not item.is_spell:
        return 0
    wanted = set(kinds)
    total = 0
    for ref in item.targets:
        if ref.kind == "player":
            total += "player" in wanted and ctx.state.is_alive(ref.id)
        elif ref.kind == "object":
            total += "permanent" in wanted and ref.id in ctx.state.battlefield
    return int(total)


#: What `keywords_had` may name: a keyword the engine implements.
_KEYWORD_WORDS = frozenset(k.value for k in Keyword)


def validate_auras_had(spec: Any, where: str) -> None:
    """``auras_had`` is ``true`` or ``{"controller": ...}``, as `enchanted_by` is.

    Held to `enchanted_by`'s own words, so the two cannot accept different
    spellings of "an Aura you control": a word (``"you"`` would read as
    anybody's Aura), an empty filter and a key the snapshot does not record are
    refused, and so is ``false`` -- "the Auras it did not wear" counts nothing.
    """
    if spec is True:
        return
    if spec is False:
        raise DslError(f"{where}: false counts nothing; true or a filter on the Auras")
    if not isinstance(spec, Mapping) or not spec:
        raise DslError(
            f"{where}: true, or a filter on the Auras such as "
            f'{{"controller": "you"}}, got {spec!r}'
        )
    unknown = set(spec) - ENCHANTED_BY_KEYS
    if unknown:
        raise DslError(
            f"{where}: {sorted(unknown)} are not recorded of the Auras; "
            f"only {sorted(ENCHANTED_BY_KEYS)}"
        )
    if spec["controller"] not in ENCHANTED_BY_CONTROLLERS:
        raise DslError(
            f"{where}.controller: one of {list(ENCHANTED_BY_CONTROLLERS)}, "
            f"got {spec['controller']!r}"
        )


#: The value keys that read one characteristic of an object, and the forms
#: `_characteristic` reads their reference in.
CHARACTERISTIC_OF_KEYS = ("power_of", "toughness_of", "mana_value_of", "mana_spent_of")
CHARACTERISTIC_REF_KEYS = frozenset({"var", "target", "binding", "self", "objects"})


def validate_characteristic_ref(ref: Any, where: str) -> None:
    """``power_of`` and its siblings name an object `_characteristic` can read.

    A snapshot (``var``), a target, a binding, the source (``self``), a
    selector (``objects``) or a bare oid. Anything else -- ``"self"`` as a bare
    string is the tempting one -- loads, and then raises on the first
    resolution, which is a broken game rather than a failed load.
    """
    if isinstance(ref, int) and not isinstance(ref, bool):
        return
    if isinstance(ref, Mapping) and len(ref) == 1 and next(iter(ref)) in CHARACTERISTIC_REF_KEYS:
        if "objects" in ref:
            validate_selector(ref["objects"], f"{where}.objects")
        return
    raise DslError(
        f"{where}: needs one object reference -- one of "
        f"{sorted(CHARACTERISTIC_REF_KEYS)} -- got {ref!r}"
    )


def validate_mana_spent_from(filt: Any, where: str) -> None:
    """The filter is a remembered mana source's, so `paid_by`'s closed keys.

    An empty filter would count every unit of mana a permanent made, which is
    not "from a Desert" and is printed nowhere; `mana_spent_of` is the total.
    """
    if not isinstance(filt, Mapping) or not filt:
        raise DslError(
            f"{where}: a non-empty filter over what the mana's source was, e.g. "
            f'{{"subtypes": ["Desert"]}}; for all mana spent use mana_spent_of'
        )
    unknown = set(filt) - PAID_BY_SELECTOR_KEYS
    if unknown:
        raise DslError(
            f"{where}: {sorted(unknown)} cannot be asked of a remembered mana "
            f"source -- it may have left the battlefield to make the mana. Use "
            f"only {sorted(PAID_BY_SELECTOR_KEYS)}"
        )
    controller = filt.get("controller")
    if controller is not None and controller not in ("you", "opponent", "any"):
        raise DslError(
            f"{where}.controller: only 'you', 'opponent' and 'any' can be asked "
            f"of the one player the snapshot records, got {controller!r}"
        )


def validate_value(expr: Any, where: str) -> None:
    """Load-time check that a value expression uses only known forms."""
    if expr is None or isinstance(expr, (int, bool)):
        return
    if isinstance(expr, str):
        if expr != "x":
            raise DslError(f"{where}: unparsable value {expr!r}")
        return
    if not isinstance(expr, Mapping):
        raise DslError(f"{where}: value must be an int or object, got {type(expr).__name__}")
    unknown = set(expr) - VALUE_KEYS
    if unknown:
        raise DslError(f"{where}: unknown value keys {sorted(unknown)}")
    for key in ("sum", "minus", "times", "max", "min"):
        if key in expr:
            if not isinstance(expr[key], list):
                raise DslError(f"{where}: {key} takes a list")
            for i, sub in enumerate(expr[key]):
                validate_value(sub, f"{where}.{key}[{i}]")
    if "half" in expr:
        validate_half(expr["half"], f"{where}.half")
    if "descended_this_turn" in expr:
        who = expr["descended_this_turn"]
        if not (isinstance(who, Mapping) or (isinstance(who, str) and who in PLAYER_SPEC_NAMES)):
            raise DslError(
                f"{where}.descended_this_turn: takes a player spec (\"you\" for "
                f"\"you descended\"), got {who!r}"
            )
    if "fraction" in expr:
        validate_fraction(expr["fraction"], f"{where}.fraction")
    if "mana_spent_from" in expr:
        validate_mana_spent_from(expr["mana_spent_from"], f"{where}.mana_spent_from")
    if "mana_spent_of_color" in expr and not (
        isinstance(expr["mana_spent_of_color"], str) and expr["mana_spent_of_color"] in COLOR_INDEX
    ):
        raise DslError(
            f"{where}.mana_spent_of_color: one colour letter of {sorted(COLOR_INDEX)}, "
            f"got {expr['mana_spent_of_color']!r}; colorless is not a colour, and "
            f"the total of every colour is mana_spent_of"
        )
    for key in CHARACTERISTIC_OF_KEYS:
        if key in expr:
            validate_characteristic_ref(expr[key], f"{where}.{key}")
    if "starting_life_of" in expr:
        validate_starting_life_of(expr["starting_life_of"], f"{where}.starting_life_of")
    if "count" in expr:
        validate_selector(expr["count"], f"{where}.count")
    if "rolled" in expr:
        validate_rolled(expr["rolled"], f"{where}.rolled")
    if "mana_symbols" in expr:
        validate_mana_symbols(expr["mana_symbols"], f"{where}.mana_symbols")
    if "counters_on" in expr:
        validate_counters_on(expr["counters_on"], f"{where}.counters_on", bound_kind=True)
    if "auras_had" in expr:
        validate_auras_had(expr["auras_had"], f"{where}.auras_had")
    if "targets_of_spell" in expr:
        kinds = expr["targets_of_spell"]
        if (
            not isinstance(kinds, (list, tuple))
            or not kinds
            or not all(isinstance(k, str) and k in TARGETS_OF_SPELL_KINDS for k in kinds)
        ):
            raise DslError(
                f"{where}.targets_of_spell: a non-empty list of "
                f"{sorted(TARGETS_OF_SPELL_KINDS)}, got {kinds!r}"
            )
    if "keywords_had" in expr:
        word = expr["keywords_had"]
        if not isinstance(word, str) or word not in _KEYWORD_WORDS:
            raise DslError(
                f"{where}.keywords_had: one implemented keyword, e.g. 'flying', got {word!r}"
            )
    if "times_tapped_this_turn" in expr:
        validate_object_ref(expr["times_tapped_this_turn"], f"{where}.times_tapped_this_turn")
    if "damage_dealt_to_this_turn" in expr:
        validate_damage_dealt_to_this_turn(
            expr["damage_dealt_to_this_turn"], f"{where}.damage_dealt_to_this_turn"
        )
    if "command_zone_casts_of" in expr:
        validate_object_ref(expr["command_zone_casts_of"], f"{where}.command_zone_casts_of")
    if "attack_power_this_combat" in expr:
        who = expr["attack_power_this_combat"]
        if not isinstance(who, str) or who not in PLAYER_SPEC_NAMES:
            raise DslError(
                f"{where}.attack_power_this_combat: needs a player spec, e.g. 'you' "
                f"(whose attackers' declared power), got {who!r}"
            )
    if "opponents_attacked_this_combat" in expr:
        who = expr["opponents_attacked_this_combat"]
        if not isinstance(who, str) or who not in PLAYER_SPEC_NAMES:
            raise DslError(
                f"{where}.opponents_attacked_this_combat: needs a player spec, e.g. 'you' "
                f"(whose attacks this combat), got {who!r}"
            )
    if "opponents_attacked_this_turn" in expr:
        who = expr["opponents_attacked_this_turn"]
        if not isinstance(who, str) or who not in PLAYER_SPEC_NAMES:
            raise DslError(
                f"{where}.opponents_attacked_this_turn: needs a player spec, e.g. 'you' "
                f"(whose attacks this turn), got {who!r}"
            )
    for key in ("max_poison_of", "total_poison_of"):
        if key not in expr:
            continue
        who = expr[key]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.{key}: needs a player spec, e.g. 'each_opponent' "
                f"(whose poison counters), got {who!r}"
            )
    if "players_with_poison" in expr:
        validate_players_with_poison(
            expr["players_with_poison"], f"{where}.players_with_poison", PLAYER_SPEC_NAMES
        )
    if "commander_casts_this_game" in expr:
        who = expr["commander_casts_this_game"]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.commander_casts_this_game: needs a player spec, e.g. 'you' "
                f"(whose commanders' casts from the command zone), got {who!r}"
            )
    if "greatest_commander_mana_value" in expr:
        who = expr["greatest_commander_mana_value"]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.greatest_commander_mana_value: needs a player spec, e.g. "
                f"'you' (whose commanders), got {who!r}"
            )
    for key in ("modified_creatures_died_this_turn", "nontoken_creatures_died_this_turn"):
        if key not in expr:
            continue
        who = expr[key]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.{key}: needs a player spec, "
                f"e.g. 'you' (under whose control they died), got {who!r}"
            )
    if "creatures_dealt_combat_damage_to_player_this_turn" in expr:
        who = expr["creatures_dealt_combat_damage_to_player_this_turn"]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.creatures_dealt_combat_damage_to_player_this_turn: needs a "
                f"player spec, e.g. 'you' (who controlled the creatures as they dealt "
                f"the damage), got {who!r}"
            )
    if "counters_put_this_turn" in expr:
        validate_counters_put_this_turn(
            expr["counters_put_this_turn"], f"{where}.counters_put_this_turn"
        )
    if "cards_discarded_this_turn" in expr:
        who = expr["cards_discarded_this_turn"]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.cards_discarded_this_turn: needs a player spec, e.g. 'you' "
                f"(who discarded), got {who!r}"
            )
    if "energy_spent_this_turn" in expr:
        validate_energy_spent_this_turn(
            expr["energy_spent_this_turn"], f"{where}.energy_spent_this_turn"
        )
    if "player_count" in expr and isinstance(expr["player_count"], Mapping) and (
        "objects" in expr["player_count"]
    ):
        validate_player_count_where(expr["player_count"], f"{where}.player_count")
    elif "player_count" in expr:
        who = expr["player_count"]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.player_count: needs a player spec, e.g. 'each_opponent' "
                f"(how many opponents you have), got {who!r}"
            )
    if "unspent_mana_count" in expr:
        who = expr["unspent_mana_count"]
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.unspent_mana_count: needs a player spec, e.g. 'you' "
                f"(whose mana pool), got {who!r}"
            )
    # `true` only. Gravestorm counts every player's permanents, and a player
    # spec here would read as a filter the count does not apply -- "you" would
    # still count an opponent's dead creature.
    if (
        "permanents_to_graveyard_this_turn" in expr
        and expr["permanents_to_graveyard_this_turn"] is not True
    ):
        raise DslError(
            f"{where}.permanents_to_graveyard_this_turn: takes `true` -- the count "
            f"is every permanent put into any graveyard from the battlefield, "
            f"got {expr['permanents_to_graveyard_this_turn']!r}"
        )
    if "permanents_entered_this_turn" in expr:
        validate_entered_filter(
            expr["permanents_entered_this_turn"],
            f"{where}.permanents_entered_this_turn",
            allow_binding=True,
        )
    departed = expr.get("cards_from_graveyard_this_turn")
    if isinstance(departed, Mapping) and "filter" in departed:
        # The typed form, refused for spells_cast_this_turn's reason: a
        # misspelled type would match nothing and switch Syrix off for good.
        if unknown := set(departed) - {"player", "filter"}:
            raise DslError(
                f"{where}.cards_from_graveyard_this_turn: unknown keys "
                f"{sorted(unknown)} (a player spec, or 'player' and 'filter')"
            )
        who = departed.get("player", "you")
        if not isinstance(who, Mapping) and (
            not isinstance(who, str) or who not in PLAYER_SPEC_NAMES
        ):
            raise DslError(
                f"{where}.cards_from_graveyard_this_turn.player: needs a player "
                f"spec, e.g. 'you' (whose graveyard), got {who!r}"
            )
        filt = departed["filter"]
        if not isinstance(filt, Mapping) or not filt:
            raise DslError(
                f"{where}.cards_from_graveyard_this_turn.filter: a non-empty "
                f'filter over the printed card, e.g. {{"types": ["Creature"]}}; '
                f"for every card use the bare player spec"
            )
        # The printed-face keys a remembered card can answer -- the set the
        # `nth` ordinals hold their filters to, less `paid_by`, which asks how
        # a spell was paid for. Imported here because `triggers` imports this
        # package.
        from ..triggers import ORDINAL_FILTER_KEYS

        allowed = ORDINAL_FILTER_KEYS - {"paid_by"}
        if unprinted := set(filt) - allowed:
            raise DslError(
                f"{where}.cards_from_graveyard_this_turn.filter: {sorted(unprinted)} "
                f"cannot be asked of a card that has left the graveyard -- only its "
                f"printed face is kept. Use only {sorted(allowed)}"
            )
        validate_selector(filt, f"{where}.cards_from_graveyard_this_turn.filter")
    spells = expr.get("spells_cast_this_turn")
    if isinstance(spells, Mapping) and "filter" in spells:
        # The typed form. Validated as a selector so a misspelled type is a load
        # error: unmatched, it would count zero for ever and turn the condition
        # permanently off -- the quiet direction, but still a card that does not
        # do what it says.
        if unknown := set(spells) - {"player", "filter"}:
            raise DslError(
                f"{where}.spells_cast_this_turn: unknown keys {sorted(unknown)} "
                f"(a player spec, or 'player' and 'filter')"
            )
        validate_selector(spells["filter"], f"{where}.spells_cast_this_turn.filter")
    for key in PER_PLAYER_COUNT_KEYS & set(expr):
        validate_per_player_count(expr[key], f"{where}.{key}")
    if "distinct" in expr:
        spec = expr["distinct"]
        if not isinstance(spec, Mapping):
            raise DslError(f"{where}.distinct: must be an object")
        unknown = set(spec) - {"of", "objects", "spells_cast_this_turn"}
        if unknown:
            raise DslError(f"{where}.distinct: unsupported keys {sorted(unknown)}")
        of = spec.get("of")
        if of not in DISTINCT_OF:
            # Defaulted or misspelled it would count powers when the card meant
            # land types, which is a plausible-looking number on every board.
            raise DslError(f"{where}.distinct: 'of' must be one of {list(DISTINCT_OF)}, got {of!r}")
        if "spells_cast_this_turn" in spec:
            # A player spec whose casts this turn join the pool. Colors only:
            # it is the one printed sentence that unions a board with the
            # turn's casts, and on any other `of` it would be read as nothing.
            if of != "color":
                raise DslError(
                    f"{where}.distinct: 'spells_cast_this_turn' joins the turn's "
                    f"casts to a count of colors only, got of {of!r}"
                )
            if not spec["spells_cast_this_turn"]:
                raise DslError(
                    f"{where}.distinct.spells_cast_this_turn: needs a player spec, "
                    f"e.g. 'you'"
                )
        if not spec.get("objects"):
            # An empty selector is the whole battlefield, so domain would count
            # an opponent's basics and coven would count their creatures.
            raise DslError(
                f"{where}.distinct: needs 'objects' -- an empty selector is "
                f"every permanent in the game, including your opponents'"
            )
        validate_selector(spec["objects"], f"{where}.distinct.objects")
    if "most_sharing_a_name" in expr:
        spec = expr["most_sharing_a_name"]
        if not isinstance(spec, Mapping) or set(spec) != {"objects"} or not spec["objects"]:
            # An empty selector is every permanent in the game, opponents'
            # included -- `distinct`'s refusal, for its reason.
            raise DslError(
                f"{where}.most_sharing_a_name: takes exactly a non-empty 'objects' selector"
            )
        validate_selector(spec["objects"], f"{where}.most_sharing_a_name.objects")
