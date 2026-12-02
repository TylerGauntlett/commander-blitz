"""Game objects -- one class for a card in any zone.

A card in hand, a permanent on the battlefield and a spell on the stack are all
the same :class:`GameObject`.  The ``oid`` is *preserved* across zone changes,
where the comprehensive rules would create a brand new object.  Permanent-only
state is reset on every zone change instead.  This is a documented simplification
(``docs/rules-coverage.md``); it only differs from real Magic for effects that
track "the new object", which the curated decks avoid.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from .enums import COLOR_ORDER, Step, Zone
from .mana import ManaOrigin
from .structs import AttackMark, CastRider, CastThisWayLink, PermanentShield, TempEffect

#: `GameObject.mana_spent_by_color` before anything was spent: one zero per
#: colour in `COLOR_ORDER`.
NO_MANA_BY_COLOR: tuple[int, ...] = (0,) * len(COLOR_ORDER)

#: Counter kinds the engine understands specially.  Anything else is inert data,
#: except a P/T-modifying spelling (`pt_counter`), which any kind may be.
PLUS_ONE = "+1/+1"
MINUS_ONE = "-1/-1"
#: Not a counter kind but the word a *reader* uses for every kind summed --
#: `counters_on`'s and `counters_had`'s "counters", where the kinds are
#: open-ended (122.1) and no list of them would be the printed card.
ANY_COUNTER_KIND = "any"
#: A **time counter**: what a suspended card in exile carries, and what an
#: impending permanent enters with (702.176a). Named like the printed one so a
#: UI that shows counters shows the right word.
TIME_COUNTER = "time"
#: A **shield counter** (122.1c): "If this permanent would be dealt damage or
#: destroyed, remove a shield counter from it instead."
#:
#: A rules-defined counter kind rather than a keyword, and the distinction is the
#: whole reason it is a constant here beside the P/T counters instead of a member
#: of `enums.Keyword`. A keyword counter grants a keyword and the characteristics
#: pipeline reads it off `enums.KEYWORD_COUNTERS`; a shield counter grants
#: nothing and is *spent*, once per event, by two replacements that live where
#: every damage and every destruction already passes -- `primitives.
#: damage_permanent` and `zones.destroy`. Named here because both of them, and
#: the loader's near-miss guard, have to agree on the exact string: it is stored
#: in `GameObject.counters` like any other kind, so `move_counters` carries it
#: onto a creature the shielding card never mentions and it keeps working there.
SHIELD = "shield"
#: A stun counter (122.1d) is the third kind spent by a replacement: if the
#: permanent would become untapped, one is removed instead and it stays tapped.
#: Read by `primitives.untap_or_stun`, which every untap goes through.
STUN = "stun"
#: A finality counter (122.1g): if a permanent with one on it would be put into
#: a graveyard from the battlefield, it is exiled instead. Not spent -- one is
#: as good as several. Read by `zones.move_object`, which every departure goes
#: through, so destruction, sacrifice and 0 toughness are all covered.
FINALITY = "finality"
#: The spelling of a **P/T-modifying counter** (122.1a, 613.4c): a signed
#: number, a slash and a signed number, both signs written -- "+1/+1", "-0/-1",
#: "+1/+0", "-2/-2". Each spelling is its own kind (122.1); the sign on a zero
#: is part of the printed name and changes nothing about its size.
PT_COUNTER_RE = re.compile(r"([+-])(\d+)/([+-])(\d+)")


@lru_cache(maxsize=256)
def pt_counter(kind: str) -> tuple[int, int] | None:
    """The (power, toughness) one counter of ``kind`` adds, or None.

    613.4c reads *every* counter of the form +X/+Y or -X/-Y in the counters
    layer, not only the two kinds 704.5q annihilates. Wall of Roots' "-0/-1"
    counter lowers toughness by one and power by nothing; a "+1/+0" counter is
    a power counter that is not a +1/+1 counter, so it neither annihilates with
    a -1/-1 counter nor counts for "a creature with a +1/+1 counter on it".
    """
    match = PT_COUNTER_RE.fullmatch(kind)
    if match is None:
        return None
    psign, power, tsign, toughness = match.groups()
    return (
        int(power) * (-1 if psign == "-" else 1),
        int(toughness) * (-1 if tsign == "-" else 1),
    )


#: The ways `GameObject.arrived_in_graveyard_this_turn` can ask a card reached
#: a graveyard: by the discard action (701.9; `primitives.discard_cards`, a cost
#: or an effect alike), by the mill action (701.13; `primitives.mill_cards`,
#: every mill and dredge's), or from a named zone by any route -- `from_library`
#: is Ghost of Ramirez DePietro's "put there from a library", which a surveil or
#: a discover's leftovers satisfy and the mill-only `milled` does not.
GRAVEYARD_ARRIVAL_WAYS = frozenset(
    {"discarded", "milled"} | {f"from_{zone.value}" for zone in Zone if zone is not Zone.GRAVEYARD}
)


#: The fields of a copy effect applied to a permanent -- `GameObject.copying`
#: and its 707.9b exceptions -- which 707.2 counts among the permanent's
#: copiable values. `copying_until_eot` is not among them: a copy of a Gogo
#: copying something until end of turn copies what Gogo is, for as long as
#: the copy exists. Read and written as a unit by `GameObject.copiable_values`
#: and `GameObject.apply_copy_effect`.
COPY_EFFECT_FIELDS = (
    "copying",
    "copying_name",
    "copying_keywords",
    "copying_remove_supertypes",
    "copying_add_types",
    "copying_set_types",
    "copying_add_subtypes",
    "copying_colors",
    "copying_no_mana_cost",
    "copying_add_supertypes",
    "copying_power",
    "copying_toughness",
    "copying_own_abilities",
    "copying_add_abilities",
)


@dataclass(frozen=True)
class CopiableValues:
    """What a copy of a permanent copies beyond its printed card (707.2, 707.3).

    ``effect`` is the copy effect the permanent was under -- `COPY_EFFECT_FIELDS`
    by name -- or ``None`` when it was copying nothing; ``overrides`` is the
    exception its own creating effect set, as `GameObject.live_copy_overrides`
    answers it. Counters, damage, Auras and every non-copy effect are absent,
    because 707.2 leaves them out.

    Taken live by `copy_permanent` off a permanent on the battlefield, and
    snapshotted by `zones.move_object` as a permanent leaves
    (`GameObject.left_copiable`), because `reset_permanent_state` clears the
    copy effect on the way out and a copy of the permanent that left uses its
    copiable values as it last existed on the battlefield (608.2h).
    """

    effect: Mapping[str, Any] | None = None
    overrides: Mapping[str, Any] | None = None


@dataclass
class GameObject:
    """A single card, token, or copy, wherever it currently is."""

    oid: int
    def_id: str
    owner: int
    controller: int
    zone: Zone
    #: Position within its zone's ordered list (library order matters; hand does not).
    zone_index: int = 0

    # -- permanent state, reset whenever the object changes zones -------------
    tapped: bool = False
    #: Turn number this object arrived on the battlefield; drives summoning sickness.
    entered_turn: int = -1
    #: Whether **this** arrival on the battlefield was a spell its controller
    #: cast -- rule 603.6e's "when this permanent enters, **if it was cast**".
    #:
    #: Stamped by `zones._enter_battlefield` on *every* entry, so it always
    #: describes the trip the permanent is on rather than anything it did
    #: earlier. That is the whole of why it exists beside `cast_step`: the cast
    #: stamps are written once by `stack.push_spell` and deliberately outlive
    #: the spell, so a permanent that was cast, died and was reanimated still
    #: answers `cast_step is not None` -- and a card that read the clause that
    #: way would hand out its enters payload again off every reanimation and
    #: every blink, which is a strictly cheaper card than the printed one.
    #:
    #: Both halves are required and neither alone is the sentence. The arrival
    #: cause says the object got here as a *resolving spell*, which a token, a
    #: reanimation and a Show and Tell all fail; `cast_step` says a player
    #: actually **cast** it, which a copy of a permanent spell fails (707.10 --
    #: a copy on the stack was never cast) even though it does resolve.
    #:
    #: Deliberately **not** cleared by `reset_permanent_state`. Nothing off the
    #: battlefield may read it -- the loader confines the clause to an enters
    #: trigger -- except the 603.4 re-check of that trigger's own intervening-if
    #: after the permanent has already left, and there 603.6e wants the
    #: last-known answer, which is the one it kept.
    entered_by_cast: bool = False
    damage: int = 0
    #: Set when damage from a deathtouch source was dealt this turn.
    deathtouched: bool = False
    #: Which zone this card was cast from, recorded by `stack.push_spell`.
    #: Rebound is "if you cast this spell **from your hand**", and that clause
    #: is the loop guard: a rebounded spell is cast from exile, so without it
    #: the card would rebound again every upkeep for ever.
    cast_from_hand: bool = False
    #: The zone this card was cast from, by name, written beside
    #: `cast_from_hand` by `stack.push_spell` -- the only moment it is knowable
    #: (601.2a moves the card to the stack first). Read by a `from_zones`
    #: clause on a `spell_cast` trigger: Klaw, Master of Sound's "whenever you
    #: play a card **from exile**".
    cast_from_zone: str | None = None
    #: Whether this card was **foretold** when it was cast: cast out of exile
    #: while it was a foretold card (`foretold_by` set, 702.143a). Written by
    #: `stack.push_spell` beside `cast_from_zone`, the last moment it is
    #: knowable -- `reset_permanent_state` forgets the foretelling the next
    #: time the card moves (400.7). The card's history, not the price: read by
    #: the `foretold` condition, Haunting Voyage's "if this spell was foretold".
    cast_foretold: bool = False
    #: Which **colours of mana were actually spent** casting this -- sunburst
    #: (702.43a) and converge. Recorded by `pay_mana`, which is the only moment
    #: it is knowable: `ManaPool.spend` decrements six integers and afterwards
    #: one blue mana is indistinguishable from another. Counts mana spent on the
    #: *generic* part too, which is what both keywords say -- a Sunburst artifact
    #: cast for `{4}` off five different lands enters with five counters.
    colors_spent: frozenset[str] = frozenset()
    #: **How much** mana of each colour was spent casting this, in
    #: `COLOR_ORDER`, generic part included -- "if {G}{G} was spent to cast it"
    #: (Wistfulness, Shadowmoor's "if {R}{R} was spent" cycle), read by the
    #: ``mana_spent_of_color`` value. `colors_spent` is the set beside it and
    #: cannot tell one green from two.
    #:
    #: Written by `pay_mana`, and zeroed wherever a cast begins -- `costs.pay`
    #: for a cast's payment, `suspend.cast_for_free` and the madness and
    #: miracle line in `replacements`, which pay nothing that is recorded -- so
    #: a card cast again starts over. Zeroed too by `zones._enter_battlefield`
    #: on any arrival that is not its own resolution: a reanimated or
    #: flickered permanent is a new object that was never cast (400.7).
    #:
    #: **Not** cleared by `reset_permanent_state`, which is where
    #: `mana_spent_origins` goes: an evoked creature's enters trigger re-checks
    #: its intervening-if as it resolves (603.4), and the evoke sacrifice may
    #: have resolved first and put the card in the graveyard.
    mana_spent_by_color: tuple[int, ...] = NO_MANA_BY_COLOR
    #: How much mana was actually **spent** casting this spell, written by
    #: `pay_mana` beside `colors_spent` and at the same instant, for the same
    #: reason: it is knowable exactly once, while the payment is happening.
    #:
    #: "…if **at least four mana was spent** to cast it" -- The Emperor of
    #: Palamecia. Not the printed mana value: a cost reduction, an alternative
    #: cost, a free cast and an additional cost all move what was paid without
    #: moving what is printed, and the card asks about the payment.
    mana_spent: int = 0
    #: "If a creature dealt damage this way would die this turn, exile it
    #: instead." A zone name, replacing the graveyard as this permanent's
    #: destination when it would die. Per-object and turn-scoped -- cleared at
    #: cleanup with the other until-end-of-turn effects, and by
    #: `reset_permanent_state`, so it cannot ride the card out of the zone it
    #: was redirected into.
    dies_to: str | None = None
    #: "Exile it ... **if it would leave the battlefield**" -- unearth, and
    #: embalm's cousins. A zone name replacing this permanent's destination
    #: whichever way it leaves: destroyed, sacrificed, bounced to hand, exiled
    #: by removal, shuffled into a library, sent to the command zone.
    #:
    #: Deliberately **not** `dies_to` with a wider gate, because the lifetimes
    #: differ and that is the whole point. `dies_to` is turn-scoped -- "would
    #: die **this turn**" -- and is cleared at cleanup. This one lasts exactly
    #: as long as the permanent is on the battlefield, so it is cleared only by
    #: `reset_permanent_state`, on the zone change that consumes it. An unearth
    #: replacement that expired at end of turn would let the card be unearthed
    #: again next turn, which is the loop the printed clause exists to close.
    leaves_to: str | None = None
    #: "…become a copy of another target creature you control, **except its name
    #: is Gogo, Mysterious Mime**." A layer-1 copy effect applied *in place*.
    #:
    #: The def id this permanent is currently copying, read by `state.card_of`
    #: -- the one place a permanent's current face is decided, so a copy shows
    #: everywhere at once exactly as a transform does, and no reader of a card
    #: needed changing. `copy_permanent` is a different thing entirely: it makes
    #: a new **token** and never alters the object it points at.
    copying: str | None = None
    #: The def id this permanent was told to enter as a copy of, recorded by
    #: `zones.offer_enters_copy` a moment before the move and consumed by
    #: `_enter_battlefield`, which turns it into `copying` above.
    #:
    #: A field of its own rather than writing `copying` directly, for
    #: `enters_cost_paid`'s reason: `reset_permanent_state` clears `copying` --
    #: a permanent that leaves the battlefield stops being a copy of anything --
    #: and it runs during the very move this answer has to survive.
    enters_copy_of: str | None = None
    #: The copy effect a token copy is created under (`CopiableValues.effect`),
    #: written by `primitives.create_token` for `copy_permanent`'s copy of a
    #: permanent that was itself copying something, and applied by
    #: `zones.move_object` as the token arrives -- before its replacements and
    #: enters-triggers are read, so the token is never seen as the copier's
    #: printed card. A field of its own for `enters_copy_of`'s reason: the
    #: arrival's `reset_permanent_state` clears `copying`.
    enters_copy_effect: Mapping[str, Any] | None = None
    #: Whether `copy_overrides` were set by the same effect that set `copying`:
    #: a token copy of a permanent that was copying something, whose own
    #: exception ("…except it's 1/1", the copied token's inherited one) sits on
    #: top of the copy it inherited (707.9b). `live_copy_overrides` keeps such
    #: overrides while `copying` holds; a later copy effect clears the flag,
    #: because it overwrites every copiable value (613.2a).
    copy_overrides_with_copy: bool = False
    #: The name the copy keeps, for the "except its name is…" clause. `None`
    #: takes the copied card's own name, which is the ordinary case.
    copying_name: str | None = None
    #: Keywords the copy carries as part of its copiable values (707.9b) -- the
    #: "…except it has **haste and dethrone**" of Dack's Duplicate, written by
    #: `zones._enter_battlefield` from a `self_enters_as_copy` replacement's
    #: ``except_``. Read by `GameState.card_of` beside `copying_name`, so the
    #: keywords are on the copied face itself and every reader sees them; and
    #: cleared with `copying`, because an exception to a copy ends when the
    #: copy does.
    copying_keywords: frozenset[str] | None = None
    #: Supertypes the copy does *not* take (707.9b) -- Spark Double's "…and it
    #: isn't legendary". Beside `copying_keywords` and for its reasons: written
    #: by `zones._enter_battlefield` from the replacement's ``except_``, read by
    #: `GameState.card_of` into the copied face so the legend rule never sees a
    #: Legendary, and cleared with `copying`.
    copying_remove_supertypes: frozenset[str] | None = None
    #: Card types the copy carries *in addition to* the copied ones (707.9b) --
    #: Phyrexian Metamorph's "…except it's an artifact in addition to its other
    #: types". Written, read and cleared beside `copying_keywords`, for its
    #: reasons.
    copying_add_types: frozenset[str] | None = None
    #: The card types the copy has *instead of* the copied ones (707.9b) --
    #: Machine God's Effigy's "…except it's an artifact", with no "in addition
    #: to its other types". `GameState.card_of` replaces the copied face's
    #: types with these and drops every subtype of a type it no longer has
    #: (205.1b), so the copy of a Bear is a bare Artifact. Written, read and
    #: cleared beside `copying_add_types`, for its reasons.
    copying_set_types: frozenset[str] | None = None
    #: Creature and other subtypes the copy carries *in addition to* the copied
    #: ones (707.9b) -- Vizier of Many Faces' "…it's a Zombie in addition to
    #: its other types", Deceptive Frostkite's Dragon. Written, read and
    #: cleared beside `copying_add_types`, for its reasons.
    copying_add_subtypes: frozenset[str] | None = None
    #: The colours the copy has *instead of* the copied ones (707.9b) --
    #: Vizier of Many Faces' "…it's white". Written, read and cleared beside
    #: `copying_add_types`, for its reasons.
    copying_colors: frozenset[str] | None = None
    #: Whether the copy has no mana cost (707.9b) -- Vizier of Many Faces'
    #: "…the token has no mana cost". `GameState.card_of` gives the copied
    #: face an empty `ManaCost`, so its mana value is 0 and it matches no
    #: printed-cost filter (202.1b). Written, read and cleared beside
    #: `copying_add_types`, for its reasons.
    copying_no_mana_cost: bool = False
    #: Supertypes the copy carries *in addition to* the copied ones (707.9b) --
    #: Sarkhan, Soul Aflame's "…and it's legendary in addition to its other
    #: types". Written by `become_copy` from its ``except_.add_supertypes``,
    #: and by a `self_enters_as_copy` replacement from its own (Ezri Dax, Newly
    #: Joined's "…she's a legendary Trill in addition to her other types"), and
    #: read and cleared beside `copying_remove_supertypes`, for its reasons.
    copying_add_supertypes: frozenset[str] | None = None
    #: The base power and toughness the copy has *instead of* the copied ones
    #: (707.9b) -- Cephalid Facetaker's "…except it's 1/4". Written by
    #: `become_copy` from its ``except_.power`` and ``except_.toughness``, on
    #: the copied face, so a layer-7b set, counters and pumps all start from
    #: the 1/4. Read and cleared beside
    #: `copying_add_supertypes`, for its reasons.
    copying_power: int | None = None
    copying_toughness: int | None = None
    #: Positions in this permanent's **own** printed ``abilities`` that the copy
    #: keeps as part of its copiable values (707.9b) -- Kimahri, Valiant
    #: Guardian's "…except its name is Kimahri, Valiant Guardian and it has
    #: vigilance **and this ability**". Written by `become_copy` from its
    #: ``except_.keep_abilities``, read by `GameState.card_of`, which appends
    #: them after the copied face's abilities so the copied indices never move,
    #: and cleared beside `copying_keywords`, for its reasons.
    copying_own_abilities: tuple[int, ...] | None = None
    #: Positions in this permanent's ``grantable_abilities`` that the copy has
    #: as part of its copiable values (707.9b) -- Machine God's Effigy's
    #: "…except it's an artifact **and it has "{T}: Add {U}."**". The quoted
    #: ability is not one the copied card prints and not a layer-6 grant: it
    #: is on the copied face itself, so no ability-removing effect sees it as
    #: granted. Written by `_enter_battlefield` from a `self_enters_as_copy`
    #: replacement's ``except_.add_abilities``, read by `GameState.card_of`,
    #: which appends the abilities after the copied face's (and any kept own
    #: ones), and cleared beside `copying_own_abilities`, for its reasons.
    copying_add_abilities: tuple[int, ...] | None = None
    #: "…**become a legendary Equipment artifact named Everflame, Heroes'
    #: Legacy**" -- The Irencrag. A name written onto the object by a resolving
    #: effect and read by `GameState.card_of`, the one place a permanent's
    #: current face is decided.
    #:
    #: Separate from `copying_name`, which is a *copy* effect's 706.2 override
    #: and only means anything beside `copying`. This one renames the card the
    #: permanent already is, with nothing copied at all.
    #:
    #: Cleared by `reset_permanent_state`: a permanent that left the
    #: battlefield is a new object (400.7) and answers to its printed name
    #: again.
    renamed_to: str | None = None
    #: "…and **loses all other abilities**" -- The Irencrag. Written by a
    #: resolving effect and read by `characteristics._derived_abilities`, the
    #: one place that decides which abilities a permanent has.
    #:
    #: A field rather than the `lose_all_abilities` **static**, which is the
    #: only shape that existed and is the wrong one here: a static is gathered
    #: off the printed face and applies from the moment the permanent enters, so
    #: written on The Irencrag it would strip "{T}: Add {C}" before any legendary
    #: creature ever arrived -- a different and strictly worse card, and no
    #: `condition` can gate it on a transformation the engine has no flag for.
    #:
    #: Cleared by `reset_permanent_state`: a permanent that left the battlefield
    #: is a new object (400.7) with its printed abilities back.
    lost_all_abilities: bool = False
    #: Whether the copy above expires at cleanup. Clone copies permanently;
    #: Gogo copies "until end of turn", and only that form is cleared.
    copying_until_eot: bool = False
    #: When this card reached a graveyard, and from where -- Banon, the
    #: Returners' Leader: "cards in your graveyard that were put there **from
    #: anywhere other than the battlefield this turn**".
    #:
    #: Per card, which is the whole point: `TurnLedger.cards_to_graveyard` is a
    #: bare integer across every graveyard at the table and retains neither
    #: which cards arrived nor where they came from, so a selector reading it
    #: could only ever see the whole yard -- and Banon would recur a creature
    #: that died in combat five turns ago.
    #:
    #: Set by `zones.move_object` on the way in and left alone afterwards.
    #: `reset_permanent_state` does not clear it, because a card that leaves the
    #: graveyard has no use for it and one that comes back is written again.
    graveyard_turn: int = -1
    graveyard_from: str | None = None
    #: **What put it there** -- the `cause` of that same move, written beside
    #: the two above. "Cards in your graveyard **you've surveilled this turn**"
    #: (Eye of Duskmantle) is ``"surveil"`` here with `graveyard_turn` the
    #: current turn, read by `surveilled_this_turn`.
    #:
    #: Per card for Banon's reason: `EventType.SURVEILLED` says how many cards a
    #: surveil binned and never which. And self-clearing for the same reason:
    #: a card that leaves the graveyard and comes back is a new object (400.7),
    #: and its arrival writes all three fields again.
    graveyard_cause: str | None = None
    #: Which **permanents' mana abilities made the mana that paid for this** --
    #: Path of Ancestry, Opal Palace, "when that mana is spent". Recorded by
    #: `pay_mana` alongside `colors_spent`, for the same reason and at the same
    #: instant: the pool holds six integers and the permanent that made a pip is
    #: unrecoverable the moment the pip is gone.
    mana_sources_spent: frozenset[int] = frozenset()
    #: **What** those permanents were -- "if mana from a Treasure was spent to
    #: cast it" (Smaug, Wicked Worm). The class-of-permanents twin of the oid
    #: set above, and it cannot be derived from it: the Treasure is sacrificed
    #: to make the mana, and `sba._tokens_and_attachments` pops the token out of
    #: `state.objects` before the spell is ever on the stack, so every oid in
    #: `mana_sources_spent` that named a Treasure resolves to nothing by the
    #: time a trigger asks. Snapshotted onto the pip at
    #: `characteristics.mana_source_traits` and carried here by `pay_mana`.
    #:
    #: Unioned rather than assigned, for `uncounterable_mana_spent`'s reason: a
    #: cast pays in more than one call when it has an additional cost, and a
    #: spell partly paid for with Treasure mana was paid for with Treasure mana.
    mana_spent_traits: frozenset[ManaOrigin] = frozenset()
    #: The same memory **per unit of mana** spent casting this -- "for each
    #: mana from a Desert spent to cast this spell" (Cataclysmic Prospecting) --
    #: one `ManaOrigin` per pip, which the set above cannot count: two mana from
    #: one Desert are one entry there. Accumulated by `pay_mana` across a cast's
    #: payments, read by the ``mana_spent_from`` value. Cleared by
    #: `reset_permanent_state`, and carried across the move onto the battlefield
    #: by `zones.move_object`, so it describes this object's own cast: the
    #: permanent a spell becomes still knows it, a card cast again starts over.
    mana_spent_origins: tuple[ManaOrigin, ...] = ()
    #: The turn this card was **drawn**, or -1 if it never was. "Choose two
    #: cards in your hand drawn this turn" -- Sylvan Library.
    #:
    #: `GameState.cards_drawn_this_turn` is the near miss and is a per-player
    #: integer: it says how many, and no selector can ask *which*. This is the
    #: same fact per card, and it has to be recorded as the card is drawn --
    #: nothing about a card in hand afterwards distinguishes one drawn this turn
    #: from one that has sat there since the opening hand.
    #:
    #: The turn rather than a flag, so it needs no clearing: a mark that had to
    #: be reset would be one more thing for a turn boundary to forget, and a
    #: stale `true` reads as a card drawn this turn that was not.
    drawn_turn: int = -1
    #: Whether any mana spent casting this carried Cavern of Souls' rider --
    #: "…and that spell can't be countered". Written by `costs.pay_mana` beside
    #: `mana_sources_spent`, at the same instant and for the same reason: the
    #: pool holds six integers and a pip's rider is gone the moment it is spent.
    #:
    #: Distinct from `CardDef.uncounterable`, which is a spell saying it about
    #: itself. This one is what somebody *else* said about it, exactly as
    #: `granted_rebound` is to `CardDef.rebound`.
    uncounterable_mana_spent: bool = False
    #: Keywords the mana that paid for this **spell** owes the **permanent** it
    #: is about to become -- Arena of Glory's "if that mana is spent on a
    #: creature spell, it gains haste until end of turn". Written by
    #: `costs.pay_mana` beside `uncounterable_mana_spent` and read by
    #: `zones._enter_battlefield`, which empties it as it hands the keywords over
    #: as `until_eot` grants.
    #:
    #: A staging field and not the grant itself, which is the whole difficulty of
    #: the printed line: the spell on the stack and the permanent are one object
    #: (400.7 notwithstanding), and `reset_permanent_state` clears
    #: `granted_keywords` and `until_eot` on the way in -- so haste written onto
    #: the spell is wiped exactly as the creature arrives, which looks right for
    #: the length of one test that never attacks. `move_object` carries this one
    #: across that reset, and **only** when the destination is the battlefield:
    #: a countered creature spell must not keep the promise in its graveyard and
    #: cash it on a later cast.
    mana_granted_keywords: set[str] = field(default_factory=set)
    #: "If you cast a creature spell this way, it gains haste and "At the
    #: beginning of the end step, sacrifice this creature."" (Strago and Relm).
    #: `mana_granted_keywords`' twin for a free cast made by an effect, staged
    #: and carried the same way -- across `reset_permanent_state` only to the
    #: battlefield -- and granted for as long as the permanent lasts rather than
    #: until end of turn. See `structs.CastRider`.
    cast_rider: CastRider | None = None
    #: "…that creature enters with two additional +1/+1 counters on it" (Yuna,
    #: Grand Summoner): counters promised to the **spell** by
    #: `spell_enters_with_counters`, staged and carried like
    #: `mana_granted_keywords` -- across `reset_permanent_state` only to the
    #: battlefield -- and added to the arrival's one placement by
    #: `zones._enter_battlefield`, which empties it.
    cast_enters_with: dict[str, int] = field(default_factory=dict)
    #: Opal Palace's "…enters with a number of additional +1/+1 counters on it
    #: equal to the number of times it's been cast from the command zone this
    #: game": the counter kinds a `mana_grant` promised the spell, staged and
    #: carried like `cast_enters_with` and counted only as it arrives, off
    #: `Player.commander_tax`, which by then holds this cast.
    cast_enters_with_command_casts: tuple[str, ...] = ()
    #: "Whenever you cast a Vampire creature spell, it gains **bloodthirst 3**"
    #: (Bloodlord of Vaasgoth): the bloodthirst a `grant_bloodthirst` gave the
    #: spell, staged and carried like `cast_enters_with` and judged only as it
    #: arrives (702.54a) -- an opponent dealt damage after the trigger resolved
    #: and before the spell did still counts. Instances add (702.54c).
    cast_bloodthirst: int = 0
    #: Rebound **granted to a spell that does not print it** -- Ojer Pakpatiq's
    #: "whenever you cast an instant spell from your hand, it gains rebound".
    #: Read beside `card.rebound` in `_place_after_resolution`, exactly as
    #: `playable_exiles` is read beside `card.graveyard_cast_exiles`: the card
    #: field is what a spell says about itself and this is what somebody else
    #: said about it, and the resolution rider cannot tell the difference.
    #:
    #: Set on the **spell's object while it is still on the stack**, which is
    #: the only window there is -- the rider is consulted during resolution and
    #: the stack list is popped by the time an effect could reach it afterwards.
    granted_rebound: bool = False
    #: "Exile that spell instead of putting it into your graveyard as it
    #: resolves. If you do, it becomes plotted." (Lilah, Undefeated Slickshot.)
    #:
    #: The same slot and the same window as `granted_rebound`: written on the
    #: spell's object while it is still on the stack, read by
    #: `_place_after_resolution`, and turned into the plotted permission after
    #: the move -- because `reset_permanent_state` runs on the way to exile and
    #: would wipe a permission set before it, which is what `rebound_by` and
    #: `exiled_by` both discovered first.
    granted_plot: bool = False
    #: "…you may exile that spell instead of putting it into its owner's
    #: graveyard as it resolves" -- Forger's Foundry, whose second ability casts
    #: "from among cards exiled with this artifact". The oid of the permanent
    #: the exile is linked to, written on the spell's object while it is on the
    #: stack (`granted_plot`'s slot), read by `_place_after_resolution`, and
    #: turned into the `exiled_by` link after the move.
    exile_on_resolution_by: int | None = None
    #: "Return Haunting Imitation to its owner's hand." The resolving instant
    #: or sorcery's own instruction, written on its object by the
    #: `return_self_to_hand_on_resolution` op while its effects run and carried
    #: out by `_place_after_resolution` as the last step of that resolution.
    returns_to_hand_on_resolution: bool = False
    #: "As an additional cost to cast this spell, you may exile a creature card
    #: from your graveyard" -- Redemptor Dreadnought, whose attack trigger reads
    #: "if a card is exiled with it". The cards a spell's `exile_from_graveyard`
    #: cost with ``link`` exiled, waiting for the permanent the spell becomes:
    #: the link is to that permanent (607.2a), so nothing is linked while the
    #: spell is on the stack, and a spell that is countered links nothing.
    #: Written by `costs.pay` while the card is still being cast, carried across
    #: the stack-to-battlefield move by `move_object` (`cast_enters_with`'s
    #: route) and turned into the `exiled_by` link there; emptied by
    #: `reset_permanent_state` on every other move.
    cast_exile_links: list[int] = field(default_factory=list)
    #: "As this land enters, you may pay 3 life." Whether the controller took
    #: that offer, answered just before the move and read by the enters
    #: replacements a moment later. Deliberately survives
    #: `reset_permanent_state` -- see the note there -- and is cleared by
    #: `_enter_battlefield` once it has been read.
    enters_cost_paid: bool = False
    #: "If this artifact would enter, you may discard a land card instead."
    #: Whether the controller took *that* offer -- Mox Diamond's, and not
    #: `enters_cost_paid`'s. Two fields because the two answers mean opposite
    #: things: a paid `unless_cost` cancels a modification and the permanent
    #: arrives either way, where a paid `instead_cost` is the only thing that
    #: lets the arrival happen at all.
    #:
    #: Recorded by `zones.offer_enters_replacement` just before the move and
    #: read by `move_object` itself, not by `_enter_battlefield`: by the time
    #: that runs the permanent is already on the battlefield, and the whole
    #: point of the clause is that an unpaid arrival never gets there.
    #:
    #: ``False`` is therefore the answer for "nobody was asked" as well as for
    #: "asked and declined", and they are deliberately the same answer -- an
    #: arrival that reached `move_object` without the offer being made is one
    #: nobody paid for, which is the printed card's own worst branch rather
    #: than a permanent that quietly enters for free.
    #:
    #: Survives `reset_permanent_state` for `enters_cost_paid`'s reason -- that
    #: reset runs during the very move this answer has to be read in.
    enters_replacement_paid: bool = False
    #: Riot (702.113): which half of "a +1/+1 counter or haste" this arrival's
    #: controller chose, ``"counter"`` or ``"haste"``.  Recorded by
    #: `zones.offer_riot_choice` just before the move and read -- and cleared --
    #: by `_enter_battlefield`, beside `enters_cost_paid` and `enters_copy_of`
    #: and for their reason: the answer belongs to *this* arrival, and a
    #: permanent that leaves and comes back is a new object (400.7) whose
    #: controller has not been asked anything.
    #:
    #: A field rather than a counter placed at the offer site, because 614.1c is
    #: the whole point of the keyword: the creature is never on the battlefield
    #: at its printed size, so the counter has to land inside the arrival, in
    #: `_enter_battlefield`, before the ENTERS_BATTLEFIELD event goes out.
    #: ``None`` is "riot never applied here", which is also what an arrival on a
    #: route that cannot stop to ask records -- a token, whose creation is not a
    #: generator.
    #:
    #: Survives `reset_permanent_state` for `enters_cost_paid`'s reason: that
    #: reset runs during the very move this answer has to be read in.
    riot_choice: str | None = None
    #: Read ahead (702.155): the chapter number this arrival's controller chose,
    #: recorded by `zones.offer_read_ahead` just before the move and read -- and
    #: cleared -- by `_enter_battlefield`, which puts that many lore counters on
    #: in place of the one every Saga enters with, and tells `sagas.entered`
    #: which chapters were skipped. ``None`` is "nobody was asked", which enters
    #: the Saga at chapter I: a token, or an arrival on a route that cannot stop.
    #:
    #: Survives `reset_permanent_state` for `riot_choice`'s reason.
    read_ahead_chapter: int | None = None
    #: What a `self_enters_with_counters` replacement's ``as_enters`` effects
    #: bound -- Sin, Unending Cataclysm's "the number of counters removed this
    #: way". Recorded by `zones.offer_as_enters_effects` just before the move,
    #: keyed by the replacement's index on the card, and read -- and cleared --
    #: by `_enter_battlefield` as the bindings its ``amount`` is evaluated
    #: with. ``None`` is "nobody was asked": the effects did not happen, so
    #: the amount reads every name as unbound.
    #:
    #: Survives `reset_permanent_state` for `riot_choice`'s reason.
    as_enters_bindings: dict[int, dict[str, Any]] | None = None
    #: The host an Aura put onto the battlefield without being cast will enchant
    #: (303.4f): a permanent's oid, or a seat in `enters_attached_to_player`.
    #: Recorded by `zones.offer_aura_host` just before the move and read -- and
    #: cleared -- by `_enter_battlefield`, which attaches the Aura as it enters.
    #: ``None`` in both is "nobody was asked", which is the cast path (the
    #: spell's target is the host, `stack._attach_aura`) and every arrival
    #: whose effect names the host itself with a following `attach`.
    #:
    #: Survives `reset_permanent_state` for `riot_choice`'s reason.
    enters_attached_to: int | None = None
    enters_attached_to_player: int | None = None
    #: The player owed a free cast at their next upkeep -- rebound (702.87a).
    #: Written on the *exiled card* rather than anywhere else, the way
    #: `suspended_by` is, because the thing waiting is the card itself.
    rebound_by: int | None = None
    #: Regeneration shields (701.15): "the **next** time this permanent would be
    #: destroyed this turn, instead …". A count rather than a boolean, because
    #: "regenerate it twice" is two shields and each is spent by one
    #: destruction. Cleared at cleanup with the rest of the until-end-of-turn
    #: state -- it is one of the few things whose whole content is that it
    #: expires.
    regeneration_shields: int = 0
    counters: dict[str, int] = field(default_factory=dict)
    attached_to: int | None = None
    #: What this was attached to a moment ago -- last-known information for the
    #: leave-the-battlefield events. `zones.move_object` calls `_detach_all`
    #: *before* it fires LEAVES_BATTLEFIELD and DIES, so by the time a "whenever
    #: equipped creature dies" trigger is matched the Equipment is attached to
    #: nothing and `attached_to` can never be the answer. Written only by
    #: `_detach_all` and cleared by `attach`; a stale value is harmless because
    #: oids are never reused, so it can only ever match the object it named.
    last_attached_to: int | None = None
    #: When this became attached to what it is attached to -- 613.7e gives an
    #: Aura, Equipment or Fortification a **new timestamp** as it becomes
    #: attached. Written by `primitives.attach` from `GameState.alloc_timestamp`,
    #: and read by the Role rule (704.5y), which keeps the newest Role. Zero on
    #: anything never attached; stale once detached, which is harmless because
    #: nothing reads it for an object that is not attached.
    attached_timestamp: int = 0
    #: When this object entered the zone it is in (613.7), from
    #: `GameState.alloc_timestamp` and so comparable with every `TempEffect`
    #: timestamp, `attached_timestamp` and `granted_keyword_at`. Written by
    #: `zones._add_to_zone`; phasing in is not a zone change and keeps it.
    #: Read by `characteristics.static_timestamp` to order a timestamped
    #: keyword removal (`lose_keyword_timestamped`) against the grants around
    #: it. Zero on an object that has never moved, which is older than
    #: anything that has.
    timestamp: int = 0
    #: When this permanent last **changed controller** (800.4a), from
    #: `GameState.alloc_timestamp`. Written by `primitives.change_control`, the
    #: steal and the handback alike, and never by a zone change: arriving is
    #: `timestamp`'s to record, so "when it came under its controller's
    #: control" is the later of the two (`came_under_control_at`). A stale value
    #: from an earlier trip is harmless for that reason -- the arrival that ended
    #: the trip has a newer `timestamp`. Read by the
    #: `came_under_control_since_last_upkeep` condition (echo, 702.30a).
    control_timestamp: int = 0
    #: When a keyword counter of each kind was last put on this permanent
    #: (613.7), written by `primitives.add_counters`. A kind missing here
    #: arrived with the permanent ("enters with") and reads as `timestamp`.
    #: Cleared with the counters by `reset_permanent_state`.
    keyword_counter_at: dict[str, int] = field(default_factory=dict)
    #: **The player this Aura enchants** -- "Enchant opponent" (Overencumbered),
    #: "Enchant player" (Sleeper's Robe). 303.4a lets an Aura's enchant ability
    #: name a *player*, and 704.5n is the state-based action that follows: an
    #: Aura attached to an illegal **object or player**, or to nothing at all, is
    #: put into its owner's graveyard.
    #:
    #: A field of its own rather than a second meaning for `attached_to`, and
    #: that is forced rather than tidy: a player id and an oid are both `int`,
    #: so one field holding either could not be read without a discriminator on
    #: every single reader. `attached_to` is consulted by the characteristics
    #: layer, the `attached` selector and trigger filters, `_detach_all`, the
    #: phasing rules and bestow, and each of those means "the *permanent* I am
    #: on"; a seat number arriving in that field would be an oid pointing at
    #: some unrelated object -- silently, and differently in every game.
    #:
    #: The two are mutually exclusive: an Aura is attached to exactly one thing
    #: (301.5c's shape for Equipment, 303.4 for Auras), so `attach` and
    #: `attach_to_player` each clear the other's link.
    #:
    #: There is no `last_attached_to_player`. That field exists for the
    #: leave-the-battlefield events, which `_detach_all` clears the link before
    #: firing; a player does not leave the battlefield, so nothing detaches this
    #: on the way out and `attached_to_player` is still readable when the Aura's
    #: own dies trigger is matched.
    attached_to_player: int | None = None
    until_eot: list[TempEffect] = field(default_factory=list)
    #: What ``until_eot`` held a moment before this object left the battlefield.
    #: Last-known information, in the same style as `last_attached_to`:
    #: `move_object` calls `reset_permanent_state` -- which empties `until_eot` --
    #: *before* it fires LEAVES_BATTLEFIELD and DIES, so a triggered ability
    #: granted until end of turn is gone by the time its own death event goes
    #: out. Malakir Rebirth is the whole card: "that creature gains 'when this
    #: creature dies, return it to the battlefield'".
    #:
    #: Written by `move_object` and cleared as the object next enters the
    #: battlefield, so it can only ever answer for the departure it describes.
    left_with: tuple[TempEffect, ...] = ()
    #: Whether the departure `left_with` describes was a **face-down**
    #: permanent's (707.2): one with no abilities, whose hidden card's own
    #: leave-the-battlefield triggers therefore do not look back at it. Written
    #: by `move_object` on every move, so it answers only for the last one.
    left_face_down: bool = False
    #: The copiable values the departure `left_with` describes had (707.2):
    #: the copy effect it was under and its creating exception, as
    #: `copiable_values` answered a moment before `reset_permanent_state`
    #: cleared them. Read by `copy_permanent`, whose copy of a permanent that
    #: has left uses them (608.2h): Ashling, the Limitless's "create a token
    #: that's a copy of **it**" of a sacrificed Omni-Changeling that was
    #: copying something. Written by `move_object` on every move, so a card
    #: that has moved again since -- embalm's exile cost, Mimic Vat's exile --
    #: answers ``None`` and is copied as the card it now is.
    left_copiable: CopiableValues | None = None
    #: Set once "it becomes monstrous"; the whole point of the word is that it
    #: only happens once, so the ability checks this before doing anything.
    monstrous: bool = False
    #: **A Class's level** (716). Every permanent enters at level 1 (716.3) and
    #: only a "{cost}: Level N" ability raises it -- through the `become_level`
    #: op -- so on anything that is not a Class it is 1 for ever and gates
    #: nothing.
    #:
    #: A property of the permanent, and **not a counter**: proliferate cannot
    #: reach it, `move_counters` cannot take it, and "remove all counters" leaves
    #: it alone. Not a copiable value either (707.2), so a token copy of a
    #: level-3 Class is a fresh object at level 1.
    #:
    #: Set back to 1 as the object *enters* the battlefield
    #: (`zones._enter_battlefield`) rather than cleared by
    #: `reset_permanent_state` on the way out. The difference is last known
    #: information: a leaves-the-battlefield trigger is collected off the object
    #: after it has left (603.10a), and it has to see the abilities the Class had
    #: at the level it had.
    class_level: int = 1
    #: **A Case's solved designation** (719.3d). Set only by the `solve` op --
    #: which the loader supplies on a Case's "To solve —" line -- and read by
    #: `Ability.present_on` for the "Solved —" abilities (719.3c).
    #:
    #: A designation and not a copiable value (707.2), so a token copy of a
    #: solved Case is a fresh, unsolved one; and lost as the object changes
    #: zones (400.7). Cleared as the object *enters* the battlefield, for
    #: `class_level`'s last-known-information reason.
    solved: bool = False
    #: One-way words a permanent has become: ``renowned``, and whatever the next
    #: set prints. Generic where `monstrous` is a field of its own, because the
    #: pattern turned out to repeat and each new adjective would otherwise be a
    #: boolean, a condition leaf and an op -- three edits to say one word.
    #:
    #: `monstrous` is deliberately *not* folded in here: it carries a
    #: `became_monstrous` event and an op that reads it, and rewriting a shipped
    #: mechanic to prove a point about tidiness is not what this is for.
    flags: set[str] = field(default_factory=set)
    #: "Those creatures don't untap during their controllers' untap steps for as
    #: long as you control this creature" -- the oid of the permanent holding
    #: them down.  The untap step clears it once that permanent is gone, which is
    #: what makes the lock end with its source rather than lasting forever.
    frozen_by: int | None = None
    #: Whose suspended card this is, while it waits in exile with time counters.
    #: Survives zone changes only in the sense that it is cleared when the card
    #: is finally cast -- see `engine/suspend.py`.
    suspended_by: int | None = None
    #: Whose foretold card this is, while it waits face down in exile, and the
    #: turn it was put there. Both are needed: 702.143a says "on a **later**
    #: turn", so a card foretold and cast on the same turn would be the printed
    #: cost paid in two instalments with the discount thrown in.
    #: Soulbond (702.94a): the creature this one is paired with. Symmetric --
    #: both objects carry the link -- because "as long as this creature is
    #: paired" is asked of *either* of them, and a one-sided link would make
    #: only one of the two buffed.
    #:
    #: Not `attached_to`, which is one-way, is read by `attached` filters as
    #: "the thing I am on", and carries the state-based action that bins an Aura
    #: attached to nothing. A pair is neither attached nor doomed by breaking.
    paired_with: int | None = None
    #: **Face down** (707.2). A permanent whose *derived* characteristics are a
    #: 2/2 colourless creature with no name, no other types and no abilities,
    #: with the real card still underneath -- morph, megamorph and manifest.
    #:
    #: Distinct from a card hidden **in exile**, which is `revealed_to` and is
    #: what foretell needed: hiding a card nobody can interact with is not
    #: showing it, while a face-down permanent is a characteristics problem.
    #:
    #: Cleared by `reset_permanent_state`: a face-down permanent that leaves the
    #: battlefield is revealed, and one that comes back is a new object.
    face_down: bool = False
    #: Cloaked (701.61a) rather than merely manifested. The shell is the same
    #: 2/2 in both, and the only difference is the **ward {2}** the cloak rule
    #: puts on it -- which comes from the rule, not from the card underneath, so
    #: it cannot live on either and has to be a flag the engine reads.
    cloaked: bool = False
    #: Put face down by **manifest** or cloak (701.34a, 701.61a), the one route
    #: whose shell turns up for the hidden creature card's own mana cost
    #: (701.34c). A card cast face down, or returned face down by
    #: `return_from_graveyard`, turns up only for a morph or disguise cost it
    #: has (702.37e, 702.168d); without one it stays face down.
    manifested: bool = False
    #: Cast face down with disguise (702.168a): the shell has cloak's ward {2}
    #: for the same reason. Set as the face-down spell resolves, and not by
    #: manifesting a disguise card, which gets no ward (701.34).
    disguised: bool = False
    #: Set on the resolving spell and read a moment later by
    #: `_place_after_resolution`, because `reset_permanent_state` clears
    #: `face_down` on the way onto the battlefield. Identity state, like
    #: `cast_kicked`, so it survives that reset.
    pending_face_down: bool = False
    #: Cipher (702.99a): the creature this exiled card is **encoded on**. Haunt's
    #: link pointed a third way -- the card in exile names a creature, and the
    #: card is what has to notice that creature connecting. The two are separate
    #: fields rather than one "linked_to", because a card could in principle be
    #: both and because the triggers that read them ask different questions.
    encoded_on: int | None = None
    #: Haunt (702.55a): the creature this exiled card is haunting. The link
    #: points at the **victim**, which is the opposite direction from
    #: `exiled_by`, and it has to: haunt's second trigger fires when the
    #: *haunted* creature dies, and the haunting card is the thing that has to
    #: still be somewhere to notice.
    haunting: int | None = None
    foretold_by: int | None = None
    foretold_turn: int = -1
    #: A creature cast off suspend has haste.  Not an until-end-of-turn effect:
    #: it lasts as long as the permanent does, which is the only reason suspend
    #: is ever better than simply waiting.
    hasted_by_suspend: bool = False
    #: Keywords granted for as long as this permanent lasts -- riot's "or with
    #: haste". Deliberately *not* an `until_eot` `TempEffect`: those are wiped
    #: at cleanup, and a riot creature that lost its haste at end of turn would
    #: be indistinguishable from one that took the counter. Reset with the rest
    #: of the battlefield state, because a permanent that leaves and returns
    #: makes the choice again.
    granted_keywords: set[str] = field(default_factory=set)
    #: When each of `granted_keywords` was granted (613.7), so a later "loses
    #: all abilities" takes the earlier ones and leaves the later ones. A
    #: keyword missing here -- riot's haste, written as the permanent arrives --
    #: reads as 0, older than anything.
    granted_keyword_at: dict[str, int] = field(default_factory=dict)
    #: The same thing for a whole ability: "It gains 'when this creature dies,
    #: draw a card'", with no printed duration -- Clavileño. Stored as the same
    #: `TempEffect` pointer `until_eot` holds, so `granted_abilities` reads both
    #: alike, but kept out of the list `clear_until_eot` sweeps. A grant with no
    #: "until end of turn" on it lasts as long as the permanent does, and one
    #: that wore off at cleanup would be a strictly weaker card.
    granted_abilities_permanent: list[TempEffect] = field(default_factory=list)
    #: Exhaust (702.177): the indices of this object's exhaust abilities that
    #: have been activated. "Activate each exhaust ability only once" is a limit
    #: on the *object*, not the turn, so it lives here rather than on
    #: `TurnLedger` -- and it is cleared by `reset_permanent_state`, because a
    #: permanent that changed zones is a new object (400.7) whose exhaust
    #: abilities have never been activated. Written by `Game._activate` the
    #: moment the activation happens, read by `legality`.
    exhausted: set[int] = field(default_factory=set)
    #: The same thing for an animation: "Target artifact or creature ... becomes
    #: a green Elk creature with base power and toughness 3/3" -- Oko, Thief of
    #: Crowns, which prints no duration. `TempEffect(kind="animate")` entries
    #: kept out of `until_eot` so cleanup does not sweep them, and read by
    #: `characteristics._compute` together with the timed ones in timestamp
    #: order. Reset with the rest of the battlefield state: an Elk that is
    #: blinked comes back as what it was printed as (400.7).
    animations: list[TempEffect] = field(default_factory=list)
    #: "That land doesn't untap during its controller's next untap step."  A
    #: *one-shot*, cleared by the untap step it skips -- unlike `frozen_by`,
    #: which holds for as long as its source is on the battlefield.  Two
    #: different lifetimes, so two different fields.
    skip_next_untap: bool = False
    #: Seats that have been *shown* this card while it sits in a hidden zone.
    #: "Look at target player's hand" (Glasses of Urza) is private information:
    #: it is not `reveal`, which is public and tells the whole table. Recorded
    #: on the card rather than as an event, because what a player is entitled to
    #: see has to be answerable every time `player_view` is built, not only in
    #: the instant the ability resolved.
    #:
    #: Cleared by `reset_permanent_state`: a card that changes zones is a new
    #: object, and having seen a card in somebody's hand does not entitle you to
    #: keep seeing it after it has been played and bounced back.
    revealed_to: set[int] = field(default_factory=set)
    #: Exiled **face down** (Necropotence): in exile, and shown to nobody but
    #: the seats in `revealed_to`.
    #:
    #: A separate flag rather than "empty `revealed_to` means hidden", because
    #: an empty set is the default for every card in every zone and exile is
    #: otherwise a **public** zone -- `player_view` sends it in full to the whole
    #: table. Without a flag saying which of the two an empty set means, a
    #: face-down exile is indistinguishable from an ordinary one and the words
    #: are inert.
    #:
    #: Distinct from `face_down`, which is the 707 morph/manifest state of a
    #: permanent on the battlefield: a card in exile has no characteristics to
    #: hide behind, so what this buys is privacy and not identity.
    #:
    #: Cleared by `reset_permanent_state` with `revealed_to`, for its reason: the
    #: card that comes back to hand is a new object and carries none of this.
    hidden_in_exile: bool = False

    # -- identity flags, preserved across zone changes ------------------------
    is_token: bool = False
    is_commander: bool = False
    #: Set on an **emblem** (114): the index into ``emblems`` of the card named
    #: by ``def_id``, which is the card whose effect created it. An emblem is an
    #: object in its owner's command zone with abilities and no other
    #: characteristics; `GameState.card_of` returns that entry, so its triggers,
    #: its name and its text reach every reader through the one funnel. Nothing
    #: moves an emblem and nothing removes one, so this is never cleared.
    emblem: int | None = None

    # -- stack state ----------------------------------------------------------
    #: Set while this object is a spell on the stack (its StackItem id).
    stack_id: int | None = None
    #: The X paid when this object was cast.  Survives resolution so that
    #: "enters with X counters" triggers can read it; reset only on a new cast.
    cast_x: int = 0
    #: Whether the kicker was paid when this object was cast.  Same contract
    #: as ``cast_x`` and for the same reason: Slinn Voda's "When this
    #: creature enters, **if it was kicked**" is an ETB trigger, and by then
    #: the StackItem is gone.  Without this the condition is silently False
    #: on every permanent -- an inert card that loads clean.
    cast_kicked: bool = False
    #: **Gift** (702.164a): which opponent was promised a gift as this object was
    #: cast, or ``None`` if none was. Same contract as `cast_kicked`, and it does
    #: two jobs rather than one: a permanent's own enters trigger reads whether
    #: the promise was made (`{"gift_promised": …}`), and any effect that runs
    #: after the spell has left the stack -- a delayed trigger it scheduled, an
    #: ability of the permanent it became -- reads *whom* it was made to, which a
    #: bool could not say.
    cast_gift_to: int | None = None
    #: Whether this object was cast for its evoke cost.  Same contract again:
    #: "it's sacrificed when it enters" is an ETB trigger, so the flag has to
    #: outlive the spell.
    cast_evoked: bool = False
    #: Whether this object was cast from a graveyard for its flashback cost.
    #: Same contract as the two above, and it does two jobs: Increasing
    #: Devotion's "if this spell was cast from a graveyard" reads it, and the
    #: once-only rider reads it to send the card to exile instead of back to
    #: the graveyard.
    #:
    #: `zone_is` cannot answer either question: it reports the source's
    #: *current* zone, which for any resolving sorcery is the stack, identically
    #: whether it was cast from hand or from the graveyard.
    cast_from_graveyard: bool = False
    #: A `grant_playable` permission on this card is **flashback**: cast it and
    #: it is exiled rather than returning to the zone it came from.
    #:
    #: "Each instant and sorcery card in your graveyard gains flashback until
    #: end of turn" -- Will of the Jeskai. Needed here where Lier's static needs
    #: nothing, and the difference is which path the cast took: a
    #: `cast_from_graveyard` permission sets `cast_from_graveyard` and the
    #: existing `graveyard_cast_exiles` default already exiles it, while a
    #: `grant_playable` cast sets neither and would leave the card in the
    #: graveyard -- repeatable for the rest of the turn, and strictly better
    #: than the printed card.
    playable_exiles: bool = False
    #: "When you cast a spell this way, …" (The Ruinous Powers): the reflexive
    #: ability the permission fires when it is used. See `CastThisWayLink`.
    playable_cast_trigger: CastThisWayLink | None = None
    #: Whether this object was cast for its **overload** cost. Same contract as
    #: `cast_kicked`: the flag has to outlive the spell, because an overloaded
    #: permanent's own enters trigger may read it.
    cast_overloaded: bool = False
    #: Which of `additional_cost_options` was paid, by index, or ``None`` for a
    #: card that offers no such choice.
    #:
    #: **Tiered** (Fire Magic, Ice Magic): "Choose one additional cost", where
    #: each tier buys a *different effect* rather than a bigger number. Bitter
    #: Triumph's two prices lead to one effect and never needed reading back;
    #: a tiered card cannot resolve at all without knowing which was paid.
    cast_cost_option: int | None = None
    #: **Spree** (702.166a): which of `CardDef.spree`'s priced modes were bought
    #: as this object was cast, by index. Same contract as `cast_cost_option` --
    #: stamped before `spell_effects` run, because the whole card is an `if` on
    #: it -- and a *set* rather than one index, because "choose one or more"
    #: buys a subset and a spell that ran only the first mode it was charged for
    #: would be a strictly worse card at the same price.
    cast_spree_modes: tuple[int, ...] = ()
    #: **Which step this object was cast in** -- addendum's "if you cast this
    #: spell during your main phase". Recorded by `stack.push_spell`, because
    #: that is the moment 608.2 is talking about: the spell can be cast in a
    #: main phase and resolve after something on the stack above it has moved
    #: the game on, so a phase read at resolution is a different question and
    #: often a different answer.
    #:
    #: ``None`` on anything that was never cast -- a token, a permanent put onto
    #: the battlefield by an effect -- which is the honest reading of a clause
    #: about how the card was *cast*.
    cast_step: Step | None = None
    #: Whether the caster was the **active player** when it was cast, which is
    #: the other half of "your main phase". Stored as the relation rather than
    #: as a player id so that a later change of control cannot rewrite history:
    #: the sentence is about who cast it, and that is settled at cast time.
    cast_on_own_turn: bool = False
    #: Whether it was cast **at a time a sorcery could have been cast** (307.1):
    #: by the active player, with priority, in a main phase, onto an empty
    #: stack. Necromancy's "if you cast it any time a sorcery couldn't have been
    #: cast". Stamped by `stack.push_spell` beside `cast_step`, because neither
    #: half of it is knowable later: the stack it went onto is not the stack it
    #: resolves off, and `cast_during` reads the phase alone -- a Necromancy
    #: cast in response during your own main phase is in the right phase and
    #: still not at sorcery timing.
    #:
    #: A cast made while an effect resolves ("you may cast it without paying
    #: its mana cost") is never at sorcery timing, whatever the step: nobody
    #: has priority mid-resolution, and 307.1 is a priority rule. Read through
    #: the `cast_at_sorcery_timing` condition, which also asks whether this
    #: object's present life is the one that cast stamped.
    cast_at_sorcery_timing: bool = False
    #: How many times this object's additional cost was paid as it was cast --
    #: casualty and replicate. On the object rather than only the StackItem,
    #: because a "when you cast this spell" trigger reads it while the spell is
    #: still on the stack and a permanent's enters trigger may read it after.
    cast_additional: int = 0
    #: How many of this spell's **printed Phyrexian** mana symbols were paid
    #: for with life as it was cast (107.4f) -- compleated's count (702.150a).
    #: Written by `game._cast` beside `cast_additional`, because the action's
    #: `phyrexian` is the only record of it and it is gone once the spell is on
    #: the stack. Read only on an arrival that was this cast
    #: (`entered_by_cast`), so a walker that is later blinked or reanimated
    #: enters at its full loyalty.
    cast_phyrexian_life: int = 0
    #: Whether this object was cast **transformed** -- disturb. Kept beside the
    #: other `cast_*` flags rather than relying on `transformed`, because
    #: `reset_permanent_state` clears that on the way onto the battlefield
    #: (712.13a, "enters front face up") and disturb is the one case that must
    #: survive it.
    cast_transformed: bool = False
    #: **Phasing** (702.26c): this permanent is phased out and "treated as
    #: though it does not exist". It is out of `state.battlefield` while this is
    #: set, so nothing has to consult the flag -- it is here so the untap step
    #: can find it again, and so the log can say which it is.
    phased_out: bool = False
    #: Set on a permanent that phased out only because what it was attached to
    #: did (702.26e, "indirectly phases out"). It phases back in with its host
    #: rather than on its own schedule, which is the whole of the difference.
    phased_out_indirectly: bool = False
    #: Which permanent phased this one out "until it leaves the battlefield" --
    #: Oubliette. The phasing twin of `exiled_by`, and it does the same two
    #: jobs: it suspends the ordinary return, since the untap walk skips a
    #: permanent that is waiting on a source rather than on a clock, and it is
    #: what a `{"phased_out_with": "self"}` selector reads back, since a
    #: phased-out permanent is out of `state.battlefield` and no ordinary
    #: selector can otherwise name it.
    #:
    #: ``None`` is the plain printed one-shot, which really does come back at
    #: its controller's next untap step.
    phased_out_by: int | None = None
    #: **Mutate** (702.140a): the synthesised card this merged permanent *is* --
    #: the card on top, carrying the abilities of everything under it.
    #:
    #: A whole ``CardDef`` rather than a pair of ids, because `card_of` is the
    #: single place derived card identity is decided and every reader already
    #: goes through it. Building the union once, here, means legality, triggers,
    #: `chars` and the serializer all see one ability list with one set of
    #: indices, and none of them needed changing.
    merged_card: Any = None
    #: The oids of the cards **underneath** this permanent. They stay in
    #: ``state.objects`` and in no zone list -- the same place a card on the
    #: stack lives -- so nothing that walks the battlefield sees them, and
    #: `zones.move_object` sends the whole pile wherever the permanent goes.
    merged_under: tuple[int, ...] = ()
    #: Set on a card that is *part of* another permanent: the oid of the pile it
    #: was merged into. The back-link, so a card in limbo can say why.
    merged_into: int | None = None
    #: Whether this object was cast for its **bestow** cost (702.103a). Beside
    #: the other `cast_*` flags and, like them, deliberately *not* cleared by
    #: `reset_permanent_state`: it is what makes the permanent an Aura once it
    #: has landed, so a flag wiped on the way onto the battlefield would leave
    #: an ordinary creature attached to something.
    cast_bestowed: bool = False
    #: Whether the spell this permanent resolved from was cast for its
    #: **impending** cost (702.176a). Bestow's contract, and for its reason: it
    #: is read on the battlefield -- by the enters-with-time-counters
    #: replacement, by the end-step tick and by `characteristics._compute`,
    #: which is where "isn't a creature while it has a time counter" lives -- so
    #: it outlives the spell. Unlike bestow's it is cleared by
    #: `zones._enter_battlefield` on any arrival that is not this object's own
    #: resolution: a reanimated Overlord was not cast at all, and must not come
    #: back thinking it was cast for its impending cost.
    cast_impending: bool = False
    #: Whether the spell this permanent resolved from was cast for a **granted**
    #: evoke cost whose sacrifice the card does not print (702.74a, Ashling,
    #: the Limitless). `cast_impending`'s contract: written by
    #: `stack._resolve_spell` just before the permanent lands and cleared by
    #: `zones._enter_battlefield` on any other arrival, so the rules'
    #: `EVOKE_SACRIFICE` trigger hears this arrival and no later one.
    cast_evoke_sacrifice: bool = False
    #: Whether this object **escaped** (702.138c-d): the spell it is, or the
    #: one it resolved from, was cast for the card's own escape cost -- its
    #: `graveyard_cost` slot. `cast_impending`'s contract: written by
    #: `stack._resolve_spell` before the spell's effects run and again just
    #: before the permanent lands, and cleared by `zones._enter_battlefield` on
    #: any other arrival.
    #:
    #: Not `cast_from_graveyard`, which is also true of a cast under somebody
    #: else's permission (Muldrotha, a `cast_from_graveyard` static) for the
    #: card's mana cost. That spell left a graveyard and did not escape, and
    #: "escapes with two +1/+1 counters" must not fire for it.
    cast_escaped: bool = False
    #: Whether this object is currently showing its **second castable face** --
    #: the Adventure half, the Aftermath half, one half of a split card.
    #: ``GameState.card_of`` reads it, exactly as it reads ``transformed``, so
    #: the cost, the type line, the targets, the effects and the name in the log
    #: are all that face's with nothing else changed.
    #:
    #: True only while the card is a *spell*: it is set as the spell is put on
    #: the stack and cleared as it leaves, because a card that showed one face
    #: on the stack and another wherever it landed would be two cards to
    #: everyone watching.
    showing_second_face: bool = False
    #: **Adventure** (715.3d): this card is in exile having gone on an
    #: adventure, and its owner may cast the *front* face from there.
    #:
    #: A flag rather than a reuse of ``exiled_by``: nothing exiled it, the card
    #: put itself there on resolution, and there is no permanent for the link to
    #: point at.
    on_adventure: bool = False
    #: "You may play the exiled card this turn." Florian, and the impulse-draw
    #: family generally. The player who may play it, and the turn on which they
    #: may -- both, because the permission expires and a card left in exile with
    #: a bare boolean would be castable for the rest of the game.
    #:
    #: Distinct from `on_adventure`, which is permanent and free of a turn, and
    #: from `play_exiled`, which casts *without paying* and does it immediately.
    #: This one is a permission with a duration, and the cost is still owed.
    playable_by: int | None = None
    playable_turn: int = -1
    #: How long the permission lasts. ``"this_turn"`` is the impulse-draw
    #: default and is read off `playable_turn`; the other two outlive the turn
    #: they were granted in and are ended by a hook in the turn structure
    #: instead, which sets `playable_by` back to None.
    #:
    #: Keyed to the *player* and cleared when their step arrives, never computed
    #: as a future turn number -- the same choice detain, goad and "until your
    #: next turn" all made, and for their reason: eliminating a player moves
    #: everybody else's next turn, and extra turns move it again.
    #:
    #: - ``"your_next_end_step"`` -- "You may play it until your next end step."
    #:   (Haste Magic.) Cleared as that end step begins, so a card exiled during
    #:   your own end step survives to the following turn's, which is what "your
    #:   **next**" says.
    #: - ``"end_of_your_next_turn"`` -- "Until the end of your next turn, you may
    #:   play that card." (Light Up the Stage.) Cleared in the cleanup of the
    #:   first of your turns to *start* after the grant, so a card exiled on your
    #:   own turn lives through the whole of the next one.
    playable_duration: str = "this_turn"
    #: "…without paying its mana cost." Plot and foretell are the two shapes
    #: that pay something other than the printed price out of exile, and
    #: foretell has a printed cost of its own -- this is the half that has none.
    playable_free: bool = False
    #: "…**as a sorcery**." A restriction on the permission rather than on the
    #: card, which is what makes it different from `_timing_ok`: a plotted
    #: *instant* may only be cast at sorcery speed, and its own type line still
    #: says instant.
    playable_sorcery_only: bool = False
    #: "You may **cast** that card for as long as it remains exiled" -- Hostage
    #: Taker, Gonti, Lord of Luxury, Thief of Sanity. A restriction on the
    #: permission, as `playable_sorcery_only` is: it reaches the cast and not
    #: the land play, so a land card carrying it is never offered as a land
    #: drop. "Play" is the wider verb (a land is played, never cast -- 305.9),
    #: and a permission without this flag is a play permission.
    playable_cast_only: bool = False
    #: "…you may cast it from your graveyard **as an Adventure**" -- Hildibrand
    #: Manderville. A restriction on which *face* the permission reaches: the
    #: Adventure half (the card's `second_face`) is offered, and the front face
    #: is not. Resolving, the half goes on its adventure as any Adventure does
    #: (715.3d), because `showing_second_face` is what that rider reads.
    playable_as_adventure: bool = False
    #: Which grant made this card playable, when that grant caps how many of
    #: its cards may be played -- Locke, Treasure Hunter: "you may cast **a
    #: spell** from among those cards", singular, out of however many were
    #: milled; Nashi, Moon Sage's Scion: "you may **play one** of those cards",
    #: a land drop included. A fresh id per resolution (`GameState.alloc_oid`,
    #: so it names no object), counted in the turn ledger: two resolutions in
    #: one turn -- a double-striking Nashi -- are two plays, and one
    #: resolution's cards share one.
    playable_group: int | None = None
    #: "…and mana of any type can be spent to cast that spell" -- Summon: Esper
    #: Valigarmanda. A relaxation of what may be *spent*, riding along with the
    #: permission that made the card castable and expiring with it, so it is
    #: kept on the card rather than on the player: the same turn's other spells
    #: are paid for normally.
    playable_any_type: bool = False
    #: "…you may spend mana as though it were mana of any color to cast it" --
    #: Elder Brain. `playable_any_type`'s narrower sibling (``{C}`` still wants
    #: colourless mana), and kept beside it for the same reason: it rides on the
    #: permission and expires with it.
    playable_any_color: bool = False
    #: A condition on the **turn** the permission may be used in, or None for
    #: one usable on any turn it is live -- one of `PLAYABLE_CONDITIONS`.
    #: Neriv, Crackling Vanguard: "**During any turn you attacked with a
    #: commander**, you may play those cards." Orthogonal to
    #: `playable_duration`, which says when the permission ends: Neriv's never
    #: does while the card is exiled, it is only shut on the other turns. Read
    #: by `playable_condition_met` where the play is offered, so nothing has to
    #: switch it on and off as turns pass.
    playable_condition: str | None = None
    #: "…its owner may cast it **for {2} rather than its mana cost**" -- airbend
    #: (Avatar's Wrath). The flat price the permission carries, as a printed
    #: mana string, or None for the ordinary permission that charges whatever
    #: the card says.
    #:
    #: A *replacement*, not a discount, and that is the whole reason it is a
    #: field rather than a number folded into the existing reductions:
    #: `cost_reduction.cost_reduction` clamps every reduction to the **generic** part of
    #: a cost, so no subtraction reaches a coloured pip and no single number is
    #: right for two airbent creatures of different mana values. {2} is {2}
    #: whether the card printed {G} or {7}{U}{U}.
    #:
    #: Distinct from `playable_free`, which is 601.2b's "without paying its
    #: mana cost" and leaves nothing to pay at all -- this one has a price, it
    #: is simply not the card's. Rides on the permission and dies with it, the
    #: way `playable_any_color` does.
    playable_alt_cost: str | None = None
    #: "…Spells you cast **this way** cost {2} less to cast" -- Urianger
    #: Augurelt's Play Arcanum. A generic discount the permission carries, read
    #: by `casting.permission_cost_reduction` only on a line that casts under
    #: this permission: another exile cast, or a flashback out of a graveyard
    #: the permission also covers, is not "this way". Kept on the card beside
    #: `playable_alt_cost` for that field's reason -- it rides on the grant and
    #: dies with it, so it ends when the permission does (this turn, for
    #: Urianger) rather than when the granting permanent leaves.
    playable_cost_reduction: int = 0
    #: "If you cast a spell this way, **pay life equal to its mana value rather
    #: than paying its mana cost**" -- Nashi, Moon Sage's Scion. An alternative
    #: cost (118.9) the permission carries, so it rides on the grant and dies
    #: with it, as `playable_alt_cost` does. Not an option beside the printed
    #: price: `casting._pay_life_lines` offers the life lines alone. A land
    #: played under it pays nothing, because it is played, never cast.
    playable_pay_life: bool = False
    #: The object whose effect granted an ``"until_next_exile_by_source"``
    #: permission -- Superior Foes of Spider-Man: "you may play that card
    #: **until you exile another card with this creature**". Read only by
    #: `zones.end_permissions_until_next_exile`, which ends the permission when
    #: that object exiles again; the source's `playable_grants` says which
    #: cards it granted, this says the grant on the card is still that one.
    playable_source: int | None = None
    #: An attack *requirement* placed on this creature -- the duration, one
    #: of ``"this_turn"`` or ``"next_combat"``, or None.  Not a TempEffect:
    #: "attacks during its controller's next combat phase" has to survive
    #: the cleanup step, and often a whole turn, because the trigger that
    #: places it fires on *your* turn and binds *their* combat.
    must_attack: str | None = None
    #: The turn the requirement was placed, which is what makes
    #: ``"this_turn"`` expire.
    must_attack_turn: int = 0
    #: The mirror: which attacker this creature must block, if able (provoke,
    #: and the lure family).  An oid rather than a bool, because a block
    #: requirement always names *what* to block -- "blocks this creature if
    #: able" -- where an attack requirement names nothing.  Scoped to one
    #: combat and cleared when blockers are locked in, so unlike
    #: ``must_attack`` there is no duration to carry.
    must_block: int | None = None
    #: "Target creature blocks this turn if able" (Peema Aether-Seer): the
    #: turn number in which this creature must block -- *any* attacker -- in
    #: every combat, or None. The other half of a block requirement, and why it
    #: is not :attr:`must_block`: it names no attacker, so any block meets it,
    #: and "this turn" spans every combat in the turn, so nothing spends it when
    #: blockers lock in. A turn number rather than a bool so it expires on its
    #: own when the turn ends, with no cleanup hook to forget.
    must_block_any_turn: int | None = None
    #: Detain (701.30a): "until **your** next turn, that permanent can't attack
    #: or block and its activated abilities can't be activated". The pid of the
    #: player who detained it, cleared by that player's own untap step.
    #:
    #: Not a `TempEffect`, for the reason `must_attack` is not: `until_eot` is
    #: wiped at cleanup, and detain has to outlive the turn it was cast in --
    #: usually by a whole turn cycle. Not a turn *number* either, because
    #: "your next turn" moves when a player is eliminated; the player is the
    #: durable thing to name, exactly as `frozen_by` names a permanent.
    detained_by: int | None = None
    #: Goad (701.38a): "until **your** next turn, that creature attacks each
    #: combat if able and attacks a player other than you if able". The pids of
    #: the players who goaded it, each cleared by that player's own untap step.
    #:
    #: Detain's field with two differences, and both are forced by the rule.
    #:
    #: A **set**, not one pid: two opponents may goad the same creature, each
    #: clock runs from their own next turn, and each of them is a player the
    #: creature must attack around. Detain can be a single pid because a second
    #: detain says nothing the first does not; a second goad does.
    #:
    #: And it is a *requirement plus a target restriction* where detain is a
    #: prohibition, which is why it could not be spelled as `must_attack`: that
    #: field is one-shot and `combat.discharge_attack_requirements` spends it
    #: when attackers lock in, so it compels one combat where goad compels every
    #: combat until the goader untaps. This is read live in
    #: `combat.attack_required` and never spent.
    goaded_by: set[int] = field(default_factory=set)
    #: The goaders in :attr:`goaded_by` whose goad lasts "for the rest of the
    #: game" (Dack Fayden, Helping Hand) -- always a subset of it. Everything
    #: goad *means* is read off `goaded_by`; this says only which marks the
    #: goader's untap step must leave alone (`temp_effects.clear_goad`). Both
    #: still end when the goader leaves the game (800.4a) or the creature
    #: leaves the battlefield (400.7).
    goaded_permanently_by: set[int] = field(default_factory=set)
    #: Goad's two requirements **without** the goaded designation: "until your
    #: next turn, creatures your opponents control attack each combat if able
    #: and attack a player other than you if able" (Kardur, Doomscourge), whose
    #: ruling is that the creatures are not goaded. The players here are read
    #: beside :attr:`goaded_by` by `player_statics.attack_goaders` -- the
    #: compulsion and the target restriction -- and by nothing that asks whether
    #: a creature *is* goaded (`player_statics.goaders`, the ``goaded`` filter),
    #: and `ungoad` leaves them alone. The clock is goad's: `clear_goad` at the
    #: player's untap step, or when the player leaves the game (800.4a).
    goad_requirements_by: set[int] = field(default_factory=set)
    #: "Prevent all damage that would be dealt to him this turn" (Gideon Jura)
    #: and "until your next turn, prevent all damage target permanent would
    #: deal" (Gideon of the Trials) -- see :class:`structs.PermanentShield`.
    #: On the object rather than a state table for goad's reason: the effect
    #: names this object, and `reset_permanent_state` ends it when the object
    #: leaves (400.7), which a table keyed by a zone-surviving oid could not.
    damage_shields: list[PermanentShield] = field(default_factory=list)
    #: "During target opponent's next turn, creatures that player controls
    #: attack Gideon Jura if able." On the **planeswalker**: compelled player ->
    #: the turn the requirement is in force, or
    #: `temp_effects.ATTACK_REQUIREMENT_PENDING` until that player's next untap
    #: step arms it. Read by `combat.required_attack_walkers`; cleared by
    #: `reset_permanent_state` (400.7 -- a Gideon that left and came back is not
    #: the one they were told to attack).
    must_be_attacked_by: dict[int, int] = field(default_factory=dict)
    #: "Until the end of your next turn, target creature attacks **that player**
    #: each combat if able" (Silver Surfer, Galactus's Herald) -- see
    #: :class:`structs.AttackMark`. On the creature for the field above's
    #: reason, and cleared by `reset_permanent_state` with it (400.7).
    attack_marks: list[AttackMark] = field(default_factory=list)

    #: "…exile all other tokens **created with this creature**" -- Faerie
    #: Artisans. The tokens an effect whose source is *this object* created,
    #: written by `primitives.create_token` for `create_token` and
    #: `copy_permanent` alike and read back by the `created_with` selector key.
    #:
    #: On the creator rather than on the token, because the link is to this
    #: *object* and not to the card (607.2a's linked-ability shape): a creator
    #: that leaves the battlefield and comes back is a new object (400.7), and
    #: the tokens its previous incarnation made are no longer "created with
    #: this creature". An oid survives every zone change, so a pointer on the
    #: token could not tell the two incarnations apart without a generation
    #: stamp the engine does not keep -- here `reset_permanent_state` ends the
    #: link at exactly the moment the object ends.
    #:
    #: Never pruned as tokens leave: a token that left the battlefield has
    #: ceased to exist (111.7), is in no zone a selector searches, and its oid
    #: is never reused.
    created_tokens: set[int] = field(default_factory=set)

    #: "…the **last** creature card exiled with it" -- Duplicant. The cards an
    #: effect whose source is *this object* exiled with a link (`exiled_by`), in
    #: the order they were exiled, written by `zones.link_exiled`.
    #:
    #: `exiled_by` on the exiled card answers *whether* a card was exiled with
    #: a permanent, and that is all the O-Ring family needs. Duplicant also
    #: needs *which one came last*, and *this* object's incarnation (607.2a,
    #: 400.7): an oid survives every zone change, so a Duplicant that was
    #: flickered still matches its old card's `exiled_by`, and only the list
    #: on the object -- emptied by `reset_permanent_state` -- tells the two
    #: incarnations apart, for `created_tokens`' reason. Read by
    #: `characteristics.last_exiled_creature_card`, which also requires the
    #: card still to be in exile with its `exiled_by` intact.
    exiled_cards: list[int] = field(default_factory=list)

    #: The cards this *object* granted an ``"until_next_exile_by_source"``
    #: permission to, ended the next time it exiles a card (Superior Foes of
    #: Spider-Man). On the source and emptied by `reset_permanent_state`, for
    #: `exiled_cards`' reason: "this creature" is one object (400.7), so once
    #: it has left the battlefield nothing it becomes can exile "another card
    #: with this creature", and the last card it granted stays playable for as
    #: long as it stays in exile.
    playable_grants: list[int] = field(default_factory=list)

    #: "As this artifact enters, choose a creature type." The type this
    #: permanent's controller named, read back by its own abilities through
    #: ``{"chosen_type_of": "self"}``.
    #:
    #: Reset with the rest of the battlefield state: a permanent that leaves and
    #: comes back is a new object as far as the rules are concerned, and chooses
    #: again.
    chosen_type: str | None = None

    #: "Choose a permanent type." Creeping Renaissance, and every "choose a card
    #: type" sweep. One of the six card types 110.4a calls permanent types, read
    #: back through ``{"chosen_card_type_of": "self"}`` in a selector's ``types``.
    #:
    #: A second slot rather than a second meaning for `chosen_type`, because the
    #: two are different axes and a card may want either: `chosen_type` holds a
    #: *creature* type (Vanquisher's Banner's "Vampire"), this holds a *card*
    #: type ("Enchantment"). One field would make "of the chosen type" ambiguous
    #: at every reader, and the reader that guessed wrong would match nothing --
    #: silently, which is the failure mode this engine is built to refuse.
    chosen_card_type: str | None = None

    #: "As this artifact enters, choose a color." Heraldic Banner. The colour
    #: letter (``"W"``…``"G"``) this permanent's controller named, read back by
    #: its own abilities through ``{"chosen_color_of": "self"}``.
    #:
    #: A separate slot rather than a second use of ``chosen_type``, because a
    #: card may print both questions and because a colour and a creature type
    #: are read by different code -- ``colors`` in a static filter and
    #: ``mana_options_of`` for the mana ability, neither of which would know
    #: what to do with a subtype name sitting in the same field.
    #:
    #: Reset with the rest of the battlefield state, for the same reason
    #: ``chosen_type`` is: a permanent that leaves and comes back is a new
    #: object as far as the rules are concerned, and chooses again.
    chosen_color: str | None = None

    #: "As this creature enters, choose a player" (Sawhorn Nemesis); "choose an
    #: opponent ... creatures attacking **the last chosen player** have menace"
    #: (Triarch Stalker). The seat a `choose_player` with ``remember: true``
    #: named, overwritten by each later choice, and read back by this
    #: permanent's statics through ``{"chosen_player_of": "self"}``.
    #:
    #: The player twin of ``chosen_color``, and reset with it: a permanent that
    #: leaves and comes back is a new object and has chosen nobody yet, so its
    #: statics name no one until it chooses again.
    chosen_player: int | None = None

    #: "…a token that's a copy of it, **except** it's a white Zombie Angel with
    #: no mana cost." Embalm and eternalize.
    #:
    #: A copy is a token whose ``def_id`` is the original's, so the "except"
    #: clause has nowhere to live on the card -- it is a property of this one
    #: object. The copiable values 707.9b lets an exception rewrite: the name
    #: (read by `GameState.card_of`), replacement colours, card types and base
    #: power/toughness; added card types, subtypes and supertypes; and whether
    #: the mana cost is gone. Anything
    #: richer belongs in a real copiable-values layer, which this engine does
    #: not have.
    #:
    #: Preserved across zone changes for the same reason ``is_token`` is: it is
    #: part of what the object *is*, not something that happened to it.
    #:
    #: Read through `live_copy_overrides`, never directly: a later copy effect
    #: on the object overwrites these values (613.2a, 707.2).
    copy_overrides: dict[str, Any] | None = None
    #: "…except **if this creature was embalmed**, the token has no mana cost"
    #: -- Vizier of Many Faces. True of a token an embalm ability created
    #: (702.128a), written by `copy_permanent`'s ``embalm`` key before the
    #: token enters, so an as-enters copy exception can ask about it, and read
    #: by the ``embalmed`` condition. Not a copiable value: a copy of an
    #: embalmed token was created by something else and is not embalmed.
    #: Never cleared, for ``is_token``'s reason.
    embalmed: bool = False

    #: "It becomes a Vampire in addition to its other types." Captivating
    #: Vampire — a *one-shot* type change with no duration, which is a different
    #: thing from the `add_subtype` **static** even though they read alike: the
    #: static applies continuously to whatever currently matches its filter,
    #: while this is written onto one object and stays there.
    #:
    #: Object state rather than a static's output, which is what makes it safe
    #: for a static's `affects` filter to read: nothing in the characteristics
    #: pipeline can change it, so no static comes to depend on another static.
    #: That matters for the card it was built for — Captivating Vampire's own
    #: "other Vampire creatures you control get +1/+1" has to see the creature
    #: it just converted.
    #:
    #: Reset with the rest of the battlefield state: a permanent that leaves and
    #: comes back is a new object, and arrives with its printed type line.
    added_subtypes: tuple[str, ...] = ()

    #: Text-changing effects on this object (613.1c, layer 3): ``(old, new)``
    #: creature-type pairs, in timestamp order. "Change the text of that
    #: creature by replacing all instances of one creature type with Vampire"
    #: -- New Blood.
    #:
    #: **Not** `added_subtypes`, which is the layer *above* and the opposite
    #: reading: that one is "it becomes a Vampire **in addition to** its other
    #: types" and leaves the printed word in place, so a Goblin under it answers
    #: to Goblin lords and Goblin removal still. This replaces the word, and
    #: replaces it everywhere -- the subtype line *and* every instance inside
    #: the object's own rules text, which is what turns a stolen Goblin lord
    #: into a Vampire lord. See `engine/text_change.py`.
    #:
    #: A tuple applied in order rather than a mapping, because 612.4 applies
    #: text changes in timestamp order and the second one reads the first one's
    #: output: Goblin→Vampire then Vampire→Zombie is a Zombie.
    #:
    #: A pipeline *input* like `added_subtypes` above -- nothing in the
    #: characteristics pipeline can write it -- so reading it in `_compute`,
    #: `_matches` and `abilities_of` alike creates no dependency between layers.
    #:
    #: Reset with the rest of the battlefield state, for `added_subtypes`'
    #: reason: a permanent that leaves and comes back is a new object and
    #: arrives with its printed text.
    text_changes: tuple[tuple[str, str], ...] = ()

    #: Which face of a transforming double-faced card this permanent is showing.
    #:
    #: The whole of the mechanic, because `GameState.card_of` is a single choke
    #: point: flip this and every reader of the card's characteristics -- the
    #: layers, legality, combat, the serializer -- sees the other face with no
    #: change of its own.
    #:
    #: Reset with the rest of the battlefield state, which is rule 712.13a: a
    #: permanent that leaves and comes back is a new object and enters with its
    #: **front** face up. Getting this wrong hands somebody a 5/5 lord for a
    #: blink.
    transformed: bool = False

    #: "…exile it until this permanent leaves the battlefield." The oid of the
    #: permanent that exiled *this* card, so its own leaves-trigger can find it
    #: again.
    #:
    #: It lives on the exiled card rather than on the exiler because the exiler
    #: is the thing that goes away: Oblivion Ring is in a graveyard by the time
    #: the return happens. The exiled card is sitting in exile, unchanged, and
    #: an oid survives every zone change, so this is the end of the link that
    #: still exists when it is needed.
    #:
    #: Set *after* the move to exile, since `reset_permanent_state` runs during
    #: it. Cleared by that same reset when the card comes back, which is right:
    #: the link is spent once it has been followed.
    exiled_by: int | None = None
    #: Which zone this card was in when it was exiled -- "return it to the zone
    #: it came from" (Cloak and Dagger, Entwined, whose one exile can take a
    #: card out of a hand *or* a permanent off the battlefield). Recorded as the
    #: zone's name rather than the enum so it serializes with the rest of the
    #: object.
    #:
    #: Written by `zones.exile`, and after the move: `move_object` runs
    #: `reset_permanent_state` on the way, which clears this for the reason it
    #: clears `exiled_by` -- a card that has since left exile came from nowhere.
    exiled_from: str | None = None
    #: "…enchant creature **put onto the battlefield with this Aura**" --
    #: Animate Dead. The Aura whose effect returned this creature, written by
    #: `return_from_graveyard`'s ``link`` after the move and read back by a
    #: ``{"returned_with": "self"}`` selector: the attach that follows the
    #: return, and the Aura's own "when this Aura leaves the battlefield, that
    #: creature's controller sacrifices it" (607.2a's linked pair).
    #:
    #: On the creature rather than on the Aura, because the second reader runs
    #: after the Aura has left and `reset_permanent_state` has emptied it.
    #: Cleared by this object's own reset: a creature that left and came back is
    #: a new object (400.7) and no longer the one put onto the battlefield with
    #: anything.
    returned_by: int | None = None
    #: "…it **becomes an Aura** with 'enchant creature put onto the battlefield
    #: with Necromancy.'" Necromancy. A printed non-Aura enchantment that an
    #: effect has made an Aura, set by the `become_aura` op and read wherever
    #: Aura-ness is asked -- beside `CardDef.is_aura` and bestow's
    #: `cast_bestowed`: `characteristics._compute` (the type line),
    #: `aura_controllers` ("enchanted"), `zones._auras_had` (the departure
    #: snapshot) and `sba._tokens_and_attachments` (704.5m). Unlike bestow's,
    #: the Aura-ness does not hang on being attached: an Aura it has become stays
    #: one, and attached to nothing it is put into its owner's graveyard.
    #:
    #: Indefinite -- the printed effect states no duration (611.2a) -- and
    #: cleared by `reset_permanent_state`: the enchantment that leaves and comes
    #: back is a new object (400.7) and was never made an Aura.
    became_aura: bool = False
    #: **Prepared** (Emeritus of Woe // Demonic Tutor). "This creature enters
    #: prepared. (While it's prepared, you may cast a copy of its spell. Doing
    #: so unprepares it.)"
    #:
    #: A state on the permanent and not a counter, because the reminder text is
    #: the whole of the mechanic and says nothing about a number: a permanent is
    #: prepared or it is not, and preparing an already-prepared one changes
    #: nothing. It is not `flags` either -- a flag is inert bookkeeping, and
    #: this is read by the casting-permission path.
    #:
    #: Cleared by `reset_permanent_state`, so a permanent that left the
    #: battlefield and came back is not still prepared: 400.7 makes it a new
    #: object, and the printed line is what puts the state on in the first
    #: place.
    prepared: bool = False

    def playable_live(self, turn: int) -> bool:
        """Is the "you may play it" permission still standing?

        One question asked in seven places -- legality, both cast paths, the
        any-type relaxation, the group ledger and the flashback rider -- which
        used to be spelled `obj.playable_turn == state.turn` at each of them.
        That spelling *is* the "this turn" duration, so generalising it meant
        replacing all seven rather than adding an eighth.

        The longer durations answer True until their hook in the turn structure
        clears `playable_by`; there is no arithmetic on future turn numbers
        here, deliberately.
        """
        if self.playable_by is None:
            return False
        if self.playable_duration == "this_turn":
            return self.playable_turn == turn
        if self.playable_duration == "later_turns":
            # Plot's "on a later turn", and the only duration with a *start*
            # rather than an end. Nothing expires it, so there is no hook: the
            # card leaves exile by being cast.
            return turn > self.playable_turn
        return True

    def arrived_in_graveyard_this_turn(self, turn: int, ways: Any) -> bool:
        """Did this card reach its graveyard this turn in one of ``ways``?

        "…target card in a graveyard that was **discarded or put there from a
        library** this turn" (Ghost of Ramirez DePietro); "…cards in your
        graveyard that were **milled** this turn" (Raul, Trouble Shooter). Any
        one way is enough; see `GRAVEYARD_ARRIVAL_WAYS`. Read off the three
        `graveyard_*` fields its arrival wrote, against the turn, so nothing
        clears it, and a card that left and came back answers for its latest
        arrival alone (400.7).
        """
        if self.zone is not Zone.GRAVEYARD or self.graveyard_turn != turn:
            return False
        for way in ways:
            if way == "discarded" and self.graveyard_cause == "discard":
                return True
            if way == "milled" and self.graveyard_cause == "mill":
                return True
            if way.startswith("from_") and self.graveyard_from == way[len("from_") :]:
                return True
        return False

    def surveilled_this_turn(self, turn: int) -> bool:
        """Is this a card in a graveyard that a surveil put there this turn?

        "…cards in your graveyard **you've surveilled this turn**" -- Eye of
        Duskmantle. Only surveil moves a library card with ``cause="surveil"``,
        and its cards go to their own owner's graveyard, so the owner is the
        player who surveilled. Asked of the object and compared against the
        turn, `drawn_turn`'s way, so nothing has to clear it.
        """
        return (
            self.zone is Zone.GRAVEYARD
            and self.graveyard_turn == turn
            and self.graveyard_cause == "surveil"
        )

    def reset_permanent_state(self) -> None:
        """Wipe everything that only means something on the battlefield."""
        self.must_attack = None
        self.must_block = None
        self.must_block_any_turn = None
        self.detained_by = None
        # A permanent that left and came back is a new object (400.7), so it is
        # no longer the creature anybody goaded -- blink your own goaded
        # creature and it owes nothing, which is the printed answer.
        self.goaded_by = set()
        self.goaded_permanently_by = set()
        self.goad_requirements_by = set()
        # And no longer the permanent a prevention shield was aimed at.
        self.damage_shields = []
        # Nor the planeswalker anybody was told to attack.
        self.must_be_attacked_by = {}
        # Nor the creature told to attack a player.
        self.attack_marks = []
        # The same new object: the tokens the old one made were not made by
        # this one, so "tokens created with this creature" is none of them.
        self.created_tokens = set()
        # Nor the cards the old one exiled (607.2a): Duplicant flickered is a
        # 2/4 again, whatever its earlier incarnation imprinted.
        self.exiled_cards = []
        self.playable_grants = []
        self.granted_keywords = set()
        self.granted_keyword_at = {}
        # Cleared like every other battlefield word, and deliberately: a spell
        # that was countered, or an instant that finished resolving, is in a
        # graveyard owing nobody haste. `move_object` restores it across this
        # reset for the one destination that is owed it -- the battlefield.
        self.mana_granted_keywords = set()
        # And the mana that paid for it, restored by `move_object` for a
        # battlefield destination only, for the same reason.
        self.mana_spent_origins = ()
        self.cast_rider = None
        self.cast_enters_with = {}
        self.cast_enters_with_command_casts = ()
        self.cast_bloodthirst = 0
        self.granted_abilities_permanent = []
        # 400.7: a new object's exhaust abilities are fresh (702.177).
        self.exhausted = set()
        self.animations = []
        self.tapped = False
        self.damage = 0
        self.deathtouched = False
        self.regeneration_shields = 0
        self.counters = {}
        self.keyword_counter_at = {}
        self.attached_to = None
        self.last_attached_to = None
        # Cleared with `attached_to` and for its reason: a permanent that left
        # the battlefield and came back is a new object (400.7), and an Aura
        # that arrives without being cast enchants only what
        # `enters_attached_to` says (303.4f). This is why `stack._attach_aura`
        # runs *after* the move.
        self.attached_to_player = None
        self.paired_with = None
        self.face_down = False
        self.cloaked = False
        self.manifested = False
        self.disguised = False
        self.until_eot = []
        self.dies_to = None
        self.leaves_to = None
        self.copying = None
        # `enters_copy_of` is deliberately absent, exactly as `enters_cost_paid`
        # and `enters_replacement_paid` are: each is an answer about the arrival
        # this reset is clearing the way for, and each is cleared by whichever
        # of `move_object` and `_enter_battlefield` has read it.
        self.copying_name = None
        self.copying_keywords = None
        self.copying_remove_supertypes = None
        self.copying_add_types = None
        self.copying_set_types = None
        self.copying_add_subtypes = None
        self.copying_colors = None
        self.copying_no_mana_cost = False
        self.copying_add_supertypes = None
        self.copying_power = None
        self.copying_toughness = None
        self.copying_own_abilities = None
        self.copying_add_abilities = None
        self.renamed_to = None
        self.lost_all_abilities = False
        self.copying_until_eot = False
        self.copy_overrides_with_copy = False
        self.monstrous = False
        # A permanent that left and came back is a new object as far as the
        # rules are concerned, so it is no longer renowned either.
        self.flags = set()
        self.frozen_by = None
        self.skip_next_untap = False
        self.exiled_by = None
        self.returned_by = None
        self.became_aura = False
        # A phased-out permanent that changes zones anyway (a player leaving the
        # game takes it along) is a new object, and must not arrive on its next
        # battlefield still flagged -- the untap walk would "phase in" a recast
        # commander a second time and list it on the battlefield twice.
        self.phased_out = False
        self.phased_out_indirectly = False
        self.phased_out_by = None
        self.chosen_type = None
        self.chosen_card_type = None
        self.chosen_color = None
        self.chosen_player = None
        self.added_subtypes = ()
        self.text_changes = ()
        self.transformed = False
        # A permanent that left the battlefield is no longer a pile: the cards
        # under it were sent along by `move_object` before this ran.
        self.merged_card = None
        self.merged_under = ()
        self.merged_into = None
        # The creature came back off its adventure and is on the battlefield;
        # there is nothing left in exile for anyone to cast.
        self.on_adventure = False
        # A card that changed zones is a new object (400.7), so a rebound
        # somebody granted the *spell* does not follow the card into its next
        # life. Read before the move that runs this, so clearing it here costs
        # the grant nothing and stops it outliving the spell it was given to.
        self.granted_rebound = False
        self.granted_plot = False
        self.exile_on_resolution_by = None
        self.returns_to_hand_on_resolution = False
        self.cast_exile_links = []
        self.playable_by = None
        self.playable_turn = -1
        self.playable_duration = "this_turn"
        self.playable_free = False
        self.playable_sorcery_only = False
        self.playable_cast_only = False
        self.playable_exiles = False
        self.playable_cast_trigger = None
        self.playable_as_adventure = False
        self.playable_group = None
        self.playable_any_type = False
        self.playable_any_color = False
        self.playable_condition = None
        self.playable_alt_cost = None
        self.playable_cost_reduction = 0
        self.playable_pay_life = False
        self.playable_source = None
        self.exiled_from = None
        self.prepared = False
        self.revealed_to = set()
        # A foretold card that leaves exile is a new object nobody foretold
        # (400.7): cast, resolved and exiled again, a foretold creature must
        # not be castable a second time for its foretell cost. `foretell_card`
        # writes both after its own move, as it writes `revealed_to`.
        self.foretold_by = None
        self.foretold_turn = -1
        # `enters_cost_paid` is deliberately *not* reset either, and for the
        # same reason as `hasted_by_suspend` below: it is the answer to a
        # question asked a moment before the move, and this runs on the way in
        # -- clearing it here would throw away the payment and tap a land its
        # controller had just paid 3 life to untap. `_enter_battlefield` clears
        # it once the replacements have read it.
        self.hidden_in_exile = False
        # `hasted_by_suspend` is deliberately *not* reset: it is set as the card
        # leaves exile to be cast, and this runs on the way onto the battlefield
        # a moment later. Clearing it here would take the haste straight back.
        self.entered_turn = -1
        self.stack_id = None

    # -- counters -------------------------------------------------------------

    def counter(self, kind: str) -> int:
        return self.counters.get(kind, 0)

    def add_counter(self, kind: str, amount: int = 1) -> int:
        """Add (or with a negative amount, remove) counters; returns the new total."""
        new = self.counters.get(kind, 0) + amount
        if new <= 0:
            self.counters.pop(kind, None)
            self._last_counter_gone(kind)
            return max(new, 0) if amount > 0 else 0
        self.counters[kind] = new
        return new

    def remove_counter(self, kind: str, amount: int = 1) -> int:
        have = self.counters.get(kind, 0)
        taken = min(have, amount)
        if have - taken <= 0:
            self.counters.pop(kind, None)
            self._last_counter_gone(kind)
        else:
            self.counters[kind] = have - taken
        return taken

    def _last_counter_gone(self, kind: str) -> None:
        """End the "for as long as it has a <kind> counter" effects: the attack
        marks (Promise of Loyalty) and the `TempEffect` entries (Xolatoyac, the
        Smiling Flood's Island).

        Here, where every road to removing a counter meets, rather than in one
        primitive: the duration ends when the last counter goes (611.2b), and a
        counter put on again later must not revive it -- which a live "has the
        counter?" read alone would do. Every caller that removes counters bumps
        `char_version` after, so a characteristic dropped here is re-read.
        """
        if self.attack_marks:
            self.attack_marks = [m for m in self.attack_marks if m.while_counter != kind]
        if self.until_eot:
            self.until_eot = [t for t in self.until_eot if t.while_counter != kind]

    # -- convenience ----------------------------------------------------------

    @property
    def live_copy_overrides(self) -> dict[str, Any] | None:
        """The `copy_overrides` still in force: none while a later copy applies.

        The exception a token's creating effect set is part of that copy
        effect's copiable values (707.9b), and a copy effect applied to the
        object afterwards -- an as-enters copy (614.1b), a `become_copy` --
        overwrites every copiable value, exceptions included (613.2a, 707.2).
        So an embalmed Vizier of Many Faces that enters as a copy of a
        creature is not white or a Zombie by embalm's exception: only by its
        own printed one, which is why the card prints it. While `copying` is
        set the copy's own exception (`copying_colors` and its siblings) is
        the one that applies, and these values come back when a timed copy
        ends. The exception is a token copy of something that was copying
        (`copy_overrides_with_copy`): there the copy and these values were set
        by the one effect that created it, and both apply.
        """
        if self.copying is None or self.copy_overrides_with_copy:
            return self.copy_overrides
        return None

    def copiable_values(self) -> CopiableValues:
        """This object's copiable values beyond its printed card, now (707.2).

        The copy effect it is under, if any, with its exceptions, and the
        exception its creating effect set. Off the battlefield the copy effect
        is gone (`reset_permanent_state`), so a card answers with its printed
        self; `left_copiable` is the answer as it left.
        """
        effect = (
            {name: getattr(self, name) for name in COPY_EFFECT_FIELDS}
            if self.copying is not None
            else None
        )
        overrides = self.live_copy_overrides
        return CopiableValues(effect=effect, overrides=dict(overrides) if overrides else None)

    def apply_copy_effect(self, effect: Mapping[str, Any]) -> None:
        """Write a copied copy effect (`CopiableValues.effect`) onto this object.

        A copy of a permanent that was copying something copies that copy
        effect and its exceptions (707.2, 707.9b), for as long as the copy
        exists: `copying_until_eot` stays false whatever the original's was.
        The overrides the creating effect set stay live beside it.
        """
        for name in COPY_EFFECT_FIELDS:
            setattr(self, name, effect.get(name))
        self.copying_no_mana_cost = bool(self.copying_no_mana_cost)
        self.copying_until_eot = False
        self.copy_overrides_with_copy = True

    @property
    def on_battlefield(self) -> bool:
        return self.zone is Zone.BATTLEFIELD

    @property
    def suspended(self) -> bool:
        """702.62b: "a card is suspended if it's in exile, has suspend, and has
        a time counter on it." The one reading of the word, shared by
        `suspend.suspended_cards` and the `suspended` selector key.

        "Has suspend" is the `suspended_by` mark, written by the suspend
        action and by `suspend.make_suspended` (the effect that "gains
        suspend"). A card exiled with time counters some other way is not
        marked and so not suspended, and a marked card whose last counter came
        off is not suspended either: it is waiting on its free cast.
        """
        return (
            self.zone is Zone.EXILE
            and self.suspended_by is not None
            and self.counter(TIME_COUNTER) > 0
        )

    def came_under_control_at(self) -> int:
        """The timestamp of the moment this came under its current controller's control.

        Its arrival in its zone or its last control change, whichever is later
        -- see `control_timestamp`.
        """
        return max(self.timestamp, self.control_timestamp)

    def summoning_sick(self, turn: int) -> bool:
        """True if this creature has not been controlled since the turn began."""
        return self.entered_turn >= turn

    @property
    def abilities_locked(self) -> bool:
        """"Its activated abilities can't be activated this turn."

        Covers mana abilities too, which is why the mana solver has to ask as
        well as legality: a locked land that still taps for mana would make the
        whole effect worth nothing against the only decks that mind it.
        """
        return self.detained_by is not None or any(
            t.kind == "lock_abilities" for t in self.until_eot
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "oid": self.oid,
            "def_id": self.def_id,
            "owner": self.owner,
            "controller": self.controller,
            "zone": self.zone.value,
            "tapped": self.tapped,
            "damage": self.damage,
            "counters": dict(self.counters),
            "added_subtypes": list(self.added_subtypes),
            "text_changes": [list(pair) for pair in self.text_changes],
            "transformed": self.transformed,
            "attached_to": self.attached_to,
            "attached_to_player": self.attached_to_player,
            "is_token": self.is_token,
            "is_commander": self.is_commander,
            "entered_turn": self.entered_turn,
            "until_eot": [t.to_dict() for t in self.until_eot],
            "animations": [t.to_dict() for t in self.animations],
            "monstrous": self.monstrous,
            "class_level": self.class_level,
            "solved": self.solved,
            "flags": sorted(self.flags),
            "detained_by": self.detained_by,
            # Sorted rather than the set itself, so the snapshot is JSON and is
            # comparable between two runs of the same game.
            "goaded_by": sorted(self.goaded_by),
            "goaded_permanently_by": sorted(self.goaded_permanently_by),
            "goad_requirements_by": sorted(self.goad_requirements_by),
            "granted_keywords": sorted(self.granted_keywords),
            "frozen_by": self.frozen_by,
            "skip_next_untap": self.skip_next_untap,
            "suspended_by": self.suspended_by,
            "hasted_by_suspend": self.hasted_by_suspend,
            # Only once an exhaust ability has been used, for the emblem line's
            # reason below.
            **({"exhausted": sorted(self.exhausted)} if self.exhausted else {}),
            # Only on an emblem, so every other object's snapshot is unchanged.
            **({"emblem": self.emblem} if self.emblem is not None else {}),
            # Only while a prevention shield stands, for the emblem line's reason.
            **(
                {"damage_shields": [shield.to_dict() for shield in self.damage_shields]}
                if self.damage_shields
                else {}
            ),
            **(
                {
                    "must_be_attacked_by": {
                        str(pid): turn for pid, turn in sorted(self.must_be_attacked_by.items())
                    }
                }
                if self.must_be_attacked_by
                else {}
            ),
            **(
                {"attack_marks": [mark.to_dict() for mark in self.attack_marks]}
                if self.attack_marks
                else {}
            ),
        }


#: The durations a "you may play it" permission may carry. ``this_turn`` is the
#: impulse-draw default and was the only one the engine had; the other two
#: outlive the turn they were granted in and are ended by hooks in
#: `turn.begin_step` rather than by arithmetic on a turn number.
PLAYABLE_DURATIONS = (
    "this_turn",
    "your_next_end_step",
    "end_of_your_next_turn",
    #: Plot (702.171a): "you may cast it as a sorcery on a **later turn**
    #: without paying its mana cost." No end at all -- a plotted card waits in
    #: exile until it is cast -- and a start that is not now: the turn it was
    #: plotted on is the one turn it may *not* be cast.
    "later_turns",
    #: Elder Brain: "You may play lands and cast spells from among the exiled
    #: cards **for as long as they remain exiled**." No end and no delayed start.
    #: Nothing expires it because nothing has to: leaving exile is a zone change,
    #: and `reset_permanent_state` clears every `playable_*` field on the way
    #: (400.7), which is exactly the moment the printed permission ends. The
    #: loader refuses it anywhere the card is not in exile for that reason.
    "while_exiled",
    #: Superior Foes of Spider-Man: "you may play that card **until you exile
    #: another card with this creature**." No clock: the end is the granting
    #: object's next exile, which `zones.end_permissions_until_next_exile`
    #: carries out at the start of every exiling op whose source it is. Tied
    #: to that object, not the card, so once the creature leaves the
    #: battlefield the last card it exiled stays playable while it is exiled.
    "until_next_exile_by_source",
)


#: The conditions on the turn a "you may play it" permission may be used in,
#: the values of an effect's ``playable_condition``. Each has a card behind it.
#:
#: - ``"you_attacked_with_a_commander"`` -- Neriv, Crackling Vanguard: "During
#:   any turn you attacked with a commander, you may play those cards." The
#:   permission holder declared as an attacker, this turn, a creature that is a
#:   commander (903.3) -- anybody's, since a stolen commander is still a
#:   commander -- read off `TurnLedger.creatures_attacked`, so a commander that
#:   attacked and then died still counts for the rest of the turn. A creature
#:   put onto the battlefield attacking was never declared and does not.
#: - ``"your_turn_opponent_lost_life_exiled_with_source"`` -- Theater of
#:   Horrors: "**During your turn, if an opponent lost life this turn**, you may
#:   play lands and cast spells from among cards **exiled with this
#:   enchantment**." It is the holder's turn, a seat still in the game other
#:   than the holder has a nonzero `TurnLedger.life_lost`, and the card is still
#:   linked (607.2a) to the object that exiled it, which is on the battlefield
#:   under the holder's control. The last clause is there because the printed
#:   permission is a static ability of the enchantment, so it works only while
#:   the enchantment is on the battlefield (113.6) and stops when the
#:   enchantment leaves. The loader asks for ``link: true`` beside it for the
#:   same reason.
PLAYABLE_CONDITIONS = (
    "you_attacked_with_a_commander",
    "your_turn_opponent_lost_life_exiled_with_source",
)


def playable_condition_met(state: Any, obj: GameObject) -> bool:
    """May ``obj``'s "you may play it" permission be used on this turn?

    True for a permission with no `playable_condition`. Asked only by the two
    places a play out of a permission is **offered** -- `casting._cast_actions`
    and the land half in `legality` -- because every later reader prices or
    pays a line that was offered, within the same turn.
    """
    condition = obj.playable_condition
    if condition is None:
        return True
    if condition == "you_attacked_with_a_commander":
        holder = obj.playable_by
        if holder is None:
            return False
        attacked = state.turn_ledger.creatures_attacked.get(holder, ())
        return any(
            (attacker := state.objects.get(oid)) is not None and attacker.is_commander
            for oid in attacked
        )
    if condition == "your_turn_opponent_lost_life_exiled_with_source":
        holder = obj.playable_by
        if holder is None or state.active_player != holder:
            return False
        lost = state.turn_ledger.life_lost
        if not any(lost.get(pid, 0) > 0 for pid in state.opponents(holder)):
            return False
        # "…from among cards exiled with this enchantment": a static of the
        # enchantment's, so the enchantment has to be on the battlefield as the
        # object that exiled the card. A source that left and came back is a
        # new object with an empty `exiled_cards` (400.7).
        source = state.objects.get(obj.exiled_by) if obj.exiled_by is not None else None
        return (
            source is not None
            and source.zone is Zone.BATTLEFIELD
            and source.controller == holder
            and obj.oid in source.exiled_cards
        )
    # The loader refuses anything else; an unknown condition opens nothing.
    return False


def playable_duration_of(spec: Mapping[str, Any]) -> str | None:
    """An effect spec's permission duration, or None when it grants none.

    Two spellings of one key. ``playable_this_turn: true`` is what every card
    written before durations existed says, and it means ``"this_turn"``; the
    general form is ``playable: "<duration>"``. The loader refuses both on one
    effect, so this never has to choose between them.
    """
    if spec.get("playable_this_turn"):
        return "this_turn"
    duration = spec.get("playable")
    if duration in PLAYABLE_DURATIONS:
        return str(duration)
    return None
