"""Plain data containers shared by the engine modules.

These live in their own module purely to keep the import graph acyclic:
``state`` needs :class:`CombatState` and :class:`StackItem`, while ``combat`` and
``stack`` need ``GameState``.  Putting the dumb containers here breaks the cycle
without any ``TYPE_CHECKING`` gymnastics.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:  # pragma: no cover
    # Type-only, so this module keeps the no-runtime-imports property its
    # docstring is about: `carddef` is a leaf, but the point of `structs` is
    # that it needs nothing.
    from .carddef import Ability, TriggerSpec
    from .characteristics import Characteristics
    from .mana import ManaOrigin
    from .objects import GameObject

TargetKind = Literal["object", "player", "stack"]


@dataclass(frozen=True, order=True)
class TargetRef:
    """A reference to something a spell or ability targets."""

    kind: TargetKind
    id: int

    @staticmethod
    def obj(oid: int) -> TargetRef:
        return TargetRef("object", oid)

    @staticmethod
    def player(pid: int) -> TargetRef:
        return TargetRef("player", pid)

    @staticmethod
    def stack(sid: int) -> TargetRef:
        return TargetRef("stack", sid)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id}

    @staticmethod
    def from_dict(raw: Mapping[str, Any]) -> TargetRef:
        return TargetRef(raw["kind"], int(raw["id"]))


@dataclass
class TempEffect:
    """A continuous effect that lasts until end of turn.

    ``kind`` is ``"pump"`` (power/toughness modification), ``"keyword"``,
    ``"lock_abilities"`` ("its activated abilities can't be activated this
    turn"), ``"ability"`` (a whole triggered or activated ability granted by
    another permanent), ``"borrowed_abilities"`` (every activated ability of
    another card, Havengul Lich's), ``"animate"`` ("becomes a 4/4 creature
    until end of turn"), ``"subtype"`` ("until end of turn, Sarkhan becomes a Dragon in
    addition to its other types": ``subtypes`` added, base P/T untouched), or
    ``"control"`` ("gain control of target permanent until end of turn"), or
    ``"cant_sacrifice"`` ("it gains \"This permanent can't be sacrificed\"",
    read by `temp_effects.sacrifice_forbidden`), or ``"lose_keyword"`` ("…lose
    hexproof **and can't have** hexproof": ``keyword`` is taken away by the last
    keyword step of ``chars``, after every grant), or
    ``"lose_keyword_timestamped"`` ("target creature **loses flying** until end
    of turn": ``keyword`` is removed in timestamp order with the grants, so a
    grant newer than ``timestamp`` gives it back -- 613.7), or ``"set_toughness"`` (an
    indefinite layer-7b "its toughness becomes N", kept on
    `GameObject.animations` and ordered against the indefinite animations there
    by ``timestamp``), or ``"combat_damage_by_toughness"`` ("assigns combat
    damage equal to its toughness rather than its power", read by
    `player_statics.assigns_damage_by_toughness`), or
    ``"attack_despite_defender"`` ("can attack this turn as though it didn't
    have defender", read by `player_statics.defender_waived`).  The lock is not a keyword
    because it is not a characteristic: it is a permission, read by legality
    and by the mana solver rather than by ``chars``, and showing it in a card's
    keyword list would be a lie.

    ``animate`` is the only kind that touches *base* characteristics, which is
    why ``power``/``toughness`` mean something different for it than they do for
    a pump: a pump's are a delta, an animation's are the value itself.

    ``control`` is the odd one out in the other direction: every other kind is
    read by ``chars`` while it lasts and does nothing when it ends, and this one
    is read by nobody and does all its work *at the end*.  ``change_control``
    has already moved the permanent by the time the entry exists; what the entry
    holds is the two seats the cleanup step needs in order to give it back, and
    it is stored here rather than in a list of its own because ``until_eot`` is
    already emptied by ``reset_permanent_state`` when a permanent leaves the
    battlefield -- which is exactly the handback that must not happen.
    """

    kind: str
    power: int = 0
    toughness: int = 0
    keyword: str | None = None
    source: int | None = None
    #: For ``kind == "ability"``: which of the source card's
    #: ``grantable_abilities`` was handed over.
    ability_index: int | None = None
    #: For ``kind == "borrowed_abilities"``: the activated abilities of another
    #: card, snapshotted as `primitives.gain_activated_abilities` resolved, and
    #: ``source`` is that card. Havengul Lich: "…gains all activated abilities
    #: of that card until end of turn." The abilities themselves rather than a
    #: pointer, because they are read off the card where it was then (a spell on
    #: the stack) and the gain outlives the card going anywhere else -- the
    #: snapshot `StackItem.granted_ability` already makes for one activation.
    abilities: tuple[Ability, ...] = ()
    #: For ``kind == "animate"``: what the permanent becomes.  Types and subtypes
    #: are *added* -- "it's still a land" is the default rather than a special
    #: case, because every printed animation says it.
    types: tuple[str, ...] = ()
    subtypes: tuple[str, ...] = ()
    colors: tuple[str, ...] = ()
    #: For ``kind == "control"``: who controlled the permanent before the steal,
    #: and who the steal handed it to.  **Both**, because the handback is
    #: conditional on the second: an effect that gave control to A has nothing
    #: to end if B has since taken the permanent off A permanently, and handing
    #: it to the original controller then would undo somebody else's card.
    previous_controller: int | None = None
    new_controller: int | None = None
    #: For ``kind == "keyword"``: the keyword is granted only while it is its
    #: controller's turn. Restless Spire and the rest of the *Restless* cycle
    #: animate into a creature "with \"During your turn, this creature has first
    #: strike\"" -- a quoted ability on the animated body, live for half the
    #: turn cycle.
    #:
    #: A named flag rather than a general `condition`, deliberately. Evaluating
    #: an arbitrary condition inside the characteristics layer is how a static
    #: comes to read another static's output, which the loader forbids
    #: everywhere else; "is it my turn" is a pipeline *input* the way a counter
    #: or a tapped flag is, so it can be read without opening that door.
    only_your_turn: bool = False
    #: For ``kind == "animate"``: the colours, card types and creature types
    #: named *replace* the permanent's own rather than adding to them. Oko,
    #: Thief of Crowns: "becomes a green Elk creature with base power and
    #: toughness 3/3" -- an Oko'd artifact stops being an artifact and an Oko'd
    #: Goblin stops being a Goblin, per the card's rulings. Supertypes are never
    #: touched: an Oko'd legend is a legendary Elk.
    exact: bool = False
    #: For an ``exact`` ``kind == "animate"``: the colours are left as they
    #: are rather than replaced by ``colors``. Vraska, Betrayal's Sting's
    #: "target creature becomes a Treasure artifact ... and loses all other card
    #: types" names no colour, and a Treasure that went colourless would stop
    #: answering "destroy target green permanent".
    keeps_colors: bool = False
    #: For ``kind == "animate"``: the animation names no size, so the base
    #: power and toughness are left alone. Only a non-creature animation may
    #: say nothing about its size (the loader's rule) -- the same Treasure.
    keeps_pt: bool = False
    #: For ``kind == "animate"``: when it began (613.7), from
    #: `GameState.alloc_timestamp`. Two animations each set a base P/T and the
    #: later one wins, which has to be decidable across the two lists an
    #: animation can live in -- `until_eot`, and `GameObject.animations` for one
    #: with no duration -- so list order alone cannot answer it. On a
    #: :attr:`while_static` control entry it is the static's timestamp as the
    #: entry began (`characteristics.static_timestamp`), so an Aura moved or
    #: blinked onto the same permanent is a new effect rather than this one.
    timestamp: int = 0
    #: "…**until your next turn**" (611.2b) rather than until end of turn: the
    #: seat whose next turn ends it, and ``None`` for the ordinary cleanup
    #: clock. Liliana, the Last Hope's -2/-1, Dovin Baan's lock, Sorin, Solemn
    #: Visitor's lifelink and Nissa, Vital Force's 5/5 land all have to be
    #: standing on the opponents' turns, which is the whole point of printing
    #: them on a loyalty ability. The entry stays in the same list -- so
    #: `chars`, legality and the mana solver read it with no change -- and
    #: `clear_until_eot` passes over it; `clear_until_next_turn` drops it in
    #: that player's untap step, beside every other ``until_your_next_turn``
    #: table, and keyed by the player for the same reason those are.
    until_player: int | None = None
    #: "…**until the end of your next turn**" (611.2b), the third clock and
    #: neither of the other two: the seat whose next turn's cleanup step ends
    #: the entry, and ``None`` on every other clock. Stilt-Man, Towering
    #: Terror's steal and the "can't be sacrificed" it grants. Read with
    #: :attr:`since_turn` by `primitives.clear_until_eot`, which ends the entry
    #: in the cleanup of the first of that seat's turns to *begin* after the
    #: grant: made during your own turn, "your next turn" is a later one.
    until_end_of_turn_of: int | None = None
    #: The turn an :attr:`until_end_of_turn_of` entry was made in. Compared only
    #: with the turn now ending and never projected forward to a future turn
    #: number, so an elimination or an extra turn that moves the seat's next
    #: turn moves the end with it -- detain's reason for keying on the seat.
    since_turn: int = 0
    #: "…for as long as **you control** Thancred Waters" (611.2b): the seat that
    #: must go on controlling :attr:`source` for the entry to stand, and
    #: ``None`` on every other clock. No cleanup or untap step ends it.
    #: `temp_effects.end_source_bound` does, eagerly, at the two moments the
    #: duration can end -- `zones.move_object` as the source leaves the
    #: battlefield and `primitives.change_control` as it changes hands -- so a
    #: source that is blinked, or stolen and handed back, does not revive it:
    #: the oid survives both, and the effect must not.
    while_controller: int | None = None
    #: "…for as long as **this creature remains on the battlefield**" (611.2b):
    #: true when :attr:`source` leaving the battlefield is the only thing that
    #: ends the entry. :attr:`while_controller`'s sibling with one of its two
    #: endings: the source changing controller does not end it, so a stolen
    #: Sower of Temptation keeps what it took for its first controller.
    #: `temp_effects.end_source_bound` ends it as `zones.move_object` takes the
    #: source off the battlefield, and the oid that may come back is a new
    #: object (400.7) that does not revive it. No cleanup or untap step ends it.
    while_source_on_battlefield: bool = False
    #: "…for as long as it has a **flood counter** on it" (611.2b): the counter
    #: kind the permanent carrying the entry must go on having, and ``None`` on
    #: every other clock. Not bound to :attr:`source`, which may leave without
    #: ending it, and no cleanup or untap step ends it.
    #: `GameObject._last_counter_gone` does, the moment the last counter of the
    #: kind is removed, so a counter put on again later does not revive it --
    #: `AttackMark.while_counter`'s clock, on a characteristic.
    while_counter: str | None = None
    #: For ``kind == "control"``: the entry is a ``control`` **static's** hold
    #: on this permanent (Control Magic, Fealty to the Realm) rather than a
    #: steal made by an effect, and :attr:`source` is the permanent with the
    #: static. No clock ends it: `primitives.reconcile_static_control` owns it
    #: wholesale -- creates it when the static starts applying, moves control
    #: as the static's seat changes (:attr:`new_controller` is the seat it last
    #: gave the permanent to, :attr:`previous_controller` the one it took it
    #: from), and ends it, with the handback, once the static no longer applies
    #: to this permanent.
    while_static: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "power": self.power,
            "toughness": self.toughness,
            "keyword": self.keyword,
            "source": self.source,
            "abilities": [ability.text for ability in self.abilities],
            "types": list(self.types),
            "subtypes": list(self.subtypes),
            "colors": list(self.colors),
            "previous_controller": self.previous_controller,
            "new_controller": self.new_controller,
            "exact": self.exact,
            "keeps_colors": self.keeps_colors,
            "keeps_pt": self.keeps_pt,
            "until_player": self.until_player,
            "until_end_of_turn_of": self.until_end_of_turn_of,
            "since_turn": self.since_turn,
            "while_controller": self.while_controller,
            "while_source_on_battlefield": self.while_source_on_battlefield,
            "while_counter": self.while_counter,
            "while_static": self.while_static,
        }


#: The durations an :class:`AttackRestriction` can carry, and the printed
#: sentence each one is.  Kept beside the class rather than as an enum because
#: every other duration in the DSL is a bare string a card file writes.
#: ``attacker_next_turn`` is "that player can't attack you **during their next
#: turn**" (Willie Lumpkin, Postman): pending until the attacker's next untap
#: step, in force for that turn, gone at its cleanup. ``until_your_next_turn``
#: is "creatures that player controls can't attack you … **until your next
#: turn**" (Orzhov Advokist): in force from resolution, keyed to the effect's
#: controller (``AttackRestriction.player``) and cleared in that player's untap
#: step, however many turns -- extra ones included -- come in between.
ATTACK_RESTRICTION_DURATIONS = (
    "this_turn",
    "this_combat",
    "attacker_next_turn",
    "until_your_next_turn",
)

#: The durations a control change can carry -- Captivating Vampire's steal, Act
#: of Treason's, and Stilt-Man, Towering Terror's "…until the end of your next
#: turn" (`TempEffect.until_end_of_turn_of`).  The first pair is spelled the way
#: ``grant_keyword``'s is, because it is the same distinction on a different
#: field; the third the way `grant_playable`'s Light Up the Stage permission
#: is, because it is the same clock.  Enumerated rather than defaulted for a
#: harsher reason than most: a misread ``"until_end_of_turn"`` is a *permanent*
#: steal, which is the strictly better card the loader has always refused to
#: let anybody write by accident.  The fourth is Yuffie, Materia Hunter's "…for
#: as long as you control Yuffie" (611.2b), spelled the way `grant_keyword`'s
#: Thancred Waters duration is (`TempEffect.while_controller`), because it is the
#: same duration ending the same way: `temp_effects.end_source_bound`, which
#: for a control entry is the handback.  The fifth is Sower of Temptation's
#: "…for as long as this creature remains on the battlefield" (611.2b,
#: `TempEffect.while_source_on_battlefield`): the same handback on the source's
#: leaving only, so it outlives the source changing controller.
CONTROL_DURATIONS = (
    "permanent",
    "until_end_of_turn",
    "end_of_your_next_turn",
    "as_long_as_you_control_source",
    "while_source_on_battlefield",
)


@dataclass(frozen=True)
class AttackRestriction:
    """"That player can't attack you." A prohibition naming **both** sides.

    The engine's other attack prohibitions are facts about one creature --
    `cant_attack`, `defender`, being tapped -- and every one of them is stored on
    the creature, because that is what they are about.  This one is about a
    *pair of players*, and neither of them need own a permanent for it to exist:
    Call for Aid is a sorcery that restricts its own caster.  So it lives on the
    table (:attr:`GameState.attack_restrictions`) beside `monarch` and
    `day_night`, and for the same reason those do.

    ``attacker`` may not declare an attacker against ``defender``.  Both are
    recorded, rather than one plus "the other guy", because the two printed
    shapes point opposite ways: Call for Aid restricts the spell's controller
    from attacking the player it targeted, Champions of Minas Tirith restricts
    the triggering opponent from attacking the ability's controller.  One field
    each is the whole of that difference.

    ``duration`` is ``"this_turn"`` (cleared by the cleanup step) or
    ``"this_combat"`` (cleared when the combat phase ends).  They are not
    interchangeable and neither is the safe default: a turn-scoped restriction
    read as combat-scoped misses the extra combat a Relentless Assault hands
    out, and a combat-scoped one read as turn-scoped taxes that extra combat for
    free.  That is why the op requires the word.
    """

    #: The player who may not attack.
    attacker: int
    #: The player who may not be attacked.
    defender: int
    duration: str = "this_turn"
    #: Does it also stop an attack on ``defender``'s **planeswalkers** -- and,
    #: since battles joined them, on 506.2's third defender kind generally?
    #: The DSL key keeps the name it was written with, because the sentence that
    #: sets it ("creatures can't attack this combat") names no defender at all
    #: and so reaches every kind; the one card that *does* name walkers by hand
    #: is `attack_defender_forbidden`'s, not this.
    #:
    #: ``False`` on every card that names a player, and that is 506.2: "you
    #: can't attack that player this turn" restricts attacking the *seat*, and
    #: attacking a planeswalker they control is not attacking them -- which is
    #: why Ghostly Prison taxes nothing when the attack goes at a walker.
    #:
    #: ``True`` is for the sentence that names **no defender at all**:
    #: "creatures can't attack this combat" (Overencumbered). There is no seat
    #: in that sentence to read narrowly, so it forbids every attack a creature
    #: could declare, and 506.2's three attack targets are all of them. Written
    #: as a flag on the pair rather than a fourth prohibition, because the pair
    #: is already the shape a whole-table lock takes: `each_player` against
    #: `each_player` installs the cross-product, and `restrict_attack` drops the
    #: self-pairs nobody could declare anyway.
    #:
    #: The same divergence, in the same predicate, that goad and the
    #: `cant_attack_you` static already carry, and it is decided the same way
    #: each time: by what the printed sentence names, never by a house rule
    #: about walkers.
    planeswalkers: bool = False
    #: Non-empty means the restriction covers **only** ``defender``'s
    #: planeswalkers with one of these subtypes, and neither the seat nor any
    #: other permanent: Jace, Multiverse Architect's "creatures they control
    #: can't attack Jaces you control this turn". The narrow mirror of
    #: ``planeswalkers``, which adds the walkers to the seat; this takes the
    #: seat away and keeps a subset of the walkers. The subtypes are read off
    #: the walker's current characteristics at declaration, so a Jace that
    #: arrives later in the turn is covered too -- a prohibition is not one of
    #: the effects 611.2c locks to the objects present at resolution.
    walker_subtypes: tuple[str, ...] = ()
    #: The permanent or spell that installed it, for the log.  Not part of the
    #: lifetime: unlike `frozen_by` this outlives its source leaving the
    #: battlefield, because a resolved one-shot effect does not care what
    #: happens to the card that made it.
    source: int | None = None
    #: An ``attacker_next_turn`` restriction's turn: ``None`` while it is
    #: pending, then the number of the attacker's next turn, written by
    #: `temp_effects.arm_attack_restrictions` in their untap step. Keyed to
    #: the player rather than projected as a number, for detain's reason: an
    #: elimination or an extra turn moves "their next turn".
    in_force_turn: int | None = None
    #: An ``until_your_next_turn`` restriction's clock: the player whose next
    #: turn ends it -- the effect's controller, not ``attacker`` -- cleared by
    #: `temp_effects.clear_attack_restrictions` in their untap step. ``None``
    #: for every other duration.
    player: int | None = None

    def in_force(self, turn: int) -> bool:
        """Does this restriction bite during ``turn``?"""
        if self.duration != "attacker_next_turn":
            return True
        return self.in_force_turn == turn

    def to_dict(self) -> dict[str, Any]:
        return {
            "attacker": self.attacker,
            "defender": self.defender,
            "duration": self.duration,
            "planeswalkers": self.planeswalkers,
            "walker_subtypes": list(self.walker_subtypes),
            "source": self.source,
            "in_force_turn": self.in_force_turn,
            "player": self.player,
        }


#: The durations an :class:`AttackMark` can carry. Spelled the way
#: `CONTROL_DURATIONS` spells the same clock, because it is the same clock.
ATTACK_MARK_DURATIONS = ("end_of_your_next_turn", "this_turn")

#: The durations a *prohibition* :class:`AttackMark` can carry -- the
#: `cant_attack_player` op's creature form (``objects``).
ATTACK_PROHIBITION_MARK_DURATIONS = ("while_counter", "next_combat")


@dataclass(frozen=True)
class CastRider:
    """What a creature spell cast free by an effect gains as it becomes a
    permanent -- Strago and Relm's "if you cast a creature spell this way, it
    gains haste and "At the beginning of the end step, sacrifice this
    creature."".

    Staged on the spell (`GameObject.cast_rider`) by `suspend.cast_for_free`
    only once the cast has happened and only for a creature spell, and cashed
    by `zones._enter_battlefield` on the permanent it becomes. Both halves are
    for as long as the permanent lasts: the sentence prints no duration.

    ``keywords`` are granted as riot's are (`granted_keywords`); ``abilities``
    index ``source``'s ``grantable_abilities``, handed over as the
    `grant_ability` op's ``duration: "permanent"`` would, so a granted trigger
    is an ability of the creature rather than a delayed trigger of the card's.
    """

    source: int
    keywords: tuple[str, ...] = ()
    abilities: tuple[int, ...] = ()


@dataclass(frozen=True)
class CastThisWayLink:
    """ "When you cast a spell this way, …" -- the reflexive ability a "you may
    play it" permission fires when a spell is cast under it.

    The Ruinous Powers: "Until end of turn, you may play that card … When you
    cast a spell this way, its owner loses life equal to its mana value." A
    trigger linked to the permission (603.12's shape: the effect that granted it
    says what happens when it is used), so no `EventType` watch can stand in
    for it -- a `spell_cast` trigger cannot tell a spell cast under this grant
    from one cast from exile some other way.

    Written onto the permitted card by the grant (`GameObject.playable_cast_trigger`)
    and read by `Game._cast` while the permission is live. ``source`` and
    ``def_id`` name the granting object and its card, snapshotted so the
    ability is found after the source has left; ``ability_index`` is the
    granting card's ``kind: "reflexive"`` ability; ``controller`` is the
    permission's holder, who controls the trigger.
    """

    source: int
    def_id: str
    ability_index: int
    controller: int


@dataclass(frozen=True)
class AttackMark:
    """"Target creature attacks **that player** each combat if able." A
    requirement written on one creature that names the defending player --
    or, with ``prohibition``, "those creatures can't attack you".

    The per-creature counterpart of :class:`AttackRestriction`, which names a
    pair of *players* and no creature: this names one creature and one seat.
    It lives on the creature (`GameObject.attack_marks`) for goad's reason --
    the effect names that object, and 400.7 ends it when the object leaves.

    Read by `combat.required_attack_defenders` beside the static form (an
    `attacks_if_able` static with ``defending``), so the two are one
    requirement to `combat.attack_required` and to 508.1d's scoring: it is
    obeyed only by attacking ``defender`` itself -- not a planeswalker or
    battle they control, which is not attacking them (506.2) -- and it owes
    nothing while that seat cannot be attacked at all ("if able").

    ``until_end_of_turn_of`` and ``since_turn`` are `TempEffect`'s "until the
    end of your next turn" clock, read the same way: the entry ends in the
    cleanup of the first of that seat's turns to begin after ``since_turn``.

    ``prohibition`` turns the mark round: Promise of Loyalty's "each of those
    creatures can't attack you or planeswalkers you control for as long as it
    has a vow counter on it". Read by `combat._attack_prohibited` beside the
    player-pair `AttackRestriction`, so it closes ``defender``'s seat -- and,
    with ``planeswalkers``, every permanent ``defender`` may be attacked
    through, which is that table's flag with that table's meaning. Its clock is
    ``while_counter``: the mark stands while the creature has a counter of
    that kind and is dropped the moment the last one goes
    (`GameObject.remove_counter`), so a counter put back later does not revive
    a duration that has ended (611.2b).

    ``next_combat`` is the other prohibition clock: Illusionist's Gambit's
    "they can't attack you or planeswalkers you control that combat", where
    "that combat" is the additional one the spell creates. It is `must_attack`'s
    ``next_combat`` clock, kept and spent the same way: the mark stands until
    the creature's controller next declares attackers and is dropped by
    `combat.discharge_attack_requirements` once that declaration is locked in,
    whether or not the creature attacked. Not a turn clock, because the
    declaration it binds may be in this turn or a later one.
    """

    #: The player the creature must (or, with ``prohibition``, may not) attack.
    defender: int
    #: The seat whose next turn's end ends the mark; ``None`` on a
    #: ``while_counter`` mark.
    until_end_of_turn_of: int | None = None
    #: The turn the mark was made in.
    since_turn: int = 0
    #: The permanent or spell that installed it, for the log.
    source: int | None = None
    #: "Can't attack" rather than "attacks if able".
    prohibition: bool = False
    #: A prohibition that also closes ``defender``'s planeswalkers and battles.
    planeswalkers: bool = False
    #: "For as long as it has a <kind> counter on it": the counter kind.
    while_counter: str | None = None
    #: "…attack that opponent this turn if able": the cleanup of the turn the
    #: mark was made in ends it, whoever's turn that is.
    this_turn: bool = False
    #: "…that combat": a prohibition spent when its creature's controller next
    #: declares attackers.
    next_combat: bool = False

    def ends_now(self, active_player: int, turn: int) -> bool:
        """Is the cleanup step of this turn the end of the mark's duration?"""
        if self.this_turn:
            return True
        if self.until_end_of_turn_of is None:
            return False
        return self.until_end_of_turn_of == active_player and self.since_turn < turn

    def to_dict(self) -> dict[str, Any]:
        return {
            "defender": self.defender,
            "until_end_of_turn_of": self.until_end_of_turn_of,
            "since_turn": self.since_turn,
            "source": self.source,
            "prohibition": self.prohibition,
            "planeswalkers": self.planeswalkers,
            "while_counter": self.while_counter,
            "this_turn": self.this_turn,
            "next_combat": self.next_combat,
        }


#: The two durations a :class:`BlockProhibition` can carry.  Neither is the one
#: `AttackRestriction` uses, and that is not an oversight -- see the class.
BLOCK_PROHIBITION_DURATIONS = ("this_turn", "until_your_next_turn")



@dataclass(frozen=True)
class GraveyardCastGrant:
    """"Until end of turn, you may cast instant and sorcery spells from any graveyard."

    Urabrask's third chapter, and Yawgmoth's Will before it. The engine's only
    graveyard-cast permission is `cast_from_graveyard`, a **static** read off a
    permanent on the battlefield -- which is the wrong shape three ways for this
    sentence, the same three ways `BlockProhibition` inverted for "can't block":

    - It needs a permanent still on the battlefield, and this chapter exiles the
      Saga in the same breath that grants the permission.
    - It has no clock; this one ends with the turn.
    - It reaches its controller's own graveyard, and this one reaches the table.

    So the grant lives on the table (:attr:`GameState.graveyard_cast_grants`)
    beside `block_prohibitions`, for the reason given there: the effect belongs
    to no permanent, and a Saga that exiles itself leaves none behind to own it.

    ``source`` is kept anyway, and it is not decoration. The rate limit is
    counted per granting object in the turn ledger, and `graveyard_cast_allows`
    resolves `chosen_type`/`chosen_color` against the granter -- both still work
    for an object in exile, because a `GameObject` outlives the zone it was in.

    ``static`` is an ordinary `cast_from_graveyard` static dict, so everything
    downstream -- the `affects_spells` filter, `grants_flashback`,
    `max_per_turn`, and the `cast_from_graveyard` mark that makes the spell
    exile as it resolves -- is the code that already existed rather than a
    second implementation of it.
    """

    player: int
    turn: int
    source: int
    static: Mapping[str, Any]

@dataclass(frozen=True)
class BlockProhibition:
    """"That creature can't block this turn." A "can't block" with a **clock**.

    The engine already had "can't block" as a static (`cant_block`, read by
    `characteristics.block_forbidden` off `_battlefield_statics`), and it is the
    wrong shape three ways over for a one-shot effect: it needs a permanent
    source sitting on the battlefield, it lasts exactly as long as that source is
    there, and its `affects` filter may read only printed characteristics -- so
    it can neither name a creature chosen when a trigger resolves nor end at a
    fixed moment.  This is the same sentence with those three properties
    inverted, so it lives on the table (:attr:`GameState.block_prohibitions`)
    beside `attack_restrictions`, for the reason given there: the effect belongs
    to no permanent, and a sorcery leaves none behind to own it.

    **"Prohibition" rather than "restriction"** only to keep two different things
    apart: `block_restriction` is already the *attacker*-side static ("this
    creature can't be blocked by Humans", read by
    `characteristics.block_restrictions`).  That one narrows who may block a
    given attacker; this one stops a given creature blocking at all.

    Two forms, and the difference is whether the set is fixed at resolution:

    ``objects``  a tuple of oids -- "up to one target creature can't block this
                 turn", "those creatures can't block".  The set is chosen when
                 the effect resolves and never grows; a creature that enters
                 afterwards was not one of them.
    ``None``     **every** creature -- Aragorn's "creatures can't block this
                 turn".  Deliberately not a snapshot of the battlefield: that
                 sentence is a turn-scoped continuous effect and catches
                 creatures that enter later in the turn, which is exactly why an
                 op writing a mark onto each creature could not express it.

    ``duration`` is ``"this_turn"`` (cleared by the cleanup step) or
    ``"until_your_next_turn"`` (cleared in :attr:`player`'s untap step, where
    detain is already cleared).  The second is not a turn *number*: eliminate a
    player and "your next turn" moves, which is why the player is recorded and
    the deadline is not.  `AttackRestriction`'s ``this_combat`` is absent because
    no printed "can't block" is scoped to one combat -- a blocking restriction
    that ended with the combat would be indistinguishable from one that never
    existed, since blockers are declared inside it.
    """

    #: The creatures restricted, or ``None`` for "every creature".  A tuple
    #: rather than a set so the record stays hashable and comparable, which is
    #: what lets the primitive deduplicate on the whole entry.
    objects: tuple[int, ...] | None = None
    duration: str = "this_turn"
    #: Whose next turn ends it.  Meaningful only for ``until_your_next_turn``;
    #: recorded for both because it is also who imposed the restriction, which is
    #: what `sba` needs to drop the entries whose clock can never come again.
    player: int | None = None
    #: The permanent or spell that installed it, for the log.  Not part of the
    #: lifetime: a resolved one-shot effect does not care what happens to the
    #: card that made it.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "objects": None if self.objects is None else list(self.objects),
            "duration": self.duration,
            "player": self.player,
            "source": self.source,
        }


#: The two durations an :class:`Unblockable` can carry -- the same pair
#: :data:`BLOCK_PROHIBITION_DURATIONS` carries, and cleared by the same two
#: hooks.  Both are printed: "target creature can't be blocked **this turn**"
#: (Rogue's Passage, Slip Through Space, Thassa) and "**until your next turn**,
#: target creature an opponent controls can't be blocked" (Sly Instigator).
UNBLOCKABLE_DURATIONS = ("this_turn", "until_your_next_turn")


@dataclass(frozen=True)
class Unblockable:
    """"Target creature can't be blocked this turn." The mirror of
    :class:`BlockProhibition`, pointing the other way down the same wire.

    The two sentences meet in `combat.can_block(state, blocker, attacker)` and
    are otherwise unrelated: a `BlockProhibition` names a would-be **blocker**
    and takes it out of every block; this names an **attacker** and takes every
    blocker out of the block against it.  Neither subsumes the other -- a
    prohibited blocker facing an ordinary attacker still cannot block, and an
    unblockable attacker is unblockable by creatures under no prohibition at all
    -- so they are two lists and two predicates, both consulted, in either order.

    The engine's existing "can't be blocked" is the `block_restriction` static
    (`characteristics.block_restrictions`, "can't be blocked by Humans"), and it
    is the wrong shape for this sentence three ways -- the three the gap record
    for Rogue's Passage names.  A static needs a permanent standing on the
    battlefield to own it, it lasts exactly as long as that permanent is there,
    and its `blockers`/`affects` filters may read only *printed* characteristics.
    So it can say "creatures with flying can't block me, while I am here" and it
    can say nothing about the creature an activated ability targeted, nor about
    the end of this turn.  This is that sentence with the source and the clock
    swapped round, so it lives on the table (:attr:`GameState.unblockables`)
    beside `block_prohibitions`, for the reason given there.

    ``objects`` is the set chosen **at resolution** and it is never empty and
    never a wildcard.  There is deliberately no counterpart of
    `BlockProhibition`'s ``objects=None`` ("every creature", live for the rest of
    the turn): no printed one-shot makes an unrestricted *everything*
    unblockable, and the plural forms that come close are controller-scoped
    ("creatures you control can't be blocked this turn" -- Keeper of Keys), which
    a global sentinel would read as making the opponent's creatures unblockable
    too.  Getting that wrong is a strictly better card, so the shape is refused
    rather than approximated; see `docs/rules-coverage.md`.

    ``duration`` is ``"this_turn"`` (cleared by the cleanup step) or
    ``"until_your_next_turn"`` (cleared in :attr:`player`'s untap step, beside
    detain and block prohibitions).  The second is not a turn *number*: eliminate
    a player and "your next turn" moves, which is why the player is recorded and
    the deadline is not.
    """

    #: The creatures that can't be blocked.  A tuple rather than a set so the
    #: record stays hashable, which is what lets the primitive deduplicate on the
    #: whole entry.
    objects: tuple[int, ...] = ()
    duration: str = "this_turn"
    #: Whose next turn ends it.  Meaningful only for ``until_your_next_turn``;
    #: recorded for both because it is also who granted the evasion, which is
    #: what `sba` needs to drop the entries whose clock can never come again.
    player: int | None = None
    #: The permanent or spell that granted it, for the log.  Not part of the
    #: lifetime: Rogue's Passage may be destroyed in response and the creature it
    #: targeted is still unblockable for the turn.
    source: int | None = None
    #: "…can't be blocked this turn **except by creatures with haste**"
    #: (Gingerbrute). A static-filter mapping the would-be blocker must match to
    #: be exempt, read off its derived characteristics when blockers are
    #: declared -- the one-turn twin of `block_restriction`'s ``blockers``, with
    #: the sense inverted: that names who *may not* block, this who *may*.
    #: ``None`` is the plain sentence, every blocker refused. Compared but not
    #: hashed, because a mapping is not hashable and equality is all the
    #: primitive's deduplication asks of it.
    except_blockers: Mapping[str, Any] | None = field(default=None, hash=False)
    #: "…can't be blocked by creatures **your opponents** control" (Rikku,
    #: Resourceful Guardian): the restriction refuses only blockers controlled
    #: by an opponent of :attr:`player`, the granting player. Not expressible as
    #: an ``except_blockers`` filter, because a static filter's ``controller`` is
    #: read relative to the *attacker*, and the attacker may be an opponent's
    #: creature with several opponents of its own. ``False`` refuses every
    #: controller's creatures.
    opponents_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "objects": list(self.objects),
            "duration": self.duration,
            "player": self.player,
            "source": self.source,
            "except_blockers": (
                dict(self.except_blockers) if self.except_blockers is not None else None
            ),
            "opponents_only": self.opponents_only,
        }


#: The durations a :class:`DamageShield` can carry.  One word, and only one, is
#: printed: "prevent all damage that would be dealt to you **this turn**"
#: (Selfless Squire, Fog, Holy Day, Awe Strike).  A tuple of one rather than a
#: bare constant so the loader can name the implemented set in its error the way
#: it does for the two lists above, and so a second word -- if a card ever prints
#: one -- is added here rather than smuggled in as a default nobody clears.
DAMAGE_SHIELD_DURATIONS = ("this_turn",)


@dataclass(frozen=True)
class DamageShield:
    """"Prevent all damage that would be dealt to you this turn."

    A prevention effect over a **player**, which is the shape the engine's two
    existing preventions cannot take.  `prevent_damage` the *static* (absorb N,
    read by `characteristics.prevented_damage`) and `protection` are both keyed
    to an object id: they walk `_battlefield_statics` and match each entry's
    `affects` filter against a *permanent*, and `static_filter_keys` has no way
    to name a seat.  Both are also continuous while their source stands on the
    battlefield, so a creature carrying one would prevent damage on every future
    turn as well -- which is a Worship, not a one-turn fog.

    So this lives on the table (:attr:`GameState.damage_shields`) beside
    `block_prohibitions` and `unblockables`, for the reason given there: the
    effect belongs to no permanent and outlives whatever installed it.  Selfless
    Squire's shield is up for the turn whether or not the Squire survives the
    combat it was flashed into, and Fog leaves no permanent behind at all.

    **All the damage, not N of it.**  There is deliberately no ``amount``: the
    printed sentence this record exists for prevents *all* damage to the player
    for the turn, and absorb-N over a player ("prevent the next 3 damage that
    would be dealt to any target this turn" -- Healing Salve) is a different
    effect with a pool that drains and a target that may be a creature instead.
    Writing it as a shield with a number would be that card's shape and not its
    behaviour, so the loader refuses an ``amount`` on this op outright rather
    than reading one and preventing everything anyway -- which loads clean and
    plays a strictly better card.  See `docs/rules-coverage.md`.

    Not consumed by use.  A shield is a fact about the turn, so it prevents every
    instance of damage that would reach the player until cleanup drops it: three
    attackers get through and all three are prevented, and each one fires its own
    `DAMAGE_PREVENTED`.  That per-instance firing is what makes the Squire's
    "put that many +1/+1 counters" add up to the whole swing.
    """

    #: The seat protected.  Not "whose next turn ends it" -- the only duration is
    #: ``this_turn`` and it ends in the active player's cleanup step whoever is
    #: shielded, which is why `clear_damage_shields` filters on duration alone
    #: rather than reusing `primitives._expired`, whose ``player`` means the
    #: other thing.
    player: int
    duration: str = "this_turn"
    #: The permanent or spell that installed it, for the log.  Not part of the
    #: lifetime: the Squire may be killed in response to its own ETB trigger and
    #: the shield still covers the turn.
    source: int | None = None
    #: "Prevent all **combat** damage that would be dealt to you this turn"
    #: (Druid's Deliverance, Defend the Hearth): the shield stops only damage
    #: dealt as combat damage (510.2), and burn, drain and fight damage still
    #: land.  Part of the record rather than a second table, because it is the
    #: same prevention over the same seat with one narrower question asked.
    combat_only: bool = False
    #: "For each 1 damage prevented **this way**, create a 2/1 … Inkling"
    #: (Inkshield, 615.5): the id tying this shield to the delayed rider its
    #: spell installed beside it (`DelayedTrigger.shield`), and carried as
    #: ``shield`` on every `DAMAGE_PREVENTED` this shield fires.  ``None`` is a
    #: shield with no rider.  An id rather than the rider itself, because the
    #: rider is DSL effects that may ask questions and `damage_player` is four
    #: frames below anything that can; drawn from `GameState.alloc_timestamp`,
    #: so it is unique game-wide and two Inkshields are two shields rather than
    #: one deduplicated entry.
    link: int | None = None

    def stops(self, *, is_combat: bool) -> bool:
        """Whether this shield prevents damage of that kind."""
        return is_combat or not self.combat_only

    def to_dict(self) -> dict[str, Any]:
        return {
            "player": self.player,
            "duration": self.duration,
            "source": self.source,
            "combat_only": self.combat_only,
            "link": self.link,
        }


@dataclass(frozen=True)
class CombatFog:
    """"Prevent all combat damage that would be dealt this turn [by non-Spider
    creatures]." -- Arachnogenesis, and every Fog that names no recipient.

    A prevention keyed to the damage's **source**, not to who is hit:
    :class:`DamageShield` is keyed to a seat and stops burn as well, and
    :class:`PermanentShield` is written onto objects chosen at resolution, so a
    creature that enters later in the turn -- or stops being a Spider -- would
    be judged by the board the spell saw. So this lives on the table
    (:attr:`GameState.combat_fogs`) and ``by`` is matched against the source
    creature's **current** characteristics each time combat damage would be
    dealt (615.1), by `temp_effects.combat_fogged`.
    """

    #: A selector over the creature dealing the damage, or ``None`` for every
    #: source. Its ``controller`` is read against :attr:`controller`.
    by: Mapping[str, Any] | None
    #: Who controlled the spell or ability, for ``by``'s "you"/"opponent".
    controller: int
    duration: str = "this_turn"
    #: The spell or permanent that installed it, for the log.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "by": dict(self.by) if self.by is not None else None,
            "controller": self.controller,
            "duration": self.duration,
            "source": self.source,
        }


#: The one clock a :class:`CombatFog` runs on.
COMBAT_FOG_DURATIONS = ("this_turn",)


@dataclass(frozen=True)
class DamageRedirect:
    """"Until end of turn, all damage that would be dealt to you and creatures
    you control is dealt to the chosen creature instead (if it's still on the
    battlefield)." -- Heroic Sacrifice.

    A replacement effect (614.9) that changes the damage's **recipient**, which
    no prevention, multiplier or addend can: each of those answers how much
    damage lands, never where. So it lives on the table
    (:attr:`GameState.damage_redirects`) beside `combat_fogs`, for
    `DamageShield`'s reason -- an instant installs it and leaves nothing behind
    to own it.

    ``permanents`` is matched against the damaged permanent's **current**
    characteristics as the damage would be dealt, `CombatFog.by`'s reading, so
    a creature that enters after the spell resolved is covered and one that
    changed controllers is not. ``to`` is fixed at resolution: "the chosen
    creature" is one object, and the entry ends the moment it leaves the
    battlefield (`end_redirects_to`, from `zones.move_object`), because an oid
    survives the zone change and the creature that comes back is a new object
    (400.7) the spell never chose.
    """

    #: The chosen creature, which receives the damage instead.
    to: int
    #: Who controlled the spell, for ``permanents``' "you".
    controller: int
    #: The seat whose damage is redirected, or ``None`` for no seat.
    player: int | None = None
    #: A selector over the permanents whose damage is redirected, or ``None``.
    permanents: Mapping[str, Any] | None = None
    duration: str = "this_turn"
    #: The spell or permanent that installed it, for the log.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "to": self.to,
            "controller": self.controller,
            "player": self.player,
            "permanents": dict(self.permanents) if self.permanents is not None else None,
            "duration": self.duration,
            "source": self.source,
        }


#: The one clock a :class:`DamageRedirect` runs on.
DAMAGE_REDIRECT_DURATIONS = ("this_turn",)

#: The two clocks a :class:`PermanentShield` can run on.  Both are printed:
#: "prevent all damage that would be dealt to him **this turn**" (Gideon Jura,
#: Gideon, Champion of Justice) and "**until your next turn**, prevent all damage
#: target permanent would deal" (Gideon of the Trials, Kiora, the Crashing Wave).
PERMANENT_SHIELD_DURATIONS = ("this_turn", "until_your_next_turn")

#: Which way a :class:`PermanentShield` faces.  ``to`` stops damage dealt **to**
#: the permanent, ``by`` stops damage the permanent **deals**, and ``to_and_by``
#: is Kiora's "dealt to and dealt by" -- one printed clause, so one record.
PERMANENT_SHIELD_DIRECTIONS = ("to", "by", "to_and_by")


@dataclass(frozen=True)
class PermanentShield:
    """"Prevent all damage that would be dealt to him this turn." / "…target
    permanent would deal."

    :class:`DamageShield` aimed at a **permanent** instead of a seat, and able to
    face either way.  Neither existing prevention could say it: the
    `prevent_damage` *static* is continuous for as long as its source stands on
    the battlefield (so as a printed line on Gideon it would shield him on every
    turn, not the one he animated in), and the `prevent_damage` *op* is keyed to
    a player.  Neither can stop damage a permanent *deals* at all.

    Lives **on the object** (:attr:`GameObject.damage_shields`), not on a state
    table, because the effect names that object and 400.7 ends it when the
    object leaves: an oid survives every zone change, so a table entry would
    follow a blinked creature into its next life, while
    `reset_permanent_state` clears this list on the way out.  Goad and detain
    are on the object for the same reason.

    ``duration`` is ``"this_turn"`` (cleared by the cleanup step) or
    ``"until_your_next_turn"`` (cleared in :attr:`player`'s untap step, beside
    detain, goad and the other "until your next turn" tables, and dropped when
    that player leaves the game -- their untap step is never coming).

    Not consumed by use, like `DamageShield`: every instance of damage in the
    window is prevented, and each fires its own `DAMAGE_PREVENTED`.
    """

    #: ``to``, ``by`` or ``to_and_by`` -- see `PERMANENT_SHIELD_DIRECTIONS`.
    dealt: str = "to"
    duration: str = "this_turn"
    #: Whose next turn ends it.  Meaningful only for ``until_your_next_turn``;
    #: recorded for both because it is also who installed the shield.
    player: int | None = None
    #: The permanent or spell that installed it, for the log.
    source: int | None = None
    #: "Prevent all **combat** damage that would be dealt to it this turn"
    #: (Fleeting Flight, Azorius Ploy): only damage dealt as combat damage
    #: (510.2) is stopped, so a burn spell or a fight still lands.
    #: `DamageShield.combat_only`'s permanent twin.
    combat_only: bool = False
    #: "If damage would be dealt to that creature this turn, prevent that damage
    #: and put that many +1/+1 counters on it" (Gatta and Luzzu, 615.5): the id
    #: tying this shield to its "prevented this way" rider, carried as
    #: ``shield`` on every `DAMAGE_PREVENTED` it fires.  `DamageShield.link`'s
    #: permanent twin, drawn from the same `GameState.alloc_timestamp`, so a
    #: linked shield never deduplicates.  ``None`` is a shield with no rider.
    link: int | None = None

    @property
    def stops_damage_to(self) -> bool:
        return self.dealt in ("to", "to_and_by")

    @property
    def stops_damage_by(self) -> bool:
        return self.dealt in ("by", "to_and_by")

    def stops(self, *, by: bool, is_combat: bool) -> bool:
        """Whether this shield prevents damage dealt to (or, with ``by``, by) its object."""
        if self.combat_only and not is_combat:
            return False
        return self.stops_damage_by if by else self.stops_damage_to

    def to_dict(self) -> dict[str, Any]:
        return {
            "dealt": self.dealt,
            "duration": self.duration,
            "player": self.player,
            "source": self.source,
            "combat_only": self.combat_only,
            "link": self.link,
        }


#: The quality "protection from **everything**" (Teferi's Protection, The One
#: Ring, Progenitus).  A sentinel in the same flat set of strings every other
#: protection quality lives in, rather than a second field: four rules already
#: ask "is this source one of the qualities?" and a boolean beside the set would
#: mean adding a second question to all four, which is exactly how one of them
#: comes to be forgotten.  It cannot collide -- no card type, subtype or colour
#: is called "everything".
PROTECTION_EVERYTHING = "everything"

#: The quality "protection from **colorless**" (Giver of Runes, 702.16 with
#: 105.2c).  Colorless is not a colour, so it cannot be a letter in
#: ``from_colors``, and a colourless source has an empty colour set, so no
#: quality built from what the source *has* could ever match it -- the match is
#: on what it lacks.  A sentinel for :data:`PROTECTION_EVERYTHING`'s reason: one
#: more string in the one flat set the four protection rules already read.  No
#: card type, subtype or colour is called "colorless" either.
PROTECTION_COLORLESS = "colorless"

#: Qualities that are not read off the source's characteristics.  The loader
#: refuses them as a written ``from_subtypes`` entry, where they would otherwise
#: sneak in as the sentinel without the flag that means it.
PROTECTION_SENTINELS = frozenset({PROTECTION_EVERYTHING, PROTECTION_COLORLESS})

#: "Protection from mana value 3 or less" (Reaver Titan) and "…3 or greater"
#: (Mistmeadow Skulk): the comparison operators a ``from_mana_value`` quality
#: takes, and the words each is printed with.  Only the two any printed card
#: says; a strict ``<`` or ``>`` is the same quality one number over.
PROTECTION_MANA_VALUE_OPS = {"<=": "or less", ">=": "or greater"}
_MANA_VALUE_PREFIX = "mana value "


def mana_value_quality(op: str, value: int) -> str:
    """The protection quality for a mana-value comparison, as the card prints it.

    A string in the same flat set every other quality lives in, for
    :data:`PROTECTION_EVERYTHING`'s reason: the four rules that read protection
    ask one question of one set, and a second field beside it is the one some
    rule forgets.  Spelled as the printed words, so the targeting reason reads
    "Protection from mana value 3 or less" with no translation.  No card type,
    subtype or colour begins "mana value ".
    """
    return f"{_MANA_VALUE_PREFIX}{int(value)} {PROTECTION_MANA_VALUE_OPS[op]}"


def parse_mana_value_quality(quality: str) -> tuple[str, int] | None:
    """``(op, value)`` for a :func:`mana_value_quality` string, else None."""
    if not quality.startswith(_MANA_VALUE_PREFIX):
        return None
    number, _, words = quality[len(_MANA_VALUE_PREFIX):].partition(" ")
    if not number.isdigit():
        return None
    for op, printed in PROTECTION_MANA_VALUE_OPS.items():
        if words == printed:
            return op, int(number)
    return None

#: The durations a :class:`PlayerProtection` can carry.  Both printed sentences
#: say "until your next turn"; ``this_turn`` is here because the cleanup step
#: already sweeps every other timed table on that word and a protection that
#: could not say it would be the one exception.
PLAYER_PROTECTION_DURATIONS = ("this_turn", "until_your_next_turn")


@dataclass(frozen=True)
class PlayerProtection:
    """"You gain protection from everything until your next turn."

    Protection over a **player**, which the existing protection cannot be.
    `characteristics.protection_from` walks `_battlefield_statics` and matches
    each static's `affects` against a *permanent*; `static_filter_keys` has no
    way to name a seat, and `grant_protection` resolved its recipients through
    `choose_objects` and skipped anything not `on_battlefield`. So a player
    could never receive it from either end.

    Lives on the table (:attr:`GameState.player_protections`) beside
    `damage_shields`, for that record's reason: the effect belongs to no
    permanent and outlives whatever installed it. Teferi's Protection is an
    Instant that leaves nothing behind at all.

    **One entry per quality**, the way granted object protection is one
    `TempEffect` per quality -- so `player_protection_from` returns the same flat
    set of strings `protection_from` does and the rules that read protection do
    not learn a second shape. :data:`PROTECTION_EVERYTHING` is one of those
    strings.

    ``duration`` is ``"this_turn"`` (cleared by the cleanup step) or
    ``"until_your_next_turn"`` (cleared in :attr:`player`'s untap step, beside
    detain, block prohibitions and unblockables). The second is not a turn
    *number*: eliminate a player and "your next turn" moves, which is why the
    player is recorded and the deadline is not.
    """

    #: The protected seat. Also whose next turn ends it -- both printed cards
    #: say "**you** gain protection … until **your** next turn", one sentence
    #: about one player, so splitting recipient from clock would be inventing a
    #: card.
    player: int
    quality: str = PROTECTION_EVERYTHING
    duration: str = "until_your_next_turn"
    #: The spell or permanent that granted it, for the log. Not part of the
    #: lifetime: Teferi's Protection is in the graveyard before its protection
    #: has done anything at all.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "player": self.player,
            "quality": self.quality,
            "duration": self.duration,
            "source": self.source,
        }


#: The durations a :class:`LifeLock` can carry.  Both are here for the reason
#: :data:`PLAYER_PROTECTION_DURATIONS` carries both: the printed sentence says
#: "until your next turn", and a table the cleanup step cannot sweep on
#: ``this_turn`` would be the one exception among the timed tables.
#: The durations an `OutcomeLock` may carry.  "This turn" is the only one any
#: printed card in this family uses -- Angel's Grace is an Instant and says it
#: outright -- and the list exists so a typo in a card file fails at load time
#: like every other piece of DSL vocabulary.
OUTCOME_LOCK_DURATIONS = ("this_turn",)


@dataclass(frozen=True)
class OutcomeLock:
    """"You can't lose the game this turn and your opponents can't win the game
    this turn." -- Angel's Grace.  Rules 104.2a, 104.3b and 614.

    ``sba._eliminate`` and ``sba.declare_win`` were the engine's only two writers
    of a game result, and `sba.declare_win`'s own docstring listed this among the
    things "deliberately not modelled, because no card in the pool needs it yet",
    adding that it "is replacement-shaped and belongs beside the other continuous
    prohibitions". Angel's Grace is the first card in the pool to need it.

    A **timed table** rather than a static, for `LifeLock`'s three reasons, which
    apply here unchanged: Angel's Grace is an Instant, so no permanent is left
    behind to carry a static; the prohibition ends at a fixed moment rather than
    when a source leaves; and the effect belongs to no object at all. Platinum
    Angel and Abyssal Persecutor want the *continuous* form of the same
    sentence, which is a static and is not built here -- see
    `docs/rules-coverage.md`.

    **Two fields, not one, because they are two sentences.** Angel's Grace prints
    both halves and most cards print only one: Platinum Angel says "you can't
    lose the game and your opponents can't win the game", but Abyssal Persecutor
    says only "you can't win the game". Folding them together would make every
    card in the family symmetric, which none of them is.

    104.3b is why ``cant_lose`` is not the same as setting life to 1: a player
    under it keeps playing at zero or negative life and loses the moment the lock
    ends. That is the whole of what Angel's Grace buys -- a turn at 1 life or
    less to find an answer -- and it is why this is a check inside
    `_player_losses` rather than a rewrite of the life total.
    """

    #: The seat the prohibition is about.
    player: int
    #: "**You** can't lose the game this turn."
    cant_lose: bool = False
    #: "Your opponents can't **win** the game this turn." Recorded against each
    #: named seat rather than as "everyone but the caster", so a one-sided
    #: printing reads the same way a symmetric one does.
    cant_win: bool = False
    duration: str = "this_turn"
    #: What installed it, for the log.
    source: int | None = None


@dataclass(frozen=True)
class FlashPermission:
    """ "Until your next turn, you may cast sorcery spells as though they had
    flash." -- Teferi, Time Raveler's +1.

    The timed, one-shot twin of the `cast_as_though_flash` static: a loyalty
    ability leaves no permanent behind whose static could carry it, the
    permission ends at a fixed moment rather than when a source leaves, and it
    covers cards drawn after it resolved -- so it belongs to the *player*, in a
    timed table beside `outcome_locks`, and `casting._timing_ok` reads it.
    ``types`` narrows it to spells of those card types (empty: every spell).

    ``subtypes`` narrows it by **creature type** (205.3m), and ``next_spell``
    makes it single-use: "{T}: The next spell of the chosen type you cast this
    turn can be cast as though it had flash" -- Witness, Progenitor's Icon. The
    type is a literal by the time it is here, snapshotted from the source's
    `chosen_type` as the ability resolved, so an Icon that has left since still
    names the type it named. A one-shot permission is **used up by the cast**
    and not by the timing it relaxed -- see
    `temp_effects.consume_next_spell_flash_permissions`.
    """

    #: Who may cast at instant speed.
    player: int
    #: The card types it covers; empty for every spell.
    types: tuple[str, ...] = ()
    #: The creature types it covers (any of them); empty for every spell.
    subtypes: tuple[str, ...] = ()
    #: Single-use: the first matching spell its player casts removes it.
    next_spell: bool = False
    #: ``this_turn`` or ``until_your_next_turn``.
    duration: str = "until_your_next_turn"
    #: What installed it, for the log.
    source: int | None = None


@dataclass(frozen=True)
class NextSpellDiscount:
    """ "The next instant or sorcery spell you cast this turn costs {X} less to
    cast, where X is the number of Wizards you control as this ability
    resolves." -- Kaza, Roil Chaser.

    `FlashPermission`'s ``next_spell`` shape with a price instead of a timing:
    owned by the player, not by a permanent (Kaza may be gone before the spell
    is cast), single-use, and over at cleanup. ``amount`` is a number by the
    time it is here -- "as this ability resolves" is read once, by the op --
    so a Wizard dying in between changes nothing. ``types`` narrows it to
    spells of any of those card types; empty, it is the next spell of any kind
    (Mutated Cultist). Read by `cost_reduction.cost_reduction`, spent by
    `temp_effects.consume_next_spell_discounts` off the cast.

    ``next_spell`` false is the every-spell form: "instant and sorcery spells
    you cast this turn cost {1} less" (Spellbinding Soprano) is the same row,
    owned by the player for the same reason -- the attacking creature may die
    in combat and the discount outlives it (611.2a) -- but no cast spends it,
    and it goes at cleanup with the rest.
    """

    #: Whose next spell is cheaper.
    player: int
    #: How much generic mana less, fixed when the effect resolved.
    amount: int
    #: The card types it covers (any of them); empty for every spell.
    types: tuple[str, ...] = ()
    #: Single-use: the first matching spell its player casts removes it.
    #: False, it discounts every matching spell until cleanup.
    next_spell: bool = True
    #: What installed it, for the log.
    source: int | None = None


#: The durations a `FlashPermission` may carry.
FLASH_PERMISSION_DURATIONS = ("this_turn", "until_your_next_turn")

#: The binding an activated ability's stack item carries its source's
#: `chosen_type` in, written by `Game._activate` before the cost is paid.
#: Last-known information for "of the chosen type": a permanent that leaves
#: the battlefield forgets its choice (`reset_permanent_state`), and an ability
#: already on the stack still resolves off what it was -- Witness,
#: Progenitor's Icon killed in response still grants its flash.
ACTIVATION_CHOSEN_TYPE = "source_chosen_type"

#: The binding a spell's stack item carries the creature type its caster
#: chose while paying a ``choose_type`` additional cost in (Celestial
#: Reunion's "choose a creature type and behold two creatures of that type").
#: Written by `costs.pay`, bound on the item by `Game._cast`, copied with the
#: rest of the bindings by a spell copy (707.10), and written onto the spell's
#: `chosen_type` by `stack._resolve_spell` before its effects run.
CAST_CHOSEN_TYPE = "cast_chosen_type"


#: The durations a `LifeFloor` may carry.
LIFE_FLOOR_DURATIONS = ("this_turn",)


@dataclass(frozen=True)
class LifeFloor:
    """"Until end of turn, damage that would reduce your life total to less than 1
    reduces it to 1 instead." -- Angel's Grace.  Rule 614.

    A **floor on the total**, not a prevention, and that distinction is the card.
    `DamageShield` is a Fog: the damage never happens, so a player at 40 ends the
    turn at 40. Angel's Grace lets the damage through and stops the total passing
    1, which is why it is normally cast *to survive at 1 life* -- and why it pairs
    with `OutcomeLock` on the same card, since surviving at 1 is useless if the
    next point kills you.

    Its own table rather than a field on `OutcomeLock`, because they are separate
    sentences that separate cards print separately, and one timed table per
    rules-relevant thing is the shape every other table here already has.

    It floors **damage only**, which is the printed word. An ordinary `lose_life`
    walks straight past it, so a Phyrexian cost or a Bitterblossom still takes
    you below 1 under Angel's Grace -- which is correct, and is the reason this is
    read in `damage_player` and nowhere else.
    """

    player: int
    #: The total the damage may not take this player below. 1 on every printed
    #: card, and a field rather than a constant because nothing about the rule
    #: requires that number.
    floor: int = 1
    duration: str = "this_turn"
    source: int | None = None


#: The durations a `PlayerHexproof` may carry. "Until end of turn" is the only
#: one printed on a card that installs one.
PLAYER_HEXPROOF_DURATIONS = ("this_turn",)


@dataclass(frozen=True)
class PlayerHexproof:
    """"**You** and permanents you control gain hexproof until end of turn." --
    Lazotep Plating.  Rule 702.11d.

    Hexproof over a **player** for a while, which neither end of the engine
    could say. The `player_hexproof` static lives on a permanent, so an Instant
    that leaves nothing behind cannot carry it, and an emblem holding it would
    last forever; `grant_keyword` writes a `TempEffect` onto an *object*, and a
    seat is not one. `PlayerProtection` is the near miss and the wrong card:
    protection also prevents damage and stops the player's *own* spells
    targeting them, where hexproof only turns away opponents.

    Its own table, read beside the static by
    `player_statics.player_has_hexproof` -- the one question
    `targeting._player_allowed` asks -- so declaring targets and the 608.2b
    re-check both see it. Swept in the cleanup step with the tables beside it.
    """

    player: int
    duration: str = "this_turn"
    #: The spell that granted it, for the log. Not part of the lifetime: Lazotep
    #: Plating is in the graveyard before its hexproof has done anything.
    source: int | None = None


#: The durations a `TokenMultiplier` may carry. "Until end of turn" is the only
#: one printed on a card that installs one.
TOKEN_MULTIPLIER_DURATIONS = ("this_turn",)


@dataclass(frozen=True)
class TokenMultiplier:
    """"Until end of turn, if one or more tokens would be created under your
    control, twice that many of those tokens are created instead." -- Kaya,
    Geist Hunter's -2.  Rules 611.2a, 614.

    The timed twin of a `replace_token_creation` static with `token_multiplier`,
    and the difference is who holds it. A static is read off a permanent for as
    long as that permanent is on the battlefield; this is the continuous effect
    a *resolved* ability created (611.2a), so it belongs to the table and keeps
    applying after the planeswalker that made it has died, been exiled or been
    bounced.

    Read in `primitives._token_creation_plan` beside the statics, as one more
    replacement of the creation, applied once (614.5) -- so it compounds with a
    Parallel Lives exactly as a second Parallel Lives would. **Never
    deduplicated**: two -2s resolved in one turn are two replacement effects, and
    each doubles the creation once.
    """

    #: The seat whose tokens are multiplied: "created **under your control**".
    #: Fixed as the ability resolves, never re-read from the source.
    player: int
    multiplier: int = 2
    duration: str = "this_turn"
    #: The object whose ability installed it, for the log. Not part of the
    #: lifetime.
    source: int | None = None


#: The durations an `UncounterableGrant` may carry. "This turn" is the only one
#: printed on a card that installs one.
UNCOUNTERABLE_GRANT_DURATIONS = ("this_turn",)


@dataclass(frozen=True)
class UncounterableGrant:
    """"Creature spells you cast this turn can't be countered." -- Domri,
    Anarch of Bolas's +1. Rules 611.2a, 611.2c, 701.6a.

    The timed twin of a `spells_cant_be_countered` static, and the difference
    is who holds it -- `TokenMultiplier`'s argument exactly. A static is read
    off a permanent for as long as that permanent is on the battlefield; this
    is the continuous effect a *resolved* ability or spell created (611.2a), so
    it belongs to the table and keeps applying after the walker has died or
    Veil of Summer has gone to the graveyard.

    It modifies a rule rather than a characteristic, so 611.2c lets it reach
    objects that did not exist as it resolved: it is asked whenever a `counter`
    op tries, of whatever spell is on the stack then. A spell its player
    already had on the stack is covered too, which is what Veil of Summer cast
    in response to a counterspell is for.

    ``affects_spells`` is the static's printed-face filter, with the chosen
    type and colour already substituted from the source as it resolved. The
    seat is ``player``, never the filter's: every printed sentence says "you".

    ``cast`` is "spells you **cast**" (Domri) rather than "spells you
    **control**" (Veil of Summer): a copy was never cast (707.10), so it is
    not covered. ``next_spell`` is "the next creature spell you cast this turn"
    (Insist, Overmaster): the first matching cast **binds** the grant to its
    stack item (``sid``) and from then on the grant covers that spell alone --
    see `temp_effects.bind_next_spell_uncounterable_grants`.
    """

    #: Whose spells are covered. Fixed as the effect resolves.
    player: int
    #: The printed-face filter; ``None`` covers every spell of the player's.
    affects_spells: Mapping[str, Any] | None = None
    #: Only spells the player cast, not copies they control.
    cast: bool = False
    #: Single-use: the first matching cast binds the grant to that spell.
    next_spell: bool = False
    #: For a bound ``next_spell`` grant: the stack item it now covers.
    sid: int | None = None
    duration: str = "this_turn"
    #: The object whose ability installed it, for the log. Not part of the
    #: lifetime.
    source: int | None = None


@dataclass(frozen=True)
class CascadeGrant:
    """"The next creature spell you cast this turn has cascade." -- Sloppity
    Bilepiper. Rules 702.85a, 611.2a.

    `UncounterableGrant`'s ``next_spell`` shape with an ability instead of a
    shield: owned by the player (the Bilepiper may be gone before the spell is
    cast), bound by the first matching cast to that spell's stack item
    (``sid``), and swept at cleanup. What it gives is **the spell's own
    cascade**: `triggers._candidate_abilities` yields the rules-supplied
    `carddef.CASCADE_TRIGGER` off the bound spell, so the trigger's source is
    the spell, its ceiling is that spell's mana value, and it resolves whatever
    became of the permanent that granted it.

    ``affects_spells`` is the printed-face filter ("creature", "noncreature");
    ``None`` is the next spell of any kind (Bigger on the Inside).
    """

    #: Whose next spell gains cascade.
    player: int
    #: The printed-face filter; ``None`` matches every spell.
    affects_spells: Mapping[str, Any] | None = None
    #: The stack item it was bound to by the cast that spent it.
    sid: int | None = None
    #: The object whose ability installed it, for the log.
    source: int | None = None


LIFE_LOCK_DURATIONS =("this_turn", "until_your_next_turn")


@dataclass(frozen=True)
class LifeLock:
    """"Until your next turn, your life total can't change." -- 118.5, 614.

    A prohibition on the *change*, in **both** directions, and that is what
    separates it from everything the engine already had. `replace_life_loss` is
    the nearest miss and misses three ways: it is a `static_effect`, so only a
    permanent can carry one and an Instant's `spell_effects` cannot install it;
    it multiplies a loss rather than forbidding a change, and a multiplier of
    zero would still be a downward-only rewrite; and it is wired into
    `lose_life` and the loss half of `damage_player` only, so `gain_life` walks
    straight past it. `DamageShield` is player-scoped but stops only damage.

    Damage is still **dealt** while this stands. The lock is on the life total,
    not on the damage: lifelink still gains nothing (that gain is a life change
    too, on whoever has the lock), commander damage is still tallied, and
    `DAMAGE_DEALT` still fires. Only the life total holds still. Protection is
    the effect that stops the damage itself, and Teferi's Protection prints both
    sentences precisely because they are two different things.

    Paying life becomes impossible rather than free (118.4 makes paying life a
    loss of life, and a cost that cannot be paid cannot be paid), so `can_pay`
    refuses it -- which is the difference between a War Room that draws for
    nothing and one that cannot be activated.

    Lives on the table (:attr:`GameState.life_locks`) beside `player_protections`
    and `damage_shields`, for their reason, and shares their clock: cleared in
    :attr:`player`'s untap step, keyed by the seat and never by a turn number.
    """

    #: The seat whose life total is frozen. Also whose next turn ends it: the
    #: printed sentence is one sentence about one player.
    player: int
    duration: str = "until_your_next_turn"
    #: The spell that installed it, for the log. Not part of the lifetime.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "player": self.player,
            "duration": self.duration,
            "source": self.source,
        }


#: The durations a :class:`CastLock` can carry.  Both, for the reason
#: :data:`LIFE_LOCK_DURATIONS` carries both: the printed sentence says "until
#: your next turn", and a timed table the cleanup step could not sweep on
#: ``this_turn`` would be the one exception among them.
CAST_LOCK_DURATIONS = ("this_turn", "until_your_next_turn")


#: The zones a `CastLock` can shut, and the set ``except_zones`` is subtracted
#: from.
#:
#: Every zone there is, including the stack and the battlefield, because both
#: are places a spell is cast from here: a prepared permanent offers a cast
#: from the battlefield, and `ops_stack.op_cast_copy` casts a copy sitting on
#: the stack. "Anywhere other than their hands" means anywhere, and a list that
#: quietly omitted a zone would be a lock with a door left open.
#:
#: A lock that shuts **all** of them is the total prohibition -- "you can't
#: cast spells this turn" -- and `player_statics.player_cant_cast_spells` reads
#: it as one, so the cast of a copy (707.12), which has no zone to compare, is
#: refused too.
CASTABLE_ZONES = ("library", "hand", "battlefield", "graveyard", "exile", "stack", "command")


@dataclass(frozen=True)
class CastLock:
    """"Until your next turn, your opponents can't cast spells from anywhere
    other than their hands." -- Avatar's Wrath.

    A prohibition on casting **from named zones**, over named seats, with a
    clock. Three things at once, and the engine had none of them together.

    **Not the `cant_cast_spells` static.** That one is player-wide and total:
    the loader refuses an `affects` or an `amount` beside it (see
    `loader.__init__`) precisely so a narrower printed line cannot load as a
    strictly stronger lock, and written bare here it would forbid the
    opponents' **hand** casts too -- a far harsher card than the one printed.
    It is also a `static_effect`, so only a permanent can carry one, and
    Avatar's Wrath is a sorcery that exiles itself.

    **Not a `set_turn_flag`.** A turn flag is read by `has_turn_flag`
    conditions and by nothing in the legality path, so a player "flagged"
    locked would go on casting; and it expires at the turn boundary rather than
    at the locking player's next turn, which is one turn too soon at a
    four-player table.

    Lives on the table (:attr:`GameState.cast_locks`) beside `life_locks` and
    `player_protections`, for their reason, and shares their clock: cleared in
    :attr:`player`'s untap step, keyed by a seat and never by a turn number,
    because eliminating a player moves everybody else's "next turn".

    :attr:`player` is the seat whose next turn **ends** it -- the `_expired`
    contract every timed table here shares -- and :attr:`affects` is who is
    *locked*. The first table where the two differ, and they have to: the
    printed sentence is "until **your** next turn, **your opponents** can't
    cast", one clock and several other seats. `DamageShield` overloads
    ``player`` the other way and is the reason `clear_damage_shields` cannot
    use `_expired`; splitting the two fields here keeps this table on the
    shared helper.
    """

    #: Whose next turn ends this. Never a turn number.
    player: int
    #: The seats that can't cast. A tuple rather than a set so the record stays
    #: hashable and `==` deduplicates two copies of one sentence.
    affects: tuple[int, ...] = ()
    #: The zones a locked player can't cast from, as `Zone` values. Named
    #: positively rather than as "everywhere except the hand", because the
    #: reader compares against `costs.zone_of` and a positive list needs no
    #: inversion at the point of use -- and because a card that locks exactly
    #: one zone ("can't cast spells from graveyards") is then the same record
    #: with a shorter list.
    zones: tuple[str, ...] = ()
    duration: str = "until_your_next_turn"
    #: The spell that installed it, for the log. Not part of the lifetime:
    #: Avatar's Wrath exiles itself on resolution and the lock stands anyway.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "player": self.player,
            "affects": list(self.affects),
            "zones": list(self.zones),
            "duration": self.duration,
            "source": self.source,
        }


#: The durations an :class:`AttackTax` can carry.  Both, for the reason
#: :data:`CAST_LOCK_DURATIONS` carries both: the printed sentence says "until
#: your next turn", and a timed table the cleanup step could not sweep on
#: ``this_turn`` would be the one exception among them.
ATTACK_TAX_DURATIONS = ("this_turn", "until_your_next_turn")


@dataclass(frozen=True)
class AttackTax:
    """"Until your next turn, creatures can't attack you unless their controller
    pays {2} for each of those creatures." -- Summon: Yojimbo, chapters II-III.

    The **timed** form of the `attack_tax` static (Propaganda), installed by a
    resolving ability rather than carried by a permanent. The static cannot
    say it: it is read off `_battlefield_statics` for exactly as long as its
    source sits there, with no clock, and a Saga that is sacrificed after its
    last chapter would take the tax with it a turn early. `cant_attack_player`
    is the other near miss and is a wall with no price -- a lock, strictly
    stronger than the printed toll.

    Lives on the table (:attr:`GameState.attack_taxes`) beside `cast_locks`,
    for their reason, and shares their clock: cleared in :attr:`player`'s untap
    step, keyed by a seat and never by a turn number. :attr:`player` is both
    the protected seat and the clock, because the printed sentence is one
    sentence about one player -- "can't attack **you**", "until **your** next
    turn".

    **Not deduplicated**, unlike the locks beside it. A lock does not stack --
    two "can't cast" say what one does -- but a tax does: two Propagandas
    charge {4}, and two of these records are two effects, each asking its own
    payment (508.1g totals them). `player_statics.attack_tax` sums them with
    the static ones.

    Planeswalkers are not taxed. The sentence names "you", and attacking a
    planeswalker is not attacking its controller (506.2) -- Propaganda's
    reading, which is the static's default too.
    """

    #: The protected seat, and whose next turn ends this.
    player: int
    #: The mana each attacking creature costs, as a mana string ("{2}").
    mana: str = ""
    duration: str = "until_your_next_turn"
    #: What installed it, for the log. Not part of the lifetime: the tax
    #: stands after the Saga that installed it is gone.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "player": self.player,
            "mana": self.mana,
            "duration": self.duration,
            "source": self.source,
        }


#: The durations a :class:`SacrificeRestriction` can carry.  One word, and only
#: one, is printed: "you can't sacrifice those creatures **this turn**" (Call for
#: Aid).  A tuple of one for the reason :data:`DAMAGE_SHIELD_DURATIONS` is one --
#: so the loader can name the implemented set in its error the way the lists
#: above do, and so a second word, if a card ever prints one, is added here
#: rather than smuggled in as a default nobody clears.
#:
#: `BlockProhibition`'s ``until_your_next_turn`` is deliberately absent: no
#: printed one-shot forbids a sacrifice past this turn, and a duration with a
#: clock nothing ever winds would be a permanent prohibition wearing a
#: temporary one's clothes.
SACRIFICE_RESTRICTION_DURATIONS = ("this_turn",)

#: The durations the `cant_sacrifice` op takes: the table's, plus "It gains
#: \"This permanent can't be sacrificed\" **until the end of your next turn**"
#: (Stilt-Man, Towering Terror).  That one is not a row in the table but a
#: `TempEffect(kind="cant_sacrifice")` on the permanent itself, because it is a
#: granted ability and has to end with the object (400.7): an oid survives a
#: zone change, and across a turn boundary a flickered permanent coming back
#: still protected is a reachable line rather than a curiosity.
CANT_SACRIFICE_DURATIONS = (*SACRIFICE_RESTRICTION_DURATIONS, "end_of_your_next_turn")


@dataclass(frozen=True)
class SacrificeRestriction:
    """"You can't sacrifice those creatures this turn." (701.17b.)

    The engine had **no** sacrifice prohibition at all, and the three things that
    look like one are each a different game action:

    * `lock_abilities` stops a permanent's own activated abilities being
      activated.  A sacrifice outlet is somebody *else's* ability -- an Altar,
      a Bloodthrone Vampire -- and the fodder's abilities have nothing to do
      with it.  It also says nothing about the `sacrifice` op or an edict.
    * `replace_deaths` redirects a permanent's death *after* it has been
      sacrificed.  The creature still leaves the battlefield and the cost is
      still paid, which is not what "can't" means.
    * `indestructible` explicitly does not prevent sacrifice (701.17a), and
      neither does any prevention or protection: a sacrifice is not damage and
      not destruction.

    So it lives on the table (:attr:`GameState.sacrifice_restrictions`) beside
    `attack_restrictions`, `block_prohibitions`, `unblockables` and
    `damage_shields`, for the reason given there: a resolving sorcery leaves no
    permanent behind to own the effect, and the restriction outlives whatever
    installed it.

    **Keyed on the objects, not on a player**, even though the printed sentence
    says "*you* can't sacrifice those creatures".  Only a permanent's controller
    ever sacrifices it (701.17a), and Call for Aid has just handed that
    controller-ship to the spell's own caster -- so "you" and "whoever could
    sacrifice these" name the same seat, and a `player` field would be a second
    way to say the first.  A prohibition that a later control change could slip
    out of would be a strictly better card than the printed one.

    ``objects`` is the set chosen **at resolution** and is never a wildcard.
    "Those creatures" is the set the same spell just gained control of; a
    creature that enters afterwards was not one of them.  There is no
    ``objects=None`` counterpart of `BlockProhibition`'s "every creature": no
    printed one-shot forbids sacrificing the whole board, and a global sentinel
    would read the one-sided printed forms as two-sided ones.
    """

    #: The permanents that can't be sacrificed.  A tuple rather than a set so
    #: the record stays hashable, which is what lets the primitive deduplicate
    #: on the whole entry.
    objects: tuple[int, ...] = ()
    duration: str = "this_turn"
    #: The permanent or spell that installed it, for the log.  Not part of the
    #: lifetime: Call for Aid is a sorcery and is in a graveyard by the time the
    #: opponent reaches for their sacrifice outlet.
    source: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "objects": list(self.objects),
            "duration": self.duration,
            "source": self.source,
        }


#: The `StackItem.bindings` key a convoke spell's cast writes: the creatures
#: tapped to pay for it (702.51c, "a creature that convoked it"), struck out one
#: by one by `zones.move_object` as they leave the battlefield. Read by the
#: ``{"convoked": true}`` selector key.
CONVOKED_BINDING = "convoked"


@dataclass(frozen=True)
class LastKnown:
    """An object as it last existed on the battlefield (113.7a, 608.2h).

    ``obj`` is a shallow copy of the `GameObject` taken as it left, and
    ``chars`` the derived characteristics it had then. Written by
    `zones.move_object` into `StackItem.source_last_known` and asked through
    `selectors.matches`'s ``last_known``. The engine's explicit-LKI pattern
    again, filed only where a later question needs it rather than for every
    object that leaves.
    """

    obj: GameObject
    chars: Characteristics


@dataclass
class StackItem:
    """One object on the stack: a spell, or an activated/triggered ability."""

    sid: int
    kind: str  # "spell" | "ability"
    controller: int
    def_id: str
    oid: int | None = None  # the spell's GameObject (kind == "spell")
    source_oid: int | None = None  # the ability's source permanent
    ability_index: int | None = None
    #: ``"activated"`` or ``"triggered"`` for an ability, ``None`` for a spell.
    #: Recorded as the ability is put on the stack, the one moment it is known:
    #: "copy target **triggered** ability you control" (Strionic Resonator,
    #: Mister Fantastic) is read off this by `targeting._ability_matches`, and
    #: neither ``kind`` nor ``bindings`` can say it -- an activated ability's
    #: cost writes bindings too. A copy keeps it (706.10).
    ability_kind: str | None = None
    #: The ability's source as it last existed on the battlefield, once it has
    #: left: "copy target ability … from another **legendary** source that's
    #: not a commander" (The Peregrine Dynamo) is still asked of a source that
    #: was destroyed in response (113.7a). Filled by
    #: `zones.move_object` the first time the source leaves the battlefield
    #: with this item on the stack, and read by `targeting._ability_matches`'s
    #: ``ability_source`` clause in preference to the object now behind the
    #: oid -- which is a different object (400.7), or nothing for a token. A
    #: copy keeps it (706.10). ``None`` while the source is where it was.
    source_last_known: LastKnown | None = None
    targets: tuple[TargetRef, ...] = ()
    x: int = 0
    modes: tuple[int, ...] = ()
    #: Were :attr:`modes` *asked* as this was cast (601.2b), or is the empty
    #: tuple merely "nobody has chosen yet"?  The two are different answers and
    #: the tuple cannot tell them apart: "choose up to two" is allowed to choose
    #: none, and without this flag `op_choose_mode` reads that as unanswered and
    #: asks again on resolution -- a second question the player already answered,
    #: and one whose modes could no longer declare the targets they own.
    modes_answered: bool = False
    #: Whether the kicker cost was paid as this spell was cast.  Decided at cast
    #: time and read on resolution, because that is the only place it can be
    #: known: nothing about the object afterwards records what was paid for it.
    kicked: bool = False
    #: **Gift** (702.164a): which opponent was promised a gift as this spell was
    #: cast, or ``None`` if none was. Decided at cast time and read on
    #: resolution, exactly as `kicked` is -- and a seat rather than a bool,
    #: because the card's reward effect has to know *whose* it is.
    gift_to: int | None = None
    evoked: bool = False
    #: Cast for its **warp** cost. Read on resolution, and it is the only cast
    #: flag here whose riders are the *rule's* rather than the card's: a warped
    #: permanent is exiled at the beginning of the next end step and may then be
    #: cast from exile on a later turn, and no warp card prints a sentence
    #: saying so. See `_place_after_resolution`.
    warped: bool = False
    #: Cast for a **granted** blitz cost (702.152a, `Action.blitzed`).
    #: `warped`'s kind of flag -- every rider is the rule's, because the card
    #: that has blitz this way prints none of them -- and read at the same
    #: moment, in `_place_after_resolution`. A printed blitz is `evoked`.
    blitzed: bool = False
    #: Cast for a **granted** evoke cost (702.74a, `Action.granted_evoke`) on a
    #: card whose own text does not sacrifice it -- `warped`'s kind of flag,
    #: the rider being the rule's. Copied onto the object as
    #: `cast_evoke_sacrifice` just before the permanent enters, so
    #: `triggers._candidate_abilities` hears its arrival. Whether the spell is
    #: *evoked* is `evoked`, set beside this by `Game._cast`.
    evoke_sacrifice: bool = False
    #: Cast for its **impending** cost (702.176a). `warped`'s kind of flag --
    #: every rider is the rule's -- and read at the same moment: copied onto
    #: the object as `cast_impending` just before the permanent enters, so the
    #: enters-with-time-counters replacement can see it.
    impending: bool = False
    #: Cast for its **bestow** cost, which makes it an Aura spell with enchant
    #: creature. Read on resolution to decide which target list the spell has:
    #: the printed card declares none, and "enchant creature" comes from the
    #: rule rather than from the card.
    bestowed: bool = False
    #: Cast for its **mutate** cost. Read on resolution both for the target list
    #: (`MUTATE_TARGET`) and because such a spell does not become a permanent of
    #: its own -- it merges into the one it targeted.
    mutated: bool = False
    #: Cast **fused**: both halves at once. Read on resolution for the target
    #: list (both halves' together) and for the effects (both halves', through
    #: one context -- the same shape `spliced` uses, and for the same reason).
    fused: bool = False
    #: Cast from a graveyard for its flashback cost. Read on
    #: resolution both by the `cast_from_graveyard` condition and by
    #: the once-only rider that exiles the card instead of
    #: returning it to the graveyard.
    flashback: bool = False
    #: Cast for an escape cost a **permission granted** (Underworld Breach, The
    #: Grim Captain's Locker), not the card's own. Read by `stack.escaped`: the
    #: spell escaped (702.138c), and it goes back to the graveyard afterwards.
    granted_escape: bool = False
    #: Cast out of a graveyard under a **permission granted by a permanent** --
    #: Edgar, Master Machinist -- rather than by the card's own flashback. The
    #: granting permanent's oid, so the per-turn use is billed to the one the
    #: line was offered under, and `None` for everything else.
    graveyard_permission: int | None = None
    #: "If that spell would be put into your graveyard, exile it instead" --
    #: the rider an *effect* puts on a spell it casts (Helmut Zemo,
    #: Mastermind), set by `cast_card`'s ``exiles``. A replacement on the
    #: spell, so it is read wherever the spell leaves the stack for a
    #: graveyard: resolving, fizzling (608.2b) and being countered. On the
    #: item, not the card: it is not the card's own rider, and another cast of
    #: the same card by other means goes to the graveyard as usual.
    exiles_instead: bool = False
    #: "…that artifact **enters tapped**", the rider on that permission. Carried
    #: on the item rather than the object because `reset_permanent_state` runs
    #: on the way onto the battlefield and would wipe a flag set beforehand.
    enters_tapped: bool = False
    #: Cast for the card's overload cost, read on resolution by the
    #: `{"overloaded": true}` condition the card branches on.
    overloaded: bool = False
    #: Which of the card's `additional_cost_options` was paid, by index. Read on
    #: resolution by the `{"cost_option": n}` condition a tiered card branches
    #: on -- the tier that was bought decides which effect happens.
    cost_option: int | None = None
    #: **Spree** (702.166a): which priced modes were bought as this spell was
    #: cast, by index, ascending. Read on resolution by the
    #: `{"spree_mode": n}` condition each printed mode is an `if` on.
    #:
    #: A tuple rather than `cost_option`'s single index, and that is the whole
    #: mechanic: "choose one or more" buys a subset, so a card that recorded
    #: only the first chosen mode would run one effect having charged for three.
    spree_modes: tuple[int, ...] = ()
    #: Card ids spliced onto this spell as it was cast. Their `spell_effects`
    #: run after the host's, in the order they were spliced on -- which is what
    #: "add this card's effects to that spell" means, and why they are recorded
    #: here rather than executed at cast time.
    #: Cast face down for {3} -- morph. Read on resolution, where the permanent
    #: is marked before it enters.
    face_down: bool = False
    spliced: tuple[str, ...] = ()
    #: Values captured when the ability triggered (e.g. the land that was played).
    bindings: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    #: See `TriggerInstance.granted_by`.
    granted_by: int | None = None
    #: The granter's card id, snapshotted as a granted ability is activated.
    #: Read only when the granter object itself is gone -- a token popped by the
    #: token state-based action -- so the ability still resolves (608.2).
    granted_def_id: str = ""
    #: See `TriggerInstance.granted_ability`.
    granted_ability: Ability | None = None
    #: See `TriggerInstance.mana_spent`. A copy keeps it (706.10).
    mana_spent: bool = False
    #: See `TriggerInstance.face`.
    face: str = ""

    @property
    def is_spell(self) -> bool:
        return self.kind == "spell"

    def to_dict(self) -> dict[str, Any]:
        return {
            "sid": self.sid,
            "kind": self.kind,
            "controller": self.controller,
            "def_id": self.def_id,
            "oid": self.oid,
            "source_oid": self.source_oid,
            "ability_index": self.ability_index,
            "ability_kind": self.ability_kind,
            "targets": [t.to_dict() for t in self.targets],
            "x": self.x,
            "kicked": self.kicked,
            "gift_to": self.gift_to,
            "description": self.description,
        }


@dataclass
class TriggerInstance:
    """A triggered ability that has fired but is not yet on the stack."""

    source_oid: int
    ability_index: int
    controller: int
    bindings: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    #: Which card the ability is printed on, snapshotted when the trigger fired.
    #:
    #: A **token** that triggers on its own death is gone by the time the
    #: trigger is drained: the token state-based action pops it out of
    #: `state.objects` rather than moving it to a graveyard, so unlike every
    #: other permanent there is no object left to read the card off. The engine's
    #: explicit-LKI pattern, in the one place a card cannot reach with a
    #: `snapshot` op of its own.
    def_id: str = ""
    #: Set when this ability was *granted* -- the oid of the permanent whose
    #: `grantable_abilities` it came from.  Resolution has to look there rather
    #: than at the source's own abilities, which do not include it.
    granted_by: int | None = None
    #: The ability itself, for one *borrowed* off a card in exile -- Hazel's
    #: Brewmaster's "Foods you control have all activated abilities of all
    #: creature cards exiled with this creature" (`grant_exiled_abilities`).
    #: Its definition is in no ``grantable_abilities`` pool, so ``granted_by``
    #: cannot name where it lives, and the card may leave exile before the
    #: ability resolves (608.2). ``ability_index`` stays the recipient's
    #: position, and `stack.ability_of` answers with this when it is set.
    granted_ability: Ability | None = None
    #: "When you spend this mana to cast…" -- Study Hall. ``ability_index``
    #: names the *mana* ability, and the ability that triggered is the one
    #: riding it, `Ability.mana_spent_trigger`; `stack.ability_of` reads this
    #: flag to step from one to the other. A flag beside the index rather than
    #: an index of its own, because the rider is not in any abilities list.
    mana_spent: bool = False
    #: The id of the face the ability is printed on, snapshotted as it
    #: triggered. A transforming permanent can turn over before its trigger
    #: resolves -- Ashling, Rimebound's two first-main-phase triggers, where the
    #: one that pays {R} to transform resolves first -- and its index then
    #: names an ability of the *other* face. 113.7a: the ability resolves as
    #: the one that triggered, so `stack.ability_of` reads this face's list
    #: whenever the source no longer shows it.
    face: str = ""


@dataclass
class DelayedTrigger:
    """An effect scheduled to happen later -- at a named step, or on an event.

    "At the beginning of the next end step, return it to the battlefield." The
    engine's ordinary triggers all fire *from* an event that has just happened;
    this is the other shape -- an effect that has already resolved arranging for
    something to happen later, with no object left to hang a trigger on.

    ``turn`` is the turn it was created on, so "the *next* upkeep" is not this
    one when the card is cast during an upkeep.

    ``combat`` is set only by ``step == "end_of_combat"`` and is the
    :attr:`GameState.combat_number` this must fire at.  Every other step happens
    once a turn, so its name is enough to say *when*; a combat phase does not,
    since `extra_combat` shipped, and "at end of combat" means the end of the
    combat the delay was created in rather than the next one to come round.

    ``trigger`` is the **other half of 603.7**, and the two are exclusive: a
    delayed ability waits either for a moment ("at the beginning of the next end
    step") or for an event ("whenever one or more creatures you control deal
    combat damage to one or more players **this turn**").  When it is set,
    ``step`` is ``""`` -- there is no step to be due at, `turn._delay_due` says
    so out loud, and `triggers.collect` is what wakes this one instead.  It
    lives on the same list and in the same struct as the step-scoped form
    because everything else about the two is identical: the bindings are
    captured when it is created, the controller is captured with them, and it
    resolves with no permanent to hang itself on.

    ``duration`` is how long an event-watching subscription is good for, and it
    is the one thing the two printed shapes of it disagree about.  See
    :data:`DELAYED_DURATIONS`.

    ``your_turn`` is the difference between "at the beginning of the next end
    step" and "at the beginning of **your** next end step" -- 16 cards print the
    second, Necropotence among them.  A step name alone cannot tell them apart,
    because every seat has an end step: a delay created at instant speed during
    an opponent's turn is due at *that* opponent's end step under the first
    reading and a full turn later under the second, which for Necropotence is
    the difference between exiling a card and getting it back on the same turn
    somebody else is taking.  `turn._delay_due` compares
    ``state.active_player`` against :attr:`controller` when this is set.
    """

    step: str
    controller: int
    effects: tuple[dict[str, Any], ...] = ()
    bindings: dict[str, Any] = field(default_factory=dict)
    source_oid: int | None = None
    description: str = ""
    turn: int = 0
    combat: int | None = None
    #: "at the beginning of **your** next end step" -- due only on a turn this
    #: trigger's own controller is taking.
    your_turn: bool = False
    #: "at the beginning of **the next turn's** upkeep" (Portent) -- due only on
    #: a turn after the one it was created on. Not the default: a turn with an
    #: additional beginning phase (Sphinx of the Second Sun) has a second upkeep
    #: and draw step, which "the next upkeep" (The Eagles Are Coming) and "your
    #: next upkeep" (Pact of Negation) are and "the next turn's upkeep" is not.
    next_turn: bool = False
    trigger: TriggerSpec | None = None
    #: "Whenever **that creature** deals combat damage to a player or
    #: planeswalker this turn" -- Hunter's Insight. The one object this
    #: subscription is about, resolved to an oid *as the delayed ability is
    #: created* and compared against the event's subject when it fires.
    #:
    #: An oid rather than the target spec it came from, for the reason the
    #: bindings and the controller are captured here rather than re-read: the
    #: spell is in a graveyard before the first blow lands, so there is nothing
    #: left to resolve "that creature" against. `TriggerSpec.source` cannot
    #: stand in either -- it says "self", and a delayed ability has no self.
    #:
    #: ``None`` is every delayed trigger printed before this one: Forth
    #: Eorlingas! watches *any* creature you control, so a scope would be a
    #: strictly narrower card.
    #:
    #: A **tuple**, because "choose up to two target creatures ... whenever
    #: **either** of those creatures deals combat damage" (Tamiyo, Field
    #: Researcher) watches every object the subject resolved to, and any one of
    #: them firing is a match. An object that leaves the battlefield is struck
    #: out of it by `zones.move_object` (400.7: it comes back a new object), and
    #: a subscription whose last subject left is dropped -- which matters once
    #: the subscription outlives the turn.
    subject_oids: tuple[int, ...] | None = None
    #: "Whenever a creature deals combat damage **to Vraska**" -- the other end
    #: of the hit. The objects the damage must land on, resolved as the ability
    #: is created exactly as ``subject_oids`` is, and compared against the
    #: event's recipient (`triggers.RECIPIENT_KEYS`) rather than its subject --
    #: the subject stays the dealer, so "destroy **that creature**" is
    #: ``{"binding": "subject"}``. Released by `zones.move_object` the same way.
    recipient_oids: tuple[int, ...] | None = None
    #: Only read when ``trigger`` is set; see :data:`DELAYED_DURATIONS`.
    duration: str = "this_turn"
    #: "If damage is prevented **this way**" (615.5): the `DamageShield.link`
    #: or `PermanentShield.link` of the one shield this rider answers.  Set only
    #: by the ``effects`` of the `prevent_damage` and `prevent_damage_permanent`
    #: ops, on a ``damage_prevented`` subscription, and compared against the
    #: event's ``shield`` key -- so a Fog, a Selfless Squire or protection
    #: preventing the same damage pays nothing, and a second Inkshield's tokens
    #: come from its own shield only.  The link alone decides the match, so the
    #: rider answers its shield on either half of the event (a seat or a
    #: permanent).
    shield: int | None = None


#: How long an event-watching delayed ability stays subscribed, and what firing
#: does to it.  Two printed shapes, and they differ on both counts at once:
#:
#: ``this_turn``
#:     "**Whenever** one or more creatures you control deal combat damage to one
#:     or more players **this turn**, you become the monarch" (Forth Eorlingas!).
#:     A subscription with a stated lifetime, firing **every** time: an extra
#:     combat this turn is a second batch and a second trigger, so a "fired" flag
#:     would be the wrong shape.  `turn._cleanup_step` is what ends it.
#:
#: ``until_it_fires``
#:     "Exile target creature an opponent controls **until** an opponent becomes
#:     the monarch" (Palace Jailer).  The delayed ability *is* the end of a
#:     duration somewhere else, so it fires **once** and the subscription is then
#:     spent -- and it must outlive the turn, because the crown may not move for
#:     six of them.  `triggers._arm_delayed` strikes it off as it arms, and
#:     `turn._cleanup_step` leaves it alone.
#:
#: ``once_this_turn``
#:     "Copy the **next** instant or sorcery spell with mana value 2 or less you
#:     cast **this turn**" (Sea Gate Stormcaller).  The card the note below used
#:     to say did not exist: it separates the two axes, firing **once** like
#:     `until_it_fires` and expiring at cleanup like `this_turn`.  Struck off by
#:     `triggers._arm_delayed` as it arms, and dropped by `turn._cleanup_step`
#:     whether or not it ever fired.
#:
#: The two axes -- repeating-or-once, and turn-scoped-or-not -- are correlated in
#: the first two printed shapes, which is why this is one field rather than two
#: booleans.  They are **not** the same question, and `once_this_turn` is the
#: combination the other two cannot express: `this_turn` re-arms on every
#: matching spell, which on Sea Gate Stormcaller is a Thousand-Year Storm, and
#: `until_it_fires` outlives the turn, so a Stormcaller whose controller casts
#: nothing cheap copies a spell on some later turn instead.  Both were measured
#: in a real game rather than reasoned about.
#: ``until_your_next_turn``
#:     "**Until your next turn**, whenever either of those creatures deals combat
#:     damage, you draw a card" (Tamiyo, Field Researcher); "until your next
#:     turn, whenever a creature deals combat damage to Vraska, destroy that
#:     creature" (Vraska the Unseen). `this_turn`'s repeating subscription on
#:     611.2b's clock: it fires **every** time, `turn._cleanup_step` leaves it
#:     alone, and `primitives.clear_until_next_turn` drops it in its
#:     controller's untap step -- and when that controller leaves the game.
#: ``this_combat``
#:     "Whenever either of those creatures deals combat damage to a player
#:     **this combat**, put a +1/+1 counter on it" (Love on the Battlefield).
#:     `this_turn`'s repeating subscription on the combat phase's clock: it
#:     fires **every** time -- each creature, in each combat damage step -- and
#:     `combat.end_combat` drops it as the end of combat step begins, so an
#:     extra combat later in the turn is not "this combat". Installed only
#:     inside a combat phase (`op_delayed_trigger` does nothing outside one,
#:     where there is no combat for it to belong to); `turn._cleanup_step`
#:     drops one that somehow survived, with the other turn-scoped entries.
DELAYED_DURATIONS = (
    "this_turn",
    "until_it_fires",
    "once_this_turn",
    "until_your_next_turn",
    "this_combat",
)


@dataclass(frozen=True)
class CountersPut:
    """One COUNTER_PLACED, as the turn ledger remembers it.

    ``put_by`` is who put them (122.6a), not the recipient's controller: a
    counter you put on an opponent's creature is one **you** put. ``types``
    are the recipient's derived card types at the moment of placement, which
    is what "on a creature" asks -- the permanent may have left, or stopped
    being a creature, by the time the question is read.

    ``oid`` is the recipient, for "if a counter was put on Wakka this turn",
    and ``None`` once that permanent has left the battlefield (400.7): the
    object that comes back is a new one no counter was put on, while the
    placement still counts for whoever put it.
    """

    put_by: int
    counter: str
    amount: int
    types: frozenset[str]
    oid: int | None = None


@dataclass(frozen=True)
class GraveyardArrival:
    """One card put into a graveyard from another zone, as the turn ledger keeps it.

    "Whenever one or more land cards are put into your graveyard from anywhere
    **for the first time each turn**" (Crawling Sensation) asks about every
    such arrival since the turn began, including the ones before the asking
    permanent existed -- so the arrivals are remembered, not the firings.
    ``owner`` is the graveyard's owner (400.3), ``card`` the card id whose
    printed face a filter is matched against (the card may have left the
    graveyard since), ``from_zone`` where it came from and ``batch`` the
    simultaneous group (`state.event_batch`) it arrived in. Folded off
    PUT_INTO_GRAVEYARD, so tokens and replaced moves are absent for that
    event's reasons.
    """

    owner: int
    card: str
    from_zone: str
    batch: int


@dataclass(frozen=True)
class EnteredPermanent:
    """One permanent as it was **at the moment it entered the battlefield**.

    "If another Human entered the battlefield under your control this turn"
    (Éowyn, Shieldmaiden).  A past-tense question about an *event*, and the
    board cannot answer it in either direction: `exists` over the battlefield is
    true when a Human has sat there since turn three and nothing entered, and
    false when a Human entered this turn and died before combat.  Both are
    ordinary lines of play, which is why the ledger has to remember the arrival
    itself.

    A **snapshot** rather than a bare oid, and that is the whole design.  The
    record has to be readable after the object has left -- the entered-and-died
    case is exactly what the clause is for -- and once it has, nothing can be
    asked of it: a token is popped out of `state.objects` entirely, a card in a
    graveyard reports *printed* characteristics rather than derived ones, and
    `reset_permanent_state` has emptied whatever a continuous effect had granted
    it.  `creatures_attacked` above stores oids because its readers only count
    them and reach for the ones still on the battlefield; this one is asked
    *which*, filtered by subtype and controller, so the answer has to travel
    with the record.

    Read off **derived** characteristics at the moment of entry, which is the
    call `combat_damage_types` makes one field down and for the same reason: a
    changeling and a creature a static has made a Human both entered as Humans,
    and by the time the trigger is checked the static may be gone.

    ``controller`` is likewise controller-at-entry.  "Entered the battlefield
    under your control" is a fact about the arrival (rule 109.5 / 400.7): a
    creature that entered under an opponent and was stolen afterwards did not
    enter under yours, and one that entered under yours and was stolen away
    still did.
    """

    oid: int
    controller: int
    types: frozenset[str] = frozenset()
    subtypes: frozenset[str] = frozenset()
    colors: frozenset[str] = frozenset()
    #: Whether the arrival was a token (111.1). "Nontoken creatures you had
    #: enter the battlefield under your control this turn" -- Gyome, Master
    #: Chef -- asks it after the fact, and a token that has since left has been
    #: popped out of `state.objects` (704.5d), so the answer has to travel with
    #: the record like every other clause the filter reads.
    is_token: bool = False
    #: The `state.event_batch` the arrival belonged to -- which permanents
    #: entered **together**. Giada, Font of Hope counts "each Angel you
    #: *already* control", and an Angel arriving in the same event is not one
    #: of them (`zones._board_additional_counters`).
    batch: int = -1

    def matches(
        self,
        *,
        controllers: Iterable[int],
        types: Iterable[str] = (),
        not_types: Iterable[str] = (),
        subtypes: Iterable[str] = (),
        colors: Iterable[str] = (),
        is_token: bool | None = None,
    ) -> bool:
        """Does this arrival answer a card's filter?

        Spelled exactly as `selectors.matches` spells the same five clauses, so
        a card author who knows one knows the other: ``types`` is all-of ("an
        artifact creature" is both), ``not_types`` none-of ("two or more
        **nonland** permanents", Celebration), ``subtypes`` and ``colors`` are
        any-of ("a Human or an Elf").  ``is_token`` is the selector's boolean:
        ``False`` is "nontoken", ``True`` is "token", and ``None`` (the clause
        left out) asks neither.  A clause left out filters nothing.
        """
        if self.controller not in set(controllers):
            return False
        if types and not set(types).issubset(self.types):
            return False
        if not_types and set(not_types) & self.types:
            return False
        if subtypes and not (set(subtypes) & self.subtypes):
            return False
        if colors and not (set(colors) & self.colors):
            return False
        if is_token is not None and self.is_token != is_token:
            return False
        return True


@dataclass
class TurnLedger:
    """Tallies of what has happened during the current turn.

    Morbid asks "did a creature die this turn", raid "did you attack", spectacle
    "did an opponent lose life", storm "how many spells have been cast".  Seven
    mechanics, and not one of them can be answered by looking at the board:
    every question is about an *event*, and the board keeps no record that one
    happened.  A creature that died is in a graveyard it may have reached six
    other ways, and a player who attacked looks exactly like one who did not
    once combat is over.

    Folded in :meth:`GameState.emit` rather than at each primitive.  Every tally
    here counts something that already emits an event, and ``emit`` is the one
    function all of them pass through, so a future effect that deals damage or
    kills a creature by some new route is counted without anybody remembering to
    count it.  That is the argument ``draw_cards`` makes for the draw tally,
    made once at the only choke point wide enough to carry all six.

    Cleared at cleanup alongside ``damage_ledger``, and deliberately *not* at
    untap where ``cards_drawn_this_turn`` clears: that one has to survive its
    own turn's cleanup because the opening hand is drawn before turn 1 exists.
    Nothing counted here can happen before the game starts.
    """

    #: How many creatures have died this turn, keyed by the player who
    #: controlled them.  "A creature died this turn" is the sum over every
    #: player; "a creature you controlled died" is one entry.
    creatures_died: dict[int, int] = field(default_factory=dict)
    #: Those of them that were **modified** as they died (700.9: a counter on
    #: it, an Equipment attached, or an Aura its controller controlled), keyed
    #: the same way -- Intermediate Chirography's "if a modified creature died
    #: under your control this turn". Folded off the DIES event's
    #: `was_modified` snapshot, because every limb is gone by the time the
    #: event goes out.
    modified_creatures_died: dict[int, int] = field(default_factory=dict)
    #: Those of them that were **not tokens**, keyed the same way -- Gadrak, the
    #: Crown-Scourge's "a Treasure token for each nontoken creature that died
    #: this turn" and Vile Redeemer's Scions. A trigger counting deaths would
    #: miss the ones before the card arrived; the ledger saw them all.
    nontoken_creatures_died: dict[int, int] = field(default_factory=dict)
    #: How many combat phases have **begun** this turn, counting the one in
    #: progress. "If it's the first combat phase of the turn" (Genji Glove,
    #: Aggravated Assault's cousins) is this being 1.
    #:
    #: Not `GameState.combat_number`, which is monotonic for the whole game on
    #: purpose -- a delayed trigger names the combat it must fire in by that
    #: integer, so resetting it per turn would make "at end of combat" fire in
    #: the wrong one. Two counters because they answer two questions: one
    #: identifies a combat for ever, this one counts them within a turn.
    #:
    #: Written by `combat.start_combat` rather than folded in `emit`, unlike
    #: every other tally here: beginning a combat emits no event, and inventing
    #: one to carry a counter would put a new entry on the trigger bus that no
    #: card subscribes to.
    combats: int = 0
    #: The total power of the creatures each player **declared as attackers in
    #: the combat in progress**, read as they were declared: player id -> sum.
    #: Pack tactics -- "if you attacked with creatures with total power 6 or
    #: greater this combat" (Minion of the Mighty).
    #:
    #: A number frozen at the declaration rather than a sum of live power,
    #: because the rulings fix it there: shrinking, killing or removing an
    #: attacker after the declaration does not stop the trigger, so the
    #: intervening-if recheck on resolution (603.4) has to read the same total
    #: it triggered on. `power_of` over `attacking: true` is the near miss and
    #: drops exactly those creatures. A creature put onto the battlefield
    #: attacking was never declared and adds nothing.
    #:
    #: Per **combat**, not per turn: `combat.start_combat` resets it, so a
    #: second combat's pack tactics counts only that combat's attackers.
    #: Summed with derived power and negatives included, as crew sums.
    attack_power_this_combat: dict[int, int] = field(default_factory=dict)
    #: The players each player **declared attackers against in the combat in
    #: progress**: attacking seat -> defending seats. Melee -- "+1/+1 for each
    #: opponent you attacked with a creature this combat" (702.121).
    #:
    #: A defending seat is `CombatState.attackers`' value, so a creature that
    #: attacked a planeswalker or a battle records that permanent's controller:
    #: 702.121b counts them, which is where this parts from `seats_attacked`
    #: (506.2's "an attack on a walker is not an attack on its controller").
    #: Frozen at the declaration for pack tactics' reasons -- an attacker
    #: removed from combat before melee resolves still attacked its opponent
    #: -- and a creature put onto the battlefield attacking was never declared
    #: and records nothing. Per **combat**: `combat.start_combat` resets it.
    opponents_attacked_this_combat: dict[int, set[int]] = field(default_factory=dict)
    #: Which creatures each player has **declared as attackers** this turn:
    #: player id -> the oids they attacked with.  Two questions, one record.
    #:
    #: Raid asks only *whether* you attacked, and for six mechanics a
    #: `set[int]` of player ids was the whole answer -- which is what this field
    #: used to be.  Relentless Assault ("untap all creatures that attacked this
    #: turn") and Windbrisk Heights ("if you attacked with three or more
    #: creatures this turn") ask **which** creatures, and neither can be
    #: answered from the board or from live combat state: `end_combat` sets
    #: `state.combat = None`, and both cards are used in the main phase *after*
    #: the combat they are talking about.  `tapped` is the tempting stand-in and
    #: is wrong in both directions -- it catches creatures tapped for mana and
    #: misses vigilant attackers.
    #:
    #: Oids rather than a recount of live permanents, because an attacker that
    #: died in combat still attacked: Windbrisk Heights unlocked by three
    #: attackers, one of which traded, has to stay unlocked in the postcombat
    #: main phase.  A `{"count": {"zone": "battlefield", ...}}` over the board
    #: has forgotten the dead one, which is why the count is read off here.
    #:
    #: The two spellings of the question cannot disagree, because `attacked`
    #: below is derived rather than stored.
    creatures_attacked: dict[int, set[int]] = field(default_factory=dict)
    #: Which **players** each creature attacked this turn: attacker oid -> the
    #: seats it was declared against. "Each player **this creature** attacked
    #: this turn loses the game" -- Angel of Destiny.
    #:
    #: The other direction from `creatures_attacked`, which is keyed by the
    #: attacking *seat* and knows nothing of whom: on a split attack at a pod
    #: it cannot say which opponent the Angel swung at, and by the end step
    #: `state.combat` -- the only place that did know -- is `None`.
    #:
    #: Seats only. A creature attacking a planeswalker or a battle is attacking
    #: that permanent and not its controller (506.2, 508.1b), so it records
    #: nothing here. And it is forgotten when the creature leaves the
    #: battlefield: an oid survives the zone change but the object does not
    #: (400.7), and a flickered Angel back from exile attacked nobody.
    players_attacked_by: dict[int, set[int]] = field(default_factory=dict)
    #: Which **players** each player attacked this turn: attacking seat -> the
    #: seats they declared an attacker against. The seat-level twin of
    #: `players_attacked_by`, and the half `GameState.attacked_last_turn` is
    #: handed at cleanup -- "if a player attacked you during their last turn"
    #: (Avenge, O-Kagachi) is a question about seats, asked turns later.
    #:
    #: Not derivable from `players_attacked_by`, which forgets a creature that
    #: has left the battlefield: a player whose only attacker died in combat
    #: still attacked you. Seats only, for the same 506.2 reason -- an attack
    #: on a planeswalker or a battle is not an attack on its controller.
    seats_attacked: dict[int, set[int]] = field(default_factory=dict)
    #: How many times each creature has **attacked** this turn: attacker oid ->
    #: the number of ATTACKS events it has been the subject of. "Whenever this
    #: creature attacks **for the first time each turn**" (Scourge of the
    #: Throne) is an `attacks` trigger with `nth: 1`, and the ordinal is written
    #: onto the ATTACKS event from this count, as a draw's or a cast's is.
    #:
    #: Counted whether or not anything triggered, which is why `max_per_turn: 1`
    #: is the near miss: that cap counts the ability's *queued* firings, so a
    #: first attack whose intervening-if failed leaves it unspent and the
    #: second attack in an extra combat fires the ability the card forbids.
    #: Every attack counts, a planeswalker or battle attack included, since the
    #: printed word is "attacks". A creature put onto the battlefield attacking
    #: never attacked (508.4) and adds nothing; one that leaves the battlefield
    #: is a new object (400.7) and starts again from nought.
    attacks_by_creature: dict[int, int] = field(default_factory=dict)
    #: How many times each permanent has **become tapped** this turn: oid ->
    #: the number of TAPPED events it has been the subject of. "…if it's the
    #: first time that creature has become tapped this turn, untap it"
    #: (Captain America, Living Legend) asks about every tap since the turn
    #: began, so the engine counts all of them, whatever was watching: a
    #: creature tapped for mana to cast the Captain has been tapped once
    #: already, and a flag written by the Captain's own trigger would miss it.
    #:
    #: Folded off TAPPED, which only `primitives.tap_permanent` fires and
    #: never for a permanent that is already tapped, so "becomes" is the
    #: primitive's reading. Entering the battlefield tapped is not becoming
    #: tapped and adds nothing. One that leaves the battlefield is a new
    #: object (400.7) and starts again from nought; phasing and a change of
    #: control are the same object and keep their count.
    taps_by_permanent: dict[int, int] = field(default_factory=dict)
    #: Which **players** each creature dealt **combat damage** to this turn:
    #: source oid -> the seats. "Destroy each nonland permanent with mana value X
    #: whose controller was dealt combat damage by this creature this turn" --
    #: Steel Hellkite, whose ability is activated in the second main phase, long
    #: after `state.combat` has gone.
    #:
    #: `players_attacked_by` is the near miss and is wrong in both directions: a
    #: creature that attacked and was blocked, or whose damage was prevented,
    #: dealt nobody anything, and one that dealt damage is not always the one
    #: that was declared against that seat. `damage_ledger` is the other near
    #: miss and records damage to *objects* only. Folded off
    #: COMBAT_DAMAGE_TO_PLAYER, which fires only for damage actually dealt, so a
    #: Fog records nothing and an infect hit (poison, no life) records the seat.
    #:
    #: Cleared for an oid when that oid **enters** the battlefield rather than
    #: when it leaves: the permanent that comes back is a new object that has
    #: dealt nobody anything (400.7), but an ability its old self put on the
    #: stack still resolves off what the old object did -- last-known
    #: information, so a Hellkite killed in response still destroys.
    players_dealt_combat_damage_by: dict[int, set[int]] = field(default_factory=dict)
    #: The same seats keyed by the **subtype** of the creature that dealt the
    #: damage -- Estinien Varlineau's "the number of your opponents who were
    #: dealt combat damage by Estinien Varlineau **or a Dragon** this turn".
    #:
    #: `combat_damage_types` below is the near miss: it says *that* a Dragon got
    #: through, at a table, and not *to whom*, so it cannot count opponents. The
    #: oid-keyed field above says whom but not what the creature was, and by the
    #: second main phase the Dragon may be dead, bounced or no longer a Dragon.
    #: Read off **derived** subtypes as the damage lands, for prowl's reason: a
    #: changeling and a creature granted the type both count, and a Dragon that
    #: loses the type afterwards still dealt the damage as one. Never cleared
    #: per oid -- the record is about the damage, not about any object.
    players_dealt_combat_damage_by_subtype: dict[str, set[int]] = field(default_factory=dict)
    #: Every seat dealt combat damage this turn, by **any** source -- Vivien's
    #: Stampede's "draw a card for each player who was dealt combat damage this
    #: turn". The union of the two records above is the near miss and is wrong
    #: twice: the oid-keyed one drops a seat when its dealer re-enters the
    #: battlefield, and the subtype-keyed one never hears of a creature with no
    #: creature type. Folded off the same COMBAT_DAMAGE_TO_PLAYER, so a
    #: prevented hit records nothing and noncombat damage never does; a seat,
    #: not a tally, so a player hit twice is one player. Never cleared per oid
    #: -- the record is about the damage, not about any object.
    players_dealt_combat_damage: set[int] = field(default_factory=set)
    #: The same record, but **which** creatures: subtype -> seat -> the
    #: dealers -- Admiral Beckett Brass's "a player who was dealt combat damage
    #: by **three or more** Pirates this turn". The seat set above says only
    #: that some Pirate got through, so one Pirate would unlock the steal.
    #: Subtypes are read as the damage lands, for that field's reason.
    #:
    #: A dealer is its oid while it stays the object that dealt the damage.
    #: When the oid enters the battlefield again it is a new object (400.7),
    #: so its old entries are re-keyed to a negative id of their own
    #: (`retire_combat_damager`): the old Pirate still counts as one of the
    #: three, and the new one is not the same Pirate counted twice.
    combat_damagers_by_subtype: dict[str, dict[int, set[int]]] = field(default_factory=dict)
    #: Which creatures dealt combat damage to a player this turn, keyed by the
    #: seat that **controlled** each one as the damage was dealt: controller ->
    #: dealers -- Indulge // Excess's "create a Treasure token for each creature
    #: you controlled that dealt combat damage to a player this turn".
    #:
    #: `players_dealt_combat_damage` above says whom, not which creatures, and
    #: `players_dealt_combat_damage_by` is keyed by oid and drops an entry when
    #: its oid re-enters, so a union of its keys would forget a creature that
    #: was flickered after the damage. A count over the battlefield forgets one
    #: that died. A dealer is counted once however many players it hit, and is
    #: re-keyed with `combat_damagers_by_subtype` as it re-enters (400.7): the
    #: old object's damage still counts once, and the new object is a second
    #: creature only if it deals combat damage too.
    combat_damagers_by_controller: dict[int, set[int]] = field(default_factory=dict)
    #: How many dealers `retire_combat_damager` has re-keyed this turn, so each
    #: gets a negative id nothing else holds.
    retired_combat_damagers: int = 0
    #: Damage dealt to each **permanent** this turn, split by who controlled
    #: the source: victim oid -> {source controller: amount}. "Each player
    #: draws cards equal to the amount of damage dealt to Grothama this turn
    #: by sources they controlled" -- Grothama, All-Devouring, which asks as
    #: Grothama leaves the battlefield and its marked damage goes with it.
    #:
    #: Folded off DAMAGE_DEALT, which `damage_permanent` fires only for damage
    #: actually dealt -- after prevention and replacement, wither's -1/-1
    #: counters and damage to a planeswalker or battle included (120.3). The
    #: controller is the source's as the damage is dealt (120.1, 608.2h), read
    #: off the object then, so a creature stolen later in the turn does not
    #: carry its damage across; ``None`` for damage with no source object.
    #: `GameState.damage_ledger` is the near miss: it records who, never how
    #: much.
    #:
    #: Cleared for an oid when that oid **enters** the battlefield, the
    #: `players_dealt_combat_damage_by` rule: a permanent that comes back is a
    #: new object nothing has damaged (400.7), while a leaves-the-battlefield
    #: trigger of the old one still reads what was dealt to it.
    damage_to_permanents: dict[int, dict[int | None, int]] = field(default_factory=dict)
    #: Damage dealt to each player this turn.
    damage_taken: dict[int, int] = field(default_factory=dict)
    #: Life *lost* by each player this turn, which is the wider question: a
    #: drain, a Phyrexian payment and a card's own cost all lose life with no
    #: damage dealt anywhere.  Damage to a player counts towards both, because
    #: rule 118.2 says damage to a player causes that much life loss -- so
    #: spectacle triggers off a Lightning Bolt, which is the whole point of it.
    life_lost: dict[int, int] = field(default_factory=dict)
    #: Life *gained* by each player this turn -- Witch of the Moors' "if you
    #: gained life this turn". Folded off `LIFE_GAINED`, so it counts every
    #: gain the engine makes (the op, lifelink) whatever was on the battlefield
    #: at the time, and it counts the replaced amount the event carries. A gain
    #: that did not happen -- a locked life total, a player who can't gain life
    #: -- fires no event and is not counted. Not derivable from the life total:
    #: gaining 2 and losing 2 leaves it where it was.
    life_gained: dict[int, int] = field(default_factory=dict)
    #: How many separate life gains each player has had this turn -- events,
    #: not life. Vanguard Seraph's "whenever you gain life **for the first time**
    #: each turn" asks for the ordinal, which `life_gained` cannot give: one
    #: gain of 4 and four gains of 1 are the same total.
    life_gains: dict[int, int] = field(default_factory=dict)
    #: How many separate life losses each player has had this turn -- events,
    #: not life, for `life_gains`' reason. Intermediate Chirography's "whenever
    #: you lose life **for the first time** each turn".
    life_losses: dict[int, int] = field(default_factory=dict)
    #: How many times each player has **investigated** this turn (701.16).
    #: Erdwal Illuminator's "whenever you investigate **for the first time**
    #: each turn" is an `investigates` trigger with `nth: 1`, and the ordinal
    #: is written onto the INVESTIGATED event from this count, as a life gain's
    #: is. Counted whether or not anything is listening, so investigating
    #: before the Illuminator arrives spends the turn's first time.
    investigations: dict[int, int] = field(default_factory=dict)
    #: How many times each player has **surveilled** this turn (701.25).
    #: Whispering Snitch's "whenever you surveil **for the first time** each
    #: turn" is a `surveils` trigger with `nth: 1`, and the ordinal is written
    #: onto the SURVEILLED event from this count, as an investigation's is.
    #: Counted whether or not anything is listening, so surveilling before the
    #: Snitch arrives spends the turn's first time.
    surveils: dict[int, int] = field(default_factory=dict)
    #: How many times each player has created tokens this turn -- creation
    #: **events**, one per `primitives.create_token` call that makes at least
    #: one, keyed by the player the tokens arrive under. Esix, Fractal Bloom's
    #: "the first time you would create one or more tokens during each of your
    #: turns": counted whether or not anything is listening, and whether or not
    #: a replacement was taken, so the turn's first creation spends the window
    #: even before Esix arrived (614: the event happened).
    token_creations: dict[int, int] = field(default_factory=dict)
    #: Spells cast this turn, per caster.  Storm counts every spell cast before
    #: it by anybody, which is the sum.
    spells_cast: dict[int, int] = field(default_factory=dict)
    #: Mana each player has spent **to cast spells** this turn: player id ->
    #: total. Expend -- "you expend 4 as you spend your fourth total mana to
    #: cast spells during a turn" (Pyreswipe Hawk). Folded off the MANA_SPENT
    #: events `costs.pay_mana` marks ``for_spell``, which is every payment
    #: toward a cast (the mana cost, kicker and every other additional cost's
    #: mana, a cast copy's) and never an activation's, so an ability's {2}
    #: expends nothing. A free cast pays no mana and adds nothing.
    mana_spent_on_spells: dict[int, int] = field(default_factory=dict)
    #: **What** was cast, per caster -- the printed id of each spell, in cast
    #: order. Beside the count rather than replacing it, because storm asks only
    #: "how many" and paying a list's length for every storm copy is worse than
    #: keeping both.
    #:
    #: Urabrask is why it exists: "only if you've cast **three or more instant
    #: and/or sorcery spells** this turn" cannot be read off a flat integer, and
    #: the count alone would let three creature spells turn the ability on --
    #: strictly better than the printed card, and silently.
    #:
    #: The id is the face that was **cast**, which is what the event carries: a
    #: disturb cast turns the card over inside `push_spell`, and the half that
    #: was cast is the half the condition is asking about.
    spells_cast_ids: dict[int, list[str]] = field(default_factory=dict)
    #: What paid for each of those spells, index for index with
    #: `spells_cast_ids`: the cast object's `mana_spent_traits` at the instant
    #: of the cast (an empty set for a free cast).
    #:
    #: Rain of Riches is why it exists: "the first spell you cast each turn
    #: **that mana from a Treasure was spent to cast**" counts a run of earlier
    #: spells by how they were paid for, and those spells have left the stack
    #: -- and their Treasures the game -- by the time a later one is cast. The
    #: printed id beside it cannot say it, so the snapshot is kept here, where
    #: `triggers._spell_ordinal` reads it.
    spells_cast_mana: dict[int, list[frozenset[ManaOrigin]]] = field(default_factory=dict)
    #: Cards put into any graveyard from anywhere this turn -- discards, mills,
    #: resolved instants and sorceries and deaths alike. Tokens are excluded
    #: because they are not cards. **Not** gravestorm's count, which is the
    #: field below: that one asks about permanents, from the battlefield only.
    cards_to_graveyard: int = 0
    #: Permanents put into any graveyard **from the battlefield** this turn, by
    #: any player and under any controller -- gravestorm (702.69a). Tokens
    #: count: a token is put into a graveyard before it ceases to exist
    #: (111.7, 704.5d), and a dying token is the commonest case on a board.
    #:
    #: Beside `cards_to_graveyard` rather than derived from it, because the two
    #: disagree in both directions: a discard or a mill is a card reaching a
    #: graveyard and no permanent leaving the battlefield, and a token dying is
    #: the reverse. `creatures_died` is the other near miss and counts only
    #: creatures, where a sacrificed Treasure or a destroyed enchantment counts
    #: here. Folded off ZONE_CHANGE's *final* destination, so a permanent
    #: whose move was replaced -- exiled by Rest in Peace, or a commander the
    #: engine's automatic 903.9a sends home -- never reached a graveyard and is
    #: not counted (see the commander-replacement row of rules-coverage.md).
    permanents_to_graveyard: int = 0
    #: Cards that **left** a graveyard this turn, per graveyard owner -- Gau,
    #: Feral Youth: "if a card left your graveyard this turn". The mirror of
    #: `cards_to_graveyard` above and deliberately not folded into it: that one
    #: counts the opposite direction, so it is true in exactly the wrong cases,
    #: and it is a single total across every graveyard at the table where this
    #: has to be answered about *your* graveyard alone.
    #:
    #: Tokens are excluded for the same reason they are there: a token in a
    #: graveyard ceases to exist as a state-based action, and counting that as
    #: "a card left" would make the condition true every turn anything died.
    #:
    #: The departed cards' **ids**, in order, rather than a bare count:
    #: Syrix, Carrier of the Flame asks whether "a **creature** card left your
    #: graveyard", and a count alone is satisfied by a land or an instant. The
    #: id is the printed card's (`GameObject.def_id`), the face a card has in
    #: a graveyard (712.8a), recorded as it leaves, so a typed filter is
    #: matched on that face however the card has changed since -- one returned
    #: transformed, or exiled face down, still left as what it was.
    cards_from_graveyard: dict[int, list[str]] = field(default_factory=dict)
    #: Every creature **subtype** that has dealt combat damage to a player this
    #: turn -- prowl, and the one tally here that is not a number.
    #:
    #: "A player was dealt combat damage by a Faerie or a Rogue" cannot be
    #: recovered from any of the tallies above: `damage_taken` says how much and
    #: to whom and nothing about the source, and the source itself may be dead,
    #: bounced or no longer a Faerie by the time a prowl spell is cast. Read off
    #: **derived** subtypes at the moment the damage lands, so a changeling and
    #: a creature granted the type both count -- which is most of what the decks
    #: printing prowl are built on.
    combat_damage_types: set[str] = field(default_factory=set)
    #: How many times each ability has *resolved* this turn, keyed by the object
    #: it belongs to and its index on that card.  Scythecat Cub's "if this is the
    #: second time this ability has resolved this turn" is a question about one
    #: ability of one permanent, so two copies of the card count separately.
    #:
    #: The odd one out here, in two ways.  It is keyed by ability rather than by
    #: player, because "this ability" is not a fact about a seat.  And it is the
    #: only tally not folded in :meth:`GameState.emit`: ``ABILITY_RESOLVED`` is
    #: emitted *after* the effects run, and the card has to count the resolution
    #: it is in the middle of, so ``stack.resolve_top`` bumps it on the way in --
    #: past the fizzle and intervening-if returns, neither of which resolves.
    ability_resolutions: dict[tuple[int, int], int] = field(default_factory=dict)

    #: How many times each ability has been **activated** this turn, keyed the
    #: same way `ability_resolutions` is. Forecast's "only once each turn"
    #: restricts *activating*, not resolving: an ability whose first activation
    #: was countered has still had its go, and a resolution count would hand it
    #: back.
    ability_activations: dict[tuple[int, int], int] = field(default_factory=dict)

    #: How many **loyalty abilities of planeswalkers** each player has
    #: activated this turn -- The Chain Veil's "if you didn't activate a loyalty
    #: ability of a planeswalker this turn". Keyed by the activating player.
    #:
    #: Not derivable from `ability_activations` above: that one is keyed by an
    #: oid and an index, and by the end step the planeswalker that was used may
    #: be in a graveyard with its ability list unreadable, or a different object
    #: after a flicker. Counted at the activation (in `Game._activate`, beside
    #: the per-ability tally), so an activation that was countered or whose
    #: source died paying its minus still counts -- it was activated.
    loyalty_activations: dict[int, int] = field(default_factory=dict)
    #: How many times each player has **cast a spell from a graveyard or
    #: activated an ability of a card in a graveyard** this turn -- Laboratory
    #: Drudge's "if you've cast a spell from a graveyard or activated an ability
    #: of a card in a graveyard this turn". Keyed by the caster or activator;
    #: any graveyard, not only their own.
    #:
    #: Neither half is derivable after the fact. A spell's
    #: `GameObject.cast_from_zone` records only that object's latest cast, so it
    #: cannot say whether a card cast twice was cast from a graveyard this turn,
    #: and an unearth or scavenge exiles its card as the cost is paid and leaves
    #: no record of the activation at all. The cast is counted in
    #: the SPELL_CAST fold (every cast path stamps `cast_from_zone` in
    #: `stack.push_spell` before it fires), the activation in `Game._activate`
    #: and `Game._activate_mana` before the cost is paid, while the card is
    #: still in the graveyard.
    graveyard_plays: dict[int, int] = field(default_factory=dict)
    #: Extra loyalty activations a permanent may make this turn, beyond 606.3's
    #: one: oid -> how many. The Chain Veil: "For each planeswalker you
    #: control, you may activate one of its loyalty abilities once this turn
    #: as though none of its loyalty abilities have been activated this turn"
    #: -- an *additional* activation per walker (its ruling), so two Veil
    #: activations are two. Keyed by oid, so a walker that arrives after the
    #: Veil resolved gets nothing, as printed.
    extra_loyalty_activations: dict[int, int] = field(default_factory=dict)
    #: Every activated ability each player has activated this turn, as what
    #: it was aimed at: player id -> one ``(is_equip, targets)`` entry per
    #: activation, where ``targets`` is a tuple of ``(controller, types,
    #: subtypes)`` for each object target, read as it was targeted (before the
    #: cost was paid). Professor Hojo's "**the first** activated ability you
    #: activate during your turn that targets a creature you control" asks
    #: whether an earlier activation matched, and the creature it targeted may
    #: since have died or changed hands -- so the answer is filed at the
    #: activation, not looked up later. Written by `Game._activate` after the
    #: cost is paid, so the activation being priced is never its own
    #: predecessor; read by `player_statics.ability_cost_reduction`.
    targeted_activations: dict[
        int, list[tuple[bool, tuple[tuple[int, frozenset[str], frozenset[str]], ...]]]
    ] = field(default_factory=dict)
    #: Every activated ability each player has activated this turn, **mana
    #: abilities included** (605.1a), as what its source permanent was: player
    #: id -> one `ManaOrigin` per activation. Tezzeret, Betrayer of Flesh's "the
    #: first activated ability **of an artifact** you activate each turn" asks
    #: whether an earlier activation's source matched, and that source may
    #: since have been sacrificed by the very cost it paid -- a Treasure, a
    #: Mind Stone -- so its characteristics are filed, not its oid. An
    #: activation from any zone but the battlefield is not filed: "an artifact"
    #: names a permanent (109.2). Written by `Game._activate` and
    #: `Game._activate_mana` once the cost is paid, and by `costs.pay_mana` for
    #: each mana ability the payment solver activates; read by
    #: `player_statics.ability_cost_reduction`'s `first_each_turn`.
    ability_sources: dict[int, list[ManaOrigin]] = field(default_factory=dict)

    #: Words written onto a permanent that wear off at the turn boundary:
    #: object id -> the flags it has been given **this turn**.  "If this creature
    #: hasn't been **exerted this turn**" (Combat Celebrant, 701.40b).
    #:
    #: The turn-scoped twin of `GameObject.flags`, and a separate store rather
    #: than a second lifetime on that set, for the reason `skip_untap` and
    #: `freeze` are two ops: the two lifetimes are different rules objects and
    #: using either for the other is wrong in both directions.  `obj.flags` is
    #: one-way on purpose -- renown must never be re-earned -- so nothing in the
    #: engine ever removes from it and a guard written there would silently read
    #: "hasn't been exerted this **game**".
    #:
    #: Keyed by oid and cleared with the rest of the ledger, so it needs no
    #: sweep of its own and cannot outlive the turn that wrote it.  Living here
    #: rather than on the object also means the record survives the permanent
    #: leaving the battlefield, which is what "has been exerted this turn" says:
    #: the same argument `creatures_attacked` makes above.
    object_flags: dict[int, set[str]] = field(default_factory=dict)

    #: object id -> the printed labels of the modes its "choose one **that
    #: hasn't been chosen this turn**" ability has chosen this turn (Parapet
    #: Thrasher, Gala Greeters, Monument to Endurance).
    #:
    #: Not `object_flags`, whose record deliberately survives the permanent
    #: leaving the battlefield because "has been exerted this turn" is about
    #: the card's history.  This record is about one *object*: 400.7 makes a
    #: permanent that left and came back a new object, which has chosen
    #: nothing, so `zones.move_object` drops the entry at the same zone change
    #: that runs `reset_permanent_state`.  And not `GameObject.flags`, which
    #: has no turn boundary -- that is `choose_mode`'s `once_each: true`,
    #: "hasn't been chosen" for the object's whole life.
    #:
    #: Keyed by label rather than mode index, as `_mode_flag` is, so a card
    #: whose modes are reordered cannot re-open a spent one.
    modes_chosen: dict[int, set[str]] = field(default_factory=dict)

    #: object id -> the player who **discarded** it this turn, for every card a
    #: discard put into a graveyard (mayhem, 702.187: "if you discarded it this
    #: turn").
    #:
    #: `modes_chosen`'s lifetime and for its reason: the permission is about the
    #: one object the discard made (400.7), so `zones.move_object` drops the
    #: entry at the next zone change -- a card cast with mayhem that resolves
    #: back into the graveyard, or one returned to hand and discarded again
    #: next turn, is a new object nobody discarded this turn. Written by
    #: `primitives.discard_cards` *after* the move, and only when the card
    #: really reached a graveyard: a discard Rest in Peace sent to exile, or
    #: madness's replacement, put nothing there to cast. Not `object_flags`,
    #: which deliberately survives the zone change.
    discarded: dict[int, int] = field(default_factory=dict)
    #: How many cards each player has **discarded** this turn: player id ->
    #: count. "If you discarded a card this turn" (Typhoid Mary, Fractured).
    #:
    #: Not `discarded` above, which is about one *object* and is dropped when
    #: that object changes zones again: a card discarded and then exiled from
    #: the graveyard (or cast with mayhem) is no longer there, but its owner
    #: still discarded a card this turn. A count keyed by the discarding seat
    #: has no object to lose. Folded off DISCARD in `GameState._tally`, so a
    #: discard madness sent to exile counts too (702.35a: it is still
    #: discarded), and a discard paid as a cost counts like any other.
    cards_discarded: dict[int, int] = field(default_factory=dict)
    #: How much **energy** each player has paid or lost this turn: player id ->
    #: counters. Blaster Hulk's "{1} less for each {E} you've paid or lost this
    #: turn" and Izzet Generatorium's "activate only if you've paid or lost four
    #: or more {E} this turn". Folded off ENERGY_PAID (a `pay_energy` cost,
    #: 107.14) and off a player's energy COUNTER_REMOVED (a removal effect such
    #: as `lose_all_player_counters`), so both ways the count goes down are
    #: counted and nothing that gave energy offsets them. Not derivable from
    #: `Player.energy`: getting two and paying two leaves it where it was.
    energy_spent: dict[int, int] = field(default_factory=dict)
    #: The **mana values noted** for each noting permanent this turn: noter
    #: oid -> every number noted, in order. Bell Borca, Spectral Sergeant:
    #: "Note the mana value of each card as it's put into exile. Bell Borca's
    #: power is equal to the greatest number noted for it this turn."
    #:
    #: Written by `zones.note_exiled_mana_value` for every battlefield permanent
    #: with an active `note_exiled_mana_value` static as anything -- a card or a
    #: token, from any zone, by anyone -- arrives in exile, read off the object
    #: in exile (a spell's X is 0 there). Per noter rather than one list of
    #: every exile this turn, because the numbers belong to the object that
    #: noted them: a card exiled before the noter entered, or while it had lost
    #: its abilities, was noted for nobody. `zones.move_object` drops the
    #: noter's entry at its next zone change, since the object that comes back
    #: is a new one with nothing noted (400.7). Read by the static value
    #: `greatest_noted_exile_mana_value`.
    exile_mana_values_noted: dict[int, list[int]] = field(default_factory=dict)

    #: Every permanent that has **entered the battlefield** this turn, in the
    #: order it arrived, as :class:`EnteredPermanent` snapshots.
    #:
    #: A list rather than a map keyed by player or by oid, because both keys
    #: lose something a card asks for.  Keyed by player it could not answer
    #: "*another* **Human**", which is the filter Éowyn prints and the reason
    #: the snapshot carries characteristics at all.  Keyed by oid it would
    #: collapse the permanent that entered, left and entered again into one
    #: arrival -- and a flicker really is two of them (400.7: a new object each
    #: time), so a card counting arrivals must see both.
    #:
    #: Nothing is ever removed while the turn lasts.  A permanent that entered
    #: and then died still entered, exactly as an attacker that died still
    #: attacked, and that is the case the board-shaped near miss (`exists`)
    #: gets wrong.  Cleared at cleanup with everything else here.
    permanents_entered: list[EnteredPermanent] = field(default_factory=list)
    #: Every placement of counters on a permanent this turn, as
    #: :class:`CountersPut` records, in order. "If you put a counter on a
    #: creature this turn" (Lasting Tarfire). Folded off COUNTER_PLACED, so the
    #: counters a permanent enters with count too (122.6), and kept when the
    #: counter or the permanent has gone since: it was still put there.
    counters_put: list[CountersPut] = field(default_factory=list)
    #: Every card put into a graveyard from another zone this turn, as
    #: :class:`GraveyardArrival` records, in order. What `nth` on a
    #: `put_into_graveyard` trigger counts: the Nth simultaneous group this
    #: turn holding a card the trigger's filter names, into a graveyard its
    #: `controller` clause names (`triggers._graveyard_ordinal`). Counted
    #: whether or not anything was listening, so a land milled before Crawling
    #: Sensation entered has already been the first time.
    graveyard_arrivals: list[GraveyardArrival] = field(default_factory=list)

    @property
    def attacked(self) -> set[int]:
        """The players who declared an attacker this turn -- raid's question.

        Derived from `creatures_attacked` rather than stored beside it.  A player
        is in this set exactly when they have an entry there, so "did you attack"
        and "which creatures did you attack with" are one fact read two ways and
        no write can leave them disagreeing.
        """
        return set(self.creatures_attacked)

    def has_attacked(self, oid: int) -> bool:
        """Was this object declared as an attacker this turn, by anybody?

        Asked of an object rather than of a seat, and deliberately not scoped by
        controller: "creatures that attacked this turn" is every attacker in the
        turn, and a creature stolen after combat still attacked.  Callers that
        care whose creature it is now say so with `controller`, which is an
        ordinary clause of the same selector.
        """
        return any(oid in oids for oids in self.creatures_attacked.values())

    def entered_this_turn(self, oid: int) -> bool:
        """Did **this** permanent enter the battlefield this turn?

        "Zurgo and Ojutai has hexproof as long as **it** entered this turn";
        "If a creature you control **that entered this turn** would deal
        damage…" (Neriv, Heart of the Storm).  The same ledger the
        `permanents_entered_this_turn` value counts, asked of one object instead
        of summed over a filter -- which is the whole difference between the two
        sentences.  Counting cannot say it: the narrowest filter writable over
        the snapshots is a list of *characteristics*, so "an Orc Dragon you
        control entered this turn" is satisfied by any other Orc Dragon and by a
        second copy of the card itself.

        Asked by oid, and asked of the ledger rather than of `entered_turn` on
        the object.  `entered_turn` is the field `summoning_sick` reads and means
        something else on purpose: `change_control` stamps it, because 302.6 says
        a permanent has not been under its new controller since their turn began.
        Stealing a creature is not that creature entering the battlefield, so a
        filter reading that field would double an Act of Treason'd attacker under
        Neriv and hand a stolen commander hexproof.  The ledger records
        *arrivals* and nothing else.

        Nothing is removed while the turn lasts, so a permanent that entered,
        left and came back still answers yes -- it has an entry for the trip it
        is currently on, which is the one the printed line asks about.
        """
        return any(entry.oid == oid for entry in self.permanents_entered)

    def retire_combat_damager(self, oid: int) -> None:
        """Re-key ``oid``'s `combat_damagers_by_subtype` and
        `combat_damagers_by_controller` entries as it re-enters.

        The object that dealt the damage is gone (400.7) and the damage it
        dealt still counts, so its entries keep a dealer of their own -- one
        negative id for every seat, subtype and controller, since they were one
        creature.
        """
        holding = [
            dealers
            for seats in self.combat_damagers_by_subtype.values()
            for dealers in seats.values()
            if oid in dealers
        ] + [dealers for dealers in self.combat_damagers_by_controller.values() if oid in dealers]
        if not holding:
            return
        self.retired_combat_damagers += 1
        gone = -self.retired_combat_damagers
        for dealers in holding:
            dealers.discard(oid)
            dealers.add(gone)

    def combat_damagers_of(self, subtypes, pid: int) -> set[int]:
        """The distinct dealers with any of ``subtypes`` that dealt ``pid``
        combat damage this turn."""
        dealers: set[int] = set()
        for name in subtypes:
            dealers |= self.combat_damagers_by_subtype.get(str(name), {}).get(pid, set())
        return dealers

    def set_object_flag(self, oid: int, flag: str) -> None:
        """Write a word onto an object for the rest of this turn."""
        self.object_flags.setdefault(oid, set()).add(flag)

    def has_object_flag(self, oid: int, flag: str) -> bool:
        """Has this object been given that word **this turn**?"""
        return flag in self.object_flags.get(oid, ())

    def mode_chosen(self, oid: int, label: str) -> None:
        """Record that this object chose the mode so labelled, this turn."""
        self.modes_chosen.setdefault(oid, set()).add(label)

    def chosen_modes(self, oid: int) -> set[str]:
        """The labels this object has chosen this turn; empty if none."""
        return self.modes_chosen.get(oid, set())

    def activations(self, oid: int, ability_index: int) -> int:
        return self.ability_activations.get((oid, ability_index), 0)

    def activated(self, oid: int, ability_index: int) -> None:
        key = (oid, ability_index)
        self.ability_activations[key] = self.ability_activations.get(key, 0) + 1

    def resolving(self, oid: int, ability_index: int) -> int:
        """Count this resolution and return how many there have now been."""
        key = (oid, ability_index)
        count = self.ability_resolutions.get(key, 0) + 1
        self.ability_resolutions[key] = count
        return count

    def clear(self) -> None:
        self.creatures_died.clear()
        self.modified_creatures_died.clear()
        self.nontoken_creatures_died.clear()
        self.creatures_attacked.clear()
        self.attack_power_this_combat.clear()
        self.opponents_attacked_this_combat.clear()
        self.players_attacked_by.clear()
        self.seats_attacked.clear()
        self.attacks_by_creature.clear()
        self.taps_by_permanent.clear()
        self.players_dealt_combat_damage_by.clear()
        self.players_dealt_combat_damage_by_subtype.clear()
        self.players_dealt_combat_damage.clear()
        self.combat_damagers_by_subtype.clear()
        self.combat_damagers_by_controller.clear()
        self.retired_combat_damagers = 0
        self.damage_to_permanents.clear()
        self.damage_taken.clear()
        self.life_lost.clear()
        self.life_gained.clear()
        self.life_gains.clear()
        self.life_losses.clear()
        self.investigations.clear()
        self.surveils.clear()
        self.token_creations.clear()
        self.spells_cast.clear()
        self.mana_spent_on_spells.clear()
        self.spells_cast_ids.clear()
        self.spells_cast_mana.clear()
        self.combat_damage_types.clear()
        self.ability_activations.clear()
        self.loyalty_activations.clear()
        self.extra_loyalty_activations.clear()
        self.graveyard_plays.clear()
        self.targeted_activations.clear()
        self.ability_sources.clear()
        self.cards_to_graveyard = 0
        self.permanents_to_graveyard = 0
        self.cards_from_graveyard.clear()
        self.ability_resolutions.clear()
        self.object_flags.clear()
        self.modes_chosen.clear()
        self.discarded.clear()
        self.cards_discarded.clear()
        self.energy_spent.clear()
        self.exile_mana_values_noted.clear()
        self.permanents_entered.clear()
        self.counters_put.clear()
        self.graveyard_arrivals.clear()
        self.combats = 0


@dataclass
class CombatState:
    """Everything about the current combat phase."""

    #: attacker oid -> the player being attacked
    attackers: dict[int, int] = field(default_factory=dict)
    #: attacker oid -> the **permanent** it is attacking, when it is attacking
    #: one rather than a seat. A parallel map rather than a union in
    #: `attackers`, which is read in about fifteen places: the permanent's
    #: controller *is* the defending player (506.2), so every existing read of
    #: `attackers[oid]` keeps meaning what it meant and stays true. Only
    #: declaration, damage assignment and serialization have to know the
    #: difference.
    #:
    #: Named for the *kind of thing* rather than for planeswalkers, because
    #: 506.2 has three attack targets and this map holds two of them: a
    #: planeswalker and a **battle** (310.7) are the same slot in the
    #: declaration, differing only in which counter the damage comes off. It
    #: was `attacking_planeswalker` while a walker was the only one.
    attacking_permanent: dict[int, int] = field(default_factory=dict)
    #: blocker oid -> the attacker it is blocking
    blockers: dict[int, int] = field(default_factory=dict)
    #: attacker oid -> ordered list of blocker oids (damage assignment order)
    block_order: dict[int, list[int]] = field(default_factory=dict)
    #: creatures that left combat (destroyed, bounced, removed)
    removed: set[int] = field(default_factory=set)
    #: which defending players still have to declare blocks, in APNAP order
    pending_blockers: list[int] = field(default_factory=list)
    #: The seat declaring blocks **for** every defender this combat, when one
    #: effect has taken that choice over: "you choose which creatures block this
    #: combat and how those creatures block" (Odric, Master Tactician).
    #:
    #: On the combat rather than on a player, because the printed duration is
    #: "this combat" -- it dies with `state.combat` and needs no separate clock,
    #: and a second combat granted the same turn correctly starts free of it.
    #: The defenders' creatures and every block-legality check are unchanged;
    #: only who answers the DECLARE_BLOCKERS decision moves.
    blocker_chooser: int | None = None
    attackers_declared: bool = False
    blockers_declared: bool = False
    first_strike_done: bool = False
    #: Bands declared this combat (702.21b): each is a list of attacker oids,
    #: "one or more attacking creatures with banding and up to one without".
    #: A list of lists rather than a map, because a creature is in at most one
    #: band and the band itself is the thing damage is assigned across.
    bands: list[list[int]] = field(default_factory=list)
    #: staged during incremental declaration, before FINISH_DECLARATION validates it
    declaring_player: int | None = None

    def band_of(self, oid: int) -> list[int]:
        """The band this attacker is in, or just itself.

        Returning the singleton rather than ``None`` is what lets the damage
        code treat banded and unbanded attackers with one expression: a
        creature is always assigned across "its band", which is usually a band
        of one.
        """
        for band in self.bands:
            if oid in band:
                return [b for b in band if b not in self.removed]
        return [oid]

    def attacking(self, oid: int) -> bool:
        return oid in self.attackers and oid not in self.removed

    def blocking(self, oid: int) -> bool:
        return oid in self.blockers and oid not in self.removed

    def is_blocked(self, attacker_oid: int) -> bool:
        return bool([b for b in self.block_order.get(attacker_oid, []) if b not in self.removed])

    def remove(self, oid: int) -> None:
        self.removed.add(oid)

    def to_dict(self) -> dict[str, Any]:
        return {
            "attackers": dict(self.attackers),
            "blockers": dict(self.blockers),
            "block_order": {k: list(v) for k, v in self.block_order.items()},
            "removed": sorted(self.removed),
            "attackers_declared": self.attackers_declared,
            "blockers_declared": self.blockers_declared,
        }


@dataclass
class Characteristics:
    """Derived, cached characteristics of a permanent (see ``characteristics.py``)."""

    power: int = 0
    toughness: int = 0
    types: frozenset[str] = frozenset()
    subtypes: frozenset[str] = frozenset()
    supertypes: frozenset[str] = frozenset()
    keywords: frozenset[str] = frozenset()
    colors: frozenset[str] = frozenset()

    def has(self, keyword: str) -> bool:
        return keyword in self.keywords
