"""Pydantic models mirroring the card JSON format.

These models are the *contract* every card file must satisfy.  They are
deliberately strict (``extra="forbid"``) so that a misspelled field is caught
rather than silently ignored -- the failure mode that would otherwise produce a
card that looks implemented but does nothing.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from commanderblitz.engine.enums import ALL_CREATURE_TYPES, CREATURE_TYPES

Strict = ConfigDict(extra="forbid")

#: A printing's 36-char Scryfall uuid.  Lives here, the bottom of ``cards/``,
#: rather than beside the one consumer that used to own it (``server/art.py``)
#: because a deck file now carries printing ids too, and this module must not
#: import from ``server/`` or, through ``registry``, from ``images``.  Anything
#: that puts an id into a URL or a filename validates it against this first --
#: it is the guard that keeps ".." and path separators unrepresentable.
SCRYFALL_ID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


class CostModel(BaseModel):
    """The cost of an activated ability."""

    model_config = Strict

    mana: str | None = None
    tap: bool = False
    untap: bool = False
    #: "{R}, {T}, **Exert this land**: …" -- Arena of Glory. Exert as a *cost*
    #: (702.121a): paying it marks the source so it does not untap during its
    #: controller's next untap step, and writes the turn flag `exerted` that
    #: `has_turn_flag` already reads.
    #:
    #: Not ``tap``: Arena's printed cost is ``{R}``, ``{T}`` **and** exert, so
    #: the tap cannot stand in for both, and exert says nothing about tapping --
    #: rule 702.121b lets an already-tapped permanent be exerted. Not the
    #: ``skip_untap`` **op** either: that runs at *resolution*, and this ability
    #: is a mana ability which never resolves at all. A permanent need be
    #: neither attacking nor a creature to pay it -- Arena of Glory is a land.
    exert: bool = False
    #: "Sacrifice another creature" -- a selector over the battlefield
    #: (``controller`` defaults to you) with an optional ``count`` and ``as``.
    #: **A list of selectors** is a sacrifice of several distinct parts, each
    #: with its own ``count`` -- Glass-Cast Heart's "Sacrifice this artifact and
    #: thirteen Blood tokens", Jarad's "Sacrifice a Swamp and a Forest": payable
    #: only when every part can be met by different permanents, and no
    #: permanent pays for two parts. Activated abilities only; no ``as`` in a
    #: part, and at least two parts.
    sacrifice: dict[str, Any] | list[dict[str, Any]] | None = None
    #: "Return a land you control to its owner's hand" -- Meloku and Trench
    #: Behemoth. A selector over the battlefield, like ``sacrifice``, and
    #: deliberately not that one: sacrificing graveyards the land, which
    #: breaks the replay-for-landfall loop those cards are built on.
    return_to_hand: dict[str, Any] | None = None
    #: "Tap five untapped Vampires you control" -- Captivating Vampire. A
    #: selector over the battlefield with a ``count``, and the permanents come
    #: back untapped next untap step, which is what separates it from
    #: ``sacrifice`` and ``return_to_hand``. Not the same as ``tap``, which is
    #: the ``{T}`` symbol and only ever taps the source.
    #: ``tap_permanents`` also carries **crew**'s ``total_power``: "tap any
    #: number of untapped creatures you control with total power N or greater".
    #: A sum rather than a headcount, read off *derived* power, so one 4/4 crews
    #: a Vehicle that four 0/1s cannot and an anthem changes who can.
    tap_permanents: dict[str, Any] | None = None
    #: "Untap two tapped creatures you control" -- Halo Fountain. The mirror of
    #: ``tap_permanents``: a selector over the battlefield with a ``count``,
    #: whose pool is forced to ``tapped: True`` instead of ``tapped: False``.
    #: Not ``untap``, which is the ``{Q}`` symbol and only ever untaps the
    #: source -- Halo Fountain taps *itself* and untaps *other* creatures, so
    #: the two appear on the same cost and mean different permanents. No
    #: ``total_power``: crew is a printed sum, and no printed line unbends a
    #: board by power.
    untap_permanents: dict[str, Any] | None = None
    #: "Remove three counters from among other artifacts, creatures, and
    #: planeswalkers you control" -- Tekuthal, Inquiry Dominus. A selector over
    #: the battlefield (controller defaults to you) with a ``count``: that many
    #: counters of **any** kinds, split among the matching permanents however
    #: the payer likes. A ``counter`` key names the one kind that may come off
    #: (Sage of Fables: "Remove a +1/+1 counter from a creature you control").
    #: Not ``remove_counters``, which takes one named kind off the source itself.
    remove_counters_from_among: dict[str, Any] | None = None
    #: "**Mill a card**" as part of an activation cost -- Millikin, Deranged
    #: Assistant, The Warring Triad. Cards come off the top of the *activating*
    #: player's library, so there is nothing to choose and no selector.
    #:
    #: Deliberately not the ``mill`` **op**. Writing it in ``effects`` moves the
    #: payment to resolution, so the ability could be activated and responded to
    #: before the cards moved -- which is observable on The Warring Triad, whose
    #: other ability counts cards in that same graveyard. It is doubly wrong on
    #: Millikin, a mana ability, since a mana ability may contain only
    #: ``add_mana``.
    mill: int = 0
    discard: int = 0
    #: Narrows what ``discard`` may throw away -- "discarding a land card".
    #: A selector over the hand; omitted, any card will do.
    discard_selector: dict[str, Any] | None = None
    #: Cycling's "Discard this card": the source discards itself, no choice.
    discard_self: bool = False
    #: "{4}, {T}, **Discard your hand**:" -- Slate of Ancestry. Every card in
    #: the payer's hand, no choice; an empty hand still pays it. Not beside
    #: ``discard`` or ``discard_x``, which count the cards that go.
    discard_hand: bool = False
    #: "{4}{B}{B}{B}, **Discard X cards**:" -- Gix, Yawgmoth Praetor. The
    #: controller announces X as the ability is activated (601.2b, 107.3), no
    #: more than the cards in hand the cost may take (``discard_selector``
    #: narrows them), and discards that many as the cost; the effects read X
    #: back with ``{"x": true}``. Activated abilities only. Not beside
    #: ``discard`` (two numbers for one payment) and not beside an ``{X}`` in
    #: ``mana``, ``loyalty_x`` or ``pay_life_x`` (an ability announces one X).
    discard_x: bool = False
    #: "{3}{B}, **Sacrifice X Foods**:" -- Insatiable Frugivore. A selector over
    #: the battlefield (``controller`` defaults to you): the controller
    #: announces X as the ability is activated (601.2b, 107.3), no more than
    #: the matching permanents they can sacrifice, and sacrifices that many as
    #: the cost; the effects read X back with ``{"x": true}``. Activated
    #: abilities only. No ``count`` (X is the count) and no ``as`` (there is no
    #: one sacrificed permanent to name); not beside ``sacrifice`` (two
    #: sacrifices drawing on one board) and not beside another announced X.
    sacrifice_x: dict[str, Any] | None = None
    #: "{T}, **Tap X untapped tokens you control**:" -- Hazel of the Rootbloom.
    #: ``sacrifice_x``'s shape over ``tap_permanents``' pool: a selector over
    #: the battlefield (``controller`` defaults to you, untapped forced), X
    #: announced as the ability is activated and bounded by the matching
    #: untapped permanents (never the source when the cost also has ``{T}``),
    #: and that many tapped as the cost; the effects -- a mana ability's
    #: ``add_mana`` ``amount`` included -- read X back with ``{"x": true}``.
    #: Activated abilities only. No ``count``, ``total_power`` or ``as``; not
    #: beside ``tap_permanents`` and not beside another announced X.
    tap_x: dict[str, Any] | None = None
    #: "{1}, **Remove X storage counters from this land**:" -- Molten
    #: Slagheap. ``{"counter": kind}`` takes X counters of that kind off the
    #: source; ``{"from": selector}`` takes all X off **one** permanent the
    #: payer picks (``controller`` defaults to you), of the named ``counter``
    #: kind or, without it, of any kinds -- Moxite Refinery's "Remove X
    #: counters from an artifact or creature you control". X is announced as
    #: the ability is activated, bounded by the most counters on one such
    #: permanent, and the effects -- a mana ability's ``add_mana`` ``amount``
    #: included -- read it back with ``{"x": true}``. Activated abilities
    #: only; no other keys, and not beside another announced X.
    remove_counters_x: dict[str, Any] | None = None
    #: "{1}{W}, {T}, **Exile this artifact**:" -- Phoenix Down. The exile twin
    #: of `discard_self`, and deliberately not `sacrifice`, which puts the
    #: source in the graveyard. The difference is the whole card here: Phoenix
    #: Down is meant to be one-shot and graveyard-proof, and sacrificing it
    #: would leave it recurrable *and* feed its own first mode.
    #:
    #: Not the `exile` op either -- an op runs at resolution, so the ability
    #: could be activated and responded to with the source still on the
    #: battlefield, and 601.2h pays costs before any of that.
    exile_self: bool = False
    #: "**Put this creature on the bottom of its owner's library**" --
    #: Timestream Navigator. The library twin of ``exile_self``: the source
    #: must be on the battlefield, and it goes to the bottom of its owner's
    #: library as the ability is activated, not as it resolves.
    tuck_self: bool = False
    #: "**Exile a blue card from your hand**" -- Force of Will's pitch. A
    #: selector over the payer's own hand with an optional ``count``, and the
    #: exile twin of ``discard`` + ``discard_selector``.
    #:
    #: Deliberately not that pair: a discarded card is in the graveyard, where
    #: delirium, threshold, Tarmogoyf and every reanimation spell can see it.
    #: The printed pitch costs exile, and the difference is the whole reason
    #: they are priced the way they are.
    #:
    #: The source is never its own fodder -- see `costs._hand_exile_pool`.
    exile_from_hand: dict[str, Any] | None = None
    #: "**Exile this card from your hand**: Add {R}" -- Simian Spirit Guide.
    #: The exile twin of ``discard_self``, and a separate flag from
    #: ``exile_self`` because that one is "Exile this artifact" and
    #: `costs.can_pay` requires its source to be on the *battlefield*. Phoenix
    #: Down keeps that stricter check; this one requires the source to be in
    #: the activating player's hand instead.
    #:
    #: Not ``exile_from_hand`` narrowed by a selector, for the same reason
    #: cycling is not ``discard: 1``: the pool would offer the whole hand and
    #: the player could "activate" the Spirit Guide by exiling something else
    #: and keeping it.
    exile_self_from_hand: bool = False
    #: "As an additional cost to cast this spell, **behold a Dragon** or pay
    #: {1}" -- Caustic Exhale. A selector with an optional ``count``: choose
    #: that many matching permanents you control and/or reveal matching cards
    #: from your hand. ``zone`` and ``controller`` are implied and refused. The
    #: spell being cast never beholds itself (601.2a). Nothing moves, so this
    #: is not ``exile_from_hand`` -- "behold a Kithkin **and exile it**" is a
    #: different cost.
    behold: dict[str, Any] | None = None
    #: "As an additional cost to cast this spell, **reveal a Dinosaur card
    #: from your hand** or pay {1}" -- Thunderherd Migration. A selector with
    #: an optional ``count``, matched among the payer's own hand only; the
    #: spell being cast never reveals itself (601.2a). Not ``behold``, which
    #: also accepts a matching permanent you control, and not
    #: ``exile_from_hand``: nothing moves.
    reveal_from_hand: dict[str, Any] | None = None
    #: "As an additional cost to cast this spell, you may **choose a creature
    #: type and behold two creatures of that type**" -- Celestial Reunion.
    #: ``"creature_type"``, beside a ``behold`` whose selector's ``subtypes``
    #: is exactly ``[{"chosen_type_of": "self"}]``. The type is chosen as the
    #: cost is paid, among those the behold could be paid with, and the
    #: spell's own ``{"chosen_type_of": "self"}`` reads it back as it
    #: resolves. Only on a spell's ``additional_cost``.
    choose_type: str | None = None
    #: "{1}{G}, **Put a card an opponent owns from exile into that player's
    #: graveyard**: ..." -- Void Attendant, the Eldrazi processors. A positive
    #: integer, how many cards: the payer chooses them among the cards in exile
    #: owned by their opponents (face down or not, exiled by anything) and each
    #: goes to its owner's graveyard. Payable only while that many exist, and
    #: never with the payer's own cards. Any cost node takes it -- an activated
    #: ability, an ``additional_cost``, or a ``may``'s ``pay`` (Ulamog's
    #: Nullifier's "you may put two cards your opponents own from exile into
    #: their owners' graveyards. If you do, ...").
    process: int = 0
    #: Usually an integer. A mapping is a value expression evaluated when the
    #: cost is paid -- War Room's "pay life equal to the number of colors in
    #: your commanders' color identity", the only life cost that is not fixed
    #: when the card is written.
    pay_life: int | dict[str, Any] = 0
    #: "As an additional cost to cast this spell, **pay X life**" -- Toxic
    #: Deluge. The caster announces X as the spell is cast (601.2b), and the
    #: spell's own effects read it back with ``{"x": true}``.
    #:
    #: A flag rather than a value expression, because every other `pay_life` is
    #: a number the *board* decides -- a literal, or War Room's count of
    #: commander colours -- and this one is the player's choice. And not
    #: `additional_repeatable` with ``pay_life: 1``, which produces the same set
    #: of outcomes but caps at `legality.MAX_ADDITIONAL_TIMES` (six), turns one
    #: payment of X life into X payments of one, and describes an *optional*
    #: cost paid a number of times rather than one mandatory announced number.
    pay_life_x: bool = False
    #: "**Pay {E}{E}**" -- spend that many of the payer's energy counters
    #: (107.14). A whole number, payable only while the player has that many;
    #: it is a counter coming off a player, not life, so it never reads
    #: "your life total can't change".
    pay_energy: int = 0
    remove_counters: dict[str, Any] | None = None
    #: "{T}, **Put a page counter on this artifact**: Scry 1." -- Mazemind
    #: Tome. ``{"counter": kind, "amount": N}`` (``amount`` defaults to one),
    #: put on the source as the ability is activated. The mirror of
    #: ``remove_counters``. Not the ``add_counters`` op, which moves the payment
    #: to resolution, where it can be responded to and where a removed source
    #: never gets the counter; and not ``loyalty``, which is a planeswalker's
    #: and carries 606.3's once-per-turn. Activated abilities only.
    put_counters: dict[str, Any] | None = None
    #: "**Blight N**" -- "To blight N, a player puts N -1/-1 counters on a
    #: creature they control" (Lorwyn Eclipsed). A positive integer. The
    #: *payer* chooses the creature as the cost is paid, so it is the right key
    #: wherever someone other than the source's controller pays: Auntie Ool's
    #: "Ward--Blight 2" is paid by the targeting opponent onto one of their own
    #: creatures. Any cost node takes it -- an activated ability, an
    #: ``additional_cost`` ("you may blight 1" with ``additional_optional``,
    #: Burning Curiosity), a ward or a ``may`` ``pay``. Not ``put_counters``,
    #: which goes on the source and asks nothing.
    blight: int = 0
    #: A loyalty cost (606.2), signed: `+1`, `0`, `-3`. Not `remove_counters`,
    #: which only ever takes them off -- a plus ability *adds* loyalty, and it
    #: is a cost rather than an effect, so it is paid whether or not the ability
    #: resolves and cannot be responded to in between.
    loyalty: int | None = None
    #: "**-X**: Sorin deals X damage to target creature or planeswalker" -- a
    #: variable loyalty cost (606.4, 107.3). The controller announces X as the
    #: ability is activated, bounded by the loyalty the planeswalker has, and
    #: removes that many loyalty counters as the cost; the ability's effects read
    #: the number back with ``{"x": true}`` / ``"x"``, exactly as an ``{X}`` in a
    #: mana cost is read.
    #:
    #: A flag beside ``loyalty`` rather than a spelling of it, and it compiles to
    #: ``loyalty: 0`` plus the flag: every reader that asks "is this a loyalty
    #: ability?" -- 606.3's once per turn, the forced sorcery timing, Teferi's
    #: permission -- asks ``cost.loyalty is not None`` and so keeps working. Not
    #: ``remove_counters``, which would drop every one of those. Not with
    #: ``loyalty`` (two numbers for one payment) and not beside an ``{X}`` in
    #: ``mana`` (an ability announces one X).
    loyalty_x: bool = False
    exile_from_graveyard: dict[str, Any] | None = None
    #: How much less **this cost node** costs -- the same language a card's
    #: `cost_reduction` speaks, read by `costs.reduction_amount`:
    #: ``{"count": {filter}}`` for "{1} less to activate for each Vampire you
    #: control", ``{"total_power": {filter}}``, or ``{"amount": N}`` for a flat
    #: "{3} less" -- which needs a ``condition``, since an ungated flat reduction
    #: is only a cheaper printed cost.
    #:
    #: ``condition`` is an ordinary condition, narrowed by the loader to the heads
    #: that can be answered *at pricing time*: Crown of Gondor's "Equip {4}. This
    #: ability costs {3} less to activate if you're the monarch."
    #:
    #: Two cost nodes read it. On an activated ability's ``cost`` it is applied by
    #: `costs.ability_mana`, which the *activation* path goes through -- the
    #: card-level field never reaches there. On ``flashback``/``graveyard_cost``
    #: it is the "costs {X} less to cast **this way**" rider, applied by
    #: `costs.variant_reduction` from the flashback branch of
    #: `legality._cast_variant` and `game._cast` only, so it discounts the
    #: graveyard cast and not the printed one. Refused on ``additional_cost``,
    #: whose mana is folded into the spell's price and never priced on its own.
    #:
    #: Generic only and clamped at zero, like every other reduction.
    mana_reduction: dict[str, Any] | None = None
    #: "X is the mana value of that card" -- Soul Foundry. A value expression
    #: that **defines** X instead of the player announcing it: evaluated when
    #: the ability is activated, and the whole of what it decides is what the
    #: ``{X}`` in this cost's ``mana`` is worth.
    #:
    #: Read by `costs.ability_mana`, which both `costs.can_pay` and `costs.pay`
    #: go through, so the ability is *offered* at exactly the X it will be
    #: *charged* -- and by `game._ask_x`, which returns it rather than putting a
    #: ``CHOOSE_X`` decision to the player. Without it a `{"mana": "{X}"}` cost
    #: is an ordinary announced X (601.2b) and the player says zero, which on an
    #: imprint card copies a Griselbrand for nothing.
    #:
    #: Only on an **activated ability's** cost, and only beside a ``mana`` cost
    #: containing ``{X}``; refused anywhere else, because nowhere else prices its
    #: mana through `ability_mana` and a field that is read in one cost node and
    #: ignored in another is a discount nobody wrote.
    #:
    #: Not ``times`` below, which multiplies the whole mana half rather than
    #: filling in one symbol, and is read only by `may`'s ``pay``.
    x_value: dict[str, Any] | None = None
    #: "X can't be 0" -- Lair of the Hydra. The least X the player may
    #: announce for this cost's ``{X}`` (601.2b, 107.3): legality offers the
    #: ability only while that much X is payable, and the ``CHOOSE_X`` question
    #: starts there. ``0`` is the unbounded announcement every other X cost has.
    #:
    #: Only on an **activated ability's** cost, beside a ``mana`` containing
    #: ``{X}`` and without ``x_value`` -- a defined X is never announced, so
    #: there is nothing for a floor to bound. A spell's X takes the card-level
    #: ``x_minimum`` instead.
    x_minimum: int = 0
    #: Cumulative upkeep: "pay its upkeep cost **for each age counter on it**".
    #: A value expression multiplying the ``mana`` half, and the only part of a
    #: cost that is not fixed when the card is written. Read only where an
    #: ``EffectContext`` exists to evaluate it -- i.e. by `may`'s `pay`, not by
    #: an activated ability's cost, which is charged before any effect runs.
    times: dict[str, Any] | int | None = None


class TargetModel(BaseModel):
    """One target requirement."""

    model_config = Strict

    id: str
    #: ``"spell_or_permanent"`` is the one kind whose pool spans two zones at
    #: once -- "target **spell or nonland permanent** an opponent controls"
    #: (Sink into Stupor). It is one instance of the word "target", so it is one
    #: spec: writing two, one of each kind, is a card that targets twice and
    #: needs both to be legal. The `selector` narrows both halves, since the
    #: printed clause ("nonland", "an opponent controls") is meant to -- unless
    #: `permanent_selector` gives the permanent half its own.
    kind: Literal[
        "permanent",
        "player",
        "spell",
        "card_in_graveyard",
        "card_in_exile",
        "any",
        "spell_or_permanent",
        #: "The owner of target **spell, nonland permanent, or card in a
        #: graveyard** puts it…" (Endless Detour). `"spell_or_permanent"` with a
        #: third half: one instance of the word "target" whose pool spans the
        #: stack, the battlefield and every graveyard. The spell half reads
        #: `selector`, the permanent half `permanent_selector` when there is
        #: one, and the graveyard half `selector` over **every** graveyard
        #: unless the selector names whose. A selector ``zone`` is refused,
        #: since the kind already names all three.
        "spell_permanent_or_graveyard_card",
        #: "Copy target activated or triggered ability **you control**" -- Peter
        #: Parker's Camera, Lithoform Engine, Strionic Resonator.
        #:
        #: `"spell"` cannot say it and is not a near miss: both stack-facing
        #: branches of `enumerate_target_tuples` filter on `item.is_spell`, which
        #: is `kind == "spell"`, so an ability on the stack was unreachable as a
        #: target rather than merely awkward to name. 113.7a is why they are
        #: different things at all -- an ability on the stack is not a spell and
        #: has no card behind it, only a source, an index and its bindings.
        "ability_on_stack",
        #: "Counter target **spell, activated ability, or triggered ability**"
        #: (Disallow). One instance of the word "target" whose pool is every
        #: object on the stack: the `"spell"` pool and the `"ability_on_stack"`
        #: pool together, spells first. A mana ability never uses the stack
        #: (605.3b), so it is never a candidate. The `selector` takes only
        #: `controller` (``"you"`` or ``"opponent"``), the one clause both a
        #: spell and an ability can answer.
        "spell_or_ability",
    ]
    #: "…any number of target creature cards **with total mana value 6 or
    #: less**" (Phoenix, Warden of Fire). A cap on the picks **together**, not
    #: on each of them: no selector clause can say it, because every clause is
    #: evaluated against one candidate in isolation and `mana_value: {"op":
    #: "<=", "value": 6}` is a different and much wider card -- six one-drops
    #: pass it and are six mana of creatures.
    total_mana_value: int | None = None
    #: "…any number of target creature cards **with total power 10 or less**"
    #: (Reunion of the House). `total_mana_value`'s sibling, summing power: a
    #: battlefield object's live power, and for a card in any other zone the
    #: power it has there -- printed, with its own characteristic-defining
    #: ability applied (604.3). A per-card `power` selector clause is the
    #: near miss and a far wider card.
    total_power: int | None = None
    selector: dict[str, Any] = Field(default_factory=dict)
    #: The selector the **permanent half** of a ``"spell_or_permanent"`` target
    #: takes instead of `selector` -- "return target **spell or creature**"
    #: (Fatehold Charm), where "creature" narrows only the permanent: any spell
    #: is legal, and of the permanents only creatures. `selector` then narrows
    #: the spell half alone. Absent, both halves read `selector`, which is
    #: Sink into Stupor's "spell or nonland permanent an opponent controls".
    #: The same on a ``"spell_permanent_or_graveyard_card"`` target, whose
    #: "**nonland** permanent" narrows the battlefield half alone (Endless
    #: Detour). Refused on every other kind, with a ``zone`` other than the battlefield,
    #: and with a clause naming a sibling target or ``{X}``.
    permanent_selector: dict[str, Any] | None = None
    #: The printed-characteristics clauses the **spell half** of a
    #: ``"spell_or_ability"`` target adds to `selector` -- "counter target
    #: **instant spell, sorcery spell**, activated ability, or triggered
    #: ability" (Sister of Silence), where "instant, sorcery" narrows only the
    #: spells and every activated or triggered ability stays legal. Merged over
    #: `selector`, whose ``controller`` and ``that_targets`` still narrow both
    #: halves. Refused on every other kind, with ``controller``,
    #: ``that_targets`` or ``zone`` in it, and with a clause naming a sibling
    #: target or ``{X}``.
    spell_selector: dict[str, Any] | None = None
    #: The player spec the **player half** of a ``"any"`` target reads instead
    #: of `selector`'s ``controller`` -- "target **opponent** or planeswalker"
    #: (Theater of Horrors, Collective Defiance), where "opponent" narrows only
    #: the players: any planeswalker is legal, your own included (115.4), and of
    #: the players only an opponent. `selector` then narrows the permanent half
    #: alone, its ``controller`` included. Absent, both halves read `selector`,
    #: which is Balefire Liege's "target player or planeswalker". Refused on
    #: every other kind, as ``"any"`` (the absent field already means that),
    #: and when it names a sibling target.
    player_selector: str | dict[str, Any] | None = None
    #: How many. ``"any"`` is "any number of target …" -- a size the *caster*
    #: chooses, including zero, rather than a number written into the card.
    #: `count: N, optional: true` is not the same thing and cannot stand in: it
    #: means "exactly N, or none", forbidding every size between 1 and N-1.
    #:
    #: A **value expression** is the third form: "return up to X target creature
    #: cards…, where X is the number of times this enchantment was kicked" is
    #: ``{"additional_paid": true}``, evaluated when the targets are declared.
    #: Only on an *ability's* targets -- see `loader.targets._compile_targets`, which
    #: refuses one on a card's own `targets` because a spell's are chosen before
    #: it has been paid for and the expression would read zero.
    #:
    #: ``"each"`` is the fourth, and only beside `one_per_player`: "**for each
    #: player**, put a contested counter on target land that player controls"
    #: (Turf War) is one target from every seat controlling a candidate, so the
    #: size is the number of such seats -- set by the board, never by the
    #: caster.
    count: int | Literal["any", "each"] | dict[str, Any] = 1
    #: The ``count`` this spec takes instead **when the spell was kicked** --
    #: "If this spell was kicked, instead choose any number of target
    #: creatures you own" (The Eagles Are Coming!).
    #:
    #: A second count and not a value expression, because the two sizes are
    #: not two numbers: unkicked is exactly one, kicked is ``"any"``, and no
    #: arithmetic yields the second. Refused on a card with no ``kicker``, and
    #: refused on a triggered ability's targets, which have no cast to have
    #: been kicked.
    count_if_kicked: int | Literal["any"] | dict[str, Any] | None = None
    #: The ``selector`` this spec takes instead **when the spell was kicked**
    #: -- "Exile target artifact or enchantment. If this spell was kicked,
    #: exile target nonland permanent instead" (Tear Asunder). One target
    #: either way; only what it may be changes, and the kicked cast both
    #: declares it and re-checks it on resolution (608.2b) against this
    #: selector. Validated as a selector of the spec's own kind. Refused on a
    #: card with no ``kicker``, on an ability's targets, beside ``mode``,
    #: ``gift_promised`` or ``cost_option``, when it names a sibling target or
    #: ``{X}``, and when it is the unkicked ``selector`` over again.
    selector_if_kicked: dict[str, Any] | None = None
    #: Which side of the **gift promise** declares this target. ``true``: only
    #: a promised cast does -- "if the gift was promised, return target
    #: creature card from your graveyard to your hand" (Consumed by Greed).
    #: ``false``: only an unpromised cast does -- the creature Into the Flood
    #: Maw bounces "instead" of the nonland permanent its promised cast points
    #: at. Absent: every cast. Legal because 601.2b announces the promise one
    #: step before 601.2c declares the targets. Refused on a card with no
    #: ``gift``, on an ability's targets and on a mode-owned spec.
    gift_promised: bool | None = None
    #: Which **tier** declares this target: the index of the card's
    #: ``additional_cost_options`` a cast must have paid. Tiered (702.183)
    #: chooses the tier as an additional cost at 601.2b, one step before 601.2c
    #: declares targets, so "• Cross-Slash -- {0} -- Destroy target tapped
    #: creature" is a target only the Cross-Slash cast has. Absent: every tier.
    #: Refused on a card without ``additional_cost_options``, on an ability's
    #: targets, and beside ``mode``, ``gift_promised`` or ``count_if_kicked``.
    cost_option: int | None = None
    #: Which **spree mode** declares this target: the index into the card's
    #: ``spree`` a cast must have bought. Spree (702.172) chooses the modes as
    #: additional costs at 601.2b, one step before 601.2c declares targets, so
    #: Requisition Raid's "+ {1} — Destroy target artifact" is a target only a
    #: cast that bought that mode has. Absent: every cast. Refused on a card
    #: without ``spree``, on an ability's targets, and beside ``mode``,
    #: ``gift_promised``, ``cost_option`` or ``count_if_kicked``.
    spree_mode: int | None = None
    #: The phase the spell must be **cast in** for this target to be declared
    #: -- "If you cast this spell during your main phase, you may exile up to
    #: one other target artifact or enchantment" (Return to Dust) is
    #: ``"your_main"``. The names the `cast_during` condition takes. Asked at
    #: 601.2c of the moment of casting, so a cast outside that phase declares
    #: no such target. Requires ``optional`` ("up to one") or ``up_to`` and the
    #: last place among the card's targets; refused with ``min_count``, on an
    #: ability's targets and
    #: beside ``mode``, ``gift_promised``, ``cost_option``, ``spree_mode``,
    #: ``count_if_kicked`` or ``selector_if_kicked``.
    cast_during: str | None = None
    #: "Return **up to** X target creature cards." The `count` is a ceiling and
    #: every size from zero through it is legal, which is the one reading none
    #: of the three above can give: a number forces exactly that many,
    #: `optional` makes it "exactly N or none", and ``"any"`` has no ceiling.
    #: Pairs with either a literal or a value expression.
    up_to: bool = False
    #: The floor beside an ``up_to`` ceiling: "**one, two, or three** target
    #: creature cards" (Aberrant Return) is ``count: 3, up_to: true,
    #: min_count: 1``. Sizes below it are not legal, so the spell cannot be
    #: cast with fewer legal targets than the floor (601.2c). Requires
    #: ``up_to`` and a literal ``count`` above it.
    min_count: int = 0
    #: "**For each player**, exile up to one target nonland permanent that
    #: player controls." The same set of legal choices as "any number of target
    #: nonland permanents, no two controlled by the same player" -- which is
    #: what this says, and why it is a constraint on the *combination* rather
    #: than one spec per seat. On ``count: "any"``, a printed ceiling
    #: (``count: N, up_to: true``) -- "exile **up to two** target artifacts
    #: and/or enchantments controlled by different players" (Protector of the
    #: Wastes) -- or a literal exact ``count`` of 2 or more: "choose **two**
    #: target creatures controlled by different players" (Run Away Together).
    #: With ``count: "each"`` it is "for each player, target land **that
    #: player controls**" (Turf War): exactly one from every seat that has a
    #: candidate, the controller's own included -- a triggered or reflexive
    #: ability's only, its picks asked seat by seat as it goes on the stack.
    one_per_player: bool = False
    #: "Exile up to two target cards **from a single graveyard**" (Waste
    #: Management, Decompose). Every chosen card shares an owner -- the
    #: inverse of `one_per_player`, and with no player targeted: a sibling
    #: ``player`` target would add an unprinted "target player" that hexproof
    #: stops. Only on ``kind: "card_in_graveyard"``, and on the sizes
    #: `one_per_player` takes, plus ``optional`` on a literal count ("you may
    #: exile two target sorcery cards from a single graveyard").
    single_graveyard: bool = False
    optional: bool = False
    #: "Choose up to two. Return those cards from your graveyard to your hand.
    #: * Target artifact card. * Target creature card. ..." -- the index of the
    #: **mode** that owns this target, into the card's single top-level
    #: ``choose_mode``.  Such a spec is declared only when that mode is chosen,
    #: which is what lets one spell carry four different targets and bind two of
    #: them.  Only on a card's own `targets`, and only on a card whose whole
    #: effect tree is one top-level ``choose_mode`` -- `loader.targets._compile_targets`
    #: refuses it anywhere else, because nowhere else is there a moment between
    #: choosing the mode and declaring the target.
    mode: int | None = None


class TriggerModel(BaseModel):
    """When a triggered ability fires."""

    model_config = Strict

    event: str
    controller: Literal["you", "opponent", "any"] = "you"
    source: Literal["self"] | None = None
    filter: dict[str, Any] | None = None
    condition: dict[str, Any] | None = None
    #: ``false`` makes ``condition`` a **"while"** clause rather than an
    #: intervening "if": checked as the event happens and not again on
    #: resolution (603.4 names "if" only) -- "Whenever this creature attacks
    #: while you don't control another Dinosaur" (Pugnacious Hammerskull).
    recheck: bool = True
    #: For ``becomes_level``: the level it waits for -- "When this Class becomes
    #: level **2**". Required there and refused on every other event.
    level: int | None = None
    #: For ``attacks``: whom the creature is attacking.  ``controller`` says
    #: whose creature is swinging, which is a different question -- "attacks you"
    #: needs this one. ``most_life`` is dethrone's "attacks the player with the
    #: most life or tied for most life", and ``monarch`` is "attacks the
    #: monarch" (The Spear of Bashenga); both are legal on ``attacks`` only.
    #: ``enchanted_player`` is the seat this Aura is attached to -- "whenever
    #: you attack enchanted player" (Archnemesis) -- attacked as a player.
    #: ``enchanted_player_or_planeswalker`` is the same seat attacked as a
    #: player or through a planeswalker they control -- "when you attack
    #: enchanted opponent or a planeswalker they control" (Tenuous Truce) --
    #: legal on the two attack events only.
    defending: (
        Literal[
            "you",
            "opponent",
            "any",
            "most_life",
            "monarch",
            "enchanted_player",
            "enchanted_player_or_planeswalker",
        ]
        | None
    ) = None
    #: "…if it wasn't put onto the battlefield with this ability."  Names the
    #: ``cause`` this trigger refuses to fire on, which is how an ability that
    #: puts permanents onto the battlefield avoids triggering on its own output.
    not_cause: str | None = None
    #: "When a spell or ability **an opponent controls** causes you to discard
    #: this card" -- Orvar, the All-Form. Who controlled the spell or ability
    #: that caused the discard, relative to this ability's controller. `discard`
    #: only, and it is not `controller`: on a discard trigger that names the
    #: player who *discarded*, so it would read "an opponent discarded a card".
    cause_controller: str | None = None
    #: For ``counter_placed``: which kind of counter this cares about.  Without
    #: it "whenever a +1/+1 counter is put on this creature" also fires on
    #: charge, slumber and -1/-1 counters, all of which the shipped pool places.
    counter: str | None = None
    #: For ``counter_placed``: "whenever **you** put one or more +1/+1 counters
    #: on this creature" (Exemplar of Light). Who put the counters (122.6a) --
    #: the controller of the placing spell or ability, or the permanent's own
    #: controller for a cost or a Saga tick -- must be this ability's
    #: controller. ``controller`` cannot say it: on ``counter_placed`` it reads
    #: the recipient's controller, so an opponent's counter on your creature
    #: passes it. Mirrors ``put_by`` on the ``replace_counters`` static.
    put_by: Literal["you"] | None = None
    #: For ``counter_removed``: "whenever **you** remove a time counter from
    #: this card" (Watcher of Hours). The player who removed the counters --
    #: the controller of the removing effect, the payer of a cost, the
    #: suspending player for suspend's upkeep tick -- must be this ability's
    #: controller.
    removed_by: Literal["you"] | None = None
    #: For ``ability_activated``: "…if it isn't a mana ability".  ``false``
    #: excludes mana abilities, ``true`` keeps only them, omitted is both.
    #: Both activation paths tag the event, so the two stop being
    #: indistinguishable to a listener; without this clause Harsh Mentor is a
    #: Manabarbs that pings every land tap.
    mana_ability: bool | None = None
    #: For ``ability_activated`` with ``mana_ability: false``: "…if one or more
    #: permanents were sacrificed to activate it" (Ashnod the Uncaring).
    #: ``true`` keeps activations whose own cost sacrificed a permanent,
    #: ``false`` those whose cost sacrificed none. Permanents sacrificed by mana
    #: abilities that paid the cost never count.
    sacrificed_to_activate: bool | None = None
    #: For ``ability_activated`` with ``mana_ability: false``: "…if life was
    #: paid to activate it" (Verrak, Warped Sengir). ``true`` keeps activations
    #: whose own cost took life -- ``pay_life`` or a Phyrexian pip paid with
    #: life -- ``false`` those whose cost took none. The amount is the
    #: trigger's ``{"binding": "life_paid"}``.
    life_paid_to_activate: bool | None = None
    #: For ``becomes_target``: "becomes the target of **a spell**" (Goldspan
    #: Dragon).  ``"spell"`` fires on spells only, ``"ability"`` on abilities
    #: only (activated and triggered alike), ``"activated_ability"`` on
    #: activated abilities only ("the target of an activated ability" --
    #: Professor Hojo), omitted on all three -- and omitted is ward's printed
    #: "a spell or ability", so leaving it off is a real reading rather than a
    #: default.
    #: Without it the only writable trigger is the wide one, and a Dragon that
    #: mints a Treasure off an opponent's tapper or your own equip is a
    #: strictly larger card.
    targeted_by: Literal["spell", "ability", "activated_ability"] | None = None
    #: For ``becomes_tapped``: "…becomes tapped, **if it isn't being declared
    #: as an attacker**" (Verity Circle, Rhoda, Geist Avenger). ``false`` drops
    #: the tap rule 508.1f makes part of declaring an attacker, ``true`` keeps
    #: only that tap, omitted is every tap.
    attack_declaration: bool | None = None
    #: For ``draw``: "whenever you draw your **second** card each turn".  The
    #: ordinal that draw must have had for its player this turn.  For
    #: ``spell_cast``: "whenever an opponent casts their second spell each
    #: turn", counted over the spells matching ``filter`` when there is one
    #: ("their first **noncreature** spell").  For ``attacks``: "whenever this
    #: creature attacks **for the first time each turn**", the creature's own
    #: count of attacks this turn.  For ``you_gain_life`` and ``life_lost``:
    #: "whenever you gain (lose) life **for the first time** each turn", the
    #: losing or gaining player's count of separate gains or losses this turn.
    #: For ``counter_placed`` with ``counter``:
    #: "when the **tenth** +1/+1 counter is put on Shang-Chi", the placement
    #: that carries the count of that kind across N.  Matched where
    #: the ability queues and never re-asked, unlike a ``condition`` on the same
    #: tally, which rule 603.4 re-evaluates after the tally has moved on.
    #: For ``put_into_graveyard`` (always ``batched``): "one or more land
    #: cards are put into your graveyard **for the first time each turn**",
    #: the Nth simultaneous group this turn the trigger's filter, controller
    #: and ``from_zones`` name, counted from the turn ledger.
    nth: int | None = None
    #: "This ability triggers only once each turn." A per-permanent cap on how
    #: many times this ability may queue in one turn.
    max_per_turn: int | None = None
    #: "Whenever **one or more** cards leave your graveyard…" -- Spirit Mascot.
    #: The event fires once per card, because that is how cards move; this says
    #: the *ability* fires once per simultaneous group. Without it, Rise of the
    #: Dark Realms emptying a five-card graveyard would put five +1/+1 counters
    #: on the Mascot instead of one.
    #:
    #: Deliberately not `max_per_turn: 1`, which the codebase already documents
    #: as the stand-in for this shape and which is a *different card*: a printed
    #: "one or more" fires again later the same turn for a second, separate
    #: departure, and a per-turn cap does not.
    batched: bool = False
    #: "…deal combat damage to a player **or battle**" -- Zurgo and Ojutai.
    #: Widens `creatures_deal_combat_damage` to 506.2's battle half, and means
    #: nothing anywhere else: the loader refuses it on any other event.
    #:
    #: Off by default because it *is* a widening. The printed sentence on every
    #: other card using this event is "to one or more players", and a swing that
    #: connected only with a battle must not fire those.
    or_battle: bool = False
    #: "…deal combat damage to **a player**" / "…to **an opponent**" -- Parapet
    #: Thrasher. Fires `creatures_deal_combat_damage` once per damaged seat, with
    #: "that player" as ``{"binding": "defender"}`` and ``defending`` naming
    #: whom it may be. The loader refuses it on any other event and beside
    #: ``or_battle``.
    per_player: bool = False
    #: "Whenever **a Dinosaur you control** is dealt damage, it deals **that
    #: much** damage…" -- Wrathful Raptors. With ``batched`` on ``dealt_damage``,
    #: one firing per damaged permanent per damage event rather than one for
    #: the whole event: a Dinosaur blocked by two creatures triggers once for
    #: the sum, and a sweeper hitting three Dinosaurs triggers three times,
    #: each with its own ``subject`` and ``amount``. The loader refuses it
    #: anywhere else.
    per_subject: bool = False
    #: For ``leaves_battlefield``: the zones the permanent must have gone *to*.
    #: "When this creature **dies or is put into exile**" -- Kaya the
    #: Inexorable's ghostform -- is ``["graveyard", "exile"]``, and a bounce or
    #: a tuck must not fire it. Refused on every other event.
    to_zones: list[str] | None = None
    #: For ``spell_cast`` and ``land_played``: the zones the card must have been
    #: played *from*. "Whenever you play a card **from exile**" -- Klaw, Master
    #: of Sound -- is ``["exile"]`` on each of the two events. For
    #: ``put_into_graveyard``: the zones the card must have come *from* --
    #: "from anywhere other than the battlefield" (Disa the Restless) lists
    #: every other zone. Refused on every other event.
    from_zones: list[str] | None = None
    #: For ``state``: the condition a state trigger (603.8) watches -- "When
    #: there are four or more page counters on this artifact" (Mazemind Tome).
    #: Any condition; it fires when the condition holds and not again while
    #: the ability is waiting or on the stack. Required on ``state`` and
    #: refused on every other event.
    state: dict[str, Any] | None = None


class AbilityModel(BaseModel):
    """An activated, triggered or static ability.

    Static abilities flatten their parameters onto the ability object
    (``effect``, ``affects``, ``power``, ...) rather than nesting them, which is
    what makes the card files readable.
    """

    model_config = Strict

    kind: Literal[
        "activated", "triggered", "static", "chapter", "reflexive", "level", "to_solve"
    ]
    #: The name a `reflexive_trigger` op calls this ability by -- "when you do"
    #: has to point at *which* do. Required on ``kind: "reflexive"`` and refused
    #: on every other kind, and the loader checks the two halves name each
    #: other, so a reflexive ability nothing fires is a load error rather than a
    #: line of the card that never happens.
    id: str | None = None
    text: str = ""
    #: **A Saga's chapter number** -- the "II" in "II — Create two 2/2 red Human
    #: Knight creature tokens with trample and haste". Required on
    #: ``kind: "chapter"`` and refused on every other kind.
    #:
    #: The ability writes no ``trigger`` of its own: the loader builds one, for
    #: the reason it supplies ``source: "self"`` on ``self_enters``. The printed
    #: line contains no word saying *when*, so there is nothing for a card author
    #: to write and every Saga in print would have to write the same thing.
    chapter: int | None = None
    #: **A Class's level** (716). Two readings of one number, both "the level
    #: band this printed line belongs to":
    #:
    #: - on ``kind: "level"`` it is required, and it is the level the line
    #:   *gains* -- "{W}: Level 2" is ``{"kind": "level", "level": 2, "cost":
    #:   {"mana": "{W}"}}``. Nothing else goes on such a line: the loader supplies
    #:   the sorcery-speed timing, the "only if level N-1" restriction and the
    #:   effect, because 716.2a says all three and the printed line says none.
    #: - on any other kind it is the level the ability is printed **under**, and
    #:   the ability exists only while the Class is at that level or higher
    #:   (716.2b). Omitted for a level-1 ability, which is always there.
    level: int | None = None
    #: **A Case** (719). ``true`` on an ability printed after "Solved —": it
    #: exists only while the Case is solved (719.3c). A ``kind: "to_solve"``
    #: line is the "To solve — [condition]" line itself, and carries only its
    #: ``text`` and the ``condition``: the loader compiles it into 719.3b's
    #: "At the beginning of your end step, if this Case is not solved and
    #: [condition], it becomes solved."
    solved: bool = False

    # activated
    cost: CostModel | None = None
    is_mana_ability: bool = False
    #: "**Equip** {2}" -- 702.6a. Marks this activated ability as the equip
    #: ability it prints, so a static can name equip abilities as a *class*:
    #: Strong Back's "equip abilities you activate that target enchanted
    #: creature cost {3} less", Leonin Shikari's "you may activate equip
    #: abilities any time you could cast an instant".
    #:
    #: Declared rather than inferred. An equip ability compiles to an ordinary
    #: activated ability whose effect is `attach`, which is exactly what Vault
    #: 101 and every reconfigure card also compile to -- so guessing from the
    #: shape would sweep in abilities that are not equip and print no such
    #: word. The loader checks the declaration against the shape instead, so
    #: the word cannot be written without the mechanic behind it.
    is_equip: bool = False
    #: "**Boast** — {4}{R}: …" -- 702.142a. Marks this activated ability as a
    #: boast ability, so a static can name boast abilities as a class:
    #: Dragonkin Berserker's "boast abilities you activate cost {1} less to
    #: activate for each Dragon you control".
    #:
    #: Declared, for `is_equip`'s reason: a boast ability compiles to an
    #: activated ability with `once_each_turn` and an attacked-this-turn
    #: `condition`, a shape other abilities print without the word. The
    #: loader holds the declaration to that shape.
    is_boast: bool = False
    #: "Spend this mana only to cast a creature spell."  A card type, lowercased.
    #: A *list* is the "and/or" form -- "Spend this mana only to cast Vampire,
    #: Cleric, and/or Demon spells" -- and its entries may be subtypes as well as
    #: types, matched as an any-of.
    #:
    #: An entry may itself be a **list**, and then every name in it must match at
    #: once: "a creature spell **of the chosen type**" is
    #: ``[["creature", {"chosen_type_of": "self"}]]``, because either half alone
    #: is a different card -- ``"creature"`` casts any creature ever printed.
    #: ``{"chosen_type_of": "self"}`` is the one entry that is not a literal
    #: name; it reads the type this permanent chose as it entered.
    #:
    #: An **object** with ``cast`` and/or ``activate`` keys says which of the two
    #: the mana is allowed to pay for -- Secluded Courtyard's "…or activate an
    #: ability of a creature source of the chosen type". A bare string or list is
    #: the ``cast`` half alone, which is what every other printing says.
    #:
    #: An entry may also be a **predicate** rather than a name --
    #: ``{"mana_value": {"op": ">=", "value": 4}}`` or
    #: ``{"x_in_mana_cost": true}``, the selector language's own spellings.
    #: Helga, Skittish Seer's "…only to cast creature spells with mana value 4 or
    #: greater or creature spells with {X} in their mana costs" is two groups,
    #: each a type name and a predicate, and neither clause has a name of its
    #: own. See `engine.mana._restriction_predicate`.
    #:
    #: Either half of the object may be the word ``"any"`` instead of a list of
    #: groups -- "Spend this mana only to activate abilities" (Cryptic Trilobite,
    #: Omen Hawker), which names no type at all. The loader refuses it on both
    #: halves at once and refuses it bare, where it would read as the ``cast``
    #: half and quietly make ordinary mana.
    #:
    #: A third key, ``"other"``, takes only ``"any"``: a restriction worded as a
    #: prohibition ("can't be spent to cast a nonartifact spell", the Vibranium
    #: token) still pays a ward price, a tax or a special action. Omitted, as on
    #: every "spend this mana only to …" card, those payments are refused.
    #:
    #: A fourth key, ``"generic"``, takes only ``false``: "This mana can't be
    #: spent to pay generic mana costs" (Jegantha, the Wellspring). Alone it
    #: leaves every payment permitted and narrows only which pips the mana pays.
    mana_restriction: (
        str
        | list[str | dict[str, Any] | list[str | dict[str, Any]]]
        | dict[str, bool | str | list[str | dict[str, Any] | list[str | dict[str, Any]]]]
        | None
    ) = None
    #: "…**and that spell can't be countered**" -- Cavern of Souls, Delighted
    #: Halfling. A rider on the mana this ability makes, not on this card: the
    #: spell it was spent on becomes uncounterable. Only meaningful beside
    #: ``is_mana_ability``, and the loader refuses it anywhere else.
    mana_uncounterable: bool = False
    #: "If that mana is spent on a creature spell, **it gains haste until end of
    #: turn**" -- Arena of Glory. A rider on the mana this ability makes, in
    #: ``mana_uncounterable``'s slot and with the harder lifetime: the keyword is
    #: handed to the *permanent* the spell becomes, as it enters.
    #:
    #: ``{"keywords": ["haste"], "spell_types": ["Creature"]}``. ``spell_types``
    #: is the printed "creature spell" half and narrows **who is given the
    #: keyword**, which is what separates it from ``mana_restriction``: that one
    #: narrows what the mana may be spent on at all, and Arena's mana pays for
    #: anything. Omitted, every spell paid for with this mana is granted the
    #: keywords. The duration is always until end of turn, the only one printed.
    #:
    #: Only meaningful beside ``is_mana_ability``, and the loader refuses it
    #: anywhere else.
    mana_grant: dict[str, Any] | None = None
    #: "…**When you spend this mana to cast your commander**, scry X" -- Study
    #: Hall, Gilanra, Scaled Nurturer. A triggered ability riding the mana this
    #: ability makes: ``{"spell": <trigger filter>, "effects": [...],
    #: "targets": [...]}``. ``spell`` is the printed spell filter, read with a
    #: `spell_cast` trigger's filter semantics; omitted, any spell. ``targets``
    #: is optional and declared as the trigger goes on the stack. In bindings,
    #: ``subject`` is the spell the mana paid for.
    #:
    #: Only meaningful beside ``is_mana_ability``, and the loader refuses it
    #: anywhere else.
    mana_spent_trigger: dict[str, Any] | None = None
    sorcery_speed_only: bool = False
    #: This activated ability *is* the cycling ability, so paying for it emits
    #: the `cycle` event a "When you cycle this card" trigger listens for.
    #: Declared rather than inferred: "Discard this card: draw" is a shape other
    #: cards print without being cycling, and a trigger firing on those would be
    #: a different card.
    is_cycling: bool = False
    #: **Forecast**: "Activate only during your upkeep, and only once each turn."
    #: Two restrictions and they only make sense together -- an ability offered
    #: from *hand* that does not remove its source is an infinite engine, and
    #: what makes forecast safe is that it may be activated once. So
    #: ``once_each_turn`` is the third satisfier of the outside-the-battlefield
    #: guard, beside cycling's self-discard and unearth's self-move.
    #:
    #: ``activate_steps`` restricts *when*; "your" is the ordinary
    #: ``condition: {"is_your_turn": true}`` and is not folded in here, because
    #: they are separable and one card prints only the timing half.
    activate_steps: list[
        Literal["upkeep", "draw_step", "precombat_main", "end_step"]
    ] = Field(default_factory=list)
    once_each_turn: bool = False
    #: **Exhaust** (702.177): "Exhaust — [Cost]: [Effect]. (Activate each
    #: exhaust ability only once.)" Once for as long as the *object* exists,
    #: not once a turn: a permanent that leaves and comes back is a new object
    #: (400.7) and may activate it again. Activated, non-mana abilities only.
    exhaust: bool = False
    #: A station symbol (721): "12+ | {U}, {T}: Add {U} for each artifact you
    #: control" -- ``{"counter": "charge", "at_least": 12}``. The permanent
    #: **has** this ability only while it has that many counters; below it the
    #: ability does not exist, so it is not offered, not a mana source and not
    #: listed. Not ``condition``, which refuses an activation of an ability the
    #: permanent still has. Activated abilities only, printed after every
    #: ungated ability and in rising order.
    threshold: dict[str, Any] | None = None

    # triggered
    trigger: TriggerModel | None = None
    active_zones: list[
        Literal["battlefield", "command", "graveyard", "hand", "exile", "stack"]
    ] = Field(
        default_factory=lambda: ["battlefield"]
    )

    # activated + triggered
    targets: list[TargetModel] = Field(default_factory=list)
    effects: list[dict[str, Any]] = Field(default_factory=list)

    # static
    effect: str | None = None
    affects: dict[str, Any] | None = None
    #: "Creature spells with flying you cast cost {1} less." Filters a *card
    #: being cast* by its printed face, which is a different question from
    #: `affects` (which picks out permanents on the battlefield).
    #:
    #: Also `cast_from_graveyard`'s "an **artifact** spell from your graveyard"
    #: and `free_cast_permission`'s "**Dragon** spells" -- three statics that
    #: name a card nobody can point at yet, and so may read only its printed
    #: face. Required on all three: an absent filter reads as "every spell",
    #: which on the last of them is Omniscience.
    #: Optional on `play_lands_from_graveyard`, where it is the land a card
    #: does not name yet either: "You may play **Desert** lands from your
    #: graveyard" (Hazezon, Shaper of Sand); absent, every land.
    #: Read by `spell_cost_increase` too -- "Spells your opponents cast … cost
    #: an additional 3 life" (Terror of the Peaks) asks the identical question
    #: of the identical card, and answers it from the same key.
    affects_spells: dict[str, Any] | None = None
    #: `ability_cost_reduction`: which **activated abilities** the discount
    #: reaches, as a class. ``{"equip": true}`` is Strong Back's "equip
    #: abilities"; the key is read against `Ability.is_equip`, which is why that
    #: marker exists -- an equip ability is otherwise indistinguishable from any
    #: other that attaches something.
    affects_abilities: dict[str, Any] | None = None
    #: `ability_cost_reduction`: whose activation is discounted -- "abilities
    #: **you** activate". The *activating player*, not the permanent's
    #: controller: an opponent equipping your Equipment is their activation.
    #:
    #: On an **activated ability**: who may activate it -- ``"opponent"`` is
    #: "Only your opponents may activate this ability" (Oft-Nabbed Goat),
    #: ``"any"`` is "Any player may activate this ability" (`Ability.activated_by`).
    activated_by: str | None = None
    #: `ability_cost_reduction`: what the activation must be **aimed at** --
    #: "equip abilities you activate **that target enchanted creature**".
    #: Matched against the refs the activation chose, as an ordinary static
    #: filter resolved against this permanent, so ``{"attached": true}`` is the
    #: creature this Aura enchants.
    #:
    #: `ability_cost_increase` reads `affects_abilities`, `activated_by` and
    #: `targeting` exactly as the reduction does -- "abilities **your
    #: opponents** activate **that target a Merfolk you control**" (Kopala) --
    #: and alone takes the class ``{"non_mana": true}``, every activated
    #: ability but a mana ability, with no `targeting` clause (Tithe Taker).
    #:
    #: `spell_cost_increase` takes the same clause pointing the other way --
    #: Terror of the Peaks' "spells your opponents cast **that target this
    #: creature**", which is ``{"self_only": true}``. The one difference is how
    #: it is read when no target exists yet: a reduction applies generously
    #: there and a tax is left out, both of them being generous to the caster.
    targeting: dict[str, Any] | None = None
    #: `ability_cost_reduction`: "**The first** activated ability you activate
    #: **during your turn** that targets a creature you control costs {2} less"
    #: (Professor Hojo). The discount reaches only the activator's first
    #: activation this turn, on their own turn, that matches `affects_abilities`
    #: and `targeting` -- counted over every such activation this turn, before
    #: this permanent arrived included, because "the first" is a fact about the
    #: activation and not about the static. Requires `targeting`, read on the
    #: snapshots in `TurnLedger.targeted_activations`.
    #:
    #: `replace_token_creation` with `copy_instead`: "**the first time** you
    #: would create one or more tokens **during each of your turns**" (Esix,
    #: Fractal Bloom). The copy is offered only on the turn's first creation
    #: event under you, on your own turn, counted by
    #: `TurnLedger.token_creations` -- so that event spends it whether or not
    #: the copy is taken, and one before this permanent arrived spends it too.
    first_during_your_turn: bool = False
    #: `ability_cost_reduction`: "**The first** activated ability **of an
    #: artifact** you activate **each turn** costs {2} less to activate"
    #: (Tezzeret, Betrayer of Flesh). The discount reaches only the
    #: activator's first activation, on any turn, of an ability whose source
    #: permanent matches `affects` -- mana abilities included (605.1a) --
    #: counted on the source snapshots in `TurnLedger.ability_sources`.
    #: Requires `affects_abilities: {"any": true}` and `affects`.
    first_each_turn: bool = False
    #: `ability_cost_reduction`: "activated abilities **of cards in your
    #: graveyard**" (Convergence of Dominion). The discount reaches an ability
    #: only while its source is a card in the graveyard of this static's
    #: controller -- unearth, scavenge, an encore -- and never one on the
    #: battlefield. Refuses `affects`, `first_each_turn` and
    #: `first_during_your_turn`, which describe permanents.
    from_graveyard: bool = False
    #: `ability_cost_reduction`: "This effect can't reduce the mana in that
    #: ability's activation cost to less than **one** mana" -- the fewest mana
    #: symbols this static's discount may leave in the cost, coloured pips
    #: included. Applied after every unfloored discount, so it bounds this
    #: static alone. ``1`` on Convergence of Dominion.
    mana_floor: int | None = None
    #: Whose seat a player-wide static reaches, relative to its controller.
    #: ``{"chosen_player_of": "self"}`` -- the seat its source remembered with
    #: `choose_player`'s ``remember`` -- is admitted on `replace_damage` alone
    #: (Sawhorn Nemesis); the loader refuses it on every other effect, whose
    #: readers take only the words.
    affects_player: Literal["you", "opponent", "any"] | dict[str, Any] | None = None
    #: ``cast_from_graveyard``: this permission is **flashback** -- Lier's "each
    #: instant and sorcery card in your graveyard has flashback. The flashback
    #: cost is equal to that card's mana cost."
    #:
    #: It carries no behaviour of its own, and that is the point. A spell cast
    #: out of a graveyard already exiles as it resolves (`graveyard_cast_exiles`
    #: defaults True, and escape is the only thing that turns it off), so the
    #: exile half of flashback was already there. What this says is that the
    #: permission needs **no `max_per_turn`**: the exile is the rate limit, card
    #: by card, so a graveyard that runs out is the whole of the cap. Without it
    #: the loader refuses an uncapped permission, correctly -- one that neither
    #: meters nor exiles recasts the same card every turn for ever.
    grants_flashback: bool = False
    #: ``cast_from_graveyard``: this permission is **escape** -- Underworld
    #: Breach's "each nonland card in your graveyard has escape. The escape cost
    #: is equal to the card's mana cost plus exile three other cards from your
    #: graveyard". ``{"exile_from_graveyard": 3}``, with ``"mana": "{3}{B}"``
    #: when the grant prints its own mana (The Grim Captain's Locker) rather
    #: than the card's mana cost.
    #:
    #: The cards it covers are castable from the graveyard **only** at that
    #: price, never at the printed one; the spell escaped (702.138c) and goes
    #: back to the graveyard afterwards. The exile is the rate limit, so the
    #: permission needs no `max_per_turn`.
    escape: dict[str, Any] | None = None
    #: ``cast_from_graveyard``: this permission is **retrace** -- Deeproot
    #: Historian's "Merfolk and Druid cards in your graveyard have retrace".
    #:
    #: The cards it covers are castable from the graveyard **only** by paying
    #: their printed costs and discarding a land card (702.81a), never at the
    #: printed price alone; the spell goes where it normally would afterwards.
    #: The discard is the rate limit, so the permission needs no `max_per_turn`.
    grants_retrace: bool = False
    #: ``cast_from_graveyard`` or ``play_lands_from_graveyard``: the permission
    #: is metered **once per permanent type** each turn -- Muldrotha, the
    #: Gravetide's "you may play a land and cast a permanent spell of each
    #: permanent type from your graveyard". Each type is its own use, counted
    #: per granting permanent; the land play is the land type's use, and a
    #: card with several types spends exactly one, the one its cast line names
    #: (`Action.graveyard_type`). Refused beside `static_max_per_turn` (the
    #: cap is one per type) and beside the self-braking riders.
    per_permanent_type: bool = False
    #: ``double_triggers``: which EVENT counts as the cause. Veyran's "if **you
    #: casting or copying an instant or sorcery spell** causes a triggered
    #: ability ... to trigger" -- a clause about what happened, not about whose
    #: ability answered it.
    #:
    #: Separate from `affects`, which is the other axis the same effect scopes
    #: on: Harmonic Prodigy filters the *permanent whose ability fired* ("a
    #: Shaman or another Wizard you control") and does not care what caused it.
    #: A card writes whichever of the two it prints; omitting these three means
    #: "any cause".
    cause_events: list[str] | None = None
    #: ``double_triggers``: whose cause it must be, read against the static's own
    #: controller. Veyran's "**you** casting or copying".
    cause_controller: Literal["you", "opponent", "any"] | None = None
    #: ``double_triggers``: what the cause must have been, as a card filter on
    #: the event's subject. Veyran's "an **instant or sorcery** spell".
    cause_filter: dict[str, Any] | None = None
    #: ``double_triggers``: the cause is "**a creature you control dealing
    #: combat damage to a player**" (Felix Five-Boots), whichever event the
    #: triggered ability listens to. Not a list of `cause_events`, because the
    #: same blow reaches four event shapes and each needs its own question
    #: asked of it: the batch only when it hit a seat, the per-source event only
    #: when that creature hit a seat, `DAMAGE_DEALT` only when it was combat
    #: damage to a player. `cause_controller` reads the dealing creature's
    #: controller. Refused beside `cause_events` and `cause_filter`.
    cause_combat_damage_to_player: bool = False
    #: "**Once during each of your turns**, you may cast an artifact spell from
    #: your graveyard." Edgar, Master Machinist. How many times a
    #: `cast_from_graveyard` permission may be used per turn, counted per
    #: granting permanent -- two Edgars are two casts, the way two Welcoming
    #: Vampires each draw.
    #:
    #: Required on that static, because a permission with no rate limit is an
    #: unbounded engine rather than the printed line. Named for the trigger
    #: field it mirrors and meaning the same thing one ability kind over.
    static_max_per_turn: int | None = None
    #: "…that artifact **enters tapped**." A rider on the permission, applied to
    #: the permanent that was cast under it rather than to the permanent
    #: granting it -- `self_enters_tapped` is a card's own replacement and is
    #: the wrong permanent entirely here.
    enters_tapped: bool = False
    #: "…cards in your graveyard that were **put there from anywhere other than
    #: the battlefield this turn**." Banon, the Returners' Leader. A list of
    #: zone names the card must have arrived from, this turn; prefix one with
    #: `!` for the complement, which is what Banon prints -- listing the four
    #: zones a card could otherwise have come from would silently miss a fifth.
    #:
    #: Beside `affects_spells` rather than inside it, because when a card
    #: reached a graveyard and from where are facts about *this copy* and not
    #: about the card, and `affects_spells` may only read the printed face.
    arrived_this_turn_from: list[str] | None = None
    #: "…from among cards in your graveyard **you've surveilled this turn**."
    #: Eye of Duskmantle, on a `cast_from_graveyard` or
    #: `play_lands_from_graveyard` static. `arrived_this_turn_from`'s sibling
    #: and beside `affects_spells` for its reason: what put a card into a
    #: graveyard is a fact about this copy, read off
    #: `GameObject.surveilled_this_turn`.
    surveilled_this_turn: bool = False
    #: "…from among cards in your graveyard that were **milled this turn**."
    #: Raul, Trouble Shooter. The selector key of the same name on a
    #: `cast_from_graveyard` or `play_lands_from_graveyard` static: a list of
    #: `objects.GRAVEYARD_ARRIVAL_WAYS`, any one enough, asked of the object.
    graveyard_arrival_this_turn: list[str] | None = None
    #: ``cant_cast_spells_from_zones``: the zones the named players can't cast
    #: spells **from** -- or, as ``except_zones``, the ones they still can.
    #: Drannith Magistrate's "from anywhere other than their hands" is
    #: ``except_zones: ["hand"]``. Exactly one of the two, spelled as the
    #: one-shot op of the same name spells them; the loader resolves either to
    #: the positive list the reader compares against.
    zones: list[str] | None = None
    except_zones: list[str] | None = None
    #: "…pay life equal to its **mana value** rather than pay its mana cost."
    #: Bolas's Citadel, on a `cast_from_library_top` static. An alternative cost
    #: imposed on somebody else's spell, which `spell_cost_reduction` cannot
    #: express: that one lowers a mana cost by an amount and cannot swap the
    #: payment to a different resource entirely.
    #:
    #: That static needs this or an `affects_spells` filter, because the
    #: permission with neither is every spell in the deck castable off the top
    #: at its printed cost.
    pay_life_instead: bool = False
    #: "If you cast a creature spell this way, **it gains haste until end of
    #: turn**" -- Thundermane Dragon, on a `cast_from_library_top` static. The
    #: keywords the permanent a spell cast through that permission becomes has
    #: until end of turn, staged on the spell the way a `mana_grant`'s are.
    #: Refused on every other static.
    cast_gains_keywords: list[str] = Field(default_factory=list)
    #: ``spells_have_cascade``: "spells you cast from your hand **with mana
    #: value X or less** have cascade, where X is the total amount of life your
    #: opponents have lost this turn" (Abaddon the Despoiler). A static value,
    #: re-read whenever the question is asked, compared with the spell's mana
    #: value (its X included). Refused on every other static.
    max_mana_value: Any = None
    power: Any = None
    toughness: Any = None
    keywords: list[str] = Field(default_factory=list)
    #: The subtypes an ``add_subtype`` static grants. Literal names, with one
    #: exception: ``{"chosen_type_of": "self"}`` -- "this creature is **the
    #: chosen type** in addition to its other types" (Roaming Throne, Arcane
    #: Adaptation, Xenograft).
    #:
    #: The same entry a *filter*'s ``subtypes`` has always taken, now on the
    #: granting side too, and it is `list[str]` no longer for that one word.
    #: Written as a literal it cannot be written at all: the type is named by a
    #: player as the permanent enters, so there is nothing to put here at load
    #: time, and the grant has to be re-read as the game goes on -- a second
    #: ``choose_type`` or a ``change_text`` moves it.
    #:
    #: The mapping is accepted on ``add_subtype`` and refused on every other
    #: static, which is the only effect that resolves it: a mapping quietly
    #: ignored is a printed line that does nothing. Literal names are also the
    #: kept type of ``imprint_characteristics`` ("It's still a Shapeshifter")
    #: and the whole creature-type line of ``set_creature_types`` ("is a
    #: Dragon … It loses all other creature types").
    subtypes: list[str | dict[str, str]] = Field(default_factory=list)
    types: list[str] = Field(default_factory=list)
    amount: Any = None
    #: ``prevent_damage``'s total shield: "Prevent **all** damage that would be
    #: dealt to other attacking Soldiers you control" (Rescue Retriever).
    #:
    #: A separate flag rather than a magic ``amount``, because absorb N and a
    #: total shield are different rules and the difference is not a number.
    #: 702.63a's absorb is per source and per instance, so a large N is still a
    #: finite per-source cap the card never printed -- three 1/1s get through an
    #: absorb 2 and do nothing to a total shield. The loader requires exactly
    #: one of this and ``amount``.
    prevent_all: bool = False
    #: ``add_subtype``'s reach past the battlefield: "…**The same is true for
    #: creature spells you control and creature cards you own that aren't on
    #: the battlefield.**" (Maskwood Nexus, Arcane Adaptation). The grant then
    #: also reaches every spell its source's controller controls and every card
    #: that player owns in another zone that `affects` describes by its printed
    #: face. Refused on any other static.
    off_battlefield: bool = False
    #: Where `replace_graveyard` sends a card instead -- "exile it instead"
    #: (Rest in Peace, Leyline of the Void). A field rather than a hard-coded
    #: exile because the same sentence is printed about a library by the
    #: Kozilek and Ulamog family, and defaulting it silently would make the
    #: two indistinguishable in a card file. `replace_dies` reads it too, for
    #: "instead exile that card" (Kalitas, Traitor of Ghet).
    destination: str | None = None
    #: ``replace_dies``: the token ids the static's **controller** creates as
    #: part of each replaced death, one of each -- Kalitas's "instead exile
    #: that card **and create a 2/2 black Zombie creature token**". Part of the
    #: replacement rather than a trigger, because the creature never dies
    #: (614.6) and a `creature_dies` trigger has nothing to fire on.
    #:
    #: ``replace_token_creation``: the third mode beside `create_instead` and
    #: `token_multiplier` -- "those tokens **plus** an additional 1/1 colorless
    #: Thopter artifact creature token with flying are created instead"
    #: (Stridehangar Automaton). The tokens about to be made are all kept and
    #: one of each id here joins them, once per creation however many of its
    #: tokens `affects_token` matched -- or once per matched token under
    #: `and_create_per_token`. See `primitives._token_creation_plan`.
    and_create: list[str] = Field(default_factory=list)
    #: ``replace_token_creation`` with `and_create`: add each listed id **that
    #: many** times rather than once -- one per matched token in the event, the
    #: count read when the static applies. Chatterfang, Squirrel General's
    #: "those tokens plus **that many** 1/1 green Squirrel creature tokens are
    #: created instead": three Treasures bring three Squirrels. Refused without
    #: `and_create`, which names what is added. See
    #: `primitives._token_creation_plan`.
    and_create_per_token: bool = False
    #: Whether `replace_graveyard` also catches a **token** -- the printed "a
    #: card **or token**" (Rest in Peace). Defaults to catching them, which is
    #: what every printed card in the family says; `false` is how one that
    #: named only cards would opt out.
    affects_token: bool | None = None
    #: Two different clauses sharing one field, because the card files read
    #: better for it and the two can never collide -- an ability is static or
    #: activated, never both.
    #:
    #: On a **static**: the "as long as..." clause. A condition tree over
    #: pipeline *inputs* only -- counters on the source, printed
    #: characteristics, zone contents, whose turn it is. See
    #: ``characteristics._condition_met``.
    #:
    #: On an **activated** ability: "Activate only if you control five or more
    #: Vampires." Checked by ``legality`` before the ability is offered, in the
    #: *full* condition language, because nothing is being computed here that
    #: another condition could depend on.
    condition: dict[str, Any] | None = None
    #: The qualities a ``protection`` static protects from.  Three lists rather
    #: than one so the card file reads like the card: "protection from
    #: planeswalkers and from Wizards" is a type and a subtype, not two nouns.
    #: A ``from_types`` entry may also be ``{"chosen_card_type_of": "self"}``
    #: -- "protection from the chosen card type" (Serra's Emissary), read off
    #: the source's `choose_type` answer when a rule asks. A ``from_colors``
    #: entry may likewise be ``{"chosen_color_of": "self"}`` -- "protection
    #: from the chosen color" (Flickering Ward), read off `choose_color`'s
    #: answer the same way.
    from_types: list[str | dict[str, str]] = Field(default_factory=list)
    from_subtypes: list[str] = Field(default_factory=list)
    from_colors: list[str | dict[str, str]] = Field(default_factory=list)
    #: "This effect doesn't remove this Aura." ``"self"`` on a ``protection``
    #: static an Aura or Equipment grants its host: the protection does not
    #: stop the static's own source from being attached to that host
    #: (`characteristics.protection_from`'s ``attaching``). Every other rule
    #: protection touches -- damage, block, target -- still sees the quality.
    spares: str | None = None
    #: "Protection from each color that's not in your commander's color
    #: identity" -- Commander's Plate. A colour set no printed list can name,
    #: because it is the five colours minus a set read off the *controller's*
    #: commanders, and it moves when the Equipment changes hands. Computed where
    #: protection is read (`characteristics.protection_from`); no commander at
    #: all is protection from all five (903.4).
    from_colors_outside_commander_identity: bool = False
    #: "Protection from colorless" (702.16, 105.2c). A flag rather than a
    #: ``from_colors`` letter because colorless is not a colour; matched against
    #: any source with no colours at all.
    from_colorless: bool = False
    #: "Protection from mana value 3 or less" (702.16, 202.3). A comparison,
    #: ``{"op": "<=", "value": 3}``, against the source's mana value -- the
    #: selector language's spelling, with ``op`` one of ``<=`` and ``>=`` and a
    #: literal integer ``value``.
    from_mana_value: dict[str, Any] | None = None
    #: "Protection from everything" (702.16i) -- `grant_protection`'s flag, on
    #: the lasting static (Vexilus Praetor). Every other quality is refused
    #: beside it: everything already contains them.
    from_everything: bool = False
    #: ``set_colors``: the colours that *replace* the printed ones. The empty
    #: list is colourless and is the whole point of the effect -- "enchanted
    #: permanent is a **colorless** land" -- so it is `None` that means "not
    #: given", never `[]`.
    #:
    #: ``mana_retention``: the mana symbols the player does not lose as steps
    #: and phases end -- ``["R"]`` for Leyline Tyrant, all six (``C`` included)
    #: for Upwelling. Required and non-empty there.
    colors: list[str] | None = None
    #: ``grant_ability``: which of the granting card's `grantable_abilities` the
    #: permanents this affects get, by index.
    ability: int | None = None
    #: ``block_restriction``: which would-be blockers are refused. A static
    #: filter over the *blocker*, so "can't be blocked by Humans" is
    #: ``{"subtypes": ["Human"]}``. On ``lure``, which would-be blockers
    #: owe the block instead: Marble Priest's ``{"subtypes": ["Wall"]}``.
    blockers: dict[str, Any] | None = None
    #: ``block_restriction``: Tromokratis' "can't be blocked unless all
    #: creatures defending player controls block it". Judged on the whole
    #: declaration rather than per pair, so it cannot be a ``blockers``
    #: filter.
    require_all: bool = False
    #: ``block_restriction``: Challenger Troll's "can't be blocked by more than
    #: one creature" -- the most creatures that may block it. A count, judged
    #: on the declaration, so neither of the two forms above.
    max_blockers: int | None = None
    #: ``block_restriction``: Troll of Khazad-dûm's "can't be blocked except
    #: by three or more creatures" -- the fewest creatures that may block it,
    #: menace's two generalised. Judged on the declaration, as the cap is.
    min_blockers: int | None = None
    #: ``can_block_only``: which attackers the creatures it ``affects`` may
    #: block. A static filter over the *attacker*, read on its derived
    #: characteristics, so Brazen Borrower's "can block only creatures with
    #: flying" is ``{"keywords": ["flying"]}``. Required there, and refused on
    #: every other effect.
    attackers: dict[str, Any] | None = None
    #: ``grant_keyword``: the N of a granted annihilator -- "enchanted creature
    #: ... has trample and **annihilator 2**" (Eldrazi Conscription). Required
    #: when ``keywords`` names ``"annihilator"`` and refused otherwise, because
    #: the word alone would be a keyword that annihilates nothing.
    annihilator: int | None = None
    #: ``attack_tax``: the tax also prices an attack on a planeswalker the
    #: static's controller controls -- "creatures can't attack you **or
    #: planeswalkers you control** unless ..." (Archangel of Tithes, Sphere of
    #: Safety). Off by default, because Propaganda's sentence names only the
    #: player and attacking a planeswalker is not attacking its controller
    #: (506.2).
    or_planeswalkers: bool = False
    #: ``attack_tax``: the X of a ``cost`` of ``{"mana": "{X}"}``, read off
    #: **each attacking creature** as it is declared (508.1g-h) -- Nils,
    #: Discipline Enforcer's "unless its controller pays {X}, where X is the
    #: number of counters on that creature" is ``{"counters": "any"}``. One
    #: leaf: ``counters``, a counter kind or ``"any"`` for every kind summed.
    #: Required with an ``{X}`` price and refused beside a fixed one.
    x_per_attacker: dict[str, Any] | None = None
    #: ``cant_attack_you``: the wall stands in front of the static's controller
    #: **only**, not their planeswalkers or battles -- Queen Mother Ramonda's
    #: "creatures with power 2 or less can't attack you". Off by default,
    #: because the effect's first sentence (Combat Calligrapher) says "you or
    #: planeswalkers you control" out loud; a sentence naming only "you" is
    #: 506.2's reading, under which attacking a walker is not attacking you.
    player_only: bool = False
    #: ``attacks_if_able``: whom the creature must attack, relative to the
    #: static's controller -- Galactus, Devourer of Worlds' "attacks **an
    #: opponent with the most life among your opponents** each combat if able"
    #: is ``"opponent_most_life"``. Omitted, the requirement names nobody and
    #: any attack obeys it. With it, only an attack on one of those players
    #: does -- not on a planeswalker or battle they control (506.2) -- and
    #: while none of them can be attacked it compels nothing.
    #:
    #: ``attack_despite_defender``: the only players the creature may attack
    #: despite defender -- Weathered Sentinels' "can attack **players who
    #: attacked you during their last turn**" is ``"attacked_you_last_turn"``.
    #: Not their planeswalkers or battles (506.2). Omitted, it may attack
    #: anything it otherwise could.
    defending: Literal["opponent_most_life", "attacked_you_last_turn"] | None = None
    #: ``control``: the seat that controls what the static ``affects`` --
    #: ``"you"`` for Control Magic's "**You** control enchanted creature",
    #: ``"monarch"`` for Fealty to the Realm's "**The monarch** controls
    #: enchanted creature" (`loader.vocabulary.STATIC_CONTROL_PLAYERS`).
    #: Required there and refused on every other effect.
    controller: str | None = None
    #: ``replace_token_creation``: which token is about to be made. A filter on
    #: a *printed face* and not on `affects`, which picks out permanents on the
    #: battlefield: the token this asks about does not exist yet, has no
    #: controller of its own and no board state to read. Academy Manufactor's is
    #: ``{"subtypes": ["Clue", "Food", "Treasure"]}``, Divine Visitation's is
    #: ``{"types": ["Creature"]}``. Omitted means "any token", which is a shape
    #: printed cards really take.
    affects_token: dict[str, Any] | None = None
    #: ``replace_token_creation``: the token ids created instead. **One of each,
    #: per token that was about to be made** -- so Academy Manufactor's three
    #: ids turn one Treasure into a Clue, a Food and a Treasure, and Divine
    #: Visitation's single id turns N Soldiers into N Angels. The list is why
    #: two very differently worded cards need one field: "instead create one of
    #: each" is a list of three and "that many are created instead" is a list of
    #: one. See `primitives._token_creation_plan`.
    create_instead: list[str] = Field(default_factory=list)
    #: ``replace_token_creation``: what the count of each token about to be made
    #: is multiplied by, the token itself unchanged. Bard, King of Dale's and
    #: Parallel Lives' "twice that many of those tokens are created instead" is
    #: ``2``. The other axis of the same static from `create_instead`, and a
    #: static carries exactly one of the two: the doublers name no token, so no
    #: id could be listed, and listing one would convert every token into it.
    #: Refused below 2 for the reason `loss_multiplier` is.
    token_multiplier: int | None = None
    #: ``replace_token_creation``: the fourth mode -- "you may **instead choose
    #: a creature other than Esix** and create that many tokens that are
    #: copies of that creature" (Esix, Fractal Bloom). A selector over the
    #: battlefield naming what may be chosen, resolved for the static's source
    #: (so `exclude_self` is "other than Esix"). Always optional: the static's
    #: controller is asked just before the creation and may choose nothing.
    #: Chosen, every token the event would make -- after every other
    #: replacement -- becomes a copy of that creature, the count kept. See
    #: `primitives._token_creation_plan`.
    copy_instead: dict[str, Any] | None = None
    #: `replace_counters`: how many counters are put on instead. "Twice that
    #: many" is ``counter_multiplier: 2``; "that many plus one" is
    #: ``counter_addend: 1``. A card uses exactly one, and the addend is why
    #: this is not a counter-flavoured `token_multiplier`: every multiplier in
    #: that family is refused below 2, and "plus one" is not a multiplier.
    #: `replace_damage`: what damage is multiplied by. Inquisitor's Flail and
    #: Furnace of Rath are ``2``, Fiery Emancipation ``3``. Refused below 2 for
    #: `token_multiplier`'s reason: 1 replaces damage with itself and 0 is a
    #: prevention, which is `prevent_damage`'s sentence and a different card.
    damage_multiplier: int | None = None
    #: `replace_damage`: what is added to damage instead. Thor, Asgard's
    #: Avenger's "it deals that much damage **plus 1** instead" is ``1``. The
    #: other axis of the same static, as ``gain_addend`` is of
    #: ``replace_life_gain``: a static uses exactly one of ``damage_multiplier``
    #: and ``damage_addend``, and the addend is refused below 1 because 0
    #: replaces damage with itself.
    damage_addend: int | None = None
    #: `replace_damage` and `prevent_damage`: a filter on the **dealer** --
    #: "if **equipped creature** would deal combat damage", "if **a creature**
    #: would deal damage to you" (Orbs of Warding). Omitted is any source, which
    #: is Furnace of Rath's "if a source would deal damage". On `prevent_damage`
    #: it is read for damage to a player only, so it needs `affects_player` and
    #: no `affects`.
    damage_source: dict[str, Any] | None = None
    #: `replace_damage` and `prevent_damage`: only combat damage. The Flail says
    #: "combat damage" and Furnace of Rath does not, and the difference is a
    #: whole card; Seraph of the Sword's shield is the prevention twin.
    combat_only: bool = False
    #: `prevent_damage` only: only damage that is **not** combat damage --
    #: "prevent all **noncombat** damage that would be dealt to other creatures
    #: you control" (Crystal Barricade). The mirror of `combat_only`; never
    #: beside it, since the two together prevent nothing.
    noncombat_only: bool = False
    counter_multiplier: int | None = None
    counter_addend: int | None = None
    #: `replace_counters`: which kind of counter the replacement is about --
    #: "+1/+1" on High Score and Hardened Scales. Omitted is every kind, which
    #: is Doubling Season's "if one or more counters would be put on". Not the
    #: `counter` on `TriggerModel`, which is a different model and a different
    #: question ("whenever a +1/+1 counter is put on this creature").
    #: Also the kind `enters_with_additional_counters` adds and the kind
    #: `cant_have_counters` forbids, where it is required, and on a
    #: `prevent_damage` total shield the kind it puts "that many" of for the
    #: damage it prevents (Panther Habit; ``+1/+1`` only).
    counter: str | None = None
    #: On a `prevent_damage` total shield: the counters it **removes** from the
    #: damaged permanent as part of the same prevention, a fixed number however
    #: much damage it prevents -- Unbreathing Horde's "prevent that damage and
    #: remove a +1/+1 counter from it" is ``{"counter": "+1/+1", "amount": 1}``
    #: (``amount`` defaults to one, ``+1/+1`` only). The removing mirror of
    #: ``counter``, which puts "that many"; the two are exclusive.
    remove_counters: dict[str, Any] | None = None
    #: `replace_counters`: only counters an **effect** puts on. Doubling
    #: Season's "if **an effect** would put one or more counters…" -- and a
    #: cost is not an effect (118.1, 602.2b), so a planeswalker's +1 loyalty
    #: ability still puts exactly one loyalty counter on as its cost. Omitted,
    #: the replacement reaches costs too, which is what "if one or more
    #: counters **would be put**" says (Hardened Scales, High Score) and what
    #: "if **you** would put" says (Vorinclex, Innkeeper's Talent).
    effects_only: bool = False
    #: `replace_counters`: keyed on **who puts** the counters rather than on
    #: what they land on -- Innkeeper's Talent's and Vorinclex's "if **you**
    #: would put one or more counters on a permanent or player". ``"you"`` is
    #: the only value. With it, ``affects`` may be omitted (any permanent,
    #: whoever controls it) and ``affects_player`` reaches players (poison).
    put_by: Literal["you"] | None = None
    #: ``replace_life_loss``: what a life loss is multiplied by. Bloodletter of
    #: Aclazotz's "they lose **twice** that much life instead" is ``2``.
    #:
    #: A multiplier rather than a flat amount because that is what the printed
    #: line says, and because the replaced event carries an amount the card
    #: never names. Required, and refused below at 0 and 1: a multiplier of 1
    #: replaces a loss with itself, and 0 is "they lose no life" -- a
    #: prevention, which is a different sentence and a much stronger card.
    loss_multiplier: int | None = None
    #: ``replace_life_gain``: what a life gain is multiplied by. Alhammarret's
    #: Archive's "you gain **twice** that much life instead" is ``2``. Required,
    #: and refused below 2 for `loss_multiplier`'s reasons: 1 replaces a gain
    #: with itself, and 0 is "you gain no life" -- `cant_gain_life`, a
    #: different sentence.
    gain_multiplier: int | None = None
    #: ``replace_life_gain``: what is added to a life gain. Angel of Vitality's
    #: "you gain that much life **plus 1** instead" is ``1``. The other axis of
    #: the same static, as ``counter_addend`` is of ``replace_counters``: a card
    #: uses exactly one of ``gain_multiplier`` and ``gain_addend``, and the
    #: addend is refused below 1 because 0 replaces a gain with itself.
    gain_addend: int | None = None
    #: ``replace_life_gain``: the gain becomes a loss of that much life by the
    #: same player. Plague Drone's and Tainted Remedy's "If an opponent would
    #: gain life, that player loses that much life instead" is ``true``. The
    #: third axis of the same static, exclusive with ``gain_multiplier`` and
    #: ``gain_addend``; only ``true`` is accepted.
    lose_instead: bool | None = None
    #: ``replace_draw``: how many cards each replaced draw becomes. Thought
    #: Reflection's and Bard, King of Dale's "draw **two** cards instead" is
    #: ``2``. Required, and refused below 2 for `loss_multiplier`'s reasons: 1
    #: replaces a draw with itself and 0 is "you draw nothing", a different card.
    draw_multiplier: int | None = None
    #: ``replace_draw``: "…except the first one you draw in each of your draw
    #: steps" (Bard, King of Dale; Alhammarret's Archive). The first *card*
    #: drawn while its controller's own draw step is running is left alone;
    #: every other draw, that step's second included, is replaced.
    except_first_in_draw_step: bool = False
    #: ``replace_mill``: how many cards each replaced mill becomes. Bruvac the
    #: Grandiloquent's and Fraying Sanity's "mill **twice** that many cards
    #: instead" is ``2``. Required, and refused below 2 for `draw_multiplier`'s
    #: reasons: 1 replaces a mill with itself and 0 mills nothing.
    #:
    #: Unlike `draw_multiplier` this scales a **count**, not a number of events:
    #: 701.13a makes milling N cards one event, where 121.2 makes drawing N
    #: cards N draws.
    mill_multiplier: int | None = None
    #: ``replace_surveil``: how many more cards each surveil looks at.
    #: Enhanced Surveillance's "you may look at an additional **two** cards
    #: each time you surveil" is ``2``. Required, and refused below 1: 0 adds
    #: nothing. An addend, never a multiplier, and per surveil: the extra cards
    #: are part of the same surveil (701.25a), binned or kept by the same
    #: choice, and two such statics add up.
    surveil_addend: int | None = None
    #: ``replace_surveil``: "you **may** look at" -- the surveiller is asked,
    #: per static and before any card is looked at, whether to take the extra
    #: cards. Without it the addend always applies.
    surveil_optional: bool = False
    #: ``reveal_first_draw``: "you **may** reveal the first card you draw each
    #: turn" -- the revealer is asked as the card is drawn. Without it the
    #: reveal is Primitive Etchings' "reveal", and nobody is asked.
    reveal_optional: bool = False
    #: ``add_mana_on_tap``: what a tapped permanent must be for the static to
    #: add mana -- Crypt Ghast's ``{"subtypes": ["Swamp"]}``. Only
    #: `loader.TAPPED_PERMANENT_KEYS`.
    tapped_permanent: dict[str, Any] | None = None
    #: ``add_mana_on_tap``: the mana added -- Crypt Ghast's ``"{B}"``, or
    #: ``{"chosen_color_of": "self"}`` for Utopia Sprawl's "one mana of the
    #: chosen color", the same spelling the ``add_mana`` op uses, or
    #: ``{"any_color": 1}`` for Regal Behemoth's "one mana of any color",
    #: picked by the tapping player each time.
    add_mana: str | dict[str, Any] | None = None
    #: ``grant_warp``: the price the filtered cards in hand gain -- Tannuk's
    #: ``"{2}{R}"``. Beside `affects_spells` rather than inside it, for
    #: `static_max_per_turn`'s reason: the filter says *which* cards and may
    #: read only their printed face, and this says what the grant costs, which
    #: is a fact about the granting permanent.
    warp_cost: str | None = None
    #: ``grant_evoke``: the evoke cost the filtered spells gain -- Ashling,
    #: the Limitless's ``"{4}"``. Beside `affects_spells` for `warp_cost`'s
    #: reason.
    evoke_cost: str | None = None
    #: ``grant_miracle``: the miracle cost the filtered cards in hand gain --
    #: Molecule Man's ``"{0}"``. Beside `affects_spells` for `warp_cost`'s
    #: reason.
    miracle_cost: str | None = None
    #: ``grant_pay_generic_with``: the currency the filtered spells gain --
    #: Inspiring Statuary's ``"tap_artifacts"`` (improvise). The card-level
    #: field's three values; beside `affects_spells` for `warp_cost`'s reason.
    pay_generic_with: (
        Literal["tap_creatures", "tap_artifacts", "exile_from_graveyard"] | None
    ) = None


class ReplacementModel(BaseModel):
    """One of the whitelisted replacement effects.

    Five of the six modify the permanent that is *already arriving*, which is
    why token creation is not here and could not be: there is no object yet.
    "If you would create a Clue, Food, or Treasure token" is a
    ``replace_token_creation`` static instead -- see `AbilityModel.create_instead`.

    ``self_enters_replaced`` is the sixth and the exception: it replaces the
    **arrival itself**, so the permanent may never enter at all.
    """

    model_config = Strict

    event: Literal[
        "self_enters",
        "self_enters_tapped",
        "self_enters_with_counters",
        "self_enters_prepared",
        #: "You may have this Equipment enter as a copy of any Equipment on the
        #: battlefield" -- Masterwork of Ingenuity, Vesuva, Phyrexian Metamorph.
        #: 614.1b: a copy effect applied *as* the permanent arrives, so it is
        #: never seen as itself.
        "self_enters_as_copy",
        #: "If this artifact would enter, you may discard a land card instead.
        #: If you do, put this artifact onto the battlefield. If you don't, put
        #: it into its owner's graveyard." -- Mox Diamond. 614.1a applied to the
        #: zone change itself: paid, the permanent finishes arriving; declined,
        #: it is sent somewhere else and **never enters**, so no enters trigger
        #: anywhere sees it and it is never on the battlefield to be responded
        #: to. See `instead_cost` and `instead_zone`.
        "self_enters_replaced",
    ]
    modify: dict[str, Any] = Field(default_factory=dict)
    #: `self_enters_as_copy`: the pool of permanents that may be copied --
    #: ``{"zone": "battlefield", "subtypes": ["Equipment"]}`` for Masterwork of
    #: Ingenuity, ``{"zone": "battlefield", "types": ["Land"]}`` for Vesuva.
    #: Required on that event and meaningless on the other four.
    #:
    #: Always offered rather than forced: every printed card in this family says
    #: "**You may** have this enter as a copy", and a copy nobody was asked
    #: about would be a strictly different card.
    copying: dict[str, Any] | None = None
    #: `self_enters_as_copy`: the copy exception (707.9b), written into the
    #: copiable values the permanent enters with -- "…except it has **haste and
    #: dethrone**" (Dack's Duplicate) is ``{"add_keywords": ["haste",
    #: "dethrone"]}``. The keywords are part of the copy, not a layer-6 grant on
    #: top of it, so the copy has them from the moment it arrives and loses
    #: them only when the copy itself ends. The other keys:
    #: ``remove_supertypes`` (`copy_permanent`'s spelling -- Spark Double's
    #: "…and it isn't legendary"), ``name`` ("…except his name is Chameleon,
    #: Master of Disguise") and ``enters_with``, a list of ``{counter, amount,
    #: condition}`` judged against the copy as it enters (Spark Double's "an
    #: additional +1/+1 counter on it if it's a creature"); ``add_subtypes``,
    #: ``colors`` and ``no_mana_cost``, `copy_permanent`'s spellings;
    #: ``set_types``, the card types the copy has *instead of* the copied
    #: ones (Machine God's Effigy's "…except it's an artifact");
    #: ``add_abilities``, positions in the card's ``grantable_abilities`` the
    #: copy has as copiable values (the Effigy's "…and it has "{T}: Add
    #: {U}.""); ``add_supertypes``, `become_copy`'s spelling (Ezri Dax, Newly
    #: Joined's "…she's a legendary Trill in addition to her other types"); and
    #: ``condition``, which makes the whole exception conditional (Vizier of
    #: Many Faces' "except if this creature was embalmed"). The loader holds
    #: the set as ``ENTERS_COPY_EXCEPT_KEYS``.
    except_: dict[str, Any] | None = None
    #: `self_enters_as_copy`: how long the copy lasts. ``permanent`` (the
    #: default) is Phyrexian Metamorph's -- 706.2 gives a copy no duration, so
    #: it lasts as long as the permanent does. ``end_of_turn`` is Cursed
    #: Mirror's "…become a copy of any creature on the battlefield **until end
    #: of turn**": at cleanup the copy and its exception end together and the
    #: permanent is its own printed card again.
    duration: Literal["permanent", "end_of_turn"] = "permanent"
    counter: str | None = None
    #: How many, as a plain integer or a **value expression** -- "enters with a
    #: +1/+1 counter on it for each other Human you control" is
    #: ``{"count": {"zone": "battlefield", "controller": "you",
    #: "subtypes": ["Human"], "exclude_self": true}}``.  Evaluated where the
    #: `condition` below is, with the same source and controller, so it counts
    #: the board the permanent is arriving on.  It has to live here rather than
    #: in an `add_counters` trigger: 614.1c means the permanent is never seen
    #: without the counters, and Éomer, King of Rohan -- who deals damage equal
    #: to his own power from a second enters trigger -- would otherwise have a
    #: payload that depended on which of two simultaneous triggers his
    #: controller happened to order first.
    amount: int | dict[str, Any] = 1
    #: `self_enters_with_counters`: effects run **as** the permanent enters,
    #: before its counters are counted -- Sin, Unending Cataclysm's "As Sin
    #: enters, remove all counters from any number of artifacts, creatures, and
    #: enchantments. Sin enters with X +1/+1 counters on it, where X is twice
    #: the number of counters removed this way." A name an effect here binds
    #: (``as``) is readable by `amount` with ``{"binding": ...}``, which is how
    #: "removed this way" reaches the number the permanent enters with.
    #:
    #: Part of the replacement (614.1c), not a trigger: nobody receives priority
    #: between the effects and the arrival, and the permanent is never seen
    #: without its counters. Run just before the move by
    #: `zones.offer_as_enters_effects`, on every route that can stop to ask; an
    #: arrival that cannot (a token) runs none of them and binds nothing. No
    #: targets: "as this enters" chooses, it does not target.
    #:
    #: Also read by `self_enters_as_copy`, whose ``copying`` is then a pool the
    #: effects bound -- The Mimeoplasm's "you may exile two creature cards from
    #: graveyards. If you do, it enters as a copy of one of those cards" is
    #: ``copying: {"binding": "exiled"}``. The copy is not offered separately
    #: (the effects carry the "you may"), the chosen model is bound as
    #: ``copied``, and ``except_.enters_with`` amounts read both names.
    as_enters: list[dict[str, Any]] | None = None
    #: Applied only when this holds, evaluated as the permanent enters with the
    #: entering object as the source -- so `exclude_self` means "other lands you
    #: control" and counts the board the land is arriving on.  The printed
    #: sentence is "enters tapped **unless** you control a Mountain", so the
    #: card writes the negation: a condition here says when the replacement
    #: *applies*, matching every other `condition` in the DSL.
    condition: dict[str, Any] | None = None
    #: "As this land enters, you may pay 3 life. If you don't, it enters
    #: tapped." (Sink into Stupor // Soporific Springs, and the shock lands.)
    #: A price the controller may pay to *avoid* the replacement, offered as
    #: the permanent enters and taking a whole `Cost` -- `pay_life` for this
    #: cycle, and the same node the rest of the DSL prices things with.
    #:
    #: The question is asked **just before** the move rather than inside it, by
    #: whichever path is putting the permanent onto the battlefield. That is
    #: observationally the same moment: 614 replacements are applied during the
    #: zone change and nobody receives priority in between, so there is no
    #: window in which the permanent exists un-replaced. It is also the only
    #: reachable moment -- `move_object` is not a generator and cannot stop to
    #: ask, and making it one would put a suspend point inside every zone
    #: change in the engine.
    unless_cost: dict[str, Any] | None = None
    #: ``self_enters_replaced``: the price that lets the arrival happen at all
    #: -- Mox Diamond's "you may **discard a land card** instead". A whole
    #: ``Cost``, so the discard selector, the sacrifice and the life payment the
    #: rest of the DSL prices things with are all reachable, and required on the
    #: event: a replaced arrival with no price is a permanent that can never
    #: enter.
    #:
    #: **The opposite polarity to `unless_cost`, and deliberately not that
    #: field.** There, paying *avoids* a modification and the permanent enters
    #: either way; here, paying is what buys the entry, and not paying sends the
    #: card to `instead_zone` instead. The two read alike in a diff and mean
    #: opposite things, so they are two keys and the loader refuses each on the
    #: other's event.
    instead_cost: dict[str, Any] | None = None
    #: ``self_enters_replaced``: where the permanent goes when the price is not
    #: paid -- "put it into its **owner's graveyard**". Its owner's copy of the
    #: zone, which is what every printed card in this family says.
    instead_zone: Literal["graveyard", "exile", "hand", "library"] = "graveyard"


class CastWindowModel(BaseModel):
    """ "Cast this spell only during …": the window a spell may be cast in.

    ``turn`` is whose turn -- ``"yours"`` or ``"opponents"`` -- and absent for
    any player's. ``steps`` names the steps, ``phase`` one phase; neither means
    any step of that turn. The names are checked by the loader against the
    engine's `Step` and `Phase`, so a misspelling is a load error.
    """

    model_config = Strict

    turn: Literal["yours", "opponents"] | None = None
    steps: list[str] | None = None
    phase: str | None = None


class EmblemModel(BaseModel):
    """The abilities printed in one emblem's quotation marks (114.1).

    An emblem has abilities and **no other characteristics** (114.3), so
    abilities are the whole of it: no name, types, cost or colour to write.
    """

    model_config = Strict

    abilities: list[AbilityModel] = Field(default_factory=list)


#: The subtype grants that may say "every creature type": the ``effect`` (a
#: static) or ``op`` (an effect) of the mapping whose ``subtypes`` it is. A copy
#: exception's ``add_subtypes`` ("…it's every creature type in addition to its
#: other types") is a grant wherever it is written, so it needs no owner.
_ALL_TYPES_OWNERS = frozenset({"add_subtype", "animate"})


def expand_all_creature_types(node: Any, path: str = "card") -> Any:
    """``"subtypes": "all_creature_types"`` -> the 205.3m list, before validation.

    Changeling (702.73a) is "every creature type", and so is Mutavault's "with
    all creature types". One spelling stands for that set in a card file and
    the loader writes `CREATURE_TYPES` in its place, so the compiled card holds
    plain names and every reader of a subtype set -- `CardDef.cda_subtypes`, a
    lord's filter, a behold, "shares a creature type" -- works unchanged.

    Accepted as the whole value of ``subtypes`` on an ``add_subtype`` static
    or op or an ``animate``, and of a copy exception's ``add_subtypes``.
    Anywhere else it is refused: a selector's ``subtypes`` would iterate the
    string as its letters and load as a filter matching nothing.
    """
    if isinstance(node, list):
        return [expand_all_creature_types(item, f"{path}[{i}]") for i, item in enumerate(node)]
    if not isinstance(node, dict):
        return node
    owner = {v for v in (node.get("effect"), node.get("op")) if isinstance(v, str)}
    out: dict[str, Any] = {}
    for key, value in node.items():
        if value == ALL_CREATURE_TYPES:
            if (key == "subtypes" and owner & _ALL_TYPES_OWNERS) or key == "add_subtypes":
                out[key] = list(CREATURE_TYPES)
                continue
            raise ValueError(
                f"{path}.{key}: {ALL_CREATURE_TYPES!r} is every creature type on a "
                f"grant -- the 'subtypes' of an add_subtype static or op or of an "
                f"animate, or a copy exception's 'add_subtypes' -- not here"
            )
        out[key] = expand_all_creature_types(value, f"{path}.{key}")
    return out


class CardModel(BaseModel):
    """One card definition."""

    model_config = Strict

    @model_validator(mode="before")
    @classmethod
    def _expand_all_creature_types(cls, data: Any) -> Any:
        return expand_all_creature_types(data)

    id: str
    name: str
    oracle_text: str = ""
    mana_cost: str | None = None
    supertypes: list[str] = Field(default_factory=list)
    types: list[str]
    subtypes: list[str] = Field(default_factory=list)
    power: int | None = None
    toughness: int | None = None
    #: Starting loyalty (306.5b). Written as a number on the card and compiled
    #: into a `self_enters_with_counters` replacement, so nothing new runs when
    #: a planeswalker arrives -- loyalty *is* counters, and every reader the
    #: engine already has for counters is a reader for loyalty.
    loyalty: int | None = None
    #: A battle's printed **defense** (310.3), the number in the box on the
    #: right. Compiled into a `self_enters_with_counters` replacement exactly as
    #: `loyalty` is, and for the same reason: defense *is* counters (310.4), so
    #: proliferate, `counters_on` and the client's badge read it with no new
    #: reader anywhere.
    #:
    #: A separate field from `loyalty` rather than one "starting counters"
    #: number, because the two are different characteristics that print on
    #: different card types and the counter kinds are not interchangeable: a
    #: `remove_counters` aimed at loyalty must not take defense off a battle,
    #: and 306.8 and 310.6 are two rules.
    defense: int | None = None
    #: A Saga's **final chapter number** (714.4). Omit it and the loader takes the
    #: highest chapter the card prints, which is right for every Saga whose text
    #: the DSL can say in full.
    #:
    #: Worth writing by hand in exactly one case, and it is the case that makes
    #: the field exist: a Saga whose last chapter is *unimplemented*. Derived, its
    #: final chapter would be the last one written, and 704.5s would sacrifice it
    #: a chapter early -- a strictly better card than the printed one, arriving
    #: silently. Written down, the Saga sits out its last chapter doing nothing,
    #: which is visibly the printed card minus a line.
    final_chapter: int | None = None
    keywords: list[str] = Field(default_factory=list)
    colors: list[str] | None = None
    color_identity: list[str] | None = None
    targets: list[TargetModel] = Field(default_factory=list)
    spell_effects: list[dict[str, Any]] = Field(default_factory=list)
    #: "…where X is the greatest power among creatures you controlled **as you
    #: cast this spell**" (Lifestream's Blessing). Named value expressions
    #: evaluated once, as the spell is put on the stack (601.2), and bound on
    #: its stack item under those names, so `spell_effects` read them with
    #: ``{"binding": name}`` at resolution. A creature that dies or shrinks in
    #: response no longer changes the number.
    as_cast: dict[str, Any] = Field(default_factory=dict)
    replacements: list[ReplacementModel] = Field(default_factory=list)
    abilities: list[AbilityModel] = Field(default_factory=list)
    #: Abilities this card grants to *another* permanent, referenced by index
    #: from a ``grant_ability`` effect.  Separate from ``abilities`` because the
    #: card itself does not have them.
    grantable_abilities: list[AbilityModel] = Field(default_factory=list)
    #: Emblems this card can give a player (114), referenced by index from an
    #: ``emblem`` effect. Each entry is the quoted text of one emblem, written
    #: as ordinary abilities -- "You get an emblem with "Whenever you cast a
    #: spell, …"". Like ``grantable_abilities`` the card does not have them; an
    #: emblem is its own object in the command zone and has nothing else.
    emblems: list[EmblemModel] = Field(default_factory=list)
    is_token: bool = False
    #: A token printed **X/X** (`*/*` on its token card): one whose base power
    #: and toughness the creating effect fixes as it is created -- "create an
    #: X/X blue Shark creature token with flying" (Shark Typhoon). Written
    #: 0/0, and created only by a `create_token` carrying a ``power`` and
    #: ``toughness`` pair, which the loader requires of it and refuses to every
    #: other token: a printed 0/0 Fractal given X counters is a different card.
    variable_pt: bool = False
    #: The id of this card's **back face**, for a transforming double-faced
    #: card. The back face is an ordinary card entry in the same pool, marked
    #: with no mana cost -- it is never cast, never shuffled into a deck, and
    #: exists only as the face a permanent shows once it has transformed.
    back_face: str | None = None
    #: The id of this card's **second castable face** — the Adventure half, the
    #: Aftermath half, the other half of a split card. An ordinary card entry in
    #: the same pool with its own name, mana cost, type line and effects,
    #: exactly as ``back_face`` is.
    #:
    #: The difference from a back face is the whole reason this is a second
    #: field rather than a reuse: a back face is one you **turn over**, and it
    #: is never cast, never drawn and never shuffled into a deck. A second face
    #: is the one thing a back face is not — a *second spell* the same card in
    #: the same zone may be cast as, at a different price, with a different type
    #: line, going somewhere different afterwards.
    second_face: str | None = None
    #: Where the second face may be cast from. Split halves and Adventures are
    #: cast from hand; an **Aftermath** half may be cast *only* from the
    #: graveyard (702.127a), which is the whole of what that keyword says.
    second_face_zone: Literal["hand", "graveyard"] = "hand"
    #: The card id of the **spell** a prepared permanent may cast a copy of --
    #: "While it's prepared, you may cast a copy of its spell" (Emeritus of Woe
    #: // Demonic Tutor). Its own field rather than a third `second_face_zone`
    #: value: casting a second face takes the object out of its zone, and this
    #: leaves the permanent where it is and puts a copy on the stack.
    prepared_face: str | None = None
    #: **Fuse** (702.102a): "You may cast one or both halves of this card from
    #: your hand." The third cast line on a split card, and the only one that is
    #: **one spell made of two faces** -- both costs paid together, both halves'
    #: targets chosen together, both halves' effects run on one resolution.
    fuse: bool = False
    #: **Adventure** (715.3c and 715.3d): the card is exiled as the Adventure spell
    #: resolves, and its owner may then cast the *front* face from exile.
    #:
    #: Off for a split card, whose halves are done with each other, and off for
    #: aftermath, which exiles for good. Set it and the second face becomes an
    #: Adventure rather than merely a second half — so this is the flag that
    #: separates the three keywords sharing the field above.
    adventure: bool = False
    #: "This spell can't be countered."
    uncounterable: bool = False
    #: Split second (702.61a): "As long as this spell is on the stack, players
    #: can't cast spells or activate abilities that aren't mana abilities."
    #: A card-level flag rather than an ability, because it is true of the
    #: *spell on the stack* and there is no permanent for it to sit on.
    split_second: bool = False
    #: "You may cast this spell as though it had flash" (Necromancy). The card's
    #: own timing permission; it does not give the card the flash keyword.
    as_though_flash: bool = False
    #: "You may cast this spell as though it had flash if you pay {2} more to
    #: cast it" (Rout), "…by tapping three untapped creatures you control with
    #: flying in addition to paying its other costs" (Tegwyll's Scouring). The
    #: price of the card's own flash permission: owed only by a cast that needs
    #: the permission, never by one made at sorcery timing.
    flash_cost: CostModel | None = None
    #: "You may cast this spell as though it had flash **if it targets a
    #: commander**" (Timely Ward). A filter over the spell's own targets, in
    #: the language of `cost_reduction.targeting`: the permission is asked of
    #: the targets the cast chose (601.2c, 601.3), so a cast outside sorcery
    #: timing is offered only at a matching target.
    flash_if_targets: dict[str, Any] | None = None
    #: "Cast this spell only before the combat damage step" (Berserk). The name
    #: of the step the casting window closes at, lowercased -- the one card
    #: field that narrows the timing window itself (`casting._timing_ok`).
    cast_before_step: str | None = None
    #: "You can't cast Serra Avenger during your first, second, or third turns
    #: of the game." How many of its controller's first turns the card can't be
    #: cast in -- ``3`` for the Avenger. Only the caster's *own* turns: with
    #: flash it could be cast on an opponent's turn. At least 1.
    cant_cast_first_turns: int | None = None
    #: "Cast this spell only during the declare blockers step on an opponent's
    #: turn" (Illusionist's Gambit), "…only during an opponent's turn"
    #: (Delirium), "…only during combat on your turn" (Savage Beating). The
    #: window outside which the spell can't be cast, by any route.
    cast_only_during: CastWindowModel | None = None
    #: **Buyback**: "You may pay an additional cost as you cast this spell. If
    #: you do, put it into your hand instead of your graveyard as it resolves."
    #:
    #: The additional cost is the ordinary `kicker` -- buyback *is* a kicker
    #: with a rider -- and this is the rider. Set it and the card's kicker
    #: becomes a buyback cost.
    buyback: bool = False
    #: **Rebound** (702.87a): "If you cast this spell from your hand, exile it as
    #: it resolves. At the beginning of your next upkeep, you may cast this card
    #: from exile without paying its mana cost."
    #:
    #: The third rider on the same slot as flashback's exile and buyback's hand,
    #: and like both it only ever replaces the *graveyard*. "From your hand" is
    #: the loop guard rather than flavour: the free cast happens from exile.
    rebound: bool = False
    #: "**Exile Teferi's Protection.**" -- the printed last line of a spell that
    #: exiles *itself* as it finishes resolving.
    #:
    #: The sixth rider on the same slot as flashback's exile, buyback's hand,
    #: rebound's exile, cipher's and adventure's, and like all of them it only
    #: ever replaces the *graveyard*. Not the `exile` op: a spell is off the
    #: stack list by the time its effects run, so `{"zone": "stack",
    #: "self_only": true}` reaches nothing and the line would silently do
    #: nothing at all. Not `exile_self` either, which is a **cost** key.
    exiles_itself: bool = False
    #: "Otherwise, put it into its owner's library **seventh from the top**"
    #: -- Approach of the Second Sun. The rider beside `exiles_itself` that
    #: redirects to a *library* rather than to exile, and the only one that
    #: carries a **depth**: the printed ordinal, counting from 1, the same
    #: way `put_on_top`'s `from_top` does.
    #:
    #: Written as a `put_on_top` op in the card's own effects it would reach
    #: nothing -- `_place_after_resolution` runs after `spell_effects` and
    #: moves a nonpermanent to the graveyard unconditionally -- which is the
    #: same reason `exiles_itself` is a rider and not an op.
    #:
    #: ``"bottom"`` is "put <this card> on the bottom of its owner's library"
    #: (Ultimate Nullification): no ordinal names the bottom of a library
    #: whose size varies.
    #:
    #: ``"shuffle"`` is "shuffle <this card> into its owner's library" (the
    #: Sun's Zenith cycle): the card goes in, then that library is shuffled. A
    #: `shuffle` op in the card's own effects runs while the card is still on
    #: the stack, so it would shuffle the library *without* it.
    tucks_itself: int | Literal["bottom", "shuffle"] | None = None
    #: "Exile <this card> with three time counters on it." -- Rousing Refrain,
    #: Suspended Sentence. The rider beside `exiles_itself` that also makes the
    #: card **suspended** (702.62): the printed number of time counters, and
    #: suspended for its owner, so the upkeep tick and the free cast recur.
    #:
    #: Not the `suspend` op in the card's own effects: the spell is already off
    #: the stack while they run, and `_place_after_resolution` would then move
    #: it on to the graveyard and wipe the mark. Not `exiles_itself`, which
    #: exiles with no counters and never brings the card back.
    suspends_itself: int | None = None
    #: **Overload** (702.96a): "You may cast this spell for its overload cost.
    #: If you do, change its text by replacing all instances of 'target' with
    #: 'each'." A third cast variant beside kicked and evoked, and the text
    #: change is written by the card as an `if` on `{"overloaded": true}` --
    #: there is no way to rewrite a printed sentence, and the two halves really
    #: are two different effects ("destroy target artifact" / "destroy each
    #: artifact"). An overloaded spell is cast with **no targets**, so every
    #: target the card declares must be `optional`.
    overload: str | None = None
    #: An **additional cost** paid as the spell is cast from hand -- casualty,
    #: replicate, and the "as an additional cost, sacrifice an artifact" family.
    #: A full ``CostModel``, unlike `kicker`, which is mana-only.
    #:
    #: ``additional_optional`` makes it "you **may**", and
    #: ``additional_repeatable`` makes it payable "any number of times"
    #: (replicate). Legality offers one cast line per number of times paid --
    #: the count changes the price and what the spell does, and is the
    #: player's to choose. How many times it was paid is
    #: read back with ``{"additional_paid": true}``.
    additional_cost: CostModel | None = None
    #: "As an additional cost to cast this spell, discard a card **or** pay 3
    #: life" -- Bitter Triumph. Two whole alternative payments, one of which the
    #: caster picks as the spell is cast.
    #:
    #: A sibling of ``additional_cost`` rather than a shape of it, because a
    #: `CostModel`'s entries are **conjunctive**: writing `discard` and
    #: `pay_life` on one cost charges both, which is a strictly worse card, and
    #: writing either alone silently drops half the printed line.
    #: ``additional_optional`` is the nearest existing thing and only makes one
    #: fixed price skippable; `choose_mode` runs at resolution and so can
    #: neither be a cost nor decide whether the spell is castable.
    #:
    #: Legality offers one cast line per **payable** branch, exactly as emerge
    #: offers one per sacrificeable creature: the player is choosing, and the
    #: choice changes the price.
    additional_cost_options: list[CostModel] = Field(default_factory=list)
    #: **Spree** (702.166a): "Choose one or more additional costs." Smuggler's
    #: Surprise. A list of priced modes of which the caster takes a non-empty
    #: **subset** as the spell is cast, pays every chosen price on top of the
    #: printed cost, and on resolution runs only the chosen modes' effects.
    #:
    #: A sibling of ``additional_cost_options`` rather than a flag on it,
    #: because that list is *exclusive* by construction: one index is chosen,
    #: one branch is charged, and `{"cost_option": n}` can only ever name one.
    #: Writing three spree modes there would let the player buy exactly one of
    #: them and never two -- a strictly weaker card wearing the right words.
    #: ``multikicker`` is one fixed price paid N times, not N distinct prices
    #: with N distinct effects, and `choose_mode` runs at *resolution*, so it
    #: can neither be a cost nor decide whether the spell is castable.
    #:
    #: Legality offers one cast line per **payable non-empty subset** -- never
    #: the unmodified spell, because 702.166a says "one or more" -- and each
    #: printed "+ <cost> — <effect>" line is an ``if`` on
    #: ``{"spree_mode": n}``, which asks whether mode ``n`` was among the modes
    #: paid for.
    spree: list[CostModel] = Field(default_factory=list)
    additional_optional: bool = False
    additional_repeatable: bool = False
    #: What that additional cost is called on screen. `kicker` is the engine's
    #: name for the general thing; "buyback" and "kicker" are two words for it,
    #: and an action reading "(kicked)" on a buyback card is wrong about what
    #: the player is buying -- the same problem `evoke_label` solves.
    kicker_label: str = "kicked"
    #: "Kicker {1}{U}" -- an additional cost that may be paid as the spell is
    #: cast.  What being kicked then *does* is an ordinary ``if`` on the
    #: ``{"kicked": true}`` condition, so no card needs new effect vocabulary.
    kicker: str | None = None
    #: "Kicker {X}. **X can't be 0**" -- Thieving Skydiver. The least X the
    #: caster may announce for a spell (601.2b, 107.3), on every cast line whose
    #: cost carries ``{X}`` -- the mana cost's or a ``kicker`` of ``{X}``.
    #: Legality offers such a line only while that much X is payable, and the
    #: ``CHOOSE_X`` question starts there; a line with no ``{X}`` in its cost
    #: (the unkicked cast) announces nothing and is unaffected. Refused on a card
    #: with no ``{X}`` in its mana cost or kicker.
    x_minimum: int = 0
    #: **Gift a tapped Fish** (702.164a): "You may promise an opponent a gift as
    #: you cast this spell." The string is *what is promised* -- ``"a tapped
    #: Fish"``, ``"a card"``, ``"a Food"`` -- and it is the printed noun phrase,
    #: because the residual gate compares it against the printed line.
    #:
    #: The kicker slot pointed at a **recipient** instead of at a price. Kicker
    #: is an additional cost the caster pays; a gift costs nothing at all and
    #: names one opponent, so legality offers one promised cast line **per
    #: opponent** at the printed price -- emerge's shape ("one line per victim"),
    #: not kicker's bool, because a promise made to the wrong seat is a
    #: different card.
    #:
    #: The reward is an ordinary effect the card writes **first** in
    #: ``spell_effects`` (702.164b: the gift happens before the spell's other
    #: effects), aimed with the ``"gift_recipient"`` player spec. Whether the
    #: promise was made is read back with ``{"gift_promised": true}``.
    gift: str | None = None
    #: **Multikicker {1}{W}** (702.32b): "You may pay an additional {1}{W} any
    #: number of times as you cast this spell."
    #:
    #: The name for a shape that already existed unnamed: it *desugars* to
    #: ``additional_cost: {mana: ...}`` with both ``additional_optional`` and
    #: ``additional_repeatable`` -- replicate's slot -- so legality offers one
    #: cast line per number of kicks and the count is read back with
    #: ``{"additional_paid": true}``.
    #:
    #: Not ``kicker``, which is one-shot: its cast variant is a bool on the
    #: action and ``{"kicked": true}`` can only answer yes or no, never how many.
    #: Give one or the other, not both spellings of the same slot.
    multikicker: str | None = None
    #: **Escalate {G}** (702.120a): the cost charged once for each mode chosen
    #: beyond the first, on a spell whose effect tree is one top-level
    #: ``choose_mode`` with ``or_more``. A mana string, or a full cost for a
    #: printed non-mana escalate ("Escalate--Tap an untapped creature you
    #: control" is ``{"tap_permanents": {"types": ["Creature"]}}``). Desugared
    #: like ``multikicker`` -- a repeatable optional additional cost -- with the
    #: number of times paid fixing how many modes the cast chooses (601.2b,
    #: then 601.2f).
    escalate: str | CostModel | None = None
    #: **Strive** (Journey into Nyx): "This spell costs {1}{W} more to cast for
    #: each target beyond the first." The mana string charged once per target
    #: past the first, on a card whose one target spec is ``count: "any"``. A
    #: cost *increase* under 601.2f, fixed by the targets chosen at 601.2c, so
    #: legality prices each target count as its own cast line and never offers
    #: a count the caster cannot pay for.
    strive: str | None = None
    #: **Bestow {5}{W}** (702.103a): "If you cast this card for its bestow cost,
    #: it's an Aura spell with enchant creature. It becomes a creature again if
    #: it's not attached to a creature."
    #:
    #: An alternative cost like ``evoke``, and unlike every other one it changes
    #: what the spell **targets**: the "enchant creature" is fixed by the rule,
    #: not by the card, so no bestow card writes a target of its own.
    bestow: str | None = None
    #: **Meld** (701.37): "exile them, then meld them into <name>". The id of the
    #: card this one melds *with*, and the id of the single oversized card the
    #: two become. The melded entry is an ordinary card in the same pool, and
    #: like a back face it is not a card anybody owns a copy of.
    #:
    #: Only the half that prints the meld trigger needs these -- Bruna carries
    #: it and Gisela does not -- so they are not required to be symmetric.
    melds_with: str | None = None
    melds_into: str | None = None
    #: **Mutate {1}{G}** (702.140a): "If you cast this spell for its mutate cost,
    #: put it over or under target non-Human creature you own. They mutate into
    #: the creature on top plus all abilities from under it."
    #:
    #: An alternative cost like ``bestow``, with a target the rule supplies
    #: rather than the card. What makes it different from every other keyword is
    #: what it *lands* as: not a permanent of its own, but a **pile** merged
    #: into one that already exists.
    mutate: str | None = None
    #: "Evoke {2}{U}" -- an *alternative* cost that replaces the printed one
    #: while casting from hand.  Subtractive where kicker is additive, and the
    #: printed mana value is unchanged: a Mulldrifter evoked is still a
    #: five-drop for anything that counts mana value.
    #:
    #: A mana string, or a full cost for a printed non-mana evoke (rule 702.74a
    #: allows any cost): "Evoke--Exile a green card from your hand" is
    #: ``{"exile_from_hand": {"colors": ["G"]}}``. The mana on the node
    #: replaces the printed cost and the rest is paid after it (601.2g), and
    #: either way the cast is evoked.
    evoke: str | CostModel | None = None
    #: What to call that cost on screen. ``evoke`` is the engine's name for a
    #: general thing — an alternative mana cost offered from hand, plus a flag
    #: the card can read back — and **dash** and **blitz** are the same
    #: mechanism under different words. Without this the action list offers
    #: "Cast Goblin Rabblemaster (evoked)" for a card that says dash, which is
    #: a lie about what the player is doing.
    #:
    #: It is not only cosmetic: the loader's price guard reads it. Evoke proper
    #: buys nothing but the discount, so an evoke cost above the printed one is
    #: a line nobody takes and is refused. Dash buys haste and the enters
    #: trigger for a turn, so a *renamed* cost may be the dearer one — Riders of
    #: Rohan is printed {3}{R}{W} with dash {4}{R}{W}. Equal to the printed cost
    #: stays refused under every label: that is one cast offered twice.
    evoke_label: str = "evoked"
    #: **Warp {1}{R}**: "You may cast this card from your hand for its warp
    #: cost. Exile that permanent at the beginning of the next end step, then
    #: you may cast it from exile on a later turn."
    #:
    #: ``evoke``'s slot -- an alternative mana cost offered from hand -- with
    #: two riders the *rule* supplies rather than the card. Evoke buys a
    #: sacrifice written on the card's own trigger; warp's exile and its later
    #: cast are printed nowhere, so they are the engine's and not a
    #: ``delayed_trigger`` ability an author has to remember. See
    #: `casting._cast_options` and `stack._place_after_resolution`.
    #:
    #: Not a discount: the printed mana value is unchanged, and a warped
    #: permanent arrives exactly as a normally-cast one does.
    warp: str | None = None
    #: ``{"mana": "{R}", "condition": {...}}`` -- **prowl** and **spectacle**.
    #: An alternative cost like evoke, and unlike evoke it is only *offered*
    #: when the condition holds: "you may cast this for its spectacle cost if
    #: an opponent lost life this turn".
    #:
    #: A field of its own rather than a condition bolted onto ``evoke``,
    #: because evoke's flag is read back on the permanent by "it's sacrificed
    #: when it enters" -- a spectacle spell reporting `cast_evoked` would be a
    #: card quietly claiming to have been evoked.
    alternative_cost: dict[str, Any] | None = None
    #: "Emerge {5}{U}{U}" -- an alternative cost that sacrifices a creature
    #: and is then reduced by that creature's mana value. Like ``evoke`` it
    #: replaces the printed cost; unlike it, how much you pay depends on
    #: what you sacrifice, which is why it cannot be a fixed ManaCost alone.
    emerge: str | None = None
    #: **Convoke**, **improvise** and **delve**: a way to pay part of the
    #: *generic* cost with something other than mana. ``"tap_creatures"`` taps
    #: creatures you control; ``"tap_artifacts"`` taps artifacts you control
    #: (improvise, 702.126a); ``"exile_from_graveyard"`` exiles cards from
    #: your graveyard. One cast line, and which permanents tap (or which cards
    #: go) is asked as the spell is paid for -- see ADR 0020.
    #:
    #: Improvise and delve pay generic only, clamped at what the spell
    #: actually costs. Convoke also pays "one mana of that creature's color"
    #: (702.51a): a creature pays a coloured or hybrid pip of its own colour,
    #: and the spell's effects name the creatures that convoked it with the
    #: ``{"convoked": true}`` selector key (702.51c).
    pay_generic_with: (
        Literal["tap_creatures", "tap_artifacts", "exile_from_graveyard"] | None
    ) = None
    #: **Offering** (702.48): the selector the sacrificed permanent must
    #: match -- ``{"types": ["Artifact"]}`` for "Artifact offering",
    #: ``{"subtypes": ["Goblin"]}`` for "Goblin offering". Adds one cast line
    #: per matching permanent you control, castable any time you could cast
    #: an instant, at the printed cost reduced by that permanent's mana cost,
    #: coloured symbols included.
    offering: dict[str, Any] | None = None
    #: "This spell costs {X} less to cast, where X is the total power of
    #: creatures you control."  Reduces the *generic* part of the cost only,
    #: never below zero and never the coloured pips -- which is what the rules
    #: say and also the only thing the payment solver could honour.
    cost_reduction: dict[str, Any] | None = None
    #: "Retrace -- you may cast this card from your graveyard by discarding a
    #: land card in addition to paying its other costs."  A whole extra way to
    #: cast the card, so it is a card-level field rather than an ability.
    retrace: bool = False
    #: "You may cast this card from your graveyard **by discarding a card** in
    #: addition to paying its other costs." -- Dragon Man, Reformed Robot.
    #: Retrace's shape with the card's own additional cost: castable from the
    #: graveyard at the printed price plus this cost, paid after the mana
    #: (601.2g). ``retrace: true`` is this field with "discard a land card", so
    #: the two are never given together; nor beside a `graveyard_cost`, which
    #: is an *alternative* price from the same zone.
    graveyard_additional_cost: CostModel | None = None
    #: Ascend: "If you control ten or more permanents, you get the
    #: city's blessing for the rest of the game." A bare keyword with
    #: no parameters, so a card-level flag rather than an ability.
    ascend: bool = False
    #: "Flashback {1}{U}, Pay 3 life" -- an alternative cost offered only from
    #: the owner's graveyard. A full cost, not just mana, because Deep Analysis
    #: charges life too. Card-level like ``retrace``, because it changes which
    #: zone the card may be cast from.
    flashback: CostModel | None = None
    #: The same field under the name the general mechanic deserves. Flashback,
    #: escape and jump-start are one capability -- an alternative cost offered
    #: only from the owner's graveyard -- and only ``flashback`` shipped first,
    #: so a card with escape on it should not have to say "flashback". Exactly
    #: one of the two may be given.
    graveyard_cost: CostModel | None = None
    #: Where the card goes when it finishes resolving, having been cast from a
    #: graveyard. The only thing that separates the three keywords:
    #:
    #: ``exile``      flashback and jump-start -- once only.
    #: ``graveyard``  **escape**, which is reusable, and which is the whole
    #:                reason this is a field rather than a hard-coded exile.
    graveyard_cast: Literal["exile", "graveyard"] = "exile"
    #: **Disturb** (702.146a): "You may cast this card **transformed** from your
    #: graveyard for its disturb cost." The graveyard cast is `graveyard_cost`,
    #: already shipped for flashback; this is the one bit disturb adds -- the
    #: card is the *back* face from the moment it goes on the stack, so its
    #: name, types and effects are the back face's and not the front's.
    graveyard_cast_transformed: bool = False
    #: **Mayhem** (702.187a): "You may cast this card from your graveyard for
    #: {cost} if you discarded it this turn. Timing rules still apply." The
    #: printed mana price. Compiled onto the `graveyard_cost` slot with escape's
    #: destination -- the card goes wherever it normally would -- plus the one
    #: condition mayhem adds: this object was discarded this turn. Refused
    #: beside `graveyard_cost`/`flashback`, `graveyard_cast` and `retrace`.
    mayhem: str | None = None
    #: **Dredge N** (702.51a): "If you would draw a card, you may instead return
    #: this card from your graveyard to your hand and mill N." The number is the
    #: mill, and it is also the price -- a player with fewer than N cards left is
    #: not offered the replacement at all.
    dredge: int = 0
    #: **Toxic N** (702.164a): "Players dealt combat damage by this creature
    #: also get N poison counters." The number, written beside ``"toxic"`` in
    #: ``keywords`` -- the word is what "creatures with toxic" filters on, and
    #: this is how many poison counters it gives. Two printed instances add up
    #: (702.164c), so the field is their total. The loader requires the two
    #: together: either alone is a creature that filters as toxic and poisons
    #: nobody, or poisons and is not "with toxic".
    toxic: int = 0
    #: **Annihilator N** (702.86a): "Whenever this creature attacks, defending
    #: player sacrifices N permanents of their choice." The N of the printed
    #: instance, written beside ``"annihilator"`` in ``keywords`` -- toxic's
    #: pairing, and the loader requires the two together for toxic's reason. The
    #: trigger is the rules', so the card writes no ability for it.
    annihilator: int = 0
    #: **Vanishing N** (702.63a): "This permanent enters with N time counters on
    #: it. At the beginning of your upkeep, remove a time counter from it. When
    #: the last is removed, sacrifice it." The N, and only the N: the loader
    #: lowers the field into the three abilities the rule makes of it -- the
    #: enters-with replacement, the upkeep tick and the `last_counter_removed`
    #: sacrifice -- so the card writes none of them. A whole number of at least
    #: 1, on a permanent card.
    vanishing: Any = None
    #: **Companion** (702.139a): "Companion — No card in your starting deck has
    #: more than one of the same mana symbol in its mana cost." The condition
    #: after the dash, verbatim, without the reminder text (Jegantha, the
    #: Wellspring). Companion functions only outside the game and does nothing
    #: while the card is in any game zone, so the field has no in-game effect:
    #: it is what lets the printed line be claimed. Choosing a companion, its
    #: deck condition and the {3} special action are not modelled -- the engine
    #: has no outside-the-game zone -- so this is exact only for a card played
    #: from the deck itself.
    companion: str | None = None
    #: **Madness** (702.35a): "If you would discard this card, exile it instead.
    #: Then you may cast it for its madness cost." The exile happens whether or
    #: not the cast is taken.
    madness: str | None = None
    #: **Miracle** (702.94a): "You may cast this card for its miracle cost when
    #: you draw it, if it's the first card you drew this turn."
    miracle: str | None = None
    #: **Foretell** (702.143a): "During your turn, you may pay {2} and exile this
    #: card from your hand face down. Cast it on a later turn for its foretell
    #: cost." This names the *later* cost; the {2} is fixed by the rule.
    #:
    #: The nearest shipped shape is suspend, and it is near enough to share the
    #: special action: both exile a card from hand to be cast later, neither
    #: uses the stack, and neither can be countered.
    foretell: str | None = None
    #: **Plot** (702.171a): "You may pay {3}{U} and exile this card from your
    #: hand. Cast it as a sorcery on a later turn without paying its mana cost.
    #: Plot only as a sorcery." This names what plotting costs; the later cast is
    #: free, which is the rule's, not the card's.
    #:
    #: Foretell's special action with the price moved to the front, so it shares
    #: `ActionKind.SUSPEND` too. What it leaves behind is the permission
    #: `grant_plot` already leaves: `playable_by` for `later_turns`, free and at
    #: sorcery speed.
    plot: str | None = None
    #: **Epic** (702.50a): "Spend the rest of the game casting no spells. At the
    #: beginning of each of your upkeeps, copy this spell except for its epic
    #: ability."
    #:
    #: A card-level flag rather than an ability, for `split_second`'s reason: it
    #: is a fact about the *spell* and about the player who cast it, and there
    #: is no permanent for it to sit on -- an epic spell is in a graveyard for
    #: the rest of the game while the restriction and the copies go on.
    epic: bool = False
    #: **Splice onto Arcane** (702.47a): "As you cast an Arcane spell, you may
    #: reveal this card from your hand and pay its splice cost. If you do, add
    #: this card's effects to that spell."
    #:
    #: The only keyword that changes what a **different** card does, so it is
    #: paid and recorded as the host goes on the stack and its effects run after
    #: the host's on resolution. ``onto`` is the subtype it may be spliced onto.
    #: **Morph** (702.37a) / **megamorph**: "You may cast this card face down as
    #: a 2/2 creature for {3}. Turn it face up any time for its morph cost."
    #: This names the *turn-face-up* price; the {3} is fixed by the rule.
    morph: str | None = None
    #: Megamorph: the creature turns up with a +1/+1 counter (702.109a).
    morph_counter: bool = False
    #: **Disguise** (702.168a): morph whose face-down permanent has ward {2}.
    #: "You may cast this card face down for {3} as a 2/2 creature with ward
    #: {2}. Turn it face up any time for its disguise cost." Names the
    #: turn-face-up price, like ``morph``, and never beside it. Unlike morph it
    #: is printed on non-creature cards too -- a land, an enchantment.
    disguise: str | None = None
    splice: str | None = None
    splice_onto: str = "Arcane"
    #: ``{"cost": "{G}", "counters": 2}`` -- "Suspend 2—{G}".  Another whole way
    #: to play the card, so like ``retrace`` it is card-level rather than an
    #: ability: the card has no suspend ability while it sits in your hand.
    suspend: dict[str, Any] | None = None
    #: ``{"cost": "{2}{W}{W}", "counters": 4}`` -- "Impending 4—{2}{W}{W}"
    #: (702.176a). Suspend's shape and ``warp``'s slot: an alternative mana cost
    #: offered from hand, with every rider the *rule's*. Cast this way, the
    #: permanent enters with that many time counters, isn't a creature while it
    #: has one, and removes one at the beginning of its controller's end step.
    #: The card prints none of that as a sentence of its own, so none of it is
    #: written here: the loader supplies the replacement and the end-step
    #: trigger, and `characteristics._compute` the type change.
    impending: dict[str, Any] | None = None
    #: Who wrote this card.  ``""`` means a person did.  ``"auto"`` means
    #: ``commanderblitz.cards.authoring`` did, and it only got here by clearing the six
    #: gates in ``authoring/verify.py`` -- including one that casts it and checks
    #: the board.  Provenance rather than rules: the loader ignores it, and it
    #: exists so a diff shows at a glance which cards a machine wrote.
    source: str = ""

    @field_validator("id")
    @classmethod
    def _snake_case_id(cls, value: str) -> str:
        if not value or not all(c.isalnum() or c == "_" for c in value):
            raise ValueError(f"card id {value!r} must be snake_case alphanumeric")
        return value


class DeckEntryModel(BaseModel):
    model_config = Strict

    id: str
    qty: int = 1


class SubstitutionModel(BaseModel):
    """A card swapped out because its text is not expressible in the DSL."""

    model_config = Strict

    slot: str
    replaced_with: str
    reason: str


class DeckRatingsModel(BaseModel):
    """How a deck plays, on five 1-4 scales.

    Editorial, not derived: nothing in a card list tells you a deck is hard to
    pilot.  An imported deck simply has none of this, and the client draws that
    state honestly rather than inventing numbers.
    """

    model_config = Strict

    speed: int = Field(ge=1, le=4)
    complexity: int = Field(ge=1, le=4)
    interaction: int = Field(ge=1, le=4)
    resilience: int = Field(ge=1, le=4)
    pilot: int = Field(ge=1, le=4)


class SignatureCardModel(BaseModel):
    """A card the deck is *about*, and one line on why."""

    model_config = Strict

    card_id: str
    why: str


class PrintingModel(BaseModel):
    """Which of a card's many printings this deck's copies use.

    Only ``scryfall_id`` is load-bearing: every image URL is a pure function of
    it.  The other three are for whoever reads the deck file, exactly as
    ``data/catalog/art_pins.json`` carries ``printing`` and ``artist`` beside
    the id it actually uses.

    ``artist`` does double duty -- it is the only credit this printing will ever
    have.  The catalog holds one row per card name, essentially never the row
    the deck's author picked, so there is nothing to look the illustrator up in.
    """

    model_config = Strict

    scryfall_id: str
    artist: str | None = None
    set_code: str = ""
    collector_number: str = ""

    @field_validator("scryfall_id")
    @classmethod
    def _real_uuid(cls, value: str) -> str:
        # This id becomes a URL and a filename.  A hand-edited or corrupted deck
        # file must fail here, loudly, rather than somewhere downstream with a
        # path separator in it.
        if not SCRYFALL_ID.match(value):
            raise ValueError(f"{value!r} is not a Scryfall id")
        return value


class ReleaseModel(BaseModel):
    """The Wizards product a precon is, as ``data/decks/sources.json`` names it.

    ``set_name`` is what the shelf groups by and ``date`` is the order: the
    newest release is the first row (ADR 0024).
    """

    model_config = Strict

    set_code: str
    set_name: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class DeckModel(BaseModel):
    """One 100-card Commander deck list."""

    model_config = Strict

    id: str
    name: str
    commanders: list[str]
    color_identity: list[str] = Field(default_factory=list)
    cards: list[DeckEntryModel]
    substitutions: list[SubstitutionModel] = Field(default_factory=list)
    notes: str = ""
    #: Where the list came from.  Defaulted so the two committed precons stay
    #: valid untouched -- the model is ``extra="forbid"``, so a required field
    #: here would have broken every deck file in the repository.
    #: ``precon`` is a list Wizards sold, inside the window; ``favorite`` is a
    #: list the maintainer chose to ship; ``moxfield`` is a player's import
    #: (ADR 0024).
    source: Literal["precon", "favorite", "moxfield"] = "precon"
    #: The Moxfield public id an import came from, case preserved -- ``id`` is
    #: a lowercased slug of it and cannot be turned back.  What the desktop
    #: build sends the hosted server so a deck imported at home can be imported
    #: there too.  ``""`` for a precon, and for any deck imported before this
    #: field existed; ``deckinfo.deck_summary`` recovers those from ``notes``.
    source_id: str = ""
    #: Which browser library imported this -- the id a client mints once into
    #: its own ``localStorage`` and sends as ``X-Library-Id``.  There are no
    #: accounts here, so this is the whole of "mine": the deck list filters on
    #: it and delete checks it.
    #:
    #: ``""`` is a precon, or a deck imported before libraries existed.  Those
    #: stay visible to everybody and deletable by anybody, which is the only way
    #: an already-imported deck can be cleaned up from the screen rather than by
    #: hand.  Defaulted for ``source``'s reason, and it matters more here: every
    #: deck file already on disk lacks the field.
    owner: str = ""

    # -- editorial metadata, for the lobby's deck catalogue ----------------
    # All optional and all defaulted, for the same ``extra="forbid"`` reason as
    # ``source``: an imported deck has none of it and must still load.
    tags: list[str] = Field(default_factory=list)
    ratings: DeckRatingsModel | None = None
    strategy: str = ""
    signature: list[SignatureCardModel] = Field(default_factory=list)
    #: Which ``ARCHETYPES`` key pilots this deck when it has no strategy module
    #: of its own (ADR 0024).  A string rather than a ``Literal`` because the
    #: archetypes live in the AI package, which the card layer never imports;
    #: ``tests/ai/strategy/test_registry.py`` checks every value resolves.
    archetype: str = ""
    #: The product a precon is.  ``None`` for anything else.
    release: ReleaseModel | None = None
    #: A player's star on their own import: it pins the deck to the top of
    #: **Yours**.  Written by ``importer.mark_starred`` and kept across a
    #: re-import of the same list.
    starred: bool = False

    #: ``card id -> printing``: which illustration this deck's copies use, when
    #: the source list said.  Overrides the catalog's pick **for this deck's
    #: seat only** -- it is never merged into the global art map, so a precon
    #: sitting at the next chair keeps its own Forests.
    #:
    #: Deck-level rather than a field on ``DeckEntryModel`` because commanders
    #: are a bare ``list[str]`` with nowhere to hang one, and because one map
    #: keyed by card id is already the shape the art layer consumes.  Defaulted
    #: for ``source``'s reason: every deck file written before this existed
    #: lacks it, and must still load under ``extra="forbid"``.
    printings: dict[str, PrintingModel] = Field(default_factory=dict)
    #: Whether every illustration this deck can have is on this machine (ADR
    #: 0022).  Written by the desktop build only: ``False`` before an import
    #: fetches its art, ``True`` once nothing is left to fetch.  ``None`` is a
    #: deck nobody has checked -- a precon, a site import, or a Deck import from
    #: before the field -- and defaulted for ``source``'s reason.
    complete: bool | None = None
