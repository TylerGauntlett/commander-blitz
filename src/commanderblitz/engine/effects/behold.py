"""Behold (Tarkir: Dragonstorm, Lorwyn Eclipsed): the pool and the reveal.

Its hand half is a cost of its own, older than behold: "As an additional cost
to cast this spell, **reveal a Dinosaur card from your hand** or pay {1}"
(Thunderherd Migration, the Ixalan and Lorwyn cycles). That is
`reveal_pool`, the same walk over the payer's own hand with no permanent
offered, so a Dinosaur already on the battlefield never pays it.

"To behold a Dragon, choose a Dragon you control or reveal a Dragon card from
your hand." One action with two sources, used in two places: the ``behold`` op
("When Sarkhan enters, you may behold a Dragon. If you do, …") and the
``behold`` cost ("As an additional cost to cast this spell, behold a Dragon or
pay {1}"). Both build the pool and announce the choice here, so the op and the
cost cannot disagree about what may be beheld.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ..characteristics import chars, off_battlefield_face
from ..enums import SUBTYPE_CLASS
from ..errors import DslError
from .context import EffectContext
from .selectors import matches, resolve_pool, validate_selector

if TYPE_CHECKING:  # pragma: no cover
    from ..state import GameState

#: Keys a behold selector may not carry, because the action fixes them: the
#: battlefield half is always "you control", and the hand half is always the
#: beholder's own hand. ``count`` is how many are beheld, not a filter.
IMPLIED_KEYS = frozenset({"zone", "controller", "count"})

#: The one axis a ``choose_type`` cost chooses on. "Choose a creature type
#: and behold two creatures of that type" is the only printing.
CHOOSE_TYPE_AXES = ("creature_type",)

#: The selector entry a ``choose_type`` cost's behold names its type with --
#: the same spelling every other "of the chosen type" reader uses.
CHOSEN_TYPE_ENTRY = {"chosen_type_of": "self"}


def names_chosen_type(selector: Mapping[str, Any]) -> bool:
    """Is this behold selector's ``subtypes`` exactly "the chosen type"?"""
    entries = selector.get("subtypes")
    return (
        isinstance(entries, list | tuple)
        and len(entries) == 1
        and isinstance(entries[0], Mapping)
        and dict(entries[0]) == CHOSEN_TYPE_ENTRY
    )


def with_chosen_type(selector: Mapping[str, Any], creature_type: str) -> dict[str, Any]:
    """The behold selector with the type chosen while paying written in.

    Substituted literally rather than left for `resolve_chosen_subtypes`,
    because that reads the *source's* `chosen_type`, and while the cost is
    being paid the source is a spell that has chosen nothing yet -- the choice
    lives on the stack item until the spell resolves.
    """
    return {**selector, "subtypes": [creature_type]}


def _subtypes(state: GameState, oid: int) -> frozenset[str]:
    """The subtypes `selectors.matches` tests a behold candidate's against:
    derived on the battlefield, the face the type grants leave in a hand."""
    obj = state.objects[oid]
    if obj.on_battlefield:
        return chars(state, oid).subtypes
    return frozenset(off_battlefield_face(state, obj).subtypes)


def chosen_type_counts(
    state: GameState, pid: int, selector: Mapping[str, Any], source_oid: int | None
) -> dict[str, int]:
    """For each creature type, how many objects a ``choose_type`` behold of
    that type could take: `behold_pool` with the chosen-type entry left out,
    counted by each candidate's creature types.

    One walk of the pool rather than one `behold_pool` per type in the game:
    legality asks this on every cast line, and a changeling alone is a
    candidate for every creature type there is. Exact, because the selector
    with a type written in is the selector without one plus that type as an
    any-of, and the subtypes counted are the ones `matches` reads.
    """
    base = {k: v for k, v in selector.items() if k != "subtypes"}
    counts: dict[str, int] = {}
    for oid in behold_pool(state, pid, base, source_oid, exclude_source=True):
        for sub in _subtypes(state, oid):
            if SUBTYPE_CLASS.get(sub, "Creature") == "Creature":
                counts[sub] = counts.get(sub, 0) + 1
    return counts


def payable_types(
    state: GameState, pid: int, selector: Mapping[str, Any], source_oid: int | None
) -> list[str]:
    """The creature types a ``choose_type`` behold could be paid with, sorted.

    Only these are offered: 601.2h lets a player begin paying only a cost they
    can pay, and a type with too few creatures would be a choice that leaves
    the cast unpayable halfway through.
    """
    need = behold_count(selector)
    return sorted(
        t for t, n in chosen_type_counts(state, pid, selector, source_oid).items() if n >= need
    )


def behold_pool(
    state: GameState,
    pid: int,
    selector: Mapping[str, Any],
    source_oid: int | None,
    *,
    exclude_source: bool = False,
) -> list[int]:
    """Every object ``pid`` could behold: matching permanents they control, then
    matching cards in their own hand.

    Only the beholder's own hand is walked, rather than a ``zone: "hand"``
    selector resolved over every player, for `costs._hand_exile_pool`'s reason:
    the hand is hidden, and an opponent's card must never become a choice.

    ``exclude_source`` is the cost's rule (601.2a): a spell is on the stack
    before its costs are paid, so a Kinsbaile Aspirant still in hand while
    legality prices the cast cannot behold itself. The op leaves it off,
    because a permanent beholding "a Dragon you control" may choose itself.
    """
    spec = {k: v for k, v in selector.items() if k not in IMPLIED_KEYS}
    ctx = EffectContext(state=state, controller=pid, source_oid=source_oid)
    permanents = resolve_pool(ctx, {**spec, "zone": "battlefield", "controller": "you"})
    hand_spec = {**spec, "zone": "hand"}
    in_hand = [oid for oid in state.players[pid].hand if matches(ctx, oid, hand_spec)]
    pool = permanents + [oid for oid in in_hand if oid not in permanents]
    if exclude_source and source_oid is not None:
        pool = [oid for oid in pool if oid != source_oid]
    return pool


def reveal_pool(
    state: GameState,
    pid: int,
    selector: Mapping[str, Any],
    source_oid: int | None,
) -> list[int]:
    """Every card ``pid`` could reveal from their own hand to pay a
    ``reveal_from_hand`` cost: `behold_pool`'s hand half alone, the source
    excluded (601.2a), because the printed cost names only the hand."""
    spec = {k: v for k, v in selector.items() if k not in IMPLIED_KEYS}
    ctx = EffectContext(state=state, controller=pid, source_oid=source_oid)
    hand_spec = {**spec, "zone": "hand"}
    return [
        oid
        for oid in state.players[pid].hand
        if oid != source_oid and matches(ctx, oid, hand_spec)
    ]


def behold_count(selector: Mapping[str, Any]) -> int:
    """How many objects the action beholds -- "behold **three** Elementals"."""
    return max(1, int(selector.get("count", 1) or 1))


def announce_beheld(
    state: GameState, pid: int, oids: Sequence[int], source_oid: int | None
) -> None:
    """Reveal the beheld cards that came from hand; a chosen permanent is
    already public and shows nothing new.

    A real reveal, so it is the same ``reveal`` event the ``reveal``
    op emits: every seat learns the card, which is the information the action
    costs the beholder.
    """
    hand = state.players[pid].hand
    shown = [state.objects[o].def_id for o in oids if o in hand and o in state.objects]
    if shown:
        state.emit("reveal", player=pid, source=source_oid, cards=shown)


def validate_behold_selector(selector: Any, where: str, *, reveal: bool = False) -> None:
    """Load-time refusals for a behold selector, shared by the op and the cost,
    and for a ``reveal_from_hand`` cost's (``reveal=True``).

    It must say *what* is beheld -- a behold of anything is no printed card --
    and may not carry ``zone`` or ``controller``, which the action fixes (a
    written one would read as a knob and be overwritten in silence). ``count``
    is a positive integer.
    """
    noun, fixed = (
        ("reveal_from_hand", "a card in your own hand")
        if reveal
        else ("behold", "a permanent you control or a card in your own hand")
    )
    if not isinstance(selector, Mapping) or not selector:
        raise DslError(
            f"{where}: {noun} needs a selector naming what is revealed, "
            f'e.g. {{"subtypes": ["Dragon"]}}'
        )
    for key in ("zone", "controller"):
        if key in selector:
            raise DslError(f"{where}: '{key}' is implied -- {noun} is always {fixed}")
    count = selector.get("count", 1)
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise DslError(f"{where}.count: a positive integer, got {count!r}")
    validate_selector({k: v for k, v in selector.items() if k != "count"}, where)
