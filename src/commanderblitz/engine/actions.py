"""Actions and pending decisions -- the engine's entire input surface.

Everything a player can ever do is one :class:`Action`.  Everything the engine
can ever ask is one :class:`PendingDecision`.  The HTTP layer and the RL action
space are both just encodings of these two types, which is why a human and a
policy exercise identical rules code.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

from .enums import ActionKind, DecisionKind
from .structs import TargetRef


@dataclass(frozen=True)
class Action:
    """One decision answer from one player.

    ``label`` is display-only and deliberately excluded from equality and
    hashing, so an action reconstructed by the RL decoder compares equal to the
    one legality produced.
    """

    kind: ActionKind
    source: int | None = None
    ability_index: int | None = None
    targets: tuple[TargetRef, ...] = ()
    choice: int | None = None
    x: int = 0
    #: Whether this cast pays the card's kicker cost.  Part of the identity, not
    #: display: "Into the Roil" and "Into the Roil (kicked)" are two different
    #: things to do with the same card and must not compare equal.
    kicked: bool = False
    #: **Gift** (702.164a): which opponent was promised the gift as this spell
    #: was cast, or ``None`` for the line that promised nobody.  A seat rather
    #: than a bool, and part of the identity for a reason `kicked` does not have
    #: to make: the two promised lines of a three-player game cost the same and
    #: are not the same thing to do, because a 1/1 handed to the player on your
    #: left is not a 1/1 handed to the player on your right.
    gift_to: int | None = None
    #: Whether this cast pays the card's *evoke* cost instead of its printed
    #: one.  Part of the identity for the same reason ``kicked`` is: a
    #: Mulldrifter cast for {2}{U} and one cast for {4}{U} are two different
    #: things to do with the same card, and only one of them dies on arrival.
    evoked: bool = False
    #: The card's **warp** price, when this cast pays it -- the mana string
    #: itself rather than a flag, because warp may be *granted* by a static on
    #: another permanent ("artifact cards and red creature cards in your hand
    #: have warp {2}{R}") and there is then nothing on the card to read the
    #: price back off. `Game._cast` charges exactly what legality offered.
    #:
    #: Part of the identity for `evoked`'s reason, and more so: a warped
    #: permanent is exiled at the next end step and the printed cast is not, so
    #: the two lines are very different things to do with one card.
    warp: str | None = None
    #: Cast for a **granted** blitz cost (702.152a) -- "each creature spell you
    #: cast with mana value 4 or greater has blitz. The blitz cost is equal to
    #: its mana cost" (Henzie "Toolbox" Torre). A flag rather than warp's price
    #: string, because the price is fixed by the grant to the card's own mana
    #: cost, which the card always carries. A *printed* blitz is the `evoked`
    #: line under the card's `evoke_label`; this is the other one.
    #:
    #: Part of the identity for `evoked`'s reason, and more so here: the line
    #: costs exactly what the printed cast costs, so the flag is the only field
    #: separating a creature that stays from one sacrificed tonight.
    blitzed: bool = False
    #: The **granted evoke** price this cast pays (702.74a) -- "Elemental
    #: permanent spells you cast from your hand gain evoke {4} as you cast
    #: them" (Ashling, the Limitless). `warp`'s kind of field, a price string,
    #: for `warp`'s reason: the price is on the granter, which may leave before
    #: `Game._cast` charges it. A *printed* evoke is the `evoked` line; this is
    #: the other one, and the spell it puts on the stack is evoked all the same
    #: (`casting.evoke_grant_reads_as_evoked`).
    #:
    #: Part of the identity for `evoked`'s reason: only one of the two lines
    #: is sacrificed on arrival.
    granted_evoke: str | None = None
    #: Cast for the card's **impending** cost (702.176a). Part of the identity
    #: for `evoked`'s reason: the impending line and the printed one share every
    #: other field, and only one of them arrives as a non-creature with time
    #: counters on it.
    impending: bool = False
    #: Cast from a graveyard for its flashback cost. Part of the
    #: action's identity like ``kicked`` and ``evoked``: the same card
    #: may be castable from hand and from the graveyard at once, and
    #: they are different actions at different prices.
    flashback: bool = False
    #: Cast for the card's **overload** cost. Part of the identity for the
    #: reason `kicked` is, and more so: an overloaded spell is a different
    #: action *and* has different targets -- none.
    overloaded: bool = False
    #: How many times this cast pays the card's additional cost -- 0, 1, or any
    #: number for replicate. Part of the identity for the reason `kicked` is:
    #: the count changes both the price and what the spell does.
    additional_times: int = 0
    #: Which branch of a modal additional cost this cast pays -- "discard a card
    #: or pay 3 life". Part of the action's identity for the reason `kicked` is:
    #: the two branches are two prices for the same spell and the player is
    #: choosing between them. `None` when the card has no modal cost.
    additional_choice: int | None = None
    #: **Spree** (702.166a): which of the card's priced modes this cast buys,
    #: by index, ascending. A *set* where `additional_choice` is one index,
    #: because "choose one or more" is a subset and a card whose two chosen
    #: modes were recorded as one would silently run half of what was paid for.
    #: Part of the action's identity for the reason `kicked` is, and more so:
    #: the seven lines a three-mode spree offers differ in this field and in
    #: nothing else. Empty for every card without spree.
    spree_modes: tuple[int, ...] = ()
    #: Cast **without paying its mana cost** (601.2b) -- a plotted card, or a
    #: spell a `free_cast_permission` static reaches ("You may cast Dragon
    #: spells without paying their mana costs").
    #:
    #: Part of the identity, and more sharply than `kicked` is: the free line
    #: and the printed one are offered *side by side* for the same card with
    #: the same targets and the same X, so they differ in this flag and in
    #: nothing else. `Game._cast` reads it to price the cast, which is why it
    #: could not stay a fact about the object the way plot's `playable_free`
    #: is: a permission the player may decline has to be recorded in the
    #: answer, not in the question.
    cast_free: bool = False
    #: Which bullet of a **modal activated ability** this activation takes --
    #: Phoenix Down. Part of the action's identity for the reason `kicked` is:
    #: 601.2b chooses the mode before 601.2c declares its targets, so the two
    #: bullets are two different things to do with one permanent and each is
    #: offered with only the targets it owns. Empty for everything else,
    #: including a modal ability whose modes own no targets -- that one is still
    #: asked at activation, as it always was.
    ability_modes: tuple[int, ...] = ()
    #: Cast off the **top of the library** under a permanent's permission --
    #: Bolas's Citadel. Part of the action's identity like `flashback`: the same
    #: card can be nowhere else, but the price is not the printed one and the
    #: action must not compare equal to a hand cast of it. What it buys is on
    #: the granting static, which `Game._cast` reads to charge the life.
    from_library_top: bool = False
    #: Cast for an **alternative cost a static granted** -- Nissa, Worldsoul
    #: Speaker's "pay eight {E} rather than pay the mana cost". The price
    #: itself, as sorted ``(cost key, amount)`` pairs, rather than a flag, for
    #: `warp`'s reason: the granting permanent can leave between the line
    #: being offered and the cast being charged, and a re-derived price would
    #: then be the printed one. Empty for every other cast.
    granted_cost: tuple[tuple[str, int], ...] = ()
    #: Cast for an **escape cost a permission granted** -- Underworld Breach's
    #: "each nonland card in your graveyard has escape", The Grim Captain's
    #: Locker's "gains 'Escape--{3}{B}, ...'". The mana half as a string and
    #: the count of *other* graveyard cards exiled beside it, for `warp`'s
    #: reason: the granting permanent can leave between the line being offered
    #: and the cast being charged. ``None`` for every other cast, including the
    #: card's own printed escape, which is `flashback`'s slot.
    escape: str | None = None
    escape_exile: int = 0
    #: Cast from a graveyard under a **retrace a permission granted** --
    #: Deeproot Historian's "Merfolk and Druid cards in your graveyard have
    #: retrace". Part of the identity for `flashback`'s reason: the same card
    #: may be castable from the graveyard at its printed price under an Edgar
    #: and with a land discarded under the grant, and those are two prices.
    #: ``False`` for every other cast, including a card's own printed retrace,
    #: which `CardDef.retrace` already prices.
    retrace: bool = False
    #: Cast from a graveyard under a ``per_permanent_type`` permission, billed
    #: as this permanent type -- Muldrotha's "a permanent spell of each
    #: permanent type … (If a card has multiple permanent types, choose one as
    #: you play it.)". The choice *is* the line, as an alternative cost's is:
    #: an artifact creature offers an "as creature" and an "as artifact" line,
    #: which share every other field, so the type is part of the identity.
    #: ``None`` for every other cast, including one under an Edgar-shaped
    #: permission metered as a whole.
    graveyard_type: str | None = None
    #: Cast out of the exile it was foretold to, for the foretell cost. Part of
    #: the identity like `flashback`: the same card can be nowhere else, but the
    #: price is not the printed one and the action must not compare equal to a
    #: hand cast of the same card.
    foretold: bool = False
    #: Cast as though it had flash **for the card's `flash_cost`** -- Rout's
    #: "{2} more", Tegwyll's Scouring's three tapped fliers. Set only on a line
    #: that needs the card's own priced permission to be cast now
    #: (`casting.flash_cost_owed`), never on one cast at sorcery timing. Part
    #: of the identity like `kicked`: the price is not the printed one, and
    #: `Game._cast` charges it off this flag.
    flash_cost: bool = False
    #: Cast **face down** for {3} -- morph. Part of the identity like `kicked`:
    #: a Morph creature cast face down and cast normally are two different
    #: things to do with one card, and they cost differently.
    face_down: bool = False
    #: Cast as the card's **second face** -- the Adventure half, the Aftermath
    #: half, the other half of a split card. Part of the identity for the reason
    #: `face_down` is, and more so than any of them: the two lines are not two
    #: prices for one spell, they are two different spells with different names,
    #: different type lines and different effects.
    second_face: bool = False
    #: Cast as a **copy of a prepared permanent's spell** -- "While it's
    #: prepared, you may cast a copy of its spell" (Emeritus of Woe // Demonic
    #: Tutor). Part of the identity like `second_face`, and one step further
    #: again: `source` is a permanent that **stays on the battlefield**, and
    #: what goes on the stack is a fresh token copy of a different card. Every
    #: other cast line moves the object it names.
    prepared: bool = False
    #: Cast **fused** -- both halves of a split card as one spell (702.102a).
    #: Part of the identity like `second_face`, and a third thing again: it is
    #: not either half, it is both, at both prices and with both target lists.
    fused: bool = False
    #: Cast for the card's **bestow** cost, which makes it an Aura spell with
    #: enchant creature. Part of the identity like `evoked`, and more so: the
    #: bestowed line is the only cast variant that carries a *target*, so the
    #: two lines for one card do not even point at the same things.
    bestowed: bool = False
    #: Cast for the card's **mutate** cost. Part of the identity like `bestowed`,
    #: and it carries a target for the same reason: the mutating line names the
    #: permanent the card is merging with, and the ordinary creature line names
    #: nothing.
    mutated: bool = False
    #: Cast for a *conditional* alternative cost -- prowl and spectacle. A
    #: separate flag from ``evoked`` rather than a reuse of it, because
    #: ``evoked`` is read back on the permanent by the "it's sacrificed when it
    #: enters" condition: a spectacle spell reporting `cast_evoked` would be a
    #: card quietly claiming to have been evoked.
    alternative: bool = False
    #: How many permanents or cards pay for the spell instead of mana --
    #: convoke (creatures tapped, each paying {1} or a pip of its colour),
    #: improvise (artifacts tapped) and delve (cards exiled from the
    #: graveyard), the last two paying generic only. The *fewest* the cast must spend,
    #: which is all legality decides: the one convoke, improvise or delve line
    #: carries it, and `Game._cast` asks which permanents or cards -- at least
    #: this many -- as the spell is paid for. Zero when
    #: the mana alone pays.
    pay_generic: int = 0
    #: How many of the spell's **Phyrexian** pips are being paid with 2 life each
    #: rather than with mana (rule 107.4f). Part of the action's identity for the
    #: same reason ``pay_generic`` is: casting Gitaxian Probe off an Island and
    #: casting it for 2 life are two different things to do with one card, at two
    #: prices, and a player at 3 life may want the first and not the second.
    #:
    #: A count rather than a flag, because a cost can print more than one --
    #: Thundering Tanadon's ``{4}{G/P}{G/P}`` offers three lines, at 0, 2 and 4
    #: life. Which *pips* those are is not asked: every printed Phyrexian symbol
    #: costs the same 2 life, so only how many is a choice.
    phyrexian: int = 0
    #: The creature sacrificed to emerge, chosen as part of the action: how
    #: much the spell costs depends on which one, so two emerge lines with
    #: different sacrifices are two different things to do.
    emerge_oid: int | None = None
    #: Which of a mana ability's ``mana_options`` this activation takes -- the
    #: colour, for "Add one mana of any colour". Part of the identity: tapping
    #: Commander's Sphere for {U} and for {R} are two different things to do.
    #:
    #: Deliberately not folded into ``choice``, which is the ordinal into a
    #: :class:`PendingDecision`'s options and is read as such by the client.
    mana_option: int | None = None
    #: A land drop's answer to "As this land enters, you may pay 2 life. If you
    #: don't, it enters tapped" -- the shock lands. ``True`` pays and the land
    #: enters untapped, ``False`` declines and it enters tapped, ``None`` is
    #: every other land drop (and any arrival that still asks, through
    #: `zones.offer_enters_costs`). Part of the identity: the two are two
    #: different land drops, and offering them as two actions is what lets an
    #: agent -- or a seat with no UI at all -- make the choice by picking one,
    #: rather than through a question that interrupts the drop.
    enters_paid: bool | None = None
    label: str = field(default="", compare=False)
    #: ``label`` with the ``" -> target, target"`` suffix removed: what this
    #: action *is*, without which of its legal targets this copy aims at.  The
    #: client groups the action list by it, so one card offering six targets is
    #: one row with six chips rather than six identical-looking rows.  Display
    #: -only, like ``label``.
    base_label: str = field(default="", compare=False)
    #: What *this* copy says on its chip when the row is a group -- "{R}" for
    #: one yield of "Add one mana of any colour".  Empty when the only thing
    #: separating a row's actions is which target they aim at, which the client
    #: already names from ``targets``.  Display-only, like ``label``.
    option_label: str = field(default="", compare=False)
    #: Permanents the mana solver would tap to pay for this, for the UI's
    #: "what will this leave me with" preview.  Display-only, like ``label``:
    #: excluded from equality and from :meth:`key`, so an action reconstructed
    #: by the RL decoder still compares equal to the one legality produced.
    #: Payment is never taken from an action -- :func:`costs.pay_mana` re-solves
    #: at resolution time, and this is only ever a forecast.
    pays: tuple[int, ...] = field(default=(), compare=False)

    def with_label(self, label: str, base_label: str | None = None) -> Action:
        return Action(
            kind=self.kind,
            source=self.source,
            ability_index=self.ability_index,
            targets=self.targets,
            choice=self.choice,
            x=self.x,
            kicked=self.kicked,
            gift_to=self.gift_to,
            evoked=self.evoked,
            warp=self.warp,
            granted_evoke=self.granted_evoke,
            flashback=self.flashback,
            alternative=self.alternative,
            pay_generic=self.pay_generic,
            phyrexian=self.phyrexian,
            emerge_oid=self.emerge_oid,
            mana_option=self.mana_option,
            enters_paid=self.enters_paid,
            label=label,
            base_label=label if base_label is None else base_label,
            option_label=self.option_label,
            pays=self.pays,
        )

    def key(self) -> tuple:
        """A hashable identity used for deterministic sorting and lookup."""
        return (
            self.kind.value,
            -1 if self.source is None else self.source,
            -1 if self.ability_index is None else self.ability_index,
            tuple((t.kind, t.id) for t in self.targets),
            -1 if self.choice is None else self.choice,
            self.x,
            self.kicked,
            -1 if self.gift_to is None else self.gift_to,
            self.evoked,
            "" if self.warp is None else self.warp,
            self.blitzed,
            "" if self.granted_evoke is None else self.granted_evoke,
            self.impending,
            self.flashback,
            self.alternative,
            self.pay_generic,
            self.phyrexian,
            -1 if self.emerge_oid is None else self.emerge_oid,
            -1 if self.mana_option is None else self.mana_option,
            # The one price-changing flag that *must* be here: the free line
            # and the printed line for one card share every other field, so
            # without it the two are one key and a lookup answers with
            # whichever came first.
            self.cast_free,
            # And the spree subset, for the same reason and more sharply: every
            # line a spree card offers shares all of the above, so without this
            # the seven subsets are one key.
            self.spree_modes,
            # The granted line and the printed one share everything else.
            self.granted_cost,
            # A granted escape line and the printed-price line under the same
            # permission-bearing board share everything else.
            "" if self.escape is None else self.escape,
            self.escape_exile,
            # A granted retrace line and the printed-price line under an Edgar
            # share everything else.
            self.retrace,
            # A Muldrotha line's "as creature" and "as artifact" share
            # everything else.
            "" if self.graveyard_type is None else self.graveyard_type,
            # A shock land's two drops share everything else.
            -1 if self.enters_paid is None else int(self.enters_paid),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "source": self.source,
            "ability_index": self.ability_index,
            "targets": [t.to_dict() for t in self.targets],
            "choice": self.choice,
            "x": self.x,
            "kicked": self.kicked,
            "gift_to": self.gift_to,
            "evoked": self.evoked,
            "warp": self.warp,
            "blitzed": self.blitzed,
            "granted_evoke": self.granted_evoke,
            "impending": self.impending,
            "cast_free": self.cast_free,
            "alternative": self.alternative,
            "pay_generic": self.pay_generic,
            "phyrexian": self.phyrexian,
            "emerge_oid": self.emerge_oid,
            "mana_option": self.mana_option,
            "enters_paid": self.enters_paid,
            "label": self.label,
            "base_label": self.base_label,
            "option_label": self.option_label,
            "pays": list(self.pays),
        }

    def to_record(self) -> dict[str, Any]:
        """Every field that is part of this action's identity, and nothing else.

        ``to_dict`` is a view for the client and names only what it draws; this
        is the lossless form a session's tape is written in (ADR 0023). It walks
        the dataclass fields rather than listing them, so a flag added to
        ``Action`` is recorded without anybody remembering to, and leaves out
        the ``compare=False`` display fields, which a replay takes from legality.
        A field still at its default is omitted, which keeps a tape small.
        """
        out: dict[str, Any] = {}
        for spec in fields(self):
            if not spec.compare:
                continue
            value = getattr(self, spec.name)
            if value == spec.default:
                continue
            if spec.name == "kind":
                value = value.value
            elif spec.name == "targets":
                value = [t.to_dict() for t in value]
            elif isinstance(value, tuple):
                value = list(value)
            out[spec.name] = value
        return out

    @staticmethod
    def from_record(raw: dict[str, Any]) -> Action:
        """The inverse of :meth:`to_record`."""
        known = {spec.name: spec for spec in fields(Action) if spec.compare}
        values: dict[str, Any] = {}
        for name, value in raw.items():
            spec = known.get(name)
            if spec is None:
                raise ValueError(f"an action has no field {name!r}")
            if name == "kind":
                value = ActionKind(value)
            elif name == "targets":
                value = tuple(TargetRef.from_dict(t) for t in value)
            elif name == "granted_cost":
                # Pairs, which JSON writes as lists: a tuple of lists would
                # never compare equal to the line legality offered.
                value = tuple((str(key), int(amount)) for key, amount in value)
            elif isinstance(spec.default, tuple):
                value = tuple(value)
            values[name] = value
        return Action(**values)

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"Action({self.label or self.kind.value})"


@dataclass(frozen=True)
class DecisionOption:
    """One selectable option presented by a :class:`PendingDecision`."""

    label: str
    ref: TargetRef | None = None
    value: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "ref": self.ref.to_dict() if self.ref else None,
            "value": self.value,
        }


@dataclass
class PendingDecision:
    """What the engine is currently waiting on.

    For choice-style decisions the player answers with repeated
    ``CHOOSE`` actions carrying an ordinal into :attr:`options`, plus a final
    ``FINISH_DECLARATION`` when fewer than ``max_count`` selections are allowed.
    """

    kind: DecisionKind
    player: int
    #: Whose declaration this is, when somebody **else** is making it.
    #:
    #: "You choose which creatures block this combat and how those creatures
    #: block" -- Odric, Master Tactician. `player` is always the seat being
    #: asked, so the client and the encoder need no special case; this names the
    #: seat the answer is *about*, which is what every legality check reads.
    #: `legal_blocks`, `blocks_valid`, `can_block` and
    #: `unmet_block_requirements` therefore keep asking about the defender
    #: exactly as they did when the defender answered for themselves -- only who
    #: is holding the prompt changes, which is the whole of what the printed card
    #: says.
    #:
    #: `None` for every ordinary decision, which is all of them but this one.
    on_behalf_of: int | None = None
    prompt: str = ""
    options: tuple[DecisionOption, ...] = ()
    min_count: int = 1
    max_count: int = 1
    #: Ordinals already chosen for this decision.
    selected: list[int] = field(default_factory=list)
    #: Extra payload (e.g. the source card id) for display and for the encoder.
    context: dict[str, Any] = field(default_factory=dict)

    @property
    def subject(self) -> int:
        """The seat this decision is *about*, which is usually the one asked."""
        return self.player if self.on_behalf_of is None else self.on_behalf_of

    @property
    def allow_done(self) -> bool:
        """Can the player stop choosing right now?"""
        return len(self.selected) >= self.min_count

    @property
    def is_complete(self) -> bool:
        return len(self.selected) >= self.max_count

    @property
    def remaining_options(self) -> list[int]:
        """Ordinals not yet chosen, in order."""
        taken = set(self.selected)
        return [i for i in range(len(self.options)) if i not in taken]

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "player": self.player,
            "prompt": self.prompt,
            "options": [o.to_dict() for o in self.options],
            "min_count": self.min_count,
            "max_count": self.max_count,
            "selected": list(self.selected),
            "allow_done": self.allow_done,
            "context": self.context,
        }


#: Decisions that are driven by a suspended effect generator rather than by the
#: turn machine.  Answering one of these resumes ``state.pending_generator``.
GENERATOR_DECISIONS = frozenset(
    {
        DecisionKind.CHOOSE_OBJECTS,
        DecisionKind.CHOOSE_MODE,
        DecisionKind.CHOOSE_X,
        DecisionKind.MAY,
        DecisionKind.CHOOSE_PLAYER,
        DecisionKind.COMMANDER_ZONE_CHANGE,
    }
)

PASS_ACTION = Action(kind=ActionKind.PASS, label="Pass")
DONE_ACTION = Action(kind=ActionKind.FINISH_DECLARATION, label="Done")
YES_ACTION = Action(kind=ActionKind.YES, label="Yes")
NO_ACTION = Action(kind=ActionKind.NO, label="No")
MULLIGAN_ACTION = Action(kind=ActionKind.MULLIGAN, label="Mulligan")
KEEP_ACTION = Action(kind=ActionKind.KEEP, label="Keep")
