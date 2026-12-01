"""Enumerations shared across the engine.

``Step`` is an ``IntEnum`` so turn progression is a simple ordered walk.
Everything else is a ``str`` enum so serialization to JSON is free.
"""

from __future__ import annotations

from enum import Enum, IntEnum


class Zone(str, Enum):
    LIBRARY = "library"
    HAND = "hand"
    BATTLEFIELD = "battlefield"
    GRAVEYARD = "graveyard"
    EXILE = "exile"
    STACK = "stack"
    COMMAND = "command"


#: Zones whose contents are ordered and hidden from other players.
HIDDEN_ZONES = frozenset({Zone.LIBRARY, Zone.HAND})

#: Zones that belong to a specific player (as opposed to the shared battlefield/stack).
PLAYER_ZONES = frozenset(
    {Zone.LIBRARY, Zone.HAND, Zone.GRAVEYARD, Zone.EXILE, Zone.COMMAND}
)


class Phase(str, Enum):
    BEGINNING = "beginning"
    PRECOMBAT_MAIN = "precombat_main"
    COMBAT = "combat"
    POSTCOMBAT_MAIN = "postcombat_main"
    ENDING = "ending"


class Step(IntEnum):
    """The 13 steps of a turn, in order."""

    UNTAP = 0
    UPKEEP = 1
    DRAW = 2
    PRECOMBAT_MAIN = 3
    BEGIN_COMBAT = 4
    DECLARE_ATTACKERS = 5
    DECLARE_BLOCKERS = 6
    FIRST_STRIKE_DAMAGE = 7
    COMBAT_DAMAGE = 8
    END_OF_COMBAT = 9
    POSTCOMBAT_MAIN = 10
    END_STEP = 11
    CLEANUP = 12


STEP_PHASE: dict[Step, Phase] = {
    Step.UNTAP: Phase.BEGINNING,
    Step.UPKEEP: Phase.BEGINNING,
    Step.DRAW: Phase.BEGINNING,
    Step.PRECOMBAT_MAIN: Phase.PRECOMBAT_MAIN,
    Step.BEGIN_COMBAT: Phase.COMBAT,
    Step.DECLARE_ATTACKERS: Phase.COMBAT,
    Step.DECLARE_BLOCKERS: Phase.COMBAT,
    Step.FIRST_STRIKE_DAMAGE: Phase.COMBAT,
    Step.COMBAT_DAMAGE: Phase.COMBAT,
    Step.END_OF_COMBAT: Phase.COMBAT,
    Step.POSTCOMBAT_MAIN: Phase.POSTCOMBAT_MAIN,
    Step.END_STEP: Phase.ENDING,
    Step.CLEANUP: Phase.ENDING,
}

MAIN_STEPS = frozenset({Step.PRECOMBAT_MAIN, Step.POSTCOMBAT_MAIN})

#: Steps in which no player receives priority under normal circumstances.
#: (Cleanup grants priority only when a trigger fired or a discard was required.)
NO_PRIORITY_STEPS = frozenset({Step.UNTAP, Step.CLEANUP})


class Color(str, Enum):
    WHITE = "W"
    BLUE = "U"
    BLACK = "B"
    RED = "R"
    GREEN = "G"


COLOR_ORDER: tuple[Color, ...] = (
    Color.WHITE,
    Color.BLUE,
    Color.BLACK,
    Color.RED,
    Color.GREEN,
)

#: Colorless is not a colour; it is tracked alongside colours in mana pools only.
COLORLESS = "C"


class CardType(str, Enum):
    """The card types of rule 205.2a, in the order a type line prints them.

    `build_type_line` renders the left half in this order, which is why Kindred
    leads: "Kindred Enchantment -- Eldrazi Aura".

    **Kindred** (308) is never alone: every Kindred card has another card type
    and is cast and resolves as that type (308.1), and the loader refuses one
    that has none. Its subtypes are creature types (205.3m, 308.3), so Eldrazi
    Conscription is an Eldrazi to every subtype filter and every creature-type
    count while never being a creature. It is not a permanent type (110.4a): a
    Kindred enchantment is a permanent because it is an enchantment. "Tribal" is
    its old name; the importer reads it as Kindred and the loader refuses it.
    """

    KINDRED = "Kindred"
    LAND = "Land"
    CREATURE = "Creature"
    ARTIFACT = "Artifact"
    ENCHANTMENT = "Enchantment"
    INSTANT = "Instant"
    SORCERY = "Sorcery"
    PLANESWALKER = "Planeswalker"
    BATTLE = "Battle"


PERMANENT_TYPES = frozenset(
    {
        CardType.LAND,
        CardType.CREATURE,
        CardType.ARTIFACT,
        CardType.ENCHANTMENT,
        CardType.PLANESWALKER,
        CardType.BATTLE,
    }
)

SPELL_ONLY_TYPES = frozenset({CardType.INSTANT, CardType.SORCERY})


class Supertype(str, Enum):
    BASIC = "Basic"
    LEGENDARY = "Legendary"
    SNOW = "Snow"


class Keyword(str, Enum):
    """Keyword abilities the engine actually implements."""

    FLYING = "flying"
    REACH = "reach"
    TRAMPLE = "trample"
    DEATHTOUCH = "deathtouch"
    LIFELINK = "lifelink"
    VIGILANCE = "vigilance"
    HASTE = "haste"
    MENACE = "menace"
    #: Skulk (702.72).  "This creature can't be blocked by creatures with
    #: greater power."  A keyword rather than a `block_restriction` static for
    #: the same reason landwalk is: it takes no parameter, the whole content of
    #: the quality is the comparison itself.  And it *could* not be one -- a
    #: static's `blockers` filter reads printed characteristics by design, while
    #: skulk must read derived power on both sides, so an anthem, a pump spell
    #: or a +1/+1 counter on either creature changes who may block.
    SKULK = "skulk"
    #: Fear (702.36), intimidate (702.13), horsemanship (702.32) and shadow
    #: (702.28).  Four more evasions in the shape skulk opened: the condition is
    #: a quality of the *would-be blocker*, or a relation between the two
    #: creatures, and it is asked of **derived** characteristics when blockers
    #: are declared.  None takes a parameter -- "artifact and/or black" and
    #: "shares a color with it" are the whole content of the quality, not an
    #: argument to it -- so there is nothing for a static to carry, and a
    #: `block_restriction`'s `blockers` filter could not say them anyway: it is
    #: a prohibition and these are exemptions, and it reads printed
    #: characteristics while a creature made black may block a fear creature.
    FEAR = "fear"
    INTIMIDATE = "intimidate"
    HORSEMANSHIP = "horsemanship"
    #: Shadow is the only evasion that cuts both ways -- "can block or be
    #: blocked by only creatures with shadow" -- which is why it is a keyword
    #: read symmetrically rather than a restriction hung on the attacker.
    SHADOW = "shadow"
    FIRST_STRIKE = "first_strike"
    DOUBLE_STRIKE = "double_strike"
    DEFENDER = "defender"
    HEXPROOF = "hexproof"
    #: Rule 702.18a.  Not hexproof with a wider net: hexproof stops opponents
    #: and shroud stops *everyone*, so the controller cannot target their own
    #: creature either.  Read only by :func:`targeting.can_be_targeted` -- it is
    #: a target rule and nothing else, unlike protection, which four rules read.
    SHROUD = "shroud"
    #: Landwalk (702.14).  One keyword per land type rather than one
    #: parameterised ability because `Keyword` is a bare string and the whole
    #: point of the quality is *which* land type: `LANDWALK_SUBTYPE` maps each
    #: to the subtype the defending player must control.  Read only by
    #: `combat.can_block`, and unlike protection it is one rule.
    PLAINSWALK = "plainswalk"
    ISLANDWALK = "islandwalk"
    SWAMPWALK = "swampwalk"
    MOUNTAINWALK = "mountainwalk"
    FORESTWALK = "forestwalk"
    #: Desertwalk -- landwalk over a *nonbasic* land type (702.14a allows any
    #: land type, 205.3i lists Desert).  The same rule as the basic five, so
    #: it is one more `LANDWALK_SUBTYPE` row and nothing else: Hazezon, Shaper
    #: of Sand and Desert Nomads print it.
    DESERTWALK = "desertwalk"
    #: Nonbasic landwalk, the same rule with the test inverted: a *supertype*
    #: the land must lack rather than a subtype it must have.  So it cannot be a
    #: `LANDWALK_SUBTYPE` row, and it is a separate keyword for the reason the
    #: subtype walks are separate from each other -- `Keyword` is a bare string.
    NONBASIC_LANDWALK = "nonbasic_landwalk"
    INDESTRUCTIBLE = "indestructible"
    #: Wither (702.90b) and infect (702.90c).  Both change the *form* damage
    #: takes, and both are keywords rather than `replacements` entries for the
    #: reason deathtouch and lifelink are: the whitelist covers what happens as
    #: a permanent **enters the battlefield**, and this is a fact about damage,
    #: read by `damage_permanent` at the one point every damage source passes
    #: through.  Neither takes a parameter -- "-1/-1 counters instead" is the
    #: whole content of the quality.
    #:
    #: Infect is wither plus poison, and is a separate keyword rather than a
    #: pair because a creature has one or the other: 702.90c is written as its
    #: own ability and a card carrying both would double neither half.
    WITHER = "wither"
    INFECT = "infect"
    #: Totem armor (702.88a).  A keyword on the *Aura*: "if enchanted permanent
    #: would be destroyed, instead remove all damage from it and destroy this
    #: Aura."  Not a `replacements` entry, because that whitelist is about a
    #: permanent entering the battlefield and this is the moment one leaves --
    #: and not parameterised, because "destroy this Aura instead" is the whole
    #: content of the quality.  Read by `zones.destroy`, which every route to a
    #: destruction already goes through.
    TOTEM_ARMOR = "totem_armor"
    FLASH = "flash"
    #: Phasing (702.26a): "a static ability that modifies the untap step of the
    #: permanent's controller". A `Keyword` rather than a static, for
    #: horsemanship's reason -- it takes no parameter, and it is read by the
    #: *turn*, which cannot filter on a static.
    #:
    #: A phased-out permanent "is treated as though it does not exist"
    #: (702.26c), which the engine says by taking it out of `state.battlefield`
    #: while leaving it in `state.objects` -- the same nowhere a card on the
    #: stack and a card under a merged permanent already live. Every walk of the
    #: battlefield therefore misses it with no test of its own.
    PHASING = "phasing"
    #: Daybound / nightbound (702.145, 702.146). A pair of `Keyword`s on the two
    #: faces of one transforming card, and the pair is the point: daybound is
    #: printed on the front and nightbound on the back, so which one `chars`
    #: reports is already the answer to "which way round is this permanent".
    #:
    #: What they modify is the **game**, not the permanent -- day and night are
    #: a designation the whole table shares (`GameState.day_night`), which is
    #: why the switching lives in `turn` beside phasing rather than in a card.
    #: Banding (702.21). Two rules sharing a word: attacking as a band, and
    #: **who chooses the damage assignment order** of the creature on the other
    #: side. The engine already has damage assignment order as a concept -- it
    #: simply sorts it by effective toughness and asks nobody -- so banding is
    #: exactly "this one is asked, and the other player is who is asked".
    BANDING = "banding"
    DAYBOUND = "daybound"
    NIGHTBOUND = "nightbound"
    #: Deck construction only -- "you can have two commanders if both have
    #: partner".  Listed here, and inert on purpose: the engine is handed a
    #: finished deck, so there is no game rule to implement.  It exists so a
    #: card carrying the word can say so instead of leaving the line unaccounted
    #: for, which the authoring verifier's residual gate would rightly reject.
    PARTNER = "partner"
    #: Deck construction only, and the second of its kind -- "you can have a
    #: Background as a second commander" (702.124).  Inert for partner's exact
    #: reason: the engine is handed a finished deck, so the word has nothing
    #: left to do once a game starts, and it exists so a card printing the line
    #: can claim it instead of leaving the authoring verifier's residual gate an
    #: unaccounted sentence.
    #:
    #: Deliberately **not** folded onto `PARTNER`, which is the near miss: the
    #: two rules build different decks.  A partner pair is two commanders that
    #: both print the word; this is one commander plus a Background enchantment,
    #: which prints nothing at all.  One word meaning both would let a deck be
    #: validated against the wrong rule the moment `validate_deck` grows an
    #: opinion about either.
    CHOOSE_A_BACKGROUND = "choose_a_background"
    #: Deck construction only, the third of its kind -- "Doctor's companion
    #: (You can have two commanders if the other is the Doctor.)", one of 702.124's
    #: partner variants.
    #: Inert for partner's reason: the engine is handed a finished deck, so the
    #: word has nothing left to do once a game starts, and it exists so a card
    #: printing the line can claim it from the authoring verifier's residual
    #: gate.
    #:
    #: Kept apart from `PARTNER` and `CHOOSE_A_BACKGROUND` because it builds a
    #: third kind of deck: the other commander is a Time Lord Doctor, which
    #: prints no keyword at all.  The printed apostrophe folds onto this value
    #: through `cards.loader.vocabulary.KEYWORD_ALIASES`.
    DOCTORS_COMPANION = "doctors_companion"
    #: Riot (702.113): "this creature enters with your choice of a +1/+1
    #: counter or haste."  The first keyword whose whole content is a **614.1c
    #: replacement**, and it is a `Keyword` rather than a `ReplacementModel`
    #: entry for the one reason that family could not carry it: every
    #: `self_enters*` event is printed on the permanent it modifies, and riot's
    #: commonest printing -- Rhythm of the Wild's "nontoken creatures you
    #: control **have riot**" -- is one permanent handing the replacement to
    #: other creatures.  A replacement is not grantable; a keyword is, through
    #: the `grant_keyword` static that already exists, so writing riot as a
    #: keyword is what makes the granted form sayable at all.
    #:
    #: It takes no parameter -- "a +1/+1 counter or haste" is the whole of the
    #: quality -- which is the routing rule in `docs/keywords.md`, and it is
    #: read at exactly one point: `zones.offer_riot_choice`, called by every
    #: arrival path that can stop to ask.  Once the permanent is on the
    #: battlefield the keyword is spent and reads as a characteristic only,
    #: which is why it is **not** in `INERT_KEYWORDS`: it does something, and it
    #: does it during a zone change rather than on the board.
    RIOT = "riot"
    #: Read ahead (702.155): "As this Saga enters, choose a chapter and start
    #: with that many lore counters.  Skipped chapters don't trigger."  Riot's
    #: shape on a Saga -- a choice made as part of the arrival, read at exactly
    #: one point, `zones.offer_read_ahead`, called beside `offer_riot_choice`
    #: by every arrival path that can stop to ask.  A `Keyword` rather than a
    #: card-level field because it is printed as one and reads as one: a
    #: characteristic the permanent keeps once the choice is spent.  Not in
    #: `INERT_KEYWORDS` for riot's reason: it does something, during a zone
    #: change rather than on the board.
    READ_AHEAD = "read_ahead"
    #: Exalted (702.83).  "Whenever a creature you control attacks alone, that
    #: creature gets +1/+1 until end of turn."  A `Keyword` rather than a
    #: printed triggered ability because the printing that needs it --
    #: "Clues you control **have exalted**" (Merchant of Truth) -- grants it,
    #: and a granted keyword is what other exalted permanents count with.  The
    #: trigger itself is `carddef.EXALTED_TRIGGER`, supplied by the rules for
    #: every permanent with the keyword, one per permanent (702.83b).
    EXALTED = "exalted"
    #: Dethrone (702.105a).  "Whenever this creature attacks the player with
    #: the most life or tied for most life, put a +1/+1 counter on it."
    #: Exalted's shape and for exalted's reason: Marchesa, the Black Rose grants
    #: it ("Other creatures you control have dethrone"), so it has to be a
    #: `Keyword` that triggers.  The trigger is `carddef.DETHRONE_TRIGGER`,
    #: supplied by the rules for every permanent with the keyword.
    DETHRONE = "dethrone"
    #: Melee (702.121a).  "Whenever this creature attacks, it gets +1/+1 until
    #: end of turn for each opponent you attacked with a creature this combat."
    #: Exalted's shape and for exalted's reason: Titania, Proud Pummeler grants
    #: it ("Other creatures you control have melee"), so it has to be a
    #: `Keyword` that triggers.  The trigger is `carddef.MELEE_TRIGGER`,
    #: supplied by the rules for every permanent with the keyword; its count is
    #: the `opponents_attacked_this_combat` value, read on resolution.
    MELEE = "melee"
    #: Flanking (702.25a).  "Whenever a creature without flanking blocks this
    #: creature, the blocking creature gets -1/-1 until end of turn."
    #: Exalted's shape and for exalted's reason: Sidewinder Sliver, Agility and
    #: Jabari's Banner grant it, so it has to be a `Keyword` that triggers --
    #: and the trigger's own exemption reads the word on the *blocker*, which
    #: only a keyword can be asked.  The trigger is `carddef.FLANKING_TRIGGER`,
    #: supplied by the rules for every permanent with the keyword.
    FLANKING = "flanking"
    #: Decayed (702.147a).  "This creature can't block.  When it attacks,
    #: sacrifice it at end of combat."  Two rules under one word, and a
    #: `Keyword` rather than a `cant_block` static plus a printed attack
    #: trigger because the word is what other cards read: Jadar, Ghoulcaller of
    #: Nephalia asks whether you control "creatures **with decayed**", which
    #: only a keyword can be filtered on -- the static-and-trigger pair would
    #: play the same and never be counted.
    #:
    #: The can't-block half is read by `combat.can_block` on **derived**
    #: keywords, so a decayed creature that loses its abilities may block.  The
    #: attack half is exalted's shape: `carddef.DECAYED_TRIGGER`, supplied by
    #: the rules for every permanent with the keyword, whose resolution
    #: schedules the sacrifice with the `delay` op at `end_of_combat` -- the
    #: end of the combat it attacked in, after combat damage.
    DECAYED = "decayed"
    #: Compleated (702.150a): "If this permanent would enter with one or more
    #: loyalty counters on it, it enters with two fewer loyalty counters on it
    #: for each Phyrexian mana symbol life was paid for as it was cast."  A
    #: 614.1c replacement on the arrival, read in `zones._enter_battlefield`
    #: beside the starting-loyalty replacement it modifies, off
    #: `GameObject.cast_phyrexian_life` -- which `game._cast` writes at the one
    #: moment the answer exists, and which only an arrival that *was* this cast
    #: (`entered_by_cast`) may read.
    COMPLEATED = "compleated"
    #: Toxic N (702.164).  "Players dealt combat damage by this creature also
    #: get N poison counters" -- in addition to the damage's other results
    #: (120.3g), which is the whole difference from infect: the hit is still
    #: life lost, and the poison rides on top of it.
    #:
    #: The one `Keyword` whose quality carries a **number**, and both halves of
    #: the routing table want it: "creatures you control **with toxic**" (Skrelv's
    #: Hive) filters on the word whatever its N, which only a `Keyword` can be
    #: filtered on, and N has nowhere to live on a bare string.  So the word is
    #: the keyword and the number is the card-level `CardDef.toxic` beside it --
    #: the total of every printed instance, which is the whole of 702.164c's
    #: "add up".  The loader requires the two together.
    #:
    #: Read at exactly one point, `primitives.damage_player`, on **derived**
    #: keywords: a Mite that loses all abilities stops poisoning.  It is in
    #: `NUMBERED_KEYWORDS`, so nothing may *grant* it: a grant has no N to give.
    TOXIC = "toxic"
    #: Annihilator N (702.86a).  "Whenever this creature attacks, defending
    #: player sacrifices N permanents of their choice."  Toxic's shape -- the
    #: word is the `Keyword`, N lives beside it on the card (`CardDef.annihilator`)
    #: -- with one difference that decides the rest: annihilator **is granted**.
    #: "Enchanted creature gets +10/+10 and has trample and annihilator 2"
    #: (Eldrazi Conscription) hands the keyword out *with its number*, so a
    #: `grant_keyword` static naming it carries its own N in an ``annihilator``
    #: key, and the loader requires the two together there as it does on a card.
    #: Every other grant spelling (an op, an animation, a counter) is a bare word
    #: and stays refused (`NUMBERED_KEYWORDS`).
    #:
    #: The trigger is the rules' sentence, so it is supplied rather than
    #: printed: `carddef.annihilator_ability(n)`, interned per N like ward's.
    #: Each instance triggers separately (702.86b) -- a printed annihilator 2
    #: wearing a Conscription attacks for two triggers -- which is
    #: `characteristics.annihilator_instances`, read by `triggers` on every
    #: event.  The keyword is read on **derived** keywords, so an Eldrazi that
    #: loses its abilities stops annihilating.
    ANNIHILATOR = "annihilator"


LANDWALK_SUBTYPE = {
    Keyword.PLAINSWALK.value: "Plains",
    Keyword.ISLANDWALK.value: "Island",
    Keyword.SWAMPWALK.value: "Swamp",
    Keyword.MOUNTAINWALK.value: "Mountain",
    Keyword.FORESTWALK.value: "Forest",
    Keyword.DESERTWALK.value: "Desert",
}

EVASION_KEYWORDS = frozenset(
    {
        Keyword.FLYING,
        Keyword.MENACE,
        Keyword.SKULK,
        Keyword.FEAR,
        Keyword.INTIMIDATE,
        Keyword.HORSEMANSHIP,
        Keyword.SHADOW,
        Keyword.NONBASIC_LANDWALK,
    }
    | {Keyword(k) for k in LANDWALK_SUBTYPE}
)

#: Keywords with no in-game effect, kept so a card can represent its own text.
#: `docs/rules-coverage.md` names them; anything added here must genuinely do
#: nothing during a game, or it belongs in the engine instead.
INERT_KEYWORDS = frozenset(
    {Keyword.PARTNER, Keyword.CHOOSE_A_BACKGROUND, Keyword.DOCTORS_COMPANION}
)

#: Keywords whose printed quality carries a number that lives on the card
#: rather than on the keyword -- toxic's N is `CardDef.toxic`, annihilator's
#: `CardDef.annihilator`.  Such a keyword may be *printed* (with its number) but
#: not granted by an op, an animation or a counter: every one of those grant
#: spellings is a bare word, and a toxic with no N would be a keyword that
#: filters as toxic and poisons nobody.  The loader refuses each grant spelling
#: of one -- except the one that can carry the number, a `grant_keyword` static
#: with the keyword's own N beside it (`NUMBER_CARRYING_GRANTS`).
NUMBERED_KEYWORDS = frozenset({Keyword.TOXIC, Keyword.ANNIHILATOR})

#: The `NUMBERED_KEYWORDS` a `grant_keyword` static may grant, because its N
#: has a key of its own there -- ``{"effect": "grant_keyword", "keywords":
#: ["annihilator"], "annihilator": 2}``.  Annihilator only: it is the one whose
#: printings grant it (Eldrazi Conscription, Nazgul Battle-Mace).  Toxic stays
#: printed-only until a card needs otherwise.
NUMBER_CARRYING_GRANTS = frozenset({Keyword.ANNIHILATOR})

#: Counter kinds that are **keyword counters** (122.1c): "a keyword counter is a
#: counter with a keyword ability's name, and a permanent with one has that
#: keyword ability".
#:
#: Derived from `Keyword` rather than listed, because the rule is the derivation
#: -- 122.1c names no subset, so any keyword the engine implements is a keyword
#: counter the moment a card asks for one. A hand-written list would be a second
#: place to forget: the next card printing a *menace* counter would place an
#: inert tally and load clean, which is the failure the authoring gates exist to
#: refuse.
#:
#: `INERT_KEYWORDS` is excluded for the reason it exists. Partner, choose a
#: Background and Doctor's companion are deck-construction words and the engine is handed a finished
#: deck, so neither counter could mean anything mid-game; a counter kind that
#: grants nothing is the inert tally in a costume.
#:
#: Read by `characteristics._compute` (the keyword-grant layer) and by
#: `cards.loader` (which refuses a near-miss spelling of one).
#: `NUMBERED_KEYWORDS` are excluded too: a toxic or annihilator counter would
#: have no N.
KEYWORD_COUNTERS = frozenset(k.value for k in Keyword) - {
    k.value for k in INERT_KEYWORDS | NUMBERED_KEYWORDS
}


class AbilityKind(str, Enum):
    ACTIVATED = "activated"
    TRIGGERED = "triggered"
    STATIC = "static"
    #: A Saga's **chapter ability** (714.1b).  A fourth kind rather than a
    #: `triggered` ability with an exotic event, because the printed line "I --
    #: …" is not a sentence any trigger vocabulary can spell: there is no word
    #: for *when* in it at all, and the whole of the timing comes from the
    #: rules.
    #:
    #: It is still a triggered ability where it counts -- 714.1b says so out
    #: loud -- so `Ability.is_triggered` answers True for it and the entire
    #: existing pipeline (matching, APNAP queueing, the stack, targets chosen as
    #: it goes on) carries it with no second implementation. What the new kind
    #: buys is the three things a `triggered` ability could not say: the chapter
    #: *number*, which the loader turns into the trigger's filter; the
    #: card-level `final_chapter` derived from those numbers; and a load-time
    #: refusal of a chapter ability on a card that is not a Saga.
    CHAPTER = "chapter"
    #: A **reflexive triggered ability** (603.11) -- "…exile each opponent's
    #: graveyard. **When you do**, choose up to one target creature card exiled
    #: this way." A fifth kind for the reason `CHAPTER` is a fourth: the printed
    #: line has no *event* in it that any trigger vocabulary could name. "When
    #: you do" means "when the instruction just above this one is carried out",
    #: which is not something the board can be watched for -- the effect that
    #: causes it has to say so itself, and the `reflexive_trigger` op is that
    #: saying.
    #:
    #: So `Ability.is_triggered` is deliberately **False** here and the ability
    #: carries no `TriggerSpec`: nothing must ever match it off an event, or a
    #: card would fire it on its own. Everything downstream of the queue is
    #: shared -- APNAP order, the stack, and targets chosen as it is put there,
    #: which is exactly what 603.11 asks for and the whole reason this is an
    #: ability on the card rather than more effects inside the spell.
    REFLEXIVE = "reflexive"
    #: **A place held for an ability this permanent does not have right now** --
    #: a Class's level-3 anthem on a Class that is level 1 (716.2b-c). Never
    #: written in a card file and never compiled by the loader: only
    #: `characteristics.abilities_of` produces one, standing in for the printed
    #: ability at the printed ability's position.
    #:
    #: A stand-in rather than a gap in the list, because positions are addresses.
    #: `Action.ability_index`, `StackItem.ability_index`, the per-turn trigger cap
    #: and the once-each-turn ledger all name an ability by where it sits, and
    #: `stack.ability_of` resolves an item against the *printed* list. Dropping a
    #: level-3 ability from the middle would renumber everything after it, and a
    #: "{3}{W}: Level 3" activated at level 2 would resolve as whatever printed
    #: ability happened to sit at its old number. So the ability keeps its seat
    #: and answers False to `is_activated`, `is_triggered` and `is_static`, which
    #: every reader already asks before doing anything with an ability.
    LATENT = "latent"


class ActionKind(str, Enum):
    PASS = "pass"
    PLAY_LAND = "play_land"
    CAST = "cast"
    #: "Rather than cast this card from your hand, you may pay {G} and exile it
    #: with two time counters on it."  A special action, not a cast: nothing
    #: goes on the stack and nothing can respond to it.
    SUSPEND = "suspend"
    ACTIVATE = "activate"
    ADD_ATTACKER = "add_attacker"
    ADD_BLOCKER = "add_blocker"
    FINISH_DECLARATION = "finish_declaration"
    CHOOSE = "choose"
    YES = "yes"
    NO = "no"
    MULLIGAN = "mulligan"
    KEEP = "keep"


class DecisionKind(str, Enum):
    PRIORITY = "priority"
    DECLARE_ATTACKERS = "declare_attackers"
    DECLARE_BLOCKERS = "declare_blockers"
    MULLIGAN = "mulligan"
    DISCARD_TO_HAND_SIZE = "discard_to_hand_size"
    CHOOSE_OBJECTS = "choose_objects"
    CHOOSE_MODE = "choose_mode"
    CHOOSE_X = "choose_x"
    MAY = "may"
    CHOOSE_PLAYER = "choose_player"
    COMMANDER_ZONE_CHANGE = "commander_zone_change"


class LossReason(str, Enum):
    LIFE = "life"
    EMPTY_LIBRARY = "empty_library"
    COMMANDER_DAMAGE = "commander_damage"
    POISON = "poison"
    CONCEDE = "concede"
    #: Somebody else's card said "you win the game" (104.2a). Its own reason for
    #: the argument POISON has: this seat did not run out of life, did not deck
    #: itself and did not concede, and the frontend prints the reason to them.
    OPPONENT_WON = "opponent_won"
    #: A card said "that player loses the game" (104.3a) -- Vraska the Unseen's
    #: Assassins, the Pact cycle's unpaid upkeep. Not OPPONENT_WON: nobody won,
    #: and in a pod the others play on.
    LOST_BY_EFFECT = "lost_by_effect"


#: Which card type each subtype belongs to -- 205.3, as one flat table.
#:
#: Read by `characteristics` when a `set_types` static replaces a permanent's
#: card types: 205.1b and 613.1d say the subtypes of a type it no longer has go
#: with it, so an Imprisoned in the Moon on a Goblin Warchief is a Land, not a
#: "Land - Goblin" that a Goblin anthem still pumps.
#:
#: **Creature types are the default and are deliberately absent.** There are 321
#: of them against 149 of everything else, the list grows with every set, and
#: a missing entry has to fail in the safe direction: an unknown subtype read as
#: a creature type is dropped when Creature is, which is right for every new
#: creature type and wrong only for a new artifact or enchantment type -- which
#: would be dropped from a permanent that stopped being a creature it never was.
#:
#: Derived from `data/catalog/cards.sqlite` over every printed type line whose
#: left half names exactly one card type (Kindred faces excluded -- "Tribal
#: Instant - Goblin" would file Goblin under Instant). That derivation is
#: reproduced as a test, so a catalog refresh that adds a type says so.
SUBTYPE_CLASS: dict[str, str] = {
    "Adventure": "Spell",
    "Ajani": "Planeswalker",
    "Aminatou": "Planeswalker",
    "Angrath": "Planeswalker",
    "Arcane": "Spell",
    "Arlinn": "Planeswalker",
    "Arzakon": "Planeswalker",
    "Ashiok": "Planeswalker",
    "Aura": "Enchantment",
    "Background": "Enchantment",
    "Bahamut": "Planeswalker",
    "Basri": "Planeswalker",
    "Blood": "Artifact",
    "Bobblehead": "Artifact",
    "Bolas": "Planeswalker",
    "Book": "Artifact",
    "Calix": "Planeswalker",
    "Cartouche": "Enchantment",
    "Case": "Enchantment",
    "Cave": "Land",
    "Chandra": "Planeswalker",
    "Class": "Enchantment",
    "Clue": "Artifact",
    "Comet": "Planeswalker",
    "Communicator": "Artifact",
    "Curse": "Enchantment",
    "Dack": "Planeswalker",
    "Dakkon": "Planeswalker",
    "Daretti": "Planeswalker",
    "Davriel": "Planeswalker",
    "Dellian": "Planeswalker",
    "Desert": "Land",
    "Dihada": "Planeswalker",
    "Domri": "Planeswalker",
    "Dovin": "Planeswalker",
    "Dyfed": "Planeswalker",
    "Ellywick": "Planeswalker",
    "Elminster": "Planeswalker",
    "Elspeth": "Planeswalker",
    "Equipment": "Artifact",
    "Estrid": "Planeswalker",
    "Feroz": "Planeswalker",
    "Food": "Artifact",
    "Forest": "Land",
    "Fortification": "Artifact",
    "Freyalise": "Planeswalker",
    "Garruk": "Planeswalker",
    "Gate": "Land",
    "Gideon": "Planeswalker",
    "Gold": "Artifact",
    "Greensleeves": "Planeswalker",
    "Grist": "Planeswalker",
    "Guff": "Planeswalker",
    "Heartwood": "Artifact",
    "Huatli": "Planeswalker",
    "Incubator": "Artifact",
    "Infinity": "Artifact",
    "Island": "Land",
    "Jace": "Planeswalker",
    "Jared": "Planeswalker",
    "Jaya": "Planeswalker",
    "Jeska": "Planeswalker",
    "Junk": "Artifact",
    "Kaito": "Planeswalker",
    "Karn": "Planeswalker",
    "Kasmina": "Planeswalker",
    "Kaya": "Planeswalker",
    "Kiora": "Planeswalker",
    "Koth": "Planeswalker",
    "Lair": "Land",
    "Lander": "Artifact",
    "Lesson": "Spell",
    "Liliana": "Planeswalker",
    "Locus": "Land",
    "Lolth": "Planeswalker",
    "Lukka": "Planeswalker",
    "Map": "Artifact",
    "Mine": "Land",
    "Minsc": "Planeswalker",
    "Mordenkainen": "Planeswalker",
    "Mountain": "Land",
    "Mutagen": "Artifact",
    "Nahiri": "Planeswalker",
    "Narset": "Planeswalker",
    "Niko": "Planeswalker",
    "Nissa": "Planeswalker",
    "Nixilis": "Planeswalker",
    "Oko": "Planeswalker",
    "Omen": "Spell",
    "Omenpath": "Land",
    "Plains": "Land",
    "Plan": "Enchantment",
    "Planet": "Land",
    "Power-Plant": "Land",
    "Powerstone": "Artifact",
    "Quest": "Enchantment",
    "Quintorius": "Planeswalker",
    "Ral": "Planeswalker",
    "Realm": "Enchantment",
    "Role": "Enchantment",
    "Room": "Enchantment",
    "Rowan": "Planeswalker",
    "Rune": "Enchantment",
    "Saga": "Enchantment",
    "Saheeli": "Planeswalker",
    "Samut": "Planeswalker",
    "Sarkhan": "Planeswalker",
    "Serra": "Planeswalker",
    "Shard": "Enchantment",
    "Shrine": "Enchantment",
    "Siege": "Battle",
    "Sifa": "Planeswalker",
    "Sivitri": "Planeswalker",
    "Sorin": "Planeswalker",
    "Spacecraft": "Artifact",
    "Sphere": "Land",
    "Stone": "Artifact",
    "Swamp": "Land",
    "Szat": "Planeswalker",
    "Tamiyo": "Planeswalker",
    "Tasha": "Planeswalker",
    "Teferi": "Planeswalker",
    "Teyo": "Planeswalker",
    "Tezzeret": "Planeswalker",
    "Thomil": "Planeswalker",
    "Tibalt": "Planeswalker",
    "Tower": "Land",
    "Town": "Land",
    "Trap": "Spell",
    "Treasure": "Artifact",
    "Tyvar": "Planeswalker",
    "Ugin": "Planeswalker",
    "Ulamog's": "Land",
    "Undercity": "Dungeon",
    "Urza": "Planeswalker",
    "Urza's": "Land",
    "Vehicle": "Artifact",
    "Vengeance": "Spell",
    "Venser": "Planeswalker",
    "Vibranium": "Artifact",
    "Vivien": "Planeswalker",
    "Vraska": "Planeswalker",
    "Vronos": "Planeswalker",
    "Will": "Planeswalker",
    "Windgrace": "Planeswalker",
    "Worzel": "Planeswalker",
    "Wrenn": "Planeswalker",
    "Xenagos": "Planeswalker",
    "Yanggu": "Planeswalker",
    "Yanling": "Planeswalker",
    "You": "Planeswalker",
    "Zariel": "Planeswalker",
}

#: Every creature type -- 205.3m, the list changeling (702.73a, "this object is
#: every creature type") and "all creature types" (Mutavault, Maskwood Nexus)
#: mean.
#:
#: Sorted, so expanding it is the same list on every run: the loader writes it
#: in place of the DSL spelling ``"subtypes": "all_creature_types"``
#: (`cards.schema.expand_all_creature_types`), and every reader of a subtype
#: set -- a lord's filter, a behold, a "shares a creature type" check, a
#: chosen-type anthem -- keeps reading plain names.
#:
#: Derived from `data/catalog/cards.sqlite` the way `SUBTYPE_CLASS` is: every
#: subtype on a Creature or Kindred type line, less the subtypes that table
#: files under another card type (Dryad Arbor's Forest, Lizard Blades'
#: Equipment), with "Time Lord" the one name that is two words. The catalog is
#: a subset of every card printed, so the 205.3m types it has no creature of
#: are added by hand (`CREATURE_TYPES_NOT_IN_CATALOG`). The derivation is a
#: test (`tests/unit/statics/test_changeling_every_creature_type.py`), so a
#: catalog refresh that prints a new creature type says so instead of leaving
#: every changeling one type short.
CREATURE_TYPES: tuple[str, ...] = (
    "Advisor", "Aenar", "Aetherborn", "Alien", "Ally", "Andorian", "Android", "Angel",
    "Antelope", "Ape", "Archer", "Archon", "Armadillo", "Armored", "Army", "Artificer",
    "Assassin", "Assembly-Worker", "Astartes", "Athlete", "Atog", "Aurochs",
    "Automaton", "Avatar", "Azra", "Badger", "Bajoran", "Balloon", "Barbarian", "Bard",
    "Basilisk", "Bat", "Bear", "Beast", "Beaver", "Beeble", "Beholder", "Berserker",
    "Betazoid", "Bird", "Bison", "Blinkmoth", "Boar", "Bolian", "Borg", "Brainiac",
    "Brikar", "Bringer", "Brushwagg", "C'tan", "Caitian", "Camarid", "Camel",
    "Capybara", "Cardassian", "Caribou", "Carrier", "Cat", "Centaur", "Champion",
    "Chimera", "Citizen", "Cleric", "Clown", "Cockatrice", "Construct", "Cow", "Coward",
    "Coyote", "Crab", "Crocodile", "Custodes", "Cyberman", "Cyborg", "Cyclops", "Dalek",
    "Dauthi", "Demigod", "Demon", "Denobulan", "Deserter", "Designer", "Detective",
    "Devil", "Dinosaur", "Djinn", "Doctor", "Dog", "Dragon", "Drake", "Dreadnought",
    "Drix", "Drone", "Druid", "Dryad", "Dwarf", "Echidna", "Edosian", "Efreet", "Egg",
    "El-Aurian", "Elder", "Eldrazi", "Elemental", "Elephant", "Elf", "Elk", "Employee",
    "Eternal", "Excalbian", "Eye", "Faerie", "Ferengi", "Ferret", "Fish", "Flagbearer",
    "Fox", "Fractal", "Frog", "Fungus", "Gamer", "Gamma", "Gargoyle", "Germ", "Giant",
    "Giraffe", "Gith", "Glimmer", "Gnoll", "Gnome", "Goat", "Goblin", "God", "Golem",
    "Gorgon", "Gorn", "Graveborn", "Gremlin", "Griffin", "Guest", "Hag", "Halfling",
    "Hamster", "Harpy", "Hedgehog", "Hellion", "Hero", "Hippo", "Hippogriff", "Hirogen",
    "Homarid", "Homunculus", "Horror", "Horse", "Human", "Hydra", "Hyena", "Illusion",
    "Illyrian", "Imp", "Incarnation", "Inhuman", "Inkling", "Inquisitor", "Insect",
    "Jackal", "Jellyfish", "Jem'Hadar", "Juggernaut", "Kangaroo", "Kavu", "Kelpien",
    "Kirin", "Kithkin", "Klingon", "Knight", "Kobold", "Kor", "Kraken", "Kree",
    "Kwejian", "Lamia", "Lammasu", "Lanthanite", "Leech", "Lemur", "Leviathan",
    "Lhurgoyf", "Licid", "Lizard", "Lobster", "Manticore", "Masticore", "Medusan",
    "Melkotian", "Mercenary", "Merfolk", "Metathran", "Mime", "Mindless-One", "Minion",
    "Minotaur", "Mite", "Mole", "Monger", "Mongoose", "Monk", "Monkey", "Moogle",
    "Moonfolk", "Mount", "Mouse", "Mutant", "Myr", "Mystic", "Na'kuhl", "Naga",
    "Nautilus", "Necron", "Nephilim", "Nightmare", "Nightstalker", "Ninja", "Noble",
    "Noggle", "Nomad", "Nymph", "Ocampa", "Octopus", "Officer", "Ogre", "Ooze", "Orb",
    "Orc", "Orgg", "Orion", "Otter", "Ouphe", "Ox", "Oyster", "Pangolin", "Peasant",
    "Pegasus", "Pentavite", "Performer", "Pest", "Phelddagrif", "Phoenix", "Phyrexian",
    "Pilot", "Pincher", "Pirate", "Plant", "Platypus", "Pony", "Porcupine", "Possum",
    "Praetor", "Primarch", "Prism", "Processor", "Q", "Qu", "Rabbit", "Raccoon",
    "Ranger", "Rat", "Rebel", "Reflection", "Rhino", "Rigger", "Robot", "Rogue",
    "Romulan", "Rukh", "Sable", "Salamander", "Samurai", "Sand", "Saproling", "Satyr",
    "Scarecrow", "Scientist", "Scion", "Scorpion", "Scout", "Sculpture", "Seal", "Serf",
    "Serpent", "Servo", "Shade", "Shaman", "Shapeshifter", "Shark", "Sheep", "Shi'ar",
    "Siren", "Skeleton", "Skrull", "Skunk", "Slith", "Sliver", "Sloth", "Slug", "Snail",
    "Snake", "Soldier", "Soltari", "Sorcerer", "Spawn", "Specter", "Spellshaper",
    "Sphinx", "Spider", "Spike", "Spirit", "Splinter", "Sponge", "Spuzzem", "Spy",
    "Squid", "Squirrel", "Starfish", "Surrakar", "Survivor", "Symbiote", "Synth",
    "Talaxian", "Talosian", "Tamarian", "Teddy", "Tellarite", "Tentacle", "Tetravite",
    "Thalakos", "Tholian", "Thopter", "Thrull", "Tiefling", "Time Lord", "Tosk", "Toy",
    "Treefolk", "Tribble", "Trill", "Trilobite", "Triskelavite", "Troll", "Turtle",
    "Tyranid", "Unicorn", "Urzan", "Utrom", "Vampire", "Varmint", "Vau-N'Akat",
    "Vedalken", "Villain", "Volver", "Vorta", "Vulcan", "Wall", "Walrus", "Warlock",
    "Warrior", "Weasel", "Weird", "Werewolf", "Whale", "Wizard", "Wolf", "Wolverine",
    "Wombat", "Worm", "Wraith", "Wurm", "Xindi", "Yeti", "Zombie", "Zubera",
)

#: The 205.3m creature types the committed catalog has no creature or Kindred
#: card of -- the half of `CREATURE_TYPES` its derivation test cannot find.
CREATURE_TYPES_NOT_IN_CATALOG: frozenset[str] = frozenset(
    {
        "Blinkmoth", "Camarid", "Caribou", "Deserter", "Guest", "Orb", "Pincher",
        "Prism", "Splinter", "Tetravite",
    }
)

#: The DSL spelling of "every creature type" on a subtype grant: an
#: ``add_subtype`` static or op, an ``animate``, a copy exception's
#: ``add_subtypes``. Expanded to `CREATURE_TYPES` as the card loads.
ALL_CREATURE_TYPES = "all_creature_types"
