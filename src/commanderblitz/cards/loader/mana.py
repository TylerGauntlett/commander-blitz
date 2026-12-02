"""Cost compilation and the mana-ability folding.

A mana ability's output is folded to a fixed tuple at load time (rule 605: it
resolves without the stack and may never stop to ask), which is why the rider
grammar lives here rather than in the engine.

The *restriction* grammar used to live here too and now does not:
`engine.mana.compile_restriction` builds it, because an `add_mana` **effect**
carries one as well and an effect's spec is still JSON when it resolves.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from commanderblitz.engine.carddef import (
    Cost,
)
from commanderblitz.engine.effects.behold import (
    CHOOSE_TYPE_AXES,
    names_chosen_type,
    validate_behold_selector,
)
from commanderblitz.engine.effects.selectors import validate_selector
from commanderblitz.engine.effects.values import (
    validate_counter_kind,
    validate_value,
)
from commanderblitz.engine.errors import DslError
from commanderblitz.engine.mana import (
    ManaKeywordGrant,
    parse_mana_production,
)

from .statics import (
    _validate_cost_reduction,
)
from .vocabulary import (
    KEYWORD_ALIASES,
    KNOWN_KEYWORDS,
    KNOWN_TYPES,
    MANA_AMOUNT_FORBIDDEN,
    MANA_RIDER_OPS,
    refuse_numbered_grant,
)


def _compile_cost(
    model,
    where: str,
    *,
    defines_x: bool = False,
    may_link: bool = False,
    binds_spell: bool = False,
) -> Cost:
    if model.x_value is not None:
        # "X is the mana value of that card." Two guards, because both failures
        # are silent: `x_value` is read by `costs.ability_mana`, which prices an
        # *activated ability's* cost and nothing else, and what it fills in is
        # the `{X}` symbol in this cost's own mana.
        if not defines_x:
            raise DslError(
                f"{where}.cost: 'x_value' defines the X of an activated ability's "
                f"cost, and this is not one -- nowhere else prices its mana "
                f"through `ability_mana`, so it would load and be ignored"
            )
        if "X" not in str(model.mana or "").upper():
            raise DslError(
                f"{where}.cost: 'x_value' says what the '{{X}}' in this cost is "
                f"worth, and there is no '{{X}}' in {model.mana!r} for it to fill in"
            )
        validate_value(model.x_value, f"{where}.cost.x_value")
    if model.x_minimum:
        # "X can't be 0." Read only where an activated ability's announced X is
        # asked and offered (`game._activate`, `legality._ability_aims`), so it
        # is refused anywhere else, on a cost with no '{X}' in its mana, and
        # beside a defined X that is never announced.
        if not defines_x:
            raise DslError(
                f"{where}.cost: 'x_minimum' bounds the X announced for an activated "
                f"ability's cost, and this is not one -- it would load and be ignored"
            )
        if model.x_minimum < 0:
            raise DslError(f"{where}.cost: 'x_minimum' cannot be negative (got {model.x_minimum})")
        if "X" not in str(model.mana or "").upper():
            raise DslError(
                f"{where}.cost: 'x_minimum' bounds the '{{X}}' in this cost's mana, "
                f"and there is no '{{X}}' in {model.mana!r}"
            )
        if model.x_value is not None:
            raise DslError(
                f"{where}.cost: 'x_minimum' bounds an announced X, and 'x_value' "
                f"defines this one -- nothing is announced"
            )
    sacrifice_parts = model.sacrifice if isinstance(model.sacrifice, list) else None
    if sacrifice_parts is not None:
        _validate_sacrifice_parts(sacrifice_parts, where, defines_x=defines_x)
    sacrifice_selector = (
        dict(model.sacrifice) if isinstance(model.sacrifice, Mapping) else None
    )
    if sacrifice_selector is not None and "as" in sacrifice_selector:
        # "…where X is **the sacrificed creature's** power" (Ghoulcaller Gisa).
        # A name the ability's effects read the sacrificed permanent back
        # through, so a property of the cost rather than a test on a candidate,
        # and lifted out before the selector language sees it -- exactly as
        # `tap_permanents`' `as` is below.
        sacrifice_name = sacrifice_selector.pop("as")
        if not isinstance(sacrifice_name, str) or not sacrifice_name:
            raise DslError(f"{where}.cost.sacrifice.as: a binding name, got {sacrifice_name!r}")
        if int(sacrifice_selector.get("count", 1) or 1) != 1:
            # "The sacrificed creature" is one creature; a name bound to the
            # first of several would read one creature's power where the card
            # meant nobody's.
            raise DslError(
                f"{where}.cost.sacrifice.as: names *the* sacrificed permanent, so "
                f"the cost must sacrifice exactly one -- no 'count' above 1"
            )
        if not defines_x and not binds_spell:
            # Only an activated ability's cost and a spell's additional cost
            # are handed a place to write the name (`costs.pay`'s `bindings`)
            # and read it back -- on resolution, or a mana ability's amount as
            # it is activated. A ward or attack tax, an alternative or
            # graveyard cost would pay the sacrifice and bind nothing, so every
            # read of the name would answer 0 while the card looked implemented.
            raise DslError(
                f"{where}.cost.sacrifice.as: only an activated ability's or a "
                f"spell's additional cost's effects can read what the cost "
                f"sacrificed; this cost names it for nothing"
            )
    validate_selector(sacrifice_selector, f"{where}.cost.sacrifice")
    return_selector = dict(model.return_to_hand) if model.return_to_hand is not None else None
    if return_selector is not None and "as" in return_selector:
        # Ninjutsu: "…attacking the same player, planeswalker or battle **the
        # returned creature** was attacking" (702.49c). `sacrifice`'s `as`,
        # for the creature a cost bounced, and refused on the same grounds.
        return_name = return_selector.pop("as")
        if not isinstance(return_name, str) or not return_name:
            raise DslError(
                f"{where}.cost.return_to_hand.as: a binding name, got {return_name!r}"
            )
        if int(return_selector.get("count", 1) or 1) != 1:
            raise DslError(
                f"{where}.cost.return_to_hand.as: names *the* returned permanent, so "
                f"the cost must return exactly one -- no 'count' above 1"
            )
        if not defines_x:
            raise DslError(
                f"{where}.cost.return_to_hand.as: only an activated ability's effects "
                f"can read what its cost returned; this cost names it for nothing"
            )
    validate_selector(return_selector, f"{where}.cost.return_to_hand")
    graveyard_selector = (
        dict(model.exile_from_graveyard) if model.exile_from_graveyard is not None else None
    )
    if graveyard_selector is not None and "as" in graveyard_selector:
        # "An opponent chooses one of **the exiled cards**" (Coin of Fate). The
        # graveyard twin of `sacrifice`'s `as`, lifted out before the selector
        # language sees it for the same reason. Any count: what it names is the
        # set the cost exiled, read back as `{"binding": …}`, so two cards is
        # two cards rather than the first of them.
        exiled_name = graveyard_selector.pop("as")
        if not isinstance(exiled_name, str) or not exiled_name:
            raise DslError(
                f"{where}.cost.exile_from_graveyard.as: a binding name, got {exiled_name!r}"
            )
        if not defines_x:
            # `sacrifice.as`' reason: only an activated ability's cost is
            # handed a place to write the name, so anywhere else every read of
            # it would be empty while the card looked implemented.
            raise DslError(
                f"{where}.cost.exile_from_graveyard.as: only an activated ability's "
                f"effects can read what its cost exiled; this cost names it for nothing"
            )
    if graveyard_selector is not None and "link" in graveyard_selector:
        # "…if a card is exiled with it" (Redemptor Dreadnought): the cost
        # records the cards it exiled as exiled with the permanent that paid it,
        # or with the permanent the spell becomes (607.2a), for a later
        # `exiled_with: "self"` to read. Lifted out with `as`, for its reason.
        link = graveyard_selector.pop("link")
        if link is not True:
            raise DslError(
                f"{where}.cost.exile_from_graveyard.link: true or absent, got {link!r}"
            )
        if not may_link:
            # Only two payers are, or become, a permanent that can hold the
            # link: an activated ability's source and a permanent spell. An
            # instant's additional cost, a flashback or an attack tax would
            # link the cards to nothing that could ever read them.
            raise DslError(
                f"{where}.cost.exile_from_graveyard.link: only an activated "
                f"ability's cost or a permanent spell's 'additional_cost' links "
                f"what it exiled -- nothing here becomes the permanent the "
                f"cards are exiled with"
            )
    validate_selector(graveyard_selector, f"{where}.cost.exile_from_graveyard")
    validate_selector(model.discard_selector, f"{where}.cost.discard_selector")
    exile_hand = dict(model.exile_from_hand) if model.exile_from_hand is not None else None
    if exile_hand is not None:
        if "zone" in exile_hand:
            # The pool is the payer's own hand and nothing else -- see
            # `costs._hand_exile_pool`, which walks that list directly rather
            # than resolving a zone, because the hand is hidden and an
            # opponent's cards must not become fodder. A `zone` written here
            # would read as a knob that works and be overwritten in silence.
            raise DslError(
                f"{where}.cost.exile_from_hand: 'zone' is implied and may not be "
                f"set; this cost always exiles from the paying player's hand"
            )
        exile_hand.pop("count", None)
        validate_selector(exile_hand, f"{where}.cost.exile_from_hand")
    if model.behold is not None:
        validate_behold_selector(model.behold, f"{where}.cost.behold")
    if model.choose_type is not None:
        _validate_choose_type(model, where, binds_spell=binds_spell)
    elif binds_spell and model.behold is not None and names_chosen_type(model.behold):
        # A spell has chosen nothing while it is being cast, so "of the chosen
        # type" with no `choose_type` to choose it matches nothing and the
        # cost could never be paid -- the card would load and never be cast.
        raise DslError(
            f"{where}.cost.behold: a spell's behold of the chosen type needs "
            f"'choose_type': 'creature_type' beside it to choose the type"
        )
    if model.reveal_from_hand is not None:
        validate_behold_selector(
            model.reveal_from_hand, f"{where}.cost.reveal_from_hand", reveal=True
        )
    if model.exile_self_from_hand and model.exile_self:
        # One source, two zones. Whichever `can_pay` checked first would decide
        # where the card had to be, and the other half would be dead text.
        raise DslError(
            f"{where}.cost: give 'exile_self' or 'exile_self_from_hand', not both -- "
            f"they are the same card leaving two different zones"
        )
    if model.tuck_self and (model.exile_self or model.exile_self_from_hand or model.discard_self):
        # One source, one destination: whichever move ran second would find the
        # card gone and the other half of the cost would be dead text.
        raise DslError(
            f"{where}.cost: 'tuck_self' moves the source to its owner's library, "
            f"so it cannot also exile or discard it"
        )
    if model.exile_self_from_hand and model.discard_self:
        # The same card cannot go to two destinations, and which one it reached
        # is the whole difference between cycling and a pitch.
        raise DslError(f"{where}.cost: give 'discard_self' or 'exile_self_from_hand', not both")
    if model.discard_hand and (
        model.discard or model.discard_x or model.discard_self or model.discard_selector
    ):
        # "Discard your hand" is every card, so a count, an X, a selector or
        # "this card" beside it would be a second answer to "which cards go",
        # and whichever ran second would find the hand already empty.
        raise DslError(
            f"{where}.cost: 'discard_hand' discards every card in hand; it takes no "
            f"'discard', 'discard_x', 'discard_self' or 'discard_selector' beside it"
        )
    if model.pay_energy < 0:
        # A negative payment is energy *given*, which is the `add_energy` op;
        # as a cost it would be a payment that makes the payer richer.
        raise DslError(f"{where}.cost.pay_energy: must be 0 or more, got {model.pay_energy}")
    if model.pay_life_x and model.pay_life:
        # Two numbers for one payment. Whichever won would be the card and the
        # other would load clean and never be charged.
        raise DslError(
            f"{where}.cost: 'pay_life_x' is the announced X, so there is no "
            f"'pay_life' amount to give as well (got {model.pay_life!r})"
        )
    if model.loyalty_x:
        # "-X". Three refusals, each a second number for one payment or a
        # second X for one announcement, and each would otherwise load clean
        # with one half never read.
        if not defines_x:
            raise DslError(
                f"{where}.cost: 'loyalty_x' is a planeswalker's -X, a cost of an "
                f"activated ability -- nothing else has loyalty to spend"
            )
        if model.loyalty is not None:
            raise DslError(
                f"{where}.cost: 'loyalty_x' is the whole loyalty cost (-X); give it "
                f"or 'loyalty', not both (got loyalty {model.loyalty!r})"
            )
        if "X" in str(model.mana or "").upper() or model.pay_life_x:
            raise DslError(
                f"{where}.cost: 'loyalty_x' announces this ability's X, so the "
                f"cost may not carry a second X in 'mana' or 'pay_life_x'"
            )
    if model.discard_x:
        # "Discard X cards". The same three refusals as `loyalty_x`: only an
        # activated ability announces an X here (`Game._activate`), a fixed
        # `discard` beside it is a second number for one payment, and a second
        # announced X would leave one of the two never asked.
        if not defines_x:
            raise DslError(
                f"{where}.cost: 'discard_x' is announced as an activated ability "
                f"is activated, and this is not one -- nothing else would ask for X"
            )
        if model.discard:
            raise DslError(
                f"{where}.cost: 'discard_x' is the whole discard (X cards); give it "
                f"or 'discard', not both (got discard {model.discard!r})"
            )
        if "X" in str(model.mana or "").upper() or model.pay_life_x or model.loyalty_x:
            raise DslError(
                f"{where}.cost: 'discard_x' announces this ability's X, so the "
                f"cost may not carry a second X in 'mana', 'pay_life_x' or 'loyalty_x'"
            )
    if model.sacrifice_x is not None:
        # "Sacrifice X Foods". `discard_x`'s three refusals, plus the two keys
        # `sacrifice` takes that this one cannot: X is the count, and "the
        # sacrificed creature" is one permanent where this cost takes X.
        sacrifice_x = dict(model.sacrifice_x)
        if not defines_x:
            raise DslError(
                f"{where}.cost: 'sacrifice_x' is announced as an activated ability "
                f"is activated, and this is not one -- nothing else would ask for X"
            )
        if model.sacrifice is not None:
            raise DslError(
                f"{where}.cost: 'sacrifice_x' is the whole sacrifice (X permanents); "
                f"give it or 'sacrifice', not both"
            )
        if (
            "X" in str(model.mana or "").upper()
            or model.pay_life_x
            or model.loyalty_x
            or model.discard_x
        ):
            raise DslError(
                f"{where}.cost: 'sacrifice_x' announces this ability's X, so the cost "
                f"may not carry a second X in 'mana', 'pay_life_x', 'loyalty_x' or "
                f"'discard_x'"
            )
        for key in ("count", "as"):
            if key in sacrifice_x:
                raise DslError(
                    f"{where}.cost.sacrifice_x: '{key}' may not be set -- X is the "
                    f"number sacrificed, announced as the ability is activated"
                )
        validate_selector(sacrifice_x, f"{where}.cost.sacrifice_x")
    if model.tap_x is not None:
        # "Tap X untapped tokens you control". `sacrifice_x`'s refusals over
        # `tap_permanents`' keys: X is the count, crew's power sum is another
        # question, and "the tapped creature" is one where this taps X.
        tap_x = dict(model.tap_x)
        if not defines_x:
            raise DslError(
                f"{where}.cost: 'tap_x' is announced as an activated ability is "
                f"activated, and this is not one -- nothing else would ask for X"
            )
        if model.tap_permanents is not None:
            raise DslError(
                f"{where}.cost: 'tap_x' is the whole tap cost (X permanents); give it "
                f"or 'tap_permanents', not both"
            )
        # An `{X}` in `mana` is not a second X: "{X}, {T}, Tap X untapped
        # artifacts you control" (Necron Overlord) pays X mana and taps X
        # permanents off the one announcement, bounded by both at once
        # (`costs.cost_x_ceiling`).
        if (
            model.pay_life_x
            or model.loyalty_x
            or model.discard_x
            or model.sacrifice_x is not None
        ):
            raise DslError(
                f"{where}.cost: 'tap_x' announces this ability's X, so the cost may "
                f"not carry a second X in 'pay_life_x', 'loyalty_x', 'discard_x' or "
                f"'sacrifice_x'"
            )
        if model.x_value is not None or model.x_minimum:
            # The `{X}` beside `tap_x` is the announced X, so nothing defines
            # it, and the announcement is bounded by what the cost takes, which
            # no printed floor is read against.
            raise DslError(
                f"{where}.cost: 'tap_x' announces this ability's X, so the cost may "
                f"not carry 'x_value' or 'x_minimum'"
            )
        for key in ("count", "total_power", "as", "tapped"):
            if key in tap_x:
                raise DslError(
                    f"{where}.cost.tap_x: '{key}' may not be set -- X untapped "
                    f"permanents are tapped, X announced as the ability is activated"
                )
        validate_selector(tap_x, f"{where}.cost.tap_x")
    if model.remove_counters_x is not None:
        _validate_remove_counters_x(model, where, defines_x=defines_x)
    if model.put_counters is not None:
        _validate_put_counters(model.put_counters, where, defines_x=defines_x)
    if model.blight < 0:
        # "Blight N" always prints a positive N; a negative one would be a cost
        # that removes -1/-1 counters, which is `remove_counters_from_among`'s
        # sentence and not this one.
        raise DslError(
            f"{where}.cost: 'blight' is how many -1/-1 counters go on a creature "
            f"you control, so it cannot be negative (got {model.blight})"
        )
    if model.process < 0:
        raise DslError(
            f"{where}.cost: 'process' is how many cards opponents own go from "
            f"exile to their owners' graveyards, so it cannot be negative "
            f"(got {model.process})"
        )
    if model.mill < 0:
        raise DslError(
            f"{where}.cost: 'mill' is how many cards go from the top of your "
            f"library to your graveyard, so it cannot be negative (got {model.mill})"
        )
    # `total_power` is crew's, and it is a property of the *cost* rather than a
    # test on any one candidate -- a selector cannot say "these together" -- so
    # it is lifted out before the selector language sees it.
    tap_selector = dict(model.tap_permanents) if model.tap_permanents is not None else None
    total_power = tap_selector.pop("total_power", None) if tap_selector is not None else None
    # `as` is Station's "**the tapped creature's** power": a name the ability's
    # effects read the tapped permanent back through. Also a property of the
    # cost rather than a test on a candidate, so lifted out beside
    # `total_power`.
    tap_name = tap_selector.pop("as", None) if tap_selector is not None else None
    if tap_selector is not None and "as" in (model.tap_permanents or {}):
        if not isinstance(tap_name, str) or not tap_name:
            raise DslError(
                f"{where}.cost.tap_permanents.as: a binding name, got {tap_name!r}"
            )
        if total_power is not None or int(tap_selector.get("count", 1) or 1) != 1:
            # "The tapped creature" is one creature. Crew and "tap five
            # Vampires" tap several, and a name bound to the first of them
            # would read one creature's power where the card meant nobody's.
            raise DslError(
                f"{where}.cost.tap_permanents.as: names *the* tapped permanent, so "
                f"the cost must tap exactly one -- no 'total_power', no 'count' above 1"
            )
    validate_selector(tap_selector, f"{where}.cost.tap_permanents")
    if total_power is not None:
        if not isinstance(total_power, int) or total_power < 1:
            raise DslError(
                f"{where}.cost.tap_permanents.total_power: crew N is a positive "
                f"integer, got {total_power!r}"
            )
        if "count" in (tap_selector or {}):
            # Two different questions -- "how many" and "how much power" -- and
            # a card giving both would be paid by whichever the code checked
            # first, which is not something the printed line ever says.
            raise DslError(f"{where}.cost.tap_permanents: give 'count' or 'total_power', not both")
    if model.mana_reduction is not None:
        if not model.mana:
            # "Costs {3} less" with no mana half to take it off. Clamped at zero,
            # so it would load clean and do nothing at all.
            raise DslError(f"{where}.cost: 'mana_reduction' needs a 'mana' cost to reduce")
        _validate_cost_reduction(
            model.mana_reduction, f"{where}.cost.mana_reduction", activated=True
        )
    if model.discard_selector is not None and not (model.discard or model.discard_x):
        raise DslError(
            f"{where}: 'discard_selector' needs a 'discard' count or 'discard_x' to narrow"
        )
    if model.tap_permanents is not None and "tapped" in model.tap_permanents:
        # The pool forces `tapped: False` -- "untapped" is part of every printed
        # line of this shape, and a cost that could re-tap something already
        # tapped is free. Spelling it in the card would read as a knob that
        # works, so it is refused rather than overridden in silence.
        raise DslError(
            f"{where}.cost.tap_permanents: 'tapped' is implied and may not be set; "
            f"this cost always taps untapped permanents"
        )
    if model.untap_permanents is not None:
        if "tapped" in model.untap_permanents:
            # The mirror guard, for the mirror reason: the pool forces
            # `tapped: True`, "tapped" is in every printed line of this shape,
            # and a cost that could "untap" an untapped creature costs nothing.
            raise DslError(
                f"{where}.cost.untap_permanents: 'tapped' is implied and may not be "
                f"set; this cost always untaps tapped permanents"
            )
        if "total_power" in model.untap_permanents:
            # Crew is `tap_permanents`', and it is a printed sum -- "total power
            # 3 or greater". Nothing printed unbends a board by power, so this
            # is refused rather than accepted and silently ignored.
            raise DslError(
                f"{where}.cost.untap_permanents: 'total_power' is crew's and belongs "
                f"to 'tap_permanents'; give a 'count'"
            )
        validate_selector(model.untap_permanents, f"{where}.cost.untap_permanents")
    if model.remove_counters_from_among is not None:
        among = dict(model.remove_counters_from_among)
        count = among.pop("count", None)
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            # "Remove three counters from among..." always prints the number,
            # and a default of one would load a strictly cheaper card.
            raise DslError(
                f"{where}.cost.remove_counters_from_among: needs a positive integer "
                f"'count', got {count!r}"
            )
        if "counter" in among:
            # "Remove a +1/+1 counter from a creature you control": one named
            # kind, off whichever permanent the payer picks. Left out, any
            # kinds. `remove_counters` is the named kind off the source alone.
            kind = among.pop("counter")
            if not isinstance(kind, str) or not kind:
                raise DslError(
                    f"{where}.cost.remove_counters_from_among.counter: a counter "
                    f"kind, got {kind!r}"
                )
            validate_counter_kind(kind, f"{where}.cost.remove_counters_from_among.counter")
        validate_selector(among, f"{where}.cost.remove_counters_from_among")
    # One constructor for both spellings of a cost -- the model here, and the
    # raw mapping an optional effect's `pay` arrives as.  See `Cost.from_spec`.
    cost = Cost.from_spec(model.model_dump())
    assert cost is not None  # model_dump() is never None
    return cost


def _validate_choose_type(model, where: str, *, binds_spell: bool) -> None:
    """Load-time refusals for a ``choose_type`` cost -- Celestial Reunion's
    "choose a creature type and behold two creatures of that type".

    Each is a card that would load and do less than printed: a choice only a
    spell's additional cost keeps (`Game._cast` binds it on the stack item, and
    nothing else is handed a place to write it), a choice nothing pays a
    behold with, and a behold that names a literal type and so ignores it.
    """
    at = f"{where}.cost.choose_type"
    if model.choose_type not in CHOOSE_TYPE_AXES:
        raise DslError(f"{at}: one of {list(CHOOSE_TYPE_AXES)}, got {model.choose_type!r}")
    if not binds_spell:
        raise DslError(
            f"{at}: only a spell's 'additional_cost' (or one of its "
            f"'additional_cost_options') keeps the chosen type for its effects"
        )
    if model.behold is None or not names_chosen_type(model.behold):
        raise DslError(
            f"{at}: needs a 'behold' whose 'subtypes' is exactly "
            f'[{{"chosen_type_of": "self"}}] -- the creatures of the chosen type'
        )


def _validate_remove_counters_x(model, where: str, *, defines_x: bool) -> None:
    """Refuse a ``remove_counters_x`` that would load and mean something else.

    "Remove X storage counters from this land". `tap_x`'s refusals -- only an
    activated ability announces it, and one X per ability -- plus its own
    keys: ``counter`` (a kind) and ``from`` (a selector), nothing else, since
    X is the amount and the cost names no number of its own.
    """
    at = f"{where}.cost.remove_counters_x"
    spec = dict(model.remove_counters_x)
    if not defines_x:
        raise DslError(
            f"{where}.cost: 'remove_counters_x' is announced as an activated "
            f"ability is activated, and this is not one -- nothing else would ask for X"
        )
    if (
        "X" in str(model.mana or "").upper()
        or model.pay_life_x
        or model.loyalty_x
        or model.discard_x
        or model.sacrifice_x is not None
        or model.tap_x is not None
    ):
        raise DslError(
            f"{where}.cost: 'remove_counters_x' announces this ability's X, so the "
            f"cost may not carry a second X in 'mana', 'pay_life_x', 'loyalty_x', "
            f"'discard_x', 'sacrifice_x' or 'tap_x'"
        )
    unknown = set(spec) - {"counter", "from"}
    if unknown:
        raise DslError(
            f"{at}: takes only 'counter' (a kind) and 'from' (a selector); X is "
            f"the amount, announced as the ability is activated (got {sorted(unknown)})"
        )
    if "counter" in spec:
        kind = spec["counter"]
        if not isinstance(kind, str) or not kind:
            raise DslError(f"{at}.counter: a counter kind, got {kind!r}")
        validate_counter_kind(kind, f"{at}.counter")
    if "from" in spec:
        selector = spec["from"]
        if not isinstance(selector, Mapping):
            raise DslError(f"{at}.from: a selector over the battlefield, got {selector!r}")
        validate_selector(dict(selector), f"{at}.from")
    elif "counter" not in spec:
        # Off the source with no kind named: "Remove X counters from this" is
        # printed nowhere, and a typo dropping `counter` would turn Molten
        # Slagheap's storage counters into any counters at all.
        raise DslError(
            f"{at}: name the 'counter' kind taken off the source, or a 'from' "
            f"selector for the one permanent the payer picks"
        )


def _validate_sacrifice_parts(parts: list[Any], where: str, *, defines_x: bool) -> None:
    """Refuse a list-form ``sacrifice`` that would load and mean something else.

    "Sacrifice this artifact and thirteen Blood tokens": each part a selector
    with its own ``count``, met by permanents no other part takes
    (`costs.sacrifice_parts_payable`).
    """
    at = f"{where}.cost.sacrifice"
    if not defines_x:
        # Only `costs.can_pay`/`pay` read the parts. An additional cost to cast
        # is also counted by `casting.additional_cost_ceiling`, a ward or tax
        # price is offered by the opponent's AI, and a mana ability is tapped by
        # the solver -- none of which reads a list, so the cost would be
        # under-counted there while the card looked implemented.
        raise DslError(
            f"{at}: a list of parts is an activated ability's cost only; "
            f"nothing else pays a sacrifice of several distinct parts"
        )
    if len(parts) < 2:
        raise DslError(
            f"{at}: a list names two or more distinct parts; one part is the "
            f"plain selector form"
        )
    for i, part in enumerate(parts):
        if not isinstance(part, Mapping):
            raise DslError(f"{at}[{i}]: each part is a selector, got {part!r}")
        if "as" in part:
            # `as` names *the* sacrificed permanent; with several parts there
            # is no one permanent the name would mean.
            raise DslError(
                f"{at}[{i}]: 'as' names the one permanent a single sacrifice "
                f"takes, and a cost of several parts has none"
            )
        count = part.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise DslError(f"{at}[{i}].count: a positive whole number, got {count!r}")
        validate_selector(dict(part), f"{at}[{i}]")


def _validate_put_counters(spec: Mapping[str, Any], where: str, *, defines_x: bool) -> None:
    """``put_counters``: a named kind and a positive literal, on an activated ability.

    Every refusal is a card that would load clean and be wrong. A missing
    ``counter`` is a tally of nothing; a zero or negative ``amount`` is a cost
    that charges nothing (or removes, which is ``remove_counters``' sentence);
    and anywhere but an activated ability's cost there is no permanent of the
    ability's own to put the counter on -- an additional cost to cast has a
    spell for a source.
    """
    at = f"{where}.cost.put_counters"
    if not defines_x:
        raise DslError(
            f"{at}: puts counters on the ability's own permanent, so it is a cost "
            f"of an activated ability only"
        )
    unknown = set(spec) - {"counter", "amount"}
    if unknown:
        raise DslError(f"{at}: unknown keys {sorted(unknown)}; give 'counter' and 'amount'")
    if "counter" not in spec:
        raise DslError(f"{at}: needs the 'counter' kind it puts on the source")
    validate_counter_kind(spec["counter"], f"{at}.counter")
    amount = spec.get("amount", 1)
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1:
        raise DslError(f"{at}.amount: a positive integer, got {amount!r}")


#: The five colours, as single-symbol production tuples. The static superset a
#: reflecting mana ability advertises before the board narrows it.
_ANY_COLOR_OPTIONS: tuple[tuple[int, ...], ...] = tuple(
    parse_mana_production(f"{{{sym}}}") for sym in ("W", "U", "B", "R", "G")
)

#: The five colours **and colorless** -- the superset a reflecting ability that
#: prints "any **type**" advertises instead. Reflecting Pool, Horizon of
#: Progress, Naga Vitalist. 106.1b names six types of mana and colorless is one
#: of them, so "any type" is the five-colour list plus ``{C}`` and nothing else:
#: it is a wider *type* list, not a wider *question*, and the board still
#: decides which of the six survive.
_ANY_TYPE_OPTIONS: tuple[tuple[int, ...], ...] = (
    *_ANY_COLOR_OPTIONS,
    parse_mana_production("{C}"),
)


def _split_mana_rider(
    effects: list[dict[str, Any]], where: str
) -> tuple[list[dict[str, Any]], tuple[Mapping[str, Any], ...]]:
    """``(the mana half, the rider)``.

    The rider is the run of effects after the mana, so the printed order is the
    order they happen in. The mana half must come first and must not be empty:
    an "ability" whose every effect is a rider is not a mana ability at all, and
    accepting one would put an ordinary activated ability inside cost payment.
    """
    split = 0
    for effect in effects:
        op = effect.get("op") if isinstance(effect, Mapping) else None
        if op not in ("add_mana", "choose_mode"):
            break
        split += 1
    mana, rider = effects[:split], effects[split:]
    for effect in mana:
        if isinstance(effect, Mapping) and "mana_restriction" in effect:
            # A mana ability's restriction belongs to the *ability*: it is
            # compiled onto `Ability.mana_restriction` and read by
            # `costs.mana_sources`, which withholds the untapped source before
            # the mana is ever made. Written on the `add_mana` instead it would
            # be read by nobody -- `activate_mana_ability` adds the parsed
            # symbols rather than running this effect -- and the card would ship
            # with the restriction silently dropped.
            raise DslError(
                f"{where}: a mana ability's 'mana_restriction' belongs on the ability, "
                f"not on its 'add_mana' -- the effect is never run, so a restriction "
                f"written here would be read by nobody"
            )
    for i, effect in enumerate(rider):
        op = effect.get("op") if isinstance(effect, Mapping) else None
        if op not in MANA_RIDER_OPS:
            raise DslError(
                f"{where}: mana abilities may only contain 'add_mana' (or a single "
                f"'choose_mode' of them), optionally followed by a rider from "
                f"{sorted(MANA_RIDER_OPS)} -- got {op!r} at effects[{split + i}]"
            )
        trigger = effect.get("trigger") if op == "delayed_trigger" else None
        if isinstance(trigger, Mapping) and (set(trigger) & {"subject", "recipient"}):
            # A mana ability has no targets and no bindings, so "that
            # creature" names nothing at activation and the subscription would
            # be installed scoped to nobody -- a card that never fires.
            raise DslError(
                f"{where}: a mana ability's delayed_trigger rider cannot scope its "
                f"trigger to a 'subject' or 'recipient' -- the activation has no "
                f"object to name"
            )
    return mana, tuple(rider)


def _mana_options(effects: list[dict[str, Any]], where: str) -> tuple[tuple[int, ...], ...]:
    """Flatten a mana ability's effects into every 6-tuple it could produce."""
    if len(effects) == 1 and effects[0].get("op") == "choose_mode":
        options = []
        for mode in effects[0].get("modes", []):
            options.append(_sum_mana(mode.get("effects", []), where))
        if not options:
            raise DslError(f"{where}: modal mana ability has no modes")
        return tuple(options)
    return (_sum_mana(effects, where),)


def _chosen_color_or_fixed(
    effects: list[dict[str, Any]], where: str
) -> tuple[tuple[int, ...], ...] | None:
    """The fixed options of "Add {R} or one mana of the chosen color", or ``None``.

    The Thriving lands. ``None`` means the ability is not this shape -- a
    ``choose_mode`` with a ``{"chosen_color_of": "self"}`` mode -- and the caller
    reads it some other way. Otherwise the shape is held exactly: every mode is
    one ``add_mana``, exactly one of them names the chosen colour, at least one
    names a fixed symbol, and none carries an ``amount``. The chosen-colour mode
    is answered live by `costs.mana_options_of`, so it is not among the options
    returned here; the fixed ones are, in the order the modes print them.
    """
    if len(effects) != 1 or effects[0].get("op") != "choose_mode":
        return None
    modes = list(effects[0].get("modes") or ())
    if not any(
        isinstance(e, Mapping) and isinstance(e.get("mana"), Mapping)
        for mode in modes
        for e in mode.get("effects") or ()
    ):
        return None
    fixed: list[tuple[int, ...]] = []
    chosen = 0
    for i, mode in enumerate(modes):
        at = f"{where}.modes[{i}]"
        mode_effects = list(mode.get("effects") or ())
        for e in mode_effects:
            if isinstance(e, Mapping) and "amount" in e:
                raise DslError(
                    f"{at}: an 'amount' is not read on a fixed-or-chosen-colour mana "
                    f"ability -- each mode adds one mana"
                )
        if len(mode_effects) == 1 and isinstance(mode_effects[0].get("mana"), Mapping):
            chosen += 1
            continue
        # A mode summing the chosen colour with another symbol reaches
        # `_sum_mana`, which refuses it.
        fixed.append(_sum_mana(mode_effects, at))
    if chosen != 1:
        raise DslError(
            f"{where}: a fixed-or-chosen-colour mana ability has exactly one "
            f'{{"chosen_color_of": "self"}} mode, not {chosen}'
        )
    if not fixed:
        raise DslError(
            f"{where}: a choose_mode whose only mode is the chosen colour is the "
            f"plain chosen-colour ability -- write the 'add_mana' on its own"
        )
    return tuple(fixed)


def _validate_mana_amount(amount: Any, where: str, *, takes_x: bool = False) -> None:
    """A mana ability's ``amount``: read at activation, so nothing it cannot see.

    ``takes_x`` is a cost that announces X by what it takes (`Cost.takes_x`,
    "Tap X untapped tokens"): that X is announced by `Game._activate_mana`
    before the mana is made, so it is the one X a mana ability may read.
    """
    validate_value(amount, where)
    if isinstance(amount, str) and amount == "x":
        if takes_x:
            return
        raise DslError(f"{where}: a mana ability has no X to read")
    if not isinstance(amount, Mapping):
        return
    bad = (MANA_AMOUNT_FORBIDDEN - {"x"} if takes_x else MANA_AMOUNT_FORBIDDEN) & set(amount)
    if bad:
        raise DslError(
            f"{where}: a mana ability is activated during payment, with no X, "
            f"targets, bindings or loop -- {sorted(bad)} would always read 0"
        )


def _bindings_read(tree: Any) -> set[str]:
    """Every ``{"binding": name}`` a value expression reads, however deep."""
    if isinstance(tree, Mapping):
        found = {str(tree["binding"])} if isinstance(tree.get("binding"), str) else set()
        for value in tree.values():
            found |= _bindings_read(value)
        return found
    if isinstance(tree, (list, tuple)):
        return set().union(*(_bindings_read(v) for v in tree)) if tree else set()
    return set()


def check_mana_amount_bindings(
    amount: Any, cost: Any, where: str, *, split: bool = False
) -> None:
    """A mana ability's amount may read only what its own cost names as paid.

    "Add an amount of {B} equal to the sacrificed creature's mana value" --
    Illuminor Szeras, ``{"mana_value_of": {"binding": "sacrificed"}}`` over a
    `sacrifice` cost with ``as: "sacrificed"``. `Game._activate_mana` hands the
    names `pay` wrote to `costs.mana_amount`, and nothing else binds anything on
    that path, so any other name would read 0 for ever while the card looked
    implemented. A split ability is refused outright: its compositions are
    offered before the cost is paid (`legality._mana_option_indices`), so there
    is no binding yet to size them by.
    """
    names = _bindings_read(amount)
    if not names:
        return
    bound = cost.binding_names() if cost is not None else frozenset()
    unbound = sorted(names - bound)
    if unbound:
        raise DslError(
            f"{where}.amount: a mana ability's amount reads only what its own cost "
            f"names with 'as' ({sorted(bound)}); {unbound} is bound by nothing"
        )
    if split:
        raise DslError(
            f"{where}.amount: a split mana ability offers its combinations before "
            f"the cost is paid, so its size cannot read what the cost names"
        )


def _sum_mana(effects: list[dict[str, Any]], where: str) -> tuple[int, ...]:
    total = [0] * 6
    for effect in effects:
        if effect.get("op") != "add_mana":
            raise DslError(
                f"{where}: mana abilities may only contain 'add_mana' "
                f"(or a single 'choose_mode' of them), got {effect.get('op')!r}"
            )
        if effect.get("persists_until_end_of_turn"):
            # A real mana ability never runs its effects: `mana_options_of`
            # reads the symbols at load time and `activate_mana_ability` adds
            # them itself, which is what keeps activation inside cost payment
            # decision-free. So the rider would be read by nobody and the
            # printed promise would simply vanish. Refused here rather than
            # honoured, because honouring it means teaching cost payment to run
            # effects -- and no printed card asks for that: Omnath and Upwelling
            # say it as a static about *all* your mana, not about a pip.
            raise DslError(
                f"{where}: 'persists_until_end_of_turn' is not read inside a mana "
                f"ability -- its mana is added from the parsed symbols, not by "
                f"running this effect"
            )
        if isinstance(effect.get("mana"), Mapping):
            # `{"chosen_color_of": "self"}` is one symbol whose colour is not
            # known at load time, so it cannot be summed with anything. It is
            # the whole ability, or a mode of its own beside fixed symbols, and
            # both shapes are read by branches in `_build_ability` before
            # anything reaches here.
            raise DslError(
                f"{where}: a chosen-colour 'add_mana' must be the mana ability's "
                f"only effect, or the only effect of one mode beside fixed-symbol "
                f"modes -- it cannot be summed with another symbol"
            )
        for i, v in enumerate(parse_mana_production(str(effect.get("mana", "")))):
            total[i] += v
    if not any(total):
        raise DslError(f"{where}: mana ability produces no mana")
    return tuple(total)


def _mana_amount(
    effects: list[dict[str, Any]], where: str, *, takes_x: bool = False
) -> Mapping[str, Any] | None:
    """The ``amount`` on a variable mana ability -- "Add {G} for each ...".

    Deliberately narrow. The amount scales *one* symbol tuple, so a card that
    carried one would be ambiguous if it also summed several `add_mana`s or
    offered modes: "for each counter" would have no single thing to multiply.
    One `add_mana`, or no amount at all.
    """
    carriers = [e for e in effects if isinstance(e, Mapping) and "amount" in e]
    if not carriers:
        return None
    if len(effects) != 1:
        raise DslError(
            f"{where}: a mana ability with an 'amount' must be a single 'add_mana' "
            f"-- there is otherwise no one symbol for the amount to scale"
        )
    amount = carriers[0]["amount"]
    _validate_mana_amount(amount, f"{where}.amount", takes_x=takes_x)
    return dict(amount) if isinstance(amount, Mapping) else amount


def _mana_grant(spec: Any, is_mana_ability: bool, where: str) -> ManaKeywordGrant | None:
    """ "…it gains haste until end of turn" compiled to a `ManaKeywordGrant`.

    ``{"keywords": ["haste"], "spell_types": ["Creature"]}`` -- Arena of Glory.
    ``spell_types`` is optional and narrows **who is given the keywords**, which
    is the whole difference from `_mana_restriction` above: that one narrows what
    the mana may be spent on at all, and this mana buys anything.

    Every name is checked here rather than at the pip, for the reason the
    restriction grammar is compiled at load time: a misspelt keyword would
    otherwise be a rider that matches nothing, which reads on the board as a
    land whose second ability is strictly worse than its first.
    """
    if spec is None:
        return None
    if not is_mana_ability:
        # It rides the mana, so on an ability that makes none it would load and
        # never be read -- `mana_uncounterable`'s refusal, for its reason.
        raise DslError(f"{where}: 'mana_grant' needs 'is_mana_ability'")
    if not isinstance(spec, Mapping):
        raise DslError(f"{where}: 'mana_grant' is an object with 'keywords'")
    unknown = set(spec) - {
        "keywords",
        "spell_types",
        "commander_only",
        "enters_with_command_zone_casts",
    }
    if unknown:
        raise DslError(f"{where}: 'mana_grant' has unknown keys {sorted(unknown)}")
    commander_only = spec.get("commander_only", False)
    if not isinstance(commander_only, bool):
        raise DslError(f"{where}: 'mana_grant.commander_only' is true or false")
    # Opal Palace: "…it enters with a number of additional +1/+1 counters on
    # it equal to the number of times it's been cast from the command zone
    # this game". A counter kind; the number is the rules' and not the card's.
    by_casts = spec.get("enters_with_command_zone_casts")
    if by_casts is not None:
        if not isinstance(by_casts, str) or not by_casts:
            raise DslError(
                f"{where}: 'mana_grant.enters_with_command_zone_casts' names a "
                f"counter kind, e.g. '+1/+1'"
            )
        if not commander_only:
            # Only a commander has been cast from the command zone, so on any
            # other spell the count is 0 and the rider is a sentence that does
            # nothing -- the printed one asks it only of your commander.
            raise DslError(
                f"{where}: 'mana_grant.enters_with_command_zone_casts' needs "
                f"'commander_only'"
            )
    raw = spec.get("keywords", [] if by_casts is not None else None)
    if not isinstance(raw, list) or (not raw and by_casts is None):
        raise DslError(
            f"{where}: 'mana_grant' needs a non-empty 'keywords' list -- a rider "
            f"that grants nothing is a sentence the card does not print"
        )
    keywords: list[str] = []
    for name in raw:
        keyword = KEYWORD_ALIASES.get(str(name), str(name))
        if keyword not in KNOWN_KEYWORDS:
            raise DslError(f"{where}: 'mana_grant' has unknown keyword {name!r}")
        keywords.append(keyword)
    refuse_numbered_grant(keywords, f"{where}: 'mana_grant'")
    types: list[str] = []
    for name in spec.get("spell_types") or []:
        # Checked against the card types as `chars().types` spells them --
        # `costs.pay_mana` intersects the two sets directly, so a lowercased
        # "creature" here would silently match no spell ever cast.
        if str(name) not in KNOWN_TYPES:
            raise DslError(f"{where}: 'mana_grant' has unknown card type {name!r}")
        types.append(str(name))
    return ManaKeywordGrant(
        keywords=tuple(keywords),
        spell_types=tuple(types),
        commander_only=commander_only,
        command_zone_cast_counters=by_casts,
    )
