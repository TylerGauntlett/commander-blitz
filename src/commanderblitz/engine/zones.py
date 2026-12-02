"""Zone changes -- the one place objects move between zones.

Everything that removes a card from one zone and puts it in another goes through
:func:`move_object`, so enters/leaves/dies triggers, permanent-state resetting,
the commander zone-change replacement and characteristic-cache invalidation all
happen in exactly one place.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from . import sagas
from .carddef import CardDef, Cost
from .characteristics import (
    aura_controllers,
    chars,
    keyword_as_it_enters,
    player_protected_from,
    protected_from,
)
from .effects import execute
from .effects.conditions import evaluate_condition
from .effects.context import EffectContext, ask_mode, ask_objects, ask_player, ask_yes_no
from .effects.selectors import matches, resolve_pool, select_players
from .effects.values import evaluate_value, object_mana_value
from .enums import Keyword, Zone
from .events import EventType
from .mana import OTHER_PAYMENT
from .objects import FINALITY, NO_MANA_BY_COLOR, GameObject
from .player_statics import counter_placement_replacements, counters_prohibited
from .structs import CONVOKED_BINDING, CastThisWayLink, LastKnown
from .temp_effects import end_redirects_to, end_source_bound
from .triggers import delayed_watches_departure, fire

if TYPE_CHECKING:  # pragma: no cover
    from .state import GameState

#: Zones a commander may be redirected to the command zone from.
COMMANDER_REPLACED_ZONES = frozenset({Zone.GRAVEYARD, Zone.EXILE, Zone.HAND, Zone.LIBRARY})


def move_object(
    state: GameState,
    oid: int,
    to_zone: Zone,
    *,
    to_player: int | None = None,
    to_top: bool = False,
    to_index: int | None = None,
    tapped: bool = False,
    cause: str = "",
    by: int | None = None,
    as_face: str | None = None,
    enters_with: Mapping[str, int] | None = None,
) -> GameObject:
    """Move an object to another zone, firing every consequent event.

    ``to_player`` defaults to the object's *owner*, which is where cards always
    go in Commander (a card put into "its owner's graveyard" never lands in
    someone else's).

    ``to_index`` is a **library position**, counted from the top with 0 meaning
    the top card -- "into its owner's library second from the top" (Hinder) and
    "fourth from the top" (Lost to Legend).  It outranks ``to_top``, which is
    the same thing said as a boolean and is kept because thirty-odd callers say
    it.  Ignored for every zone but a library: a graveyard and an exile are
    unordered piles as far as any rule the engine models is concerned.

    ``cause`` says *how* the object moved and ``by`` says *what moved it* -- the
    resolving spell or ability, or the creature that dealt the killing blow.
    Both ride on the ``ZONE_CHANGE`` event and are for the log and the client's
    exit animation, which otherwise cannot say more than that a card vanished.
    Neither is on ``DIES`` or ``LEAVES_BATTLEFIELD``: nothing reads them there,
    and a new key in a *fired* event's data can collide with a card's trigger
    bindings.

    ``as_face`` is ``"front"`` or ``"back"`` and says which face a double-faced
    permanent **arrives** as -- "return it to the battlefield transformed"
    (Joshua, Phoenix's Dominant) and "return it to the battlefield (front face
    up)" on the other side of the same card. It has to be a parameter here and
    cannot be set by the caller afterwards, twice over: `reset_permanent_state`
    clears `transformed` on the way in, and the arriving face is what every
    enters-replacement and enters-trigger must see -- a Saga's lore counter is a
    replacement on the back face, so a permanent that turned over one line later
    would already have entered as something else.

    ``enters_with`` is counters the **effect moving it** says it enters with --
    "If that card has mana value 3 or less, it enters with three additional
    +1/+1 counters on it" (Turntimber Symbiosis). A parameter for `as_face`'s
    reason: an "enters with" is a replacement on the arrival (614.1c), so it is
    put on in `_enter_battlefield` with the card's own printed ones as one
    placement (122.6), and a caller adding them after the move would have had
    the permanent on the battlefield at its printed size first. Ignored unless
    the object actually arrives -- an arrival replaced to a graveyard enters
    with nothing.
    """
    obj = state.objects[oid]
    from_zone = obj.zone
    card = state.card_of(obj)
    owner = obj.owner
    target_player = owner if to_player is None else to_player
    # Resolved now rather than at emit time: a creature that traded in combat is
    # moved in the same state-based-actions pass as the thing it killed, so by
    # the time the event goes out the culprit may itself be out of `objects`.
    # The client needs a card id it can turn into a printed name either way.
    by_card = _card_id_of(state, by)

    # -- "if this artifact would enter … instead" (614.1a) ------------------
    # Mox Diamond. The only replacement in the DSL that replaces the **arrival
    # itself** rather than decorating a permanent that is already arriving, so
    # it is the only one that cannot live in `_enter_battlefield`: by the time
    # that function runs the object is on the battlefield, every enters trigger
    # is about to see it, and the card says it was never there.
    #
    # The question was asked a moment ago by `offer_enters_replacement`, which
    # left its answer on the object; this reads it. An arrival that got here
    # without being asked counts as unpaid -- see the field's note.
    #
    # Before the commander replacement below on purpose: 903.9a replaces the
    # *new* destination, so a commander Mox that was not paid for is redirected
    # to a graveyard here and then to the command zone there, which is the two
    # replacements applied in the order the rules apply them.
    if to_zone is Zone.BATTLEFIELD and from_zone is not Zone.BATTLEFIELD:
        replaced = _arrival_replacement(card)
        paid = obj.enters_replacement_paid
        obj.enters_replacement_paid = False
        # 707.2: a permanent put onto the battlefield face down has no
        # abilities at all, so it has no replacement either. `face_down` is
        # written *after* the move by both routes -- `stack._place_after_resolution`
        # for a morph and `ops_counters.op_manifest` for a manifest -- so the
        # flag cannot be read here and the two are named instead.
        face_down = obj.pending_face_down or cause == "manifest"
        if replaced is not None and not paid and not face_down:
            to_zone = Zone(str(replaced.get("instead_zone", "graveyard")))
            target_player = owner
            # Overwritten rather than defaulted: "resolved" is how the card got
            # here and no longer how it is leaving, and the log line a player
            # needs is the one saying the arrival was replaced.
            cause = "enters_replaced"

    # -- "if a nontoken creature an opponent controls would die, instead…" --
    # Kalitas, Traitor of Ghet. **Before** the commander replacement below,
    # unlike `replace_graveyard`, because here the order shows: 903.9a moves a
    # commander to the command zone *after* it has been exiled, so an
    # opponent's commander dying under Kalitas is exiled, Kalitas's controller
    # gets the Zombie, and the commander still goes home -- the redirect below
    # takes exile as readily as a graveyard. Ordered after it, the commander
    # would never be dying and the Zombie would be lost.
    #
    # Only a death: battlefield to graveyard, as asked. The creature does not
    # die (614.6), so `DIES` below never fires for it.
    dies_rider: tuple[int, int, tuple[str, ...]] | None = None
    if from_zone is Zone.BATTLEFIELD and to_zone is Zone.GRAVEYARD:
        replaced_dies = _dies_replacement(state, obj, card)
        if replaced_dies is not None:
            to_zone, dies_rider = replaced_dies
            target_player = owner
            cause = cause or "dies_replaced"

    # -- commander zone-change replacement (rule 903.9a) --------------------
    # Simplification: the owner always chooses the command zone.  Documented in
    # docs/rules-coverage.md; it is what a player picks in practice, and it keeps
    # zone changes out of the decision system entirely.
    if obj.is_commander and not obj.is_token and to_zone in COMMANDER_REPLACED_ZONES:
        to_zone = Zone.COMMAND
        target_player = owner
        cause = cause or "commander_replacement"

    # -- "if a card or token would be put into a graveyard, exile it instead" --
    # Rest in Peace, Leyline of the Void, Planar Void. The **fifth** named hook
    # on the replacement whitelist `docs/rules-coverage.md` describes, and not the
    # start of a rule-616 system: there is still no event object and no
    # "replaced by" chain, and a replacement of anything other than these five
    # remains engine work.
    #
    # Gated on `to_zone` **alone**, where `dies_to` below is also gated on
    # `from_zone is Zone.BATTLEFIELD`. That is the printed difference: "from
    # anywhere" catches a milled card, a discard, a countered or resolved spell
    # leaving the stack, a token that dies, a card put there from exile or the
    # command zone, and a permanent dying -- for every player at once.
    #
    # **After the commander replacement above, which therefore wins.** 616.1
    # gives the choice between two applicable replacements to the affected
    # player, and the engine does not ask -- it already does not ask for the
    # commander case, which `rules-coverage.md` records as "the owner always
    # chooses the command zone". A commander dying under Rest in Peace goes to
    # the command zone, which is what a player picks in practice; by the time
    # this runs `to_zone` is no longer a graveyard, so this hook simply does not
    # apply. Ordered the other way round it would exile people's commanders.
    if to_zone is Zone.GRAVEYARD:
        redirect = _graveyard_replacement(state, obj, card)
        if redirect is not None:
            to_zone = redirect
            target_player = owner
            cause = cause or "graveyard_replaced"

    # -- "if it would die this turn, exile it instead" ----------------------
    # Gallifrey Falls, Anger of the Gods, the whole exile-wrath family. Applied
    # here rather than in `destroy` because the printed word is **die**, which
    # is broader than "be destroyed": a creature sacrificed, or one whose
    # toughness went to zero, has also died, and neither of those routes through
    # `destroy` at all. This is the single funnel every one of them shares.
    #
    # After the commander replacement above, which outranks it: a commander that
    # would be exiled instead of dying still goes to the command zone if its
    # owner says so (903.9a replaces the *new* destination, not the old one).
    if (
        obj.dies_to
        and from_zone is Zone.BATTLEFIELD
        and to_zone is Zone.GRAVEYARD
    ):
        to_zone = Zone(obj.dies_to)
        target_player = owner

    # "If a permanent with a finality counter on it would be put into a
    # graveyard from the battlefield, exile it instead" (122.1g) -- Shuri's
    # Fabricator. On the counter rather than the card, so it works on whatever
    # carries one and `move_counters` and `proliferate` need nothing. The
    # counter is read, never spent: one is as good as five. Gated like
    # `dies_to` -- battlefield to graveyard -- and for the same reason placed
    # after the commander replacement, which leaves nothing here to replace.
    # `_dies_replacement` defers to it as the affected player's own (616.1).
    if (
        from_zone is Zone.BATTLEFIELD
        and to_zone is Zone.GRAVEYARD
        and obj.counter(FINALITY) > 0
    ):
        to_zone = Zone.EXILE
        target_player = owner
        cause = cause or "graveyard_replaced"

    # "…or **if it would leave the battlefield**" -- unearth. The whole
    # departure and not just the death: bounced, exiled, shuffled away, sent to
    # the command zone. After `dies_to` so the wider clause wins when a card
    # carries both, which changes nothing when they name the same zone and is
    # the right way round when they do not -- this one is what the card printed
    # about *leaving*, and dying is one way of leaving.
    if obj.leaves_to and from_zone is Zone.BATTLEFIELD:
        to_zone = Zone(obj.leaves_to)
        target_player = owner

    was_creature = from_zone is Zone.BATTLEFIELD and "Creature" in chars(state, oid).types
    was_on_battlefield = from_zone is Zone.BATTLEFIELD
    # Snapshotted here for the same reason `was_creature` is: by the time a
    # leaves-battlefield trigger resolves, the object is out of combat and there
    # is nothing left to ask.  This is the engine's explicit-LKI pattern, in the
    # one place a card cannot reach with a `snapshot` op of its own.
    was_attacking = was_on_battlefield and state.combat is not None and state.combat.attacking(oid)
    # Snapshotted for the same reason, and it is the whole of persist and
    # undying: "if it had no -1/-1 counters on it" is asked *about a creature
    # that has just died*, and `reset_permanent_state` empties `counters` on the
    # way out. Read afterwards it is always zero, so both keywords would return
    # every creature for ever.
    had_counters = dict(obj.counters) if was_on_battlefield else {}
    # "Whenever an enchanted creature dies, draw a card for each Aura you
    # controlled that was attached to it" (Hateful Eidolon). Asked about a
    # creature that has left, which `_detach_all` below has stripped of every
    # Aura before the event goes out: the Auras attached as it left, one seat
    # per Aura, are the look-back (603.10a). See `_auras_had`.
    had_auras = _auras_had(state, obj) if was_on_battlefield else []
    # "If a **modified** creature died under your control this turn"
    # (Intermediate Chirography): 700.9's three limbs -- a counter, an
    # Equipment, an Aura its controller controlled -- asked as it left, because
    # `_detach_all` strips the attachments and `reset_permanent_state` the
    # counters before DIES goes out. The live reading is
    # `selectors._is_modified`; this is the same answer from the snapshots,
    # with "you" the creature's own controller. Folded into the turn ledger by
    # `GameState._tally`.
    had_equipment = _equipment_had(state, obj) if was_on_battlefield else 0
    # An Aura or Equipment leaving while attached becomes unattached from its
    # host, and its own "whenever this Equipment becomes unattached" sees it
    # (603.10a): Grafted Wargear destroyed still costs the creature.
    left_host = obj.attached_to if was_on_battlefield else None
    was_modified = was_on_battlefield and (
        any(n > 0 for n in had_counters.values())
        or had_equipment > 0
        or any(seat == obj.controller for seat in had_auras)
    )
    # "…create a number of Treasure tokens equal to **its power**" (Goldvein
    # Hydra), asked about a creature that has just died. `power_of {"self":
    # true}` reads `chars()`, and by the time the trigger resolves the object is
    # a graveyard card: `reset_permanent_state` has cleared its counters and no
    # anthem applies to it any more, so it answers with the printed line -- 0
    # for a Hydra. `counters_had` recovers only the +1/+1 counters, which is a
    # different number the moment a pump spell, an anthem or a -1/-1 counter is
    # involved.
    #
    # Snapshotted here, beside `had_counters`, for exactly its reason and at
    # exactly its moment: this is the engine's explicit-LKI pattern in the one
    # place a card cannot reach with a `snapshot` op of its own, because that op
    # runs at resolution and the creature is already gone. Deliberately *not* a
    # global last-known-information system; see docs/rules-coverage.md.
    if was_on_battlefield:
        _seen = chars(state, oid)
        had_power, had_toughness = _seen.power, _seen.toughness
        # "Whenever a creature you control **without flying** dies" (Luminous
        # Broodmoth): the keywords it had as it left (603.10a), derived -- a
        # flying counter, an anthem's grant and a loss all count. The printed
        # face is the trap: a creature Broodmoth returned wears a flying
        # counter, dies with flying, and must not come back again.
        had_keywords = sorted(_seen.keywords)
        # And its subtypes, derived, for the same look-back: "whenever a
        # **Mutant** you control dies" (Jenova, Ancient Calamity) is about a
        # creature an `add_subtype` op made one, which the printed face never
        # says. See `triggers.departed_subtypes`.
        had_subtypes = sorted(str(s) for s in _seen.subtypes)
        # And for the same reason, into any record a cost made of this
        # permanent: Station reads "the tapped creature's power" at resolution,
        # as the creature last existed on the battlefield if it has gone. See
        # `costs.bind_paid_object`. A record already filled in belongs to an
        # earlier departure -- the creature left, came back as a new object
        # (400.7) and is leaving again -- and keeps the answer it had.
        for record in state.paid_objects.values():
            if record["oid"] == oid and record["power"] is None:
                record["power"], record["toughness"] = had_power, had_toughness
        # And into every ability of it still on the stack: "copy target ability
        # … from another **legendary** source" (The Peregrine Dynamo) is asked
        # of the source as it last existed (113.7a), and the object behind this
        # oid is about to be a graveyard card or, for a token, nothing. Kept by
        # an item that already has one, for `paid_objects`' reason.
        lki: LastKnown | None = None
        for item in state.stack:
            if item.source_oid == oid and not item.is_spell and item.source_last_known is None:
                lki = lki or LastKnown(obj=copy.copy(obj), chars=_seen)
                item.source_last_known = lki
    else:
        had_power = had_toughness = 0
        had_keywords = []
        had_subtypes = None
    # Who sacrificed it, snapshotted with the rest: `reset_permanent_state` puts
    # control back to the owner on the way out, and "whenever **you** sacrifice"
    # is about the player who did it -- a different answer for a stolen
    # permanent.
    controller_before = obj.controller

    # Mutate: the pile goes where the permanent goes (702.140f). Read *before*
    # anything else, because `reset_permanent_state` below clears the list a
    # moment later -- the same snapshot `had_counters` needs and for the same
    # reason.
    merged = tuple(obj.merged_under) if was_on_battlefield else ()
    # The until-end-of-turn effects this object was carrying, snapshotted for
    # the same reason `had_counters` is: `reset_permanent_state` empties
    # `until_eot` a few lines below and the leave-the-battlefield events fire
    # *after* that. A triggered ability granted until end of turn -- Malakir
    # Rebirth's "that creature gains 'when this creature dies, return it'" --
    # would otherwise be gone before its own death event went out, every time.
    left_with = (
        (*obj.until_eot, *obj.granted_abilities_permanent) if was_on_battlefield else ()
    )
    # And whether it left **face down**, snapshotted for the same reason:
    # `reset_permanent_state` clears `face_down` on the way out, and a
    # face-down permanent has no abilities (707.2), so the hidden card's own
    # "when this dies" must not hear its departure (603.10a looks back at the
    # shell). An Ashcloud Phoenix that dies face down stays in the graveyard.
    left_face_down = was_on_battlefield and obj.face_down
    # And its copiable values (707.2), for the same reason: the copy effect it
    # was under goes with `reset_permanent_state`, and "create a token that's a
    # copy of **it**" (Ashling, the Limitless) about a permanent that has left
    # copies it as it last existed on the battlefield (608.2h).
    left_copiable = obj.copiable_values() if was_on_battlefield else None
    # "If that mana is spent on a creature spell, **it gains haste until end of
    # turn**" (Arena of Glory). Snapshotted for `left_with`'s reason and carried
    # the other way: `reset_permanent_state` empties it a few lines below, and
    # the promise is owed to the permanent the spell is *becoming*. Restored
    # only for a battlefield destination, so a countered creature spell does not
    # sit in its graveyard holding a haste to cash on a later cast.
    mana_granted_keywords = obj.mana_granted_keywords
    mana_spent_origins = obj.mana_spent_origins
    cast_rider = obj.cast_rider
    cast_enters_with = obj.cast_enters_with
    cast_enters_with_command_casts = obj.cast_enters_with_command_casts
    cast_bloodthirst = obj.cast_bloodthirst
    # The cards a `link` exile cost took while this was being cast, owed to the
    # permanent the spell becomes and to nothing else (607.2a). See
    # `costs._link_cost_exiles`.
    cast_exile_links = obj.cast_exile_links if from_zone is Zone.STACK else []

    if was_on_battlefield:
        _remember_leaving_dies_replacer(state, obj)

    _remove_from_zone(state, obj)

    if from_zone is Zone.GRAVEYARD:
        # An Aura enchanting this card in its graveyard (Animate Dead, 303.4a)
        # is attached to nothing once the card leaves: what arrives anywhere
        # else is a new object (400.7) under the same oid, and a link left in
        # place would have the Aura enchanting a creature someone else
        # reanimated. `sba` puts the Aura into its owner's graveyard (704.5m).
        for other_id in state.battlefield:
            other = state.objects.get(other_id)
            if other is not None and other.attached_to == oid:
                other.attached_to = None

    if was_on_battlefield:
        _detach_all(state, oid)
        # Every subscription but the ones waiting for this very departure; those
        # are released below, once it has been announced (603.10a).
        _release_delayed_subject(state, oid, look_back=True)
        # "…is dealt to the chosen creature instead (if it's still on the
        # battlefield)". It is not, and the object that may come back is a new
        # one (400.7) under the same oid. See `structs.DamageRedirect`.
        end_redirects_to(state, oid)
        # "…for as long as you control this creature" and "…for as long as
        # this creature remains on the battlefield" are over (611.2b), and the
        # permanent that may come back under the same oid is not it.
        end_source_bound(state, oid, left_battlefield=True)
        # 702.99c: an encoded card stops being encoded once its creature
        # leaves the battlefield, and the creature that may come back under the
        # same oid is a new object (400.7) that nothing is encoded on. The link
        # lives on the card in exile, so it is cut from that end.
        for other in state.objects.values():
            if other.encoded_on == oid:
                other.encoded_on = None
        # "Each creature that convoked this spell" (702.51c) is that object,
        # and the one that may come back under the same oid is not it.
        for item in state.stack:
            convoked = item.bindings.get(CONVOKED_BINDING)
            if convoked and oid in convoked:
                item.bindings[CONVOKED_BINDING] = [o for o in convoked if o != oid]

    obj.zone = to_zone
    if to_zone is not Zone.BATTLEFIELD or from_zone is not Zone.BATTLEFIELD:
        obj.reset_permanent_state()
        # 400.7: the object that arrives has chosen no modes this turn, though
        # it keeps its oid. See `TurnLedger.modes_chosen`.
        state.turn_ledger.modes_chosen.pop(oid, None)
        # The same 400.7 boundary for mayhem's "if you discarded it this
        # turn": see `TurnLedger.discarded`.
        state.turn_ledger.discarded.pop(oid, None)
        # And for "the greatest number noted for it this turn": a noter that
        # comes back is a new object with nothing noted. See
        # `TurnLedger.exile_mana_values_noted`.
        state.turn_ledger.exile_mana_values_noted.pop(oid, None)

    if as_face is not None:
        # After the reset, which clears `transformed`, and before anything reads
        # the arriving object: `card` is recomputed below so the replacements
        # and the enters event see the face that is actually arriving.
        obj.transformed = as_face == "back"
        card = state.card_of(obj)

    obj.left_with = left_with
    obj.left_face_down = left_face_down
    obj.left_copiable = left_copiable
    if to_zone is Zone.BATTLEFIELD and obj.enters_copy_effect is not None:
        # A token copy of a permanent that was copying something arrives as
        # that copy (707.2): after the reset, which clears `copying`, and
        # before anything reads the arriving face -- its replacements and the
        # enters event are the copied card's, as for a copy applied as a
        # permanent enters (614.1b).
        obj.apply_copy_effect(obj.enters_copy_effect)
        obj.enters_copy_effect = None
        card = state.card_of(obj)
    if to_zone is Zone.BATTLEFIELD:
        obj.mana_granted_keywords = mana_granted_keywords
        obj.mana_spent_origins = mana_spent_origins
        obj.cast_rider = cast_rider
        obj.cast_enters_with = cast_enters_with
        obj.cast_enters_with_command_casts = cast_enters_with_command_casts
        obj.cast_bloodthirst = cast_bloodthirst
    _add_to_zone(state, obj, to_zone, target_player, to_top=to_top, to_index=to_index)
    state.bump_chars()
    if to_zone is Zone.BATTLEFIELD:
        # After the move, which emptied the source's `exiled_cards`, and before
        # any enters trigger is checked. A card that left exile in the meantime
        # is a new object (400.7) and was not exiled with this permanent.
        for linked in cast_exile_links:
            card_obj = state.objects.get(linked)
            if card_obj is not None and card_obj.zone is Zone.EXILE:
                link_exiled(state, linked, oid)

    # The cards that were underneath follow, each to its own owner's copy of the
    # zone. They were in no zone list while merged, so this is the first move
    # any of them has made since resolving -- and it goes through this same
    # function, so each fires its own zone-change event and each ends up
    # somewhere a card can legally be.
    for merged_oid in merged:
        merged_obj = state.objects.get(merged_oid)
        if merged_obj is None:
            continue
        merged_obj.merged_into = None
        # Straight to the destination rather than recursing through the
        # battlefield: a card under a pile was never *on* the battlefield in the
        # sense that matters here, so it has no leaves-the-battlefield trigger
        # of its own to fire.
        merged_obj.zone = to_zone
        merged_obj.reset_permanent_state()
        _add_to_zone(
            state, merged_obj, to_zone, merged_obj.owner, to_top=to_top, to_index=to_index
        )

    state.emit(
        EventType.ZONE_CHANGE,
        player=owner,
        source=oid,
        oid=oid,
        card=card.id,
        **{
            "from": from_zone.value,
            "to": to_zone.value,
            "cause": cause,
            "by": by,
            "by_card": by_card,
        },
    )

    # "…put there from anywhere other than the battlefield **this turn**" --
    # Banon. Recorded per card as it arrives, because the turn ledger's count is
    # a bare integer over every graveyard and cannot say which card or whence.
    if to_zone is Zone.GRAVEYARD and from_zone is not Zone.GRAVEYARD:
        obj.graveyard_turn = state.turn
        obj.graveyard_from = from_zone.value
        obj.graveyard_cause = cause

    # "Note the mana value of each card as it's put into exile" -- Bell Borca.
    # After the move, so the number is the object's in exile (a spell's X is 0
    # there) and a noter exiling itself is no longer on the battlefield to note
    # it. A card that was under a merged pile is put into exile too.
    if to_zone is Zone.EXILE and from_zone is not Zone.EXILE:
        note_exiled_mana_value(state, [oid, *merged])

    # "Whenever one or more cards leave your graveyard" -- Spirit Mascot, Cyan.
    # Narrow on purpose: `ZONE_CHANGE` above records *every* move and stays off
    # the trigger bus, because routing it through `fire` would run the trigger
    # scan on every draw, discard and shuffle in the game.
    #
    # Tokens are excluded for the reason the ledger excludes them: a token in a
    # graveyard ceases to exist as a state-based action, and that is not a card
    # leaving. `player` is the graveyard's **owner** (400.3), so "your
    # graveyard" is answered about the yard rather than about whoever moved the
    # card -- an opponent's graveyard hate still fires your Mascot.
    if (
        from_zone is Zone.GRAVEYARD
        and to_zone is not Zone.GRAVEYARD
        and not obj.is_token
    ):
        fire(
            state,
            EventType.LEAVES_GRAVEYARD,
            player=owner,
            source=oid,
            oid=oid,
            card=card.id,
            batch=state.event_batch,
        )

    # "Whenever one or more land cards are put into your graveyard from
    # anywhere" -- The Gitrog Monster. The arrival half of the block above, and
    # narrow for its reason. `to_zone` is the *final* destination, after every
    # replacement, so a card Rest in Peace exiled never reached a graveyard and
    # fires nothing; tokens are excluded because every printed form asks about
    # a card. `player` is the graveyard's owner (400.3), so "your graveyard" is
    # a fact about the yard and not about whoever moved the card.
    if (
        to_zone is Zone.GRAVEYARD
        and from_zone is not Zone.GRAVEYARD
        and not obj.is_token
    ):
        fire(
            state,
            EventType.PUT_INTO_GRAVEYARD,
            player=owner,
            source=oid,
            oid=oid,
            card=card.id,
            from_zone=from_zone.value,
            batch=state.event_batch,
        )

    if was_on_battlefield:
        fire(
            state,
            EventType.LEAVES_BATTLEFIELD,
            player=owner,
            source=oid,
            oid=oid,
            card=card.id,
            was_creature=was_creature,
            # 1/0 rather than a bool, so a card reads it with the ordinary
            # `{"binding": "was_attacking"}` value expression and no new
            # condition vocabulary has to exist for it.
            was_attacking=1 if was_attacking else 0,
            had_counters=had_counters,
            had_power=had_power,
            had_toughness=had_toughness,
            had_auras=had_auras,
            had_keywords=had_keywords,
            had_subtypes=had_subtypes,
            # 1/0 for `was_attacking`'s reason; a trigger filter's `modified`
            # answers a departure from it (`triggers.departed_modified`).
            was_modified=1 if was_modified else 0,
            # Where it went, for a trigger's `to_zones`: "when this creature
            # dies **or is put into exile**" (Kaya the Inexorable's ghostform)
            # must not fire on a bounce or a tuck.
            to_zone=to_zone.value,
        )
        # "Whenever you sacrifice a token…" -- fired beside DIES rather than
        # instead of it, because a sacrificed permanent really does die and
        # everything listening for that must still hear it. `controller` is the
        # player who sacrificed, which is what "whenever **you** sacrifice"
        # asks; `owner` would be the wrong question for a stolen permanent.
        if cause == "sacrificed":
            fire(
                state,
                EventType.SACRIFICED,
                player=controller_before,
                source=oid,
                oid=oid,
                card=card.id,
                was_creature=was_creature,
                had_auras=had_auras,
                had_subtypes=had_subtypes,
                was_modified=1 if was_modified else 0,
            )
        if to_zone is Zone.GRAVEYARD:
            fire(
                state,
                EventType.DIES,
                player=owner,
                source=oid,
                oid=oid,
                card=card.id,
                was_creature=was_creature,
                had_counters=had_counters,
                had_power=had_power,
                had_toughness=had_toughness,
                had_auras=had_auras,
                had_keywords=had_keywords,
                had_subtypes=had_subtypes,
                # 1/0 for `was_attacking`'s reason.
                was_modified=1 if was_modified else 0,
            )
        if left_host is not None:
            from .primitives import fire_unattached  # primitives imports this module

            fire_unattached(state, oid, left_host, attachment_left=True)
        # The departure has been heard, so a subscription waiting for it has
        # had its one chance: the object that comes back is a new one (400.7)
        # and its next death is not the one the delayed ability was about.
        _release_delayed_subject(state, oid, look_back=False)

    # "…and create a 2/2 black Zombie creature token": the rest of the
    # replacement event, performed once the card is in exile. Under the
    # replacement's controller, which is Kalitas's and not the dead creature's.
    if dies_rider is not None:
        from .primitives import create_token  # primitives imports this module

        rider_source, rider_controller, rider_tokens = dies_rider
        for token_id in rider_tokens:
            create_token(state, token_id, rider_controller, 1, source=rider_source)

    if to_zone is Zone.BATTLEFIELD:
        _enter_battlefield(
            state,
            obj,
            card,
            forced_tapped=tapped,
            cause=cause,
            from_zone=from_zone,
            enters_with=enters_with,
        )

    return obj


#: The static effect that notes exiled mana values -- see
#: `note_exiled_mana_value`.
NOTE_EXILED_MANA_VALUE = "note_exiled_mana_value"


def _prints_exile_note(state: GameState, obj: GameObject) -> bool:
    return any(
        ability.is_static and ability.static and ability.static.get("effect") == NOTE_EXILED_MANA_VALUE
        for ability in state.card_of(obj).abilities
    )


def note_exiled_mana_value(state: GameState, oids: list[int]) -> None:
    """Note the mana value of each object just put into exile (Bell Borca).

    Every permanent on the battlefield with an active `note_exiled_mana_value`
    static notes each number, on `TurnLedger.exile_mana_values_noted` under its
    own oid. The noters are read through `_battlefield_statics`, so a permanent
    that has lost its abilities notes nothing; the static is ungrantable, so a
    walk over printed faces first is a complete pre-check and keeps the common
    case -- nobody noting -- to one cheap pass over the battlefield.

    The number is read off the object in exile: its printed mana value, 0 for
    a copy that has no mana cost, and X counted as 0 (202.3e is about the
    stack). A token counts with its mana value, as the rulings say.
    """
    if not any(
        (obj := state.objects.get(b)) is not None and _prints_exile_note(state, obj)
        for b in state.battlefield
    ):
        return
    # Looked up per call: tests patch `characteristics._battlefield_statics`.
    from .characteristics import _battlefield_statics

    noters = list(
        dict.fromkeys(
            source.oid
            for source, static in _battlefield_statics(state)
            if static.get("effect") == NOTE_EXILED_MANA_VALUE and source.zone is Zone.BATTLEFIELD
        )
    )
    if not noters:
        return
    noted = state.turn_ledger.exile_mana_values_noted
    for oid in oids:
        obj = state.objects.get(oid)
        if obj is None or obj.zone is not Zone.EXILE:
            continue
        overrides = obj.live_copy_overrides
        value = 0 if overrides and overrides.get("no_mana_cost") else state.card_of(obj).mana_value
        for noter in noters:
            noted.setdefault(noter, []).append(value)
    # A static's input (`greatest_noted_exile_mana_value`), and `chars` caches
    # per `char_version`.
    state.bump_chars()


def _card_id_of(state: GameState, oid: int | None) -> str | None:
    """The card id behind an oid, or None if there is no such object."""
    if oid is None:
        return None
    obj = state.objects.get(oid)
    return state.card_of(obj).id if obj is not None else None


def _remove_from_zone(state: GameState, obj: GameObject) -> None:
    if obj.zone is Zone.BATTLEFIELD:
        if obj.oid in state.battlefield:
            state.battlefield.remove(obj.oid)
        combat = state.combat
        if combat is not None:
            combat.remove(obj.oid)
        return
    if obj.zone is Zone.STACK:
        state.stack = [item for item in state.stack if item.oid != obj.oid]
        return
    lst = state.players[obj.owner].zone_list(obj.zone)
    if obj.oid in lst:
        lst.remove(obj.oid)


def _add_to_zone(
    state: GameState,
    obj: GameObject,
    zone: Zone,
    pid: int,
    *,
    to_top: bool = False,
    to_index: int | None = None,
) -> None:
    # 613.7: an object receives a timestamp as it enters a zone.
    obj.timestamp = state.alloc_timestamp()
    if zone is Zone.BATTLEFIELD:
        state.battlefield.append(obj.oid)
        return
    if zone is Zone.STACK:
        # Stack membership is managed by stack.py, which owns the StackItem list.
        return
    lst = state.players[pid].zone_list(zone)
    if to_index is not None and zone is Zone.LIBRARY:
        # Clamped by hand rather than left to `list.insert`, which is forgiving
        # in one direction and actively wrong in the other: an index past the
        # end already appends, but a **negative** one counts back from the
        # bottom, so a card asked for "first from the top" with a depth read off
        # an empty board would land second from the *bottom* and nothing would
        # ever say so. The upper clamp is the printed rule for a short library:
        # a card put fourth from the top of a two-card library goes as deep as
        # it can, which is the bottom.
        lst.insert(max(0, min(int(to_index), len(lst))), obj.oid)
    elif to_top and zone is Zone.LIBRARY:
        lst.insert(0, obj.oid)
    else:
        lst.append(obj.oid)


def _auras_had(state: GameState, obj: GameObject) -> list[int]:
    """The controllers of the Auras attached to a leaving permanent, one per Aura.

    Read before `_detach_all` unattaches them, so a departure trigger can look
    back at what the creature wore (603.10a). The engine moves a simultaneous
    event's permanents one at a time, so an Aura destroyed in the same event as
    its host -- a "destroy all nonland permanents" that reaches the Aura first
    -- has already left and is recovered from `GameState.leaving_auras`, the
    batch-scoped record `_remember_leaving_dies_replacer` keeps for Kalitas.

    A leaving Aura that is itself attached to a permanent still on the
    battlefield is recorded there, under its controller as it left.
    """
    batch = state.event_batch
    kept = [entry for entry in state.leaving_auras if entry[0] == batch]
    seats = aura_controllers(state, obj.oid)
    seats.extend(seat for _, host, seat in kept if host == obj.oid)
    host = obj.attached_to
    if (
        host is not None
        and host in state.battlefield
        and (state.card_of(obj).is_aura or obj.cast_bestowed or obj.became_aura)
    ):
        kept.append((batch, host, obj.controller))
    state.leaving_auras[:] = kept
    return seats


def _equipment_had(state: GameState, obj: GameObject) -> int:
    """How many Equipment were attached to a leaving permanent (700.9's "equipped").

    `_auras_had`'s walk for the other kind of attachment, and for its reason:
    read before `_detach_all`, with an Equipment that left earlier in the same
    simultaneous event -- "destroy all nonland permanents" reaching it before
    its host -- recovered from `GameState.leaving_equipment`. An Equipment is
    told by its derived subtypes, the test `selectors._is_modified` makes of
    the board, and anybody's counts: "equipped" asks what is attached, not
    whose it is.
    """
    batch = state.event_batch
    kept = [entry for entry in state.leaving_equipment if entry[0] == batch]
    count = sum(1 for _, host in kept if host == obj.oid)
    for other_oid in state.battlefield:
        other = state.objects.get(other_oid)
        if other is None or other.attached_to != obj.oid:
            continue
        if "Equipment" in chars(state, other_oid).subtypes:
            count += 1
    host = obj.attached_to
    if (
        host is not None
        and host in state.battlefield
        and "Equipment" in chars(state, obj.oid).subtypes
    ):
        kept.append((batch, host))
    state.leaving_equipment[:] = kept
    return count


def _detach_all(state: GameState, oid: int) -> None:
    """Unattach anything attached to a permanent that is leaving, and unpair it.

    Soulbond's link is symmetric, so breaking it is two writes: the leaving
    object's own is cleared by `reset_permanent_state`, and the *partner's* has
    to be cleared here -- nothing else walks back along it, and a creature left
    pointing at a card in a graveyard would keep the bonus for ever.
    """
    for other_id in list(state.battlefield):
        other = state.objects.get(other_id)
        if other is None:
            continue
        if other.attached_to == oid:
            other.attached_to = None
            # Remembered, because this runs *before* LEAVES_BATTLEFIELD and DIES
            # fire: a "whenever equipped creature dies" trigger asked about
            # `attached_to` here would find nothing, every time.
            other.last_attached_to = oid
            from .primitives import fire_unattached  # primitives imports this module

            fire_unattached(state, other_id, oid)
        if other.paired_with == oid:
            other.paired_with = None



def _arrival_replacement(card: CardDef) -> Mapping[str, Any] | None:
    """The card's ``self_enters_replaced`` replacement, if it has one.

    One per card: two clauses each replacing the same arrival would have to be
    applied in some order, and no printed card asks that question. The first
    written wins, which is the answer the loader's ordering already gives every
    other replacement.
    """
    for replacement in card.replacements:
        if replacement.get("event") == "self_enters_replaced":
            return replacement
    return None


def offer_enters_replacement(state: GameState, oid: int, controller: int):
    """"If this artifact would enter, you may discard a land card instead."

    Mox Diamond. Asked here, beside `offer_enters_costs` and `offer_enters_copy`
    and for their stated reason -- `move_object` is not a generator and cannot
    stop for a decision, and making it one would put a suspend point inside
    every zone change in the engine. Asking a moment early is not an
    approximation: 614 applies the replacements during the zone change and
    nobody receives priority in between.

    **Called from every arrival path that can stop to ask**, not only from the
    cast line, and that is the whole of this function's design. A version wired
    into `stack._place_after_resolution` alone would be right for a Mox Diamond
    cast out of hand and wrong for every blink and every reanimation in the
    format -- the card says "if this artifact **would enter**", which is any
    arrival from any zone, and a permanent returned by Animate Dead is arriving
    exactly as hard as one that was cast.

    The answer is left on `obj.enters_replacement_paid`, which
    `reset_permanent_state` deliberately does not clear and `move_object` reads
    and clears as it decides where the card is actually going. Unlike its two
    neighbours this answer is *not* read by `_enter_battlefield`: that runs
    after the object is on the battlefield, and an unpaid Mox never gets there.

    An unaffordable price is not offered, exactly as `offer_enters_costs` does
    not offer one: a player with no land in hand is not asked a question whose
    "yes" cannot be honoured, and the permanent goes to `instead_zone`.
    """
    # Local: `costs` imports `zones` to sacrifice, exile and bounce.
    from .costs import can_pay, pay

    obj = state.objects.get(oid)
    if obj is None:
        return
    card = state.card_of(obj)
    replacement = _arrival_replacement(card)
    if replacement is None:
        return
    cost = Cost.from_spec(replacement.get("instead_cost"))
    # `source_oid` is the arriving card itself, which is what keeps a Mox
    # Diamond in hand from being its own discard: `costs._discard_pool` drops
    # the source from the pool for 601.2a's reason, and the same exclusion is
    # the right one here for 614's -- the object being replaced is the one on
    # its way to the battlefield, not fodder sitting in a hand.
    if not can_pay(state, controller, cost, oid, purpose=OTHER_PAYMENT):
        return
    ctx = EffectContext(
        state=state, controller=controller, source_oid=oid, source_name=card.name
    )
    prompt = f"Pay {card.name}'s cost to have it enter?"
    if not (yield from ask_yes_no(ctx, prompt, controller)):
        return
    if (yield from pay(state, controller, cost, oid, purpose=OTHER_PAYMENT)):
        obj.enters_replacement_paid = True


def enters_cost_offer(state: GameState, oid: int, controller: int, card=None):
    """The first "pay this as it enters" price ``controller`` could pay, or ``None``.

    With the replacement it belongs to, so a caller can say what paying buys.
    `legality` asks this to offer a shock land as two land drops, and
    :func:`offer_enters_costs` asks it to know whether there is anything to
    ask -- one reading, so the two cannot disagree about which lands have a
    choice. ``card`` is the face arriving, when it is not the object's own
    (a modal DFC's land half, before it is showing).
    """
    from .costs import can_pay

    obj = state.objects.get(oid)
    if obj is None:
        return None
    card = card or state.card_of(obj)
    for replacement in card.replacements:
        node = replacement.get("unless_cost")
        if not node:
            continue
        if _price_buys_nothing(state, obj, replacement):
            continue
        cost = Cost(**node) if not isinstance(node, Cost) else node
        if can_pay(state, controller, cost, oid, purpose=OTHER_PAYMENT):
            return replacement, cost
    return None


def _price_buys_nothing(state: GameState, obj: GameObject, replacement) -> bool:
    """"…enters tapped unless you pay 3 life", on an arrival that enters untapped anyway.

    An `enters_untapped` static (Archelos, Lagoon Mystic) untaps the permanent
    after its own replacement applies, so paying avoids nothing and the price
    is neither offered as a second land drop nor asked. Only the tapped kind: a
    price that avoids something else is still offered.
    """
    event = replacement.get("event")
    tapped_kind = event == "self_enters_tapped" or (
        event == "self_enters" and (replacement.get("modify") or {}).get("tapped")
    )
    return bool(tapped_kind) and board_untaps_arrival(state, obj)


def offer_enters_costs(
    state: GameState, oid: int, controller: int, *, decided: bool | None = None
):
    """"As this enters, you may pay 3 life." Ask, and pay if the answer is yes.

    Called **just before** `move_object` by whichever path is putting the
    permanent onto the battlefield -- `game._play_land` for a land drop,
    `stack._place_after_resolution` for a permanent spell. Both are generators
    already; `move_object` is not, and making it one would put a suspend point
    inside every zone change in the engine.

    Asking a moment early is not an approximation. 614 applies the replacements
    during the zone change and nobody receives priority in between, so there is
    no window in which the permanent exists with the question unanswered -- the
    same argument `_play_land` already makes for setting `showing_second_face`
    before the move.

    The answer is left on `obj.enters_cost_paid`, which
    `reset_permanent_state` deliberately does not clear and
    `_enter_battlefield` clears once the replacements have read it.

    An unaffordable price is not offered: `can_pay` is asked first, so a player
    at 2 life is never shown a question whose yes would kill them and whose
    payment would fail anyway.

    ``decided`` is an answer given before the arrival -- a shock land's drop
    carries it (`Action.enters_paid`), so it is honoured here and nothing is
    asked. ``None`` asks, which is every arrival that is not a land drop.
    """
    # Local: `costs` imports `zones` to sacrifice, exile and bounce.
    from .costs import can_pay, pay

    obj = state.objects.get(oid)
    if obj is None:
        return
    card = state.card_of(obj)
    for replacement in card.replacements:
        node = replacement.get("unless_cost")
        if not node:
            continue
        if _price_buys_nothing(state, obj, replacement):
            continue
        cost = Cost(**node) if not isinstance(node, Cost) else node
        if not can_pay(state, controller, cost, oid, purpose=OTHER_PAYMENT):
            continue
        if decided is False:
            continue
        if decided is None:
            ctx = EffectContext(
                state=state, controller=controller, source_oid=oid, source_name=card.name
            )
            prompt = enters_cost_prompt(replacement, cost, card.name)
            if not (yield from ask_yes_no(ctx, prompt, controller)):
                continue
        if (yield from pay(state, controller, cost, oid, purpose=OTHER_PAYMENT)):
            obj.enters_cost_paid = True


def _life_only(cost: Cost) -> bool:
    return bool(cost.pay_life) and cost == Cost(pay_life=cost.pay_life)


def enters_cost_prompt(replacement, cost: Cost, name: str) -> str:
    """The question, naming the price and what it buys when both are simple.

    The shock lands, "pay 2 life or it enters tapped": "Pay Blood Crypt's
    cost?" asked the player to remember the card's text mid-land-drop.
    """
    if replacement.get("event") == "self_enters_tapped" and _life_only(cost):
        return f"Pay {cost.pay_life} life so {name} enters untapped?"
    return f"Pay {name}'s cost as it enters?"


def enters_cost_options(replacement, cost: Cost) -> tuple[str, str]:
    """What the two land drops say on their chips: (paying, declining)."""
    price = f"Pay {cost.pay_life} life" if _life_only(cost) else "Pay the cost"
    if replacement.get("event") == "self_enters_tapped":
        return f"{price}, untapped", "Tapped"
    return price, "Don't pay"


def offer_enters_copy(state: GameState, oid: int, controller: int):
    """"You may have this enter **as a copy** of any Equipment on the battlefield."

    Masterwork of Ingenuity, Vesuva, Phyrexian Metamorph. Asked here, beside
    `offer_enters_costs` and from the same two call sites, for that function's
    stated reason: `move_object` is not a generator and cannot stop for a
    decision, and making it one would put a suspend point inside every zone
    change in the engine.

    Asking a moment early is not an approximation, and the argument is the one
    `offer_enters_costs` makes: 614 applies the replacements *during* the zone
    change and nobody receives priority in between, so there is no window in
    which the permanent exists with the question unanswered. That is the whole
    point of the clause -- 614.1b means the permanent is **never seen as
    itself**, which is the difference between this and a `self_enters` trigger
    running `become_copy`. Written that way, Masterwork would arrive as a blank
    Equipment, everything watching an Equipment enter would see the blank, and
    anything that answered the trigger would answer it before the copy existed.

    `copy_permanent` is not the mechanism either: it calls `create_token` and
    makes a *new* permanent, where Masterwork has to enter as the real card --
    it stays a card, it can be equipped and returned, and its copy is set as it
    arrives.

    Always an offer: every printed card in this family says "you may", and a
    copy nobody was asked about would be a different card. An empty pool asks
    nothing, which is the printed answer with no Equipment on the table.

    The answer is left on `obj.enters_copy_of`, which `reset_permanent_state`
    deliberately does not clear and `_enter_battlefield` clears once it has
    turned it into `copying`.
    """

    obj = state.objects.get(oid)
    if obj is None:
        return
    chosen = yield from ask_enters_copy(state, state.card_of(obj), controller, oid)
    if chosen is not None:
        obj.enters_copy_of = chosen


def ask_enters_copy(state: GameState, card: CardDef, controller: int, source_oid: int | None):
    """Ask ``card``'s as-enters copy question; the def id chosen, or None.

    The body of `offer_enters_copy`, apart so a token can be asked before it
    exists: `effects.tokens.ask_token_enters_copies` asks it for each token a
    `copy_permanent` is about to make whose copied face prints the clause --
    an embalmed Vizier of Many Faces enters as a copy as surely as a cast one
    does. ``source_oid`` is the object the pool is resolved for.
    """
    for replacement in card.replacements:
        if replacement.get("event") != "self_enters_as_copy":
            continue
        # "As The Mimeoplasm enters, you may exile two creature cards from
        # graveyards. If you do, it enters as a copy of one of those cards" --
        # the pool is what the replacement's own ``as_enters`` effects bind, so
        # it does not exist yet. `offer_as_enters_effects` runs those effects
        # and makes this choice after them, on every route that runs them.
        if replacement.get("as_enters"):
            continue
        selector = replacement.get("copying") or {}
        ctx = EffectContext(
            state=state, controller=controller, source_oid=source_oid, source_name=card.name
        )

        # `exclude_self` is implicit and structural rather than written: the
        # permanent is still on its way in and is not on the battlefield, so a
        # battlefield selector cannot find it. 706.2's "it copies nothing else"
        # needs no help here.
        pool = resolve_pool(ctx, selector)
        if not pool:
            continue
        if not (
            yield from ask_yes_no(
                ctx, f"Have {card.name} enter as a copy of another permanent?", controller
            )
        ):
            continue
        chosen = yield from ask_objects(
            ctx,
            f"Copy which permanent for {card.name}?",
            pool,
            1,
            1,
            controller,
            purpose="enters_as_copy",
        )
        if not chosen:
            continue
        model = state.objects.get(chosen[0])
        if model is not None:
            return state.card_of(model).id
        return None
    return None


#: Riot's two halves, in the order the reminder text prints them.
RIOT_COUNTER, RIOT_HASTE = "counter", "haste"


def offer_riot_choice(state: GameState, oid: int, controller: int):
    """Riot (702.113): "with your choice of a +1/+1 counter or haste."

    Rhythm of the Wild's "nontoken creatures you control have riot", and the
    printed cycle that carries the word itself. Asked here, beside
    `offer_enters_costs`, `offer_enters_copy` and `offer_enters_replacement`,
    and for their stated reason: `move_object` is not a generator and cannot
    stop for a decision, and making it one would put a suspend point inside
    every zone change in the engine.

    Asking a moment early is not an approximation, and it is the whole of the
    keyword. 614.1c applies the replacement **during** the zone change and
    nobody receives priority in between, so there is no window in which the
    creature exists with the question unanswered -- which is exactly what a
    `self_enters` trigger running `choose_mode` over `add_counters` and
    `grant_keyword` could not promise. Written that way the creature arrives at
    its printed size first: a 0/0 that is only alive because of the counter is
    binned by state-based actions before the trigger resolves, every other
    enters trigger reads a size riot says was never on the board, and an
    opponent holds priority with a creature that should never have been seen
    without its counter.

    **Per creature, and the controller's.** Two riot creatures entering
    together are two questions, because the choice is part of each arrival
    rather than a mode of the effect that made them.

    The answer is left on `obj.riot_choice`, which `reset_permanent_state`
    deliberately does not clear and `_enter_battlefield` reads and clears as
    the permanent arrives. An arrival that reached `move_object` without being
    asked -- a token, whose creation is not a generator -- records no choice and
    gets neither half, which is the printed card this unblocks anyway: Rhythm of
    the Wild says **nontoken**.
    """

    obj = state.objects.get(oid)
    if obj is None:
        return
    if not keyword_as_it_enters(state, oid, Keyword.RIOT.value):
        return
    card = state.card_of(obj)
    # "…**creatures** you control have riot." Riot on a noncreature permanent is
    # a keyword with nothing to do: a +1/+1 counter on an enchantment changes no
    # characteristic anything reads, and haste is a fact about attacking and
    # tapping a *creature*. Read off the printed face, because the object is not
    # a permanent yet and the layer pipeline has nothing to say about it -- the
    # same face `keyword_as_it_enters` matched the granting static against.
    if "Creature" not in card.types:
        return
    ctx = EffectContext(
        state=state, controller=controller, source_oid=oid, source_name=card.name
    )
    chosen = yield from ask_mode(
        ctx,
        f"{card.name} enters with a +1/+1 counter, or with haste?",
        ["A +1/+1 counter", "Haste"],
        controller,
    )
    obj.riot_choice = RIOT_HASTE if chosen and chosen[0] == 1 else RIOT_COUNTER


_ROMAN = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")


def read_ahead_labels(card: CardDef) -> list[str]:
    """One option per chapter, "Chapter II: Discard any number of cards…".

    Numbered here rather than taken whole from the printed line, because one
    printed line can carry two chapters ("I, II — …") and two options with the
    same label are one option to whoever is reading them.
    """
    assert card.final_chapter is not None
    text = {
        ability.chapter: ability.text.split("—", 1)[-1].strip()
        for ability in card.abilities
        if ability.chapter is not None
    }
    labels = []
    for number in range(1, card.final_chapter + 1):
        numeral = _ROMAN[number - 1] if number <= len(_ROMAN) else str(number)
        body = text.get(number)
        labels.append(f"Chapter {numeral}: {body}" if body else f"Chapter {numeral}")
    return labels


def offer_read_ahead(state: GameState, oid: int, controller: int):
    """Read ahead (702.155): "Choose a chapter and start with that many lore
    counters."

    Riot's shape and riot's call sites, for riot's reason: 702.155a makes the
    choice **as the Saga enters**, so it is part of the arrival rather than a
    trigger after it, and `move_object` cannot stop to ask. Asked a moment
    early, with nobody receiving priority in between, which is the argument
    `offer_enters_costs` makes. So a Saga cast from hand is asked as it
    resolves, not when it is cast, and one reanimated or blinked is asked
    the same question on the same route.

    One `CHOOSE_MODE` with an option per chapter, tagged ``read_ahead``. The
    first option is chapter I, the printed default of every Saga without the
    keyword, and it is what a seat with no opinion takes -- the authoring
    verifier and the CPU strategies need no new reading of the board.

    The answer is left on `obj.read_ahead_chapter` for `_enter_battlefield`.
    """

    obj = state.objects.get(oid)
    if obj is None:
        return
    card = state.card_of(obj)
    # No chapters, nothing to start on: the keyword on anything but a Saga is a
    # word with nothing to do, as riot is on a noncreature.
    if card.final_chapter is None:
        return
    if not keyword_as_it_enters(state, oid, Keyword.READ_AHEAD.value):
        return
    ctx = EffectContext(
        state=state, controller=controller, source_oid=oid, source_name=card.name
    )
    chosen = yield from ask_mode(
        ctx,
        f"{card.name} reads ahead: start on which chapter?",
        read_ahead_labels(card),
        controller,
        purpose="read_ahead",
    )
    obj.read_ahead_chapter = chosen[0] + 1 if chosen else 1


def offer_as_enters_effects(state: GameState, oid: int, controller: int):
    """"As Sin enters, remove all counters from any number of artifacts,
    creatures, and enchantments. Sin enters with X +1/+1 counters on it, where
    X is twice the number of counters removed this way."

    A `self_enters_with_counters` replacement's ``as_enters`` effects, run
    here, beside `offer_riot_choice` and `offer_read_ahead` and from their call
    sites, for their reason: `move_object` is not a generator and cannot stop
    for the choice the effects ask, and making it one would put a suspend
    point inside every zone change in the engine.

    Running them a moment early is not an approximation. 614.1c applies the
    replacement **during** the zone change and nobody receives priority in
    between, so no player can act between the effects and the arrival. A
    `self_enters` trigger running the same effects is the wider card the gap
    named: the permanent would arrive at its printed size, every other enters
    trigger would read that size, and an opponent would hold priority with the
    counters still where they were.

    The permanent itself is not on the battlefield yet, so a battlefield pool
    cannot find it -- which is the printed answer, since the object entering is
    not yet one of the "artifacts, creatures, and enchantments".

    The replacement's ``condition`` is judged first, against the board the
    permanent is arriving on, and a replacement whose condition fails runs
    nothing. What the effects bind is left on `obj.as_enters_bindings`, keyed
    by the replacement's index, for `_enter_battlefield` to evaluate the
    ``amount`` with.

    **An as-enters copy** (The Mimeoplasm). On a `self_enters_as_copy`
    replacement the effects run first and the ``copying`` pool is resolved
    against what they bound -- ``{"binding": "exiled"}``, cards in exile rather
    than permanents. "If you do, it enters as a copy of one of those cards": the
    "you may" is the effects' own, so the copy is not offered a second time --
    an empty pool (nothing was exiled) is the printed "if you don't", and the
    permanent enters as itself; otherwise the controller picks the model, which
    is forced when the pool holds one card. The model is bound as ``copied``
    beside the effects' names, so the exception's ``enters_with`` amount can
    read "the power of **the other** card" as
    ``{"power_of": {"objects": {"binding": "exiled", "exclude_binding":
    "copied"}}}``. The model is a **card**, and the copy takes its copiable
    values as that card (707.2, 707.9): the printed face, with a
    characteristic-defining ability still applying off the battlefield
    (604.3). The counters are not copiable values; they are placed as it
    enters, in the one placement every other "enters with" joins (122.6).
    """

    obj = state.objects.get(oid)
    if obj is None:
        return
    card = state.card_of(obj)
    for index, replacement in enumerate(card.replacements):
        effects = replacement.get("as_enters")
        event = replacement.get("event")
        if not effects or event not in ("self_enters_with_counters", "self_enters_as_copy"):
            continue
        if not evaluate_condition(
            state, replacement.get("condition"), controller=controller, source=oid
        ):
            continue
        ctx = EffectContext(
            state=state,
            controller=controller,
            source_oid=oid,
            source_name=card.name,
            x=obj.cast_x,
        )
        yield from execute(ctx, effects)
        if event == "self_enters_as_copy":
            pool = resolve_pool(ctx, replacement.get("copying") or {})
            if pool:
                chosen = yield from ask_objects(
                    ctx,
                    f"{card.name} enters as a copy of which card?",
                    pool,
                    1,
                    1,
                    controller,
                    purpose="enters_as_copy",
                )
                model = state.objects.get(chosen[0]) if chosen else None
                if model is not None:
                    obj.enters_copy_of = state.card_of(model).id
                    ctx.bindings["copied"] = [model.oid]
        bound = obj.as_enters_bindings if obj.as_enters_bindings is not None else {}
        bound[index] = dict(ctx.bindings)
        obj.as_enters_bindings = bound


def graveyard_hosts(state: GameState, aura_oid: int, controller: int) -> list[int]:
    """The cards in graveyards an Aura's enchant clause allows it to enchant.

    "Enchant creature card in a graveyard" (Animate Dead, 303.4a): an Aura
    whose first target spec is ``card_in_graveyard`` enchants a *card*, and
    resolves attached to it in the graveyard (608.3b). Empty for every other
    Aura, which is what keeps `primitives.attach` and `sba` refusing a
    graveyard host to them. The clause is read for ``controller``, the Aura's
    controller, as `offer_aura_host` reads a battlefield clause.

    The other half of Animate Dead's enchant ability -- "enchant creature put
    onto the battlefield with this Aura", gained as its enters trigger
    resolves -- needs nothing here: that host is on the battlefield, and
    `enchant_clause_holds` leaves an Aura with this clause un-re-tested there,
    since its first target spec names the graveyard card, not that creature.
    """
    aura = state.objects.get(aura_oid)
    if aura is None:
        return []
    card = state.card_of(aura)
    if not card.is_aura or not card.targets or card.targets[0].kind != "card_in_graveyard":
        return []
    spec = card.targets[0]
    ctx = EffectContext(
        state=state, controller=controller, source_oid=aura_oid, source_name=card.name
    )
    return [
        host
        for host in resolve_pool(ctx, {**dict(spec.selector), "zone": "graveyard"})
        if host != aura_oid
    ]


def offer_aura_host(
    state: GameState, oid: int, controller: int, restrict: Mapping[str, Any] | None = None
):
    """303.4f: an Aura put onto the battlefield without being cast **chooses
    what it will enchant as it enters**. Returns whether it may enter at all.

    "Return this card to the battlefield", "you may put an Aura or Equipment
    card from among them onto the battlefield" -- the effect names no host, so
    ``controller``, the player it enters under, chooses one its enchant clause
    allows. The clause is the Aura's first target spec, the same one
    `stack._attach_aura` reads off a cast Aura: "enchant creature you control"
    is ``{"controller": "you"}`` read for that player, and "enchant opponent" a
    seat other than theirs.

    **Not targeting.** Nothing is targeted (115.1), so hexproof, shroud and
    ward do not narrow the pool; protection does, because a permanent or player
    with protection can't be *enchanted* by an Aura with that quality (702.16c)
    -- the half `primitives.attach` and `attach_to_player` already enforce.

    **No legal host, no arrival** (303.4f, 303.4g): the answer is ``False`` and
    the caller leaves the card in the zone it was in. Without this the Aura
    entered enchanting nothing, every enters trigger saw it, and `sba` put it
    into a graveyard -- a different zone change from the one the rules allow,
    and a card leaving the library or exile that should have stayed there.

    Asked from every arrival path that can stop to ask, for
    `offer_enters_costs`' reason: `move_object` is not a generator. The answer
    is left on `obj.enters_attached_to` (or `enters_attached_to_player`) for
    `_enter_battlefield`, which attaches the Aura as it enters. The cast path
    never calls this -- the spell's target is the host -- and neither does an
    effect that names the host itself: that is `offer_named_host`.

    ``restrict`` is the arrival op's ``aura_host`` filter -- Retether's "Only
    creatures can be enchanted this way" -- one of "any other applicable
    effects" 303.4f holds the choice to. The pool is the enchant clause's
    hosts that also match it, read for ``controller``; it names permanents, so
    an "enchant player" Aura and one enchanting a card in a graveyard have no
    host under it and stay where they are (303.4g).
    """
    obj = state.objects.get(oid)
    if obj is None:
        return True
    card = state.card_of(obj)
    obj.enters_attached_to = None
    obj.enters_attached_to_player = None
    # A bestow card arriving uncast is a creature (702.103e), and the printed
    # face is what is arriving: `is_aura` is the test. An Aura with no enchant
    # clause written -- a Role token, attached by the op that creates it --
    # has nothing to choose against and arrives as before.
    if not card.is_aura or not card.targets:
        return True
    spec = card.targets[0]
    ctx = EffectContext(
        state=state, controller=controller, source_oid=oid, source_name=card.name
    )
    if spec.kind == "player":
        if restrict is not None:
            return False
        clause = spec.selector.get("controller", "any")
        allowed = None if clause == "any" else set(select_players(ctx, clause))
        seats = [
            pid
            for pid in state.alive()
            if (allowed is None or pid in allowed) and not player_protected_from(state, pid, oid)
        ]
        if not seats:
            return False
        chosen = yield from ask_player(
            ctx, f"Which player will {card.name} enchant?", seats, controller
        )
        if chosen is None:
            return False
        obj.enters_attached_to_player = chosen
        return True
    pool = _aura_host_pool(state, oid, controller)
    if restrict is not None:
        allowed = set(resolve_pool(ctx, {**dict(restrict), "zone": "battlefield"}))
        pool = [host for host in pool if host in allowed]
    if not pool:
        return False
    chosen = yield from ask_objects(ctx, f"What will {card.name} enchant?", pool, 1, 1, controller)
    if not chosen:
        return False
    obj.enters_attached_to = chosen[0]
    return True


def _aura_host_pool(state: GameState, oid: int, controller: int) -> list[int]:
    """Every permanent (or graveyard card) the Aura ``oid`` could enchant as it
    enters under ``controller``: its enchant clause -- the first target spec --
    less protection (702.16c). Not targeting, so hexproof, shroud and ward do
    not narrow it. Empty for an "enchant player" clause, whose host is a seat.
    """
    card = state.card_of(state.objects[oid])
    spec = card.targets[0]
    if spec.kind == "player":
        return []
    if spec.kind == "card_in_graveyard":
        # "Enchant creature card in a graveyard" (Animate Dead): the host is a
        # card, so protection -- an ability that functions on the battlefield
        # (113.6) -- does not narrow it.
        return graveyard_hosts(state, oid, controller)
    ctx = EffectContext(
        state=state, controller=controller, source_oid=oid, source_name=card.name
    )
    selector = {**dict(spec.selector), "zone": "battlefield"}
    return [
        host
        for host in resolve_pool(ctx, selector)
        if host != oid and not protected_from(state, host, oid, attaching=True)
    ]


def enchant_clause_holds(state: GameState, aura_oid: int) -> bool:
    """Does the Aura ``aura_oid`` still satisfy its enchant clause where it is?

    303.4d: an Aura's enchant ability restricts what it can be attached to for
    as long as it is on the battlefield, and 704.5m puts one attached to an
    illegal object or player into its owner's graveyard. The clause is the
    Aura's first target spec, the one `offer_aura_host` and the cast read, asked
    of the one host it is on, for its controller now -- so "enchant creature
    you control" fails when the creature changes hands, "enchant creature with
    another Aura attached to it" when the other Aura leaves, and "enchant
    creature" when the host stops being one.

    ``True`` -- nothing to re-test -- for an Aura with no clause written (a Role,
    attached by the op that made it), for a printed non-Aura that became one
    (Necromancy, whose clause is the creature it returned), and for "enchant
    creature card in a graveyard" (Animate Dead), whose battlefield clause is
    the creature put onto the battlefield with it and whose graveyard host is
    `graveyard_hosts`' question. Not targeting, and not protection: hexproof,
    shroud and ward never apply, and protection is checked as the Aura
    attaches (`primitives.attach`).
    """
    obj = state.objects.get(aura_oid)
    if obj is None:
        return True
    card = state.card_of(obj)
    if not card.is_aura or not card.targets:
        return True
    spec = card.targets[0]
    if spec.kind == "card_in_graveyard":
        return True
    ctx = EffectContext(
        state=state, controller=obj.controller, source_oid=aura_oid, source_name=card.name
    )
    if obj.attached_to_player is not None:
        if spec.kind != "player":
            return False
        clause = spec.selector.get("controller", "any")
        return clause == "any" or obj.attached_to_player in select_players(ctx, clause)
    if obj.attached_to is None:
        return True
    if spec.kind == "player":
        return False
    return matches(ctx, obj.attached_to, {**dict(spec.selector), "zone": "battlefield"})


def offer_named_host(state: GameState, oid: int, controller: int, hosts: list[int]) -> bool:
    """303.4f's other half: the effect **names** the host -- "return … to the
    battlefield attached to that creature" (Unfinished Business), "…attached to
    that token" (Forum Filibuster). Returns whether the card may enter at all.

    ``hosts`` is what the arrival op's ``host_named`` selector resolved to, and
    its first entry is the host; nothing is asked. An Aura enters attached to it
    only if it could legally enchant it -- the same clause and protection test
    `offer_aura_host` builds its choice from, so a named host is held to exactly
    what a chosen one is. When it couldn't, or there is no host left to name
    (the creature never arrived), the answer is ``False`` and the Aura stays in
    the zone it was in (303.4g), which is the printed "(If the Auras can't
    enchant that creature, they remain in your graveyard.)" An Aura with no
    enchant clause written -- a Role token -- is held only to protection, by
    `primitives.attach` as it enters.

    An Equipment always enters, attached to the host if `primitives.attach`
    allows it and unattached if not (701.3b leaves it where it is; here that is
    on the battlefield, equipping nothing). Anything else -- the creature an
    "Aura and/or Equipment" pool may not hold -- enters unattached.

    The answer is left on `obj.enters_attached_to` for `_enter_battlefield`, so
    the card is attached as it enters, before ENTERS_BATTLEFIELD goes out, as
    `offer_aura_host`'s answer is.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return True
    card = state.card_of(obj)
    obj.enters_attached_to = None
    obj.enters_attached_to_player = None
    host = next((h for h in hosts if h != oid), None)
    if card.is_aura:
        if host is None:
            return False
        if card.targets and host not in _aura_host_pool(state, oid, controller):
            return False
        obj.enters_attached_to = host
        return True
    if host is not None and card.is_equipment:
        obj.enters_attached_to = host
    return True


def _apply_board_enters_tapped(state: GameState, obj: GameObject) -> None:
    """"Creatures your opponents control enter tapped." Authority of the Consuls.

    The whole family -- Imposing Sovereign, Kismet, Frozen Aether, Loxodon
    Gatekeeper, Root Maze, Orb of Dreams, Thalia Heretic Cathar -- and the one
    thing a card's own ``replacements`` can never say. That list is a closed
    ``self_*`` Literal read off the **arriving** card, so every branch of it
    speaks about itself; `self_enters_tapped` on Authority taps the enchantment
    and leaves the opponents alone. This is the other direction: a static on one
    permanent, about somebody else's arrivals, however they arrive -- cast, put
    onto the battlefield, created as a token, returned from a graveyard -- since
    they all funnel through here.

    Read before the printed loop below, not after, and it does not matter which:
    both only ever set ``tapped`` to True, and neither reads the other. Before,
    so the printed "…unless you pay 3 life" branch keeps the last word on its own
    card.

    **The arriving permanent is excluded as a source.** Orb of Dreams says
    "Permanents enter tapped" and does not tap itself: a permanent's own static
    is not applying to its own entrance, and by this point in `_enter_battlefield`
    the object is already in ``state.battlefield`` -- which is what makes the
    ordinary `_matches` filter language work here at all, and would otherwise
    make every symmetric card in the family tap itself on arrival. That is the
    same defect, reached from the other side, that `self_enters_tapped` gave ten
    of these cards.
    """
    # Looked up per call: tests patch `characteristics._battlefield_statics`.
    from .characteristics import _battlefield_statics, _matches

    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "enters_tapped":
            continue
        if source_obj.oid == obj.oid:
            continue
        if _matches(state, obj, source_obj, static.get("affects")):
            obj.tapped = True
            return


def board_untaps_arrival(state: GameState, obj: GameObject) -> bool:
    """Does an `enters_untapped` static make ``obj`` enter untapped?

    "As long as Archelos is untapped, other permanents enter untapped" (Archelos,
    Lagoon Mystic); "Lands you control enter untapped" (Horizon Explorer). The
    mirror of `_apply_board_enters_tapped`: a static on one permanent about
    other permanents' arrivals, however they arrive.

    Asked with `_matches_wherever`, so it answers for a permanent that is about
    to arrive as well as for one already placed: `offer_enters_costs` asks it a
    moment before the move, to skip a "pay 3 life or it enters tapped" question
    whose answer could not change anything. The arriving permanent is excluded
    as a source, for `_apply_board_enters_tapped`'s reason.
    """
    # Looked up per call: tests patch `characteristics._battlefield_statics`.
    from .characteristics import _battlefield_statics, _matches_wherever

    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "enters_untapped":
            continue
        if source_obj.oid == obj.oid:
            continue
        if _matches_wherever(state, obj, source_obj, static.get("affects") or {}):
            return True
    return False


def _apply_board_enters_untapped(state: GameState, obj: GameObject) -> None:
    """Untap an arrival an `enters_untapped` static describes.

    Applied after everything that can make an arrival tapped: an effect that
    puts the permanent onto the battlefield tapped, a board `enters_tapped`
    static and the permanent's own "enters tapped" replacement. 614.12 makes
    each of those a replacement on the same event, and 616.1 lets the affected
    permanent's controller order them; applying this one last is the order
    every controller would choose, so it is not asked. Two statics that
    disagree -- Archelos untapped beside Authority of the Consuls -- end
    untapped for the same reason.
    """
    if obj.tapped and board_untaps_arrival(state, obj):
        obj.tapped = False


def _board_additional_counters(state: GameState, obj: GameObject) -> list[tuple[str, int]]:
    """ "Each planeswalker you control enters with an additional loyalty counter
    on it." Oath of Gideon (614.1c).

    `_apply_board_enters_tapped`'s shape with a quantity: a static on one
    permanent about other permanents' arrivals, whichever way they arrive. A
    replacement on the *entering* and nothing else -- which is the whole reason
    it is not `replace_counters` with an addend: that one reaches every
    placement, so it would also add one to each +1 loyalty cost, and the
    printed card never does.

    Returns ``(kind, amount)`` per matching static rather than writing them:
    each is one more replacement on the single 122.6 placement
    `_entering_counters` orders, so Hardened Scales and Doubling Season apply
    to the total the permanent enters with and not to each source apart.
    Every matching static adds its own amount (two Oaths, two counters). The
    arriving permanent is excluded as a source, as in
    `_apply_board_enters_tapped`.

    **The amount may be a count** -- Giada, Font of Hope: "Each other Angel you
    control enters with an additional +1/+1 counter on it **for each Angel you
    already control**." Still the replacement, evaluated as the Angel enters,
    so it is never on the battlefield at its printed size; a `permanent_enters`
    trigger running `add_counters` would be respondable and late.

    "Already" is the whole difficulty, because by this point the arrival is in
    ``state.battlefield`` and an ordinary count would include it. So the count
    leaves out the **entering group** -- the arrival itself and everything that
    entered in the same simultaneous event (`state.event_batch`, read off the
    turn ledger). Two Angels created by one effect see only the Angels that
    were there before, which is the printed ruling. For the same reason a
    source in that group applies nothing: Giada entering alongside an Angel was
    not on the battlefield when the Angel's entry was decided (614.12).

    **Or a turn-ledger tally** -- Gorma, the Gullet: "...for each creature that
    died under your control this turn." Read through the static value language
    (`_static_value`) at the moment of entry, with "you" the source's
    controller; no deaths is zero, and zero adds nothing. A death is never the
    arrival, so "already" has nothing to leave out.
    """
    # Looked up per call: tests patch `characteristics._battlefield_statics`.
    from .characteristics import (
        _battlefield_statics,
        _matches,
        _matching_objects,
        _static_value,
    )

    entering = {
        entry.oid
        for entry in state.turn_ledger.permanents_entered
        if entry.batch == state.event_batch
    } | {obj.oid}
    out: list[tuple[str, int]] = []
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "enters_with_additional_counters":
            continue
        if source_obj.oid in entering:
            continue
        if not _matches(state, obj, source_obj, static.get("affects")):
            continue
        amount = static.get("amount", 1)
        if isinstance(amount, Mapping) and "count" in amount:
            amount = sum(
                1
                for other in _matching_objects(state, amount["count"], source_obj)
                if other.oid not in entering
            )
        elif isinstance(amount, Mapping):
            amount = _static_value(state, amount, source_obj)
        if int(amount) > 0:
            out.append((str(static.get("counter")), int(amount)))
    return out


def _compleated_reduction(obj: GameObject, card: CardDef) -> int:
    """Compleated (702.150a): two fewer loyalty per Phyrexian symbol paid with life.

    "If this permanent would enter with one or more loyalty counters on it and
    the player who cast it chose to pay life for any of its Phyrexian mana
    symbols, it enters with two fewer loyalty counters for each Phyrexian mana
    symbol life was paid for." Returned as the number of counters to take off,
    because it is one more replacement on the arrival's loyalty and
    `_entering_counters` decides where in the order it goes -- the printed
    ruling: "Any other replacement effect that would apply to the number of
    loyalty counters it enters the battlefield with will apply as normal."

    "**Would enter with one or more**" is the floor and the guard both: a walker
    the arrival gave no loyalty is untouched, and the count stops at zero; a
    walker reduced to zero is then binned by 704.5i, which is what the rule
    means to happen.

    Only on the arrival that *was* the cast (`entered_by_cast`): the count is a
    fact about how one casting was paid, and a walker blinked or reanimated later
    enters with its printed loyalty.
    """
    if Keyword.COMPLEATED.value not in card.keywords:
        return 0
    if not obj.entered_by_cast or obj.cast_phyrexian_life <= 0:
        return 0
    return 2 * obj.cast_phyrexian_life


def _graveyard_replacement(state: GameState, obj: GameObject, card: CardDef) -> Zone | None:
    """Where a card or token headed for a graveyard actually goes -- 614.

    "If a card or token would be put into a graveyard from anywhere, exile it
    instead." -- Rest in Peace; Leyline of the Void says it about one player's
    cards, Planar Void about a different subset again.

    Returns the replacement zone, or ``None`` when no static on the board speaks
    about this object. Short-circuits before touching the statics at all when
    there are none, because this runs on **every** zone change into a graveyard --
    every mill, discard, death and resolved spell in the game.

    `affects_player` is read against the object's **owner**, not its controller.
    That is the printed relation: Leyline of the Void says "your opponents'
    graveyards", and a creature you have stolen still goes to its owner's
    graveyard (404.1), so the seat whose graveyard is being replaced is the
    owner's. Reading the controller would exile a stolen card that should go to
    its owner's pile untouched.

    `affects` narrows by printed characteristics -- "creature cards", "instant and
    sorcery cards" -- and is matched against the printed face rather than derived
    characteristics, because the object is leaving and by this point its
    battlefield state is gone. `_matches_printed` is the same matcher
    `graveyard_cast_allows` uses, and for its reason.

    A **token** is covered by default, which is the printed "a card **or token**".
    `affects_token: false` is how a card that says only "card" would opt out; no
    printed card in this family does, so nothing sets it today and the default is
    the common case rather than a guess.
    """
    # Looked up per call: tests patch `characteristics._battlefield_statics`.
    from .characteristics import _battlefield_statics, _matches_printed

    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "replace_graveyard":
            continue
        if obj.is_token and static.get("affects_token") is False:
            continue
        # No default. The loader already refuses a `replace_graveyard` without
        # `affects_player`, so this is defence in depth rather than a live path
        # -- but the default that suggests itself here is `"any"`, and `"any"` is
        # precisely what turns Leyline of the Void into Rest in Peace. A static
        # that reached this point malformed should do nothing at all, which is
        # the failure a test can see, rather than silently becoming the most
        # powerful card in the family.
        if (who := static.get("affects_player")) is None:
            continue
        if who == "you" and obj.owner != source_obj.controller:
            continue
        if who == "opponent" and obj.owner == source_obj.controller:
            continue
        if (filt := static.get("affects")) is not None and not _matches_printed(card, filt):
            continue
        return Zone(str(static.get("destination", "exile")))
    return None


#: What a replaced death still owes once the card has moved: ``(source oid, the
#: replacement's controller, token ids to create)``.
_DiesRider = tuple[int, int, tuple[str, ...]]


def _dies_replacement(
    state: GameState, obj: GameObject, card: CardDef
) -> tuple[Zone, _DiesRider] | None:
    """Where a dying permanent goes instead, and what its replacement creates -- 614.

    "If a nontoken creature an opponent controls would die, instead exile that
    card and create a 2/2 black Zombie creature token." -- Kalitas, Traitor of
    Ghet. Asked by `move_object` about a battlefield-to-graveyard move only,
    while the permanent is still on the battlefield, so `affects` reads it as it
    stands -- its controller, `is_token`, its type -- with `_matches`, the
    filter language every static speaks.

    **The affected player's own replacements come first** (616.1). A creature
    under `dies_to` or `leaves_to`, one carrying a finality counter (122.1g),
    or one a `replace_graveyard` would also exile, belongs to a player who would apply that one and leave nothing dying
    for Kalitas to make a Zombie from, so this does not apply to it. That is the
    choice the engine makes for them without asking, as it does for the
    commander replacement.

    A source that left the battlefield in this same simultaneous event still
    applies (`GameState.leaving_dies_replacers`): Kalitas dying beside an
    opponent's creatures in one wrath still exiles them. One static applies per
    death -- the event is no longer a death once one has (614.5) -- and the
    first in battlefield order is the one taken.
    """
    if obj.dies_to or obj.leaves_to or obj.counter(FINALITY) > 0:
        return None
    # Looked up per call: tests patch `characteristics._battlefield_statics`.
    from .characteristics import _battlefield_statics, _matches

    candidates = [
        (source_obj, static)
        for source_obj, static in _battlefield_statics(state)
        if static.get("effect") == "replace_dies"
    ]
    candidates.extend(
        (source_obj, static)
        for batch, source_obj, static in state.leaving_dies_replacers
        if batch == state.event_batch
    )
    if not candidates:
        return None
    if _graveyard_replacement(state, obj, card) is not None:
        return None
    for source_obj, static in candidates:
        if not _matches(state, obj, source_obj, static.get("affects")):
            continue
        tokens = tuple(str(token_id) for token_id in static.get("and_create", ()))
        rider = (source_obj.oid, source_obj.controller, tokens)
        return Zone(str(static.get("destination", "exile"))), rider
    return None


def _remember_leaving_dies_replacer(state: GameState, obj: GameObject) -> None:
    """Keep a leaving permanent's `replace_dies` statics for the rest of its event.

    Snapshotted before `reset_permanent_state` hands control back to the owner,
    because "an opponent" is measured against the controller Kalitas had. Older
    entries are dropped as the batch moves on, so the list never outgrows one
    simultaneous event.
    """
    from .characteristics import _static_active, abilities_of

    statics = [
        ability.static
        for ability in abilities_of(state, obj.oid)
        if ability.is_static
        and ability.static
        and ability.static.get("effect") == "replace_dies"
        and Zone.BATTLEFIELD in ability.active_zones
        and _static_active(state, obj, ability.static)
    ]
    batch = state.event_batch
    kept = [entry for entry in state.leaving_dies_replacers if entry[0] == batch]
    if statics:
        snapshot = replace(obj)
        kept.extend((batch, snapshot, static) for static in statics)
    state.leaving_dies_replacers[:] = kept


#: One replacement on the counters an arriving permanent is given, as
#: `_entering_counters` orders them: ``("add", n)`` is an "enters with" (printed,
#: starting loyalty, Giada, Oath of Gideon, riot); ``("scale", multiplier,
#: addend)`` is a `replace_counters` static (Hardened Scales, Doubling Season);
#: ``("reduce", n)`` is compleated.
_EnteringEffect = tuple


def _entering_effect_applies(effect: _EnteringEffect, count: int) -> bool:
    """Whether a replacement applies to the arrival as it now stands (616.1).

    An "enters with" always does. The other two say "**if** one or more
    counters would be put" / "would enter with **one or more**", so on a count
    of zero they are not applicable *yet* -- Hardened Scales does not give one
    counter to a creature entering with none -- and become applicable once an
    "enters with" has been applied (616.1e).
    """
    return effect[0] == "add" or count > 0


def _apply_entering_effect(effect: _EnteringEffect, count: int) -> int:
    """One replacement applied to the count the ones before it left."""
    if effect[0] == "add":
        return count + int(effect[1])
    if effect[0] == "scale":
        return count * int(effect[1]) + int(effect[2])
    return max(0, count - int(effect[1]))


def _entering_counters(
    state: GameState, obj: GameObject, kind: str, adds: list[int], reduction: int = 0
) -> int:
    """How many ``kind`` counters an arriving permanent enters with -- one placement.

    122.6: counters a permanent is given *as it enters* are "put on" it, and
    they are put on in **one** event, however many effects contributed to the
    number. Every "enters with" is a replacement effect (614.1c; a
    planeswalker's loyalty is the intrinsic one in 306.5b), and so are Hardened
    Scales, Doubling Season and compleated -- so they are all replacements on
    the same event, each applied once (614.5), in the order the affected
    permanent's controller chooses (616.1; Hardened Scales' ruling: "you choose
    the order to apply those effects, no matter who controls the sources").

    What was wrong before: each "enters with" was replaced on its own, and
    Giada's and Oath of Gideon's extra counters were not replaced at all. So
    Doubling Season with a printed-two Hydra under Giada gave 2*2 + 1 = 5
    rather than (2+1)*2 = 6, Hardened Scales gave a creature entering with only
    Giada's counter nothing extra, and a printed counter and a riot counter
    would each have collected their own Hardened Scales bonus.

    **The order is the controller's, and the engine takes the one that leaves
    the most counters** -- the order a player picks for counters on their own
    permanent, and the reason the choice is not asked: no shipped "enters with"
    puts on a counter its controller would want fewer of. The search is over
    every order of a handful of effects, deduplicated, and it matters in
    exactly two places:

    - **addends before multipliers**: Hardened Scales then Doubling Season is
      (n+1)*2, the other way n*2+1.
    - **compleated** (702.150a) is not always best last. It applies only to an
      arrival that "would enter with one or more loyalty counters", so it can
      be chosen only once some "enters with" has applied (616.1f) -- but not
      necessarily the walker's own. A walker at three loyalty with both
      symbols paid for in life (four fewer) under Oath of Gideon: Oath, then
      compleated (one to zero), then the printed three, is three; printed then
      Oath then compleated is zero, binned. With a multiplier it is the other
      way round: 2L - 2k beats 2(L - 2k). Rather than encode the cases, every
      order 616.1e-f allows is tried. This is the literal reading of 616.1 and
      the compleated ruling ("any other replacement effect ... will apply as
      normal"); no ruling addresses Oath of Gideon and compleated together.

    `primitives.add_counters` keeps battlefield order for a placement on the
    battlefield, the divergence `docs/rules-coverage.md` records; an arrival's
    own counters are the one placement whose order is now the controller's.

    Not a cost (122.6a: the permanent's controller puts them), so every
    applicable static applies, ``effects_only`` included. Written onto the
    object by the caller before it is ever seen; the COUNTER_PLACED is
    `_fire_entered_with_counters`'s, once it has arrived.
    """

    effects: list[_EnteringEffect] = [("add", n) for n in adds if n > 0]
    if not effects:
        return 0
    if counters_prohibited(state, obj.oid, kind):
        # "Can't have -1/-1 counters put on them": the permanent enters without
        # them -- a persisted creature comes back with no counter at all.
        return 0
    effects += [
        (
            "scale",
            int(static.get("counter_multiplier") or 1),
            int(static.get("counter_addend") or 0),
        )
        for static in counter_placement_replacements(state, obj.oid, kind, by=obj.controller)
    ]
    if reduction > 0:
        effects.append(("reduce", reduction))

    memo: dict[tuple[tuple[_EnteringEffect, ...], int], int] = {}

    def best(remaining: tuple[_EnteringEffect, ...], count: int) -> int:
        # 616.1e: one applicable replacement at a time, the controller's pick,
        # until none still applies. Each is applied once (614.5) and is *not*
        # skipped by being chosen late -- an inapplicable one simply cannot be
        # chosen yet. Duplicates (two Oaths, two Seasons) are one choice.
        key = (remaining, count)
        if key not in memo:
            options = [
                best(remaining[:i] + remaining[i + 1 :], _apply_entering_effect(effect, count))
                for i, effect in enumerate(remaining)
                if (i == 0 or effect != remaining[i - 1])
                and _entering_effect_applies(effect, count)
            ]
            memo[key] = max(options, default=count)
        return memo[key]

    return best(tuple(sorted(effects)), 0)


def _fire_entered_with_counters(
    state: GameState, obj: GameObject, before: Mapping[str, int]
) -> None:
    """COUNTER_PLACED for the counters a permanent entered with -- 122.6.

    "Some spells and abilities refer to counters being 'put' on an object.
    This refers to putting counters on that object while it's on the
    battlefield **and also to an object that's given counters as it enters
    the battlefield**." So "whenever you put one or more +1/+1 counters on
    this creature" (Exemplar of Light) triggers for the counters Giada, Font
    of Hope gives it as it enters, and the printed ruling on Simic Ascendancy
    and Sharktocrab says the same: "An ability that triggers when counters are
    put on a permanent will trigger if that permanent somehow enters the
    battlefield with those counters."

    What was wrong without this: the counters were written straight onto the
    object and nothing fired, on the reasoning that the permanent was never on
    the battlefield without them. True, and the reason they are written
    *before* the arrival -- but 122.6 says they were still put there.

    Fired **after** ENTERS_BATTLEFIELD, so the permanent is on the battlefield
    and its own "whenever ... on this creature" is among the candidates. One
    event per kind, carrying what actually arrived -- every enters-with path
    (printed counters, starting loyalty, a Saga's first lore counter, defense,
    `enters_with_additional_counters`, riot, compleated) has already been
    applied, replacements included, so the amount is the count on the object
    less whatever it carried in. One event and not one per source, because it
    is one event: the permanent entering with its counters, and "one or more"
    triggers once for it.

    ``put_by`` is the permanent's controller (122.6a: "the permanent's
    controller puts them"), whoever's static supplied them. ``source`` is the
    permanent itself -- no spell or ability placed them.

    **Not a chapter.** A Saga's first lore counter is reported here like any
    other, and chapter I is still `sagas.entered`'s alone: chapters ride
    CHAPTER_REACHED, which only `sagas.chapters_reached` fires, and that is not
    called from here -- so chapter I triggers exactly once.
    """
    for kind, have in list(obj.counters.items()):
        amount = have - before.get(kind, 0)
        if amount <= 0:
            continue
        fire(
            state,
            EventType.COUNTER_PLACED,
            player=obj.controller,
            source=obj.oid,
            oid=obj.oid,
            counter=kind,
            amount=amount,
            put_by=obj.controller,
            # What it carried in -- nought for a new object (400.7) -- so an
            # `nth` trigger sees an arrival with ten counters cross ten.
            before=before.get(kind, 0),
        )


def _enter_battlefield(
    state: GameState,
    obj: GameObject,
    card: CardDef,
    *,
    forced_tapped: bool = False,
    cause: str = "",
    from_zone: Zone | None = None,
    enters_with: Mapping[str, int] | None = None,
) -> None:
    """Apply enter-the-battlefield replacements, then fire the ETB event."""
    obj.entered_turn = state.turn
    obj.tapped = forced_tapped
    # 716.3: a Class enters at level 1. Here and not in `reset_permanent_state`,
    # which runs on the way *out* and would take the level from the object a
    # leaves-the-battlefield trigger is about to be collected off -- see
    # `GameObject.class_level`.
    obj.class_level = 1
    # 719.3d and 400.7: a Case enters unsolved, for the same reason.
    obj.solved = False
    # "…**if it was cast**" (603.6e). Written here, before the replacements and
    # long before the ENTERS_BATTLEFIELD event below, because the trigger's own
    # intervening-if is evaluated as the ability queues off that event.
    #
    # Written on *every* arrival, so it describes this trip and no other:
    # `cast_step` and the other `cast_*` stamps are set once by
    # `stack.push_spell` and never cleared, and a permanent that was cast, died
    # and came back would still answer to them.
    #
    # `cause == "resolved"` alone is not the clause either. A **copy** of a
    # permanent spell resolves the same way and was never cast (707.10), and it
    # is a fresh object with no cast stamp on it -- so the two halves together
    # are what the sentence says, and each one alone is a wider card.
    obj.entered_by_cast = cause == "resolved" and obj.cast_step is not None
    # Impending (702.176a) asks "was **this** permanent's impending cost paid",
    # and only its own resolution can say yes. `stack._resolve_spell` writes the
    # flag just before this move; every other arrival -- a reanimation, a
    # flicker, a return from exile -- is a new object (400.7) that was never
    # cast, so the stamp left over from an earlier cast must not reach the
    # replacement below.
    if cause != "resolved":
        obj.cast_impending = False
        # Escape (702.138c) asks the same thing of the same arrival: a
        # permanent that escaped, left and came back did not escape this time.
        obj.cast_escaped = False
        # A granted evoke's sacrifice is owed by the evoked cast alone.
        obj.cast_evoke_sacrifice = False
        # And so is a printed one (702.74a, "if its evoke cost was paid"): a
        # reanimated Mulldrifter was not cast at all, and stays.
        obj.cast_evoked = False
        # And "if {G}{G} was spent to cast it": nothing was, this time.
        obj.mana_spent_by_color = NO_MANA_BY_COLOR
    # A fresh arrival answers for nothing that happened before it.
    obj.left_with = ()
    # What it carried in, so the counters it enters with -- and only those --
    # are reported as put on it (122.6). See `_fire_entered_with_counters`.
    counters_before = dict(obj.counters)
    # The "enters with" amounts, per kind, before any counter replacement: they
    # are one placement (122.6) and are put on together below.
    entering: dict[str, list[int]] = {}

    # Cleared once the loop below has read it: the answer belongs to this one
    # arrival, and a permanent that leaves and comes back is a new object
    # (400.7) whose controller has not been asked anything.
    paid_on_arrival = obj.enters_cost_paid
    obj.enters_cost_paid = False
    # The same one-arrival answer, from `offer_enters_copy` a moment ago.
    copy_on_arrival = obj.enters_copy_of
    obj.enters_copy_of = None
    # And the chapter `offer_read_ahead` was told, for the lore counter below
    # and for `sagas.entered` at the end.
    read_ahead = obj.read_ahead_chapter
    obj.read_ahead_chapter = None
    # And what `offer_as_enters_effects` bound, per replacement, for the
    # "enters with X counters" amounts below.
    as_enters_bound = obj.as_enters_bindings or {}
    obj.as_enters_bindings = None
    _apply_board_enters_tapped(state, obj)
    # A list rather than the tuple itself: a copy applied below appends the
    # copied face's "enters with" counters to it (614.12).
    replacements = list(card.replacements)
    for index, replacement in enumerate(replacements):
        event = replacement.get("event")
        # "…unless you control a Mountain or a Plains" (614.12). Evaluated here
        # rather than by a static, because the answer is only ever asked once
        # and the board it is asked about is the one the permanent is arriving
        # on -- `_add_to_zone` has already run, so `exclude_self` is what makes
        # "two or more *other* lands" count the right number.
        if not evaluate_condition(
            state, replacement.get("condition"), controller=obj.controller, source=obj.oid
        ):
            continue
        if event == "self_enters_as_copy":
            # 614.1b: applied *as* it enters, so the permanent is never seen as
            # itself -- which is exactly what a `self_enters` trigger running
            # `become_copy` could not promise.
            #
            # `duration` defaults to ``permanent``: a copy applied as a
            # permanent enters lasts as long as the permanent does (706.2 has no
            # duration). Cursed Mirror's "until end of turn" is the timed form,
            # which `clear_until_eot` ends -- and with it the exception, so the
            # artifact is its printed self again.
            #
            # ``except_``'s ``add_keywords`` is 707.9b: "…except it has haste"
            # is written into the copiable values, on `copying_keywords`.
            #
            # The rest of this loop goes on reading the **printed** card's
            # replacements, which is what every card in this family wants:
            # Vesuva's "enter tapped" is printed on Vesuva, not on the land it
            # copies. The one addition is the copied face's "enters with"
            # counters, appended below.
            if copy_on_arrival is not None:
                exception = replacement.get("except_") or {}
                # "…except **if this creature was embalmed**, the token has no
                # mana cost…" (Vizier of Many Faces): an exception that is
                # part of the copy only when its condition holds, judged now,
                # before the copy applies, with the arriving permanent as the
                # source. Failing, the copy is a plain one (707.9b).
                if not evaluate_condition(
                    state,
                    exception.get("condition"),
                    controller=obj.controller,
                    source=obj.oid,
                ):
                    exception = {}
                obj.copying = copy_on_arrival
                obj.copy_overrides_with_copy = False
                obj.copying_until_eot = replacement.get("duration") == "end_of_turn"
                added = exception.get("add_keywords")
                obj.copying_keywords = frozenset(added) if added else None
                # "…and it isn't legendary" (Spark Double), and "…except his
                # name is Chameleon, Master of Disguise" -- the two other
                # copiable values an exception rewrites, read by `card_of`.
                dropped = exception.get("remove_supertypes")
                obj.copying_remove_supertypes = frozenset(dropped) if dropped else None
                # "…except it's an artifact in addition to its other types"
                # (Phyrexian Metamorph).
                types_added = exception.get("add_types")
                obj.copying_add_types = frozenset(types_added) if types_added else None
                # "…except it's an artifact" (Machine God's Effigy): the type
                # line replaced rather than added to.
                retyped = exception.get("set_types")
                obj.copying_set_types = frozenset(retyped) if retyped else None
                # "…it's a Zombie in addition to its other types", "…it's
                # white", "…the token has no mana cost" (Vizier of Many Faces;
                # Deceptive Frostkite's Dragon) -- `copy_permanent`'s keys of
                # the same names, here as the copy's own copiable values. A
                # token's creating exception does not survive this copy
                # (`GameObject.live_copy_overrides`), so these are the only
                # ones the copy has.
                subtypes_added = exception.get("add_subtypes")
                obj.copying_add_subtypes = (
                    frozenset(subtypes_added) if subtypes_added else None
                )
                colors = exception.get("colors")
                obj.copying_colors = frozenset(colors) if colors is not None else None
                obj.copying_no_mana_cost = bool(exception.get("no_mana_cost"))
                # "…and she's a legendary Trill in addition to her other types"
                # (Ezri Dax, Newly Joined): `become_copy`'s key of the same
                # name, so the copy of a nonlegendary creature is legendary
                # from the moment it arrives and the legend rule sees it.
                supertypes_added = exception.get("add_supertypes")
                obj.copying_add_supertypes = (
                    frozenset(supertypes_added) if supertypes_added else None
                )
                obj.copying_power = None
                obj.copying_toughness = None
                obj.copying_own_abilities = None
                # "…and it has "{T}: Add {U}."" (Machine God's Effigy): a
                # quoted ability, written once under the card's
                # `grantable_abilities`, on the copied face (707.9b).
                quoted = tuple(int(i) for i in exception.get("add_abilities") or ())
                obj.copying_add_abilities = quoted or None
                obj.copying_name = exception.get("name")
                state.bump_chars()
                # 614.12: the copied face's own "enters with" -- above all a
                # planeswalker's intrinsic starting loyalty (306.5b), which
                # the loader compiles as one -- applies to a permanent entering
                # as a copy of it. Appended to the list this loop is walking, so
                # they join the one placement below (122.6). Only counters: the
                # printed card's other replacements stay the ones read, as the
                # note above says.
                replacements.extend(
                    r
                    for r in state.registry.get(copy_on_arrival).replacements
                    if r.get("event") == "self_enters_with_counters"
                    or (
                        r.get("event") == "self_enters"
                        and (r.get("modify") or {}).get("counters")
                    )
                )
                # "…except it enters with an additional +1/+1 counter on it if
                # it's a creature, it enters with an additional loyalty counter
                # on it if it's a planeswalker" (Spark Double). Part of the same
                # replacement (614.1c), so judged now, against the copy -- the
                # 0/0 is never seen at its printed size, and a planeswalker copy
                # enters with its copied loyalty and the extra one in a single
                # placement.
                for entry in exception.get("enters_with") or ():
                    if not evaluate_condition(
                        state,
                        entry.get("condition"),
                        controller=obj.controller,
                        source=obj.oid,
                    ):
                        continue
                    # "…except it enters with X additional +1/+1 counters on
                    # it" (Altered Ego): X is the one announced on casting,
                    # read from `cast_x` as `self_enters_with_counters` reads it.
                    ctx = EffectContext(
                        state=state,
                        controller=obj.controller,
                        source_oid=obj.oid,
                        x=obj.cast_x,
                    )
                    # "…equal to the power of the other card" (The
                    # Mimeoplasm): what this replacement's ``as_enters``
                    # effects exiled, and the model `offer_as_enters_effects`
                    # bound as ``copied``.
                    ctx.bindings.update(as_enters_bound.get(index, {}))
                    entering.setdefault(str(entry["counter"]), []).append(
                        evaluate_value(ctx, entry.get("amount", 1))
                    )
            continue
        if event == "self_enters_prepared":
            # "This creature **enters prepared**." A characteristic of the
            # arrival, in the slot enters-tapped occupies, and not a trigger:
            # the permanent is never seen unprepared, so nothing can respond in
            # the window between its arriving and its state being set -- and
            # `self_enters` triggers reading `has_prepared` would answer
            # differently depending on which of them the controller ordered
            # first.
            obj.prepared = True
            continue
        if event == "self_enters_tapped" or (
            event == "self_enters" and replacement.get("modify", {}).get("tapped")
        ):
            # "…**unless** you pay 3 life." The offer was made and answered a
            # moment ago, just before the move, by whichever path is putting
            # this permanent onto the battlefield -- see `offer_enters_costs`.
            # Read here rather than asked here because `move_object` is not a
            # generator and cannot stop for a decision, and making it one would
            # put a suspend point inside every zone change in the engine.
            if replacement.get("unless_cost") and paid_on_arrival:
                continue
            obj.tapped = True
        elif event == "self_enters_with_counters" or (
            event == "self_enters" and "counters" in replacement.get("modify", {})
        ):
            # `modify` defaults to `{}` in the schema, so `get("modify", replacement)`
            # returned that empty dict rather than falling back -- and the
            # top-level `counter`/`amount` form was then silently dropped. A card
            # written that way entered with no counters at all and nothing said
            # so, which is the exact failure the DSL's load-time checks exist to
            # prevent. Fall back only when `modify` has nothing in it.
            # "…for each other Human you control" (Éomer, King of Rohan). The
            # amount is a value expression, evaluated on the board the permanent
            # is arriving on with the arrival as the source -- the same context
            # the condition above is judged in, so `exclude_self` means "other"
            # and the count is the one 614.1c says the permanent is never seen
            # without.  A trigger running `add_counters` could not do this: it
            # would put the permanent on the battlefield at its printed size
            # first, and on Éomer, whose other enters trigger deals damage equal
            # to his power, the whole payload would turn on trigger ordering.
            # "This creature enters with **X** +1/+1 counters on it" (Goldvein
            # Hydra). `cast_x` is written by `stack.resolve` before the move and
            # is one of the few fields `reset_permanent_state` deliberately does
            # not clear, so the X the player announced is still readable here --
            # it simply was never passed in, and `{"x": true}` quietly evaluated
            # to 0. A printed 0/0 Hydra then arrived as a 0/0 and was binned by
            # state-based actions before anything could grow it.
            #
            # This is why 614.1c wants a replacement rather than a `self_enters`
            # trigger running `add_counters`: the permanent is never seen at its
            # printed size, so it is never seen dead.
            ctx = EffectContext(
                state=state,
                controller=obj.controller,
                source_oid=obj.oid,
                x=obj.cast_x,
            )
            # "…where X is twice the number of counters removed this way"
            # (Sin): the names this replacement's ``as_enters`` effects bound a
            # moment ago. Keyed by index, so only the printed card's own
            # replacements read them -- a copied face's appended "enters with"
            # sits past the end of the printed list.
            if replacement.get("as_enters") and index < len(card.replacements):
                ctx.bindings.update(as_enters_bound.get(index, {}))
            counters = (replacement.get("modify") or {}).get("counters") or {}
            if counters:
                for kind, amount in counters.items():
                    entering.setdefault(str(kind), []).append(evaluate_value(ctx, amount))
            elif replacement.get("counter") == sagas.LORE and read_ahead is not None:
                # Read ahead (702.155a): the Saga "enters with the chosen number
                # of lore counters", which is the 714.2b counter's amount and not
                # an addition to it -- one placement, so Doubling Season doubles
                # the chosen number rather than the one.
                entering.setdefault(sagas.LORE, []).append(read_ahead)
            else:
                entering.setdefault(str(replacement.get("counter", "+1/+1")), []).append(
                    evaluate_value(ctx, replacement.get("amount", 1))
                )

    # "As long as Archelos is untapped, other permanents enter untapped."
    # After every way an arrival can be made tapped above -- the moving effect's
    # own "tapped", a board `enters_tapped` static and the card's own
    # replacement -- so it has the last word over all three.
    _apply_board_enters_untapped(state, obj)

    # Turntimber Symbiosis: the "enters with" the moving effect itself names --
    # see `move_object`'s ``enters_with``. The same placement, for Giada's
    # reason below.
    for kind, amount in (enters_with or {}).items():
        entering.setdefault(str(kind), []).append(int(amount))

    # Yuna, Grand Summoner: the "enters with" promised to the spell this
    # permanent was (`spell_enters_with_counters`), on the same placement and
    # emptied as it is read -- the promise belongs to this arrival.
    promised = obj.cast_enters_with
    obj.cast_enters_with = {}
    for kind, amount in promised.items():
        entering.setdefault(str(kind), []).append(int(amount))
    # Opal Palace: the same promise, its size read now -- "the number of times
    # it's been cast from the command zone this game", which `Game` bumped as
    # this cast was made, after the mana that paid for it was spent.
    by_casts = obj.cast_enters_with_command_casts
    obj.cast_enters_with_command_casts = ()
    if by_casts:
        casts = state.players[obj.owner].commander_tax.get(obj.oid, 0)
        for kind in by_casts:
            if casts:
                entering.setdefault(str(kind), []).append(int(casts))

    # Bloodlord of Vaasgoth: a granted bloodthirst (702.54a), judged now, as
    # the permanent enters -- "if an opponent was dealt damage this turn" --
    # and on the same placement, for Yuna's reason above.
    thirst = obj.cast_bloodthirst
    obj.cast_bloodthirst = 0
    if thirst and any(
        state.turn_ledger.damage_taken.get(p, 0) > 0 for p in state.opponents(obj.controller)
    ):
        entering.setdefault("+1/+1", []).append(int(thirst))

    # Giada, Font of Hope and Oath of Gideon: more "enters with" on the same
    # placement, so the counter replacements below see them in the total.
    for kind, amount in _board_additional_counters(state, obj):
        entering.setdefault(kind, []).append(amount)

    # Riot (702.113), applied in the slot enters-with-counters occupies and for
    # its reason: 614.1c, so the creature is never on the battlefield without
    # whichever half its controller picked. The question was asked a moment ago,
    # just before the move, by `offer_riot_choice`.
    #
    # `granted_keywords` rather than an `until_eot` entry, which is the whole of
    # "or with haste": an until-end-of-turn haste on a creature that entered
    # this turn does the same thing today and nothing ever after, so from the
    # next turn a riot creature that took haste would be indistinguishable from
    # one that took the counter. `reset_permanent_state` emptied that set a few
    # lines ago, on this very move, so the grant is this arrival's and no
    # earlier one's.
    riot_choice = obj.riot_choice
    obj.riot_choice = None
    if riot_choice == RIOT_HASTE:
        obj.granted_keywords.add(Keyword.HASTE.value)
    elif riot_choice == RIOT_COUNTER:
        entering.setdefault("+1/+1", []).append(1)

    # Every "enters with" gathered, the counters are put on in one placement
    # (122.6), per kind: Hardened Scales and Doubling Season apply once to the
    # total and compleated takes its place in the order -- `_entering_counters`.
    reduction = _compleated_reduction(obj, card)
    for kind, amounts in entering.items():
        total = _entering_counters(
            state, obj, kind, amounts, reduction if kind == "loyalty" else 0
        )
        if total > 0:
            obj.add_counter(kind, total)

    # "…it gains haste until end of turn" (Arena of Glory), in the slot beside
    # riot and for a neighbouring reason: the creature is never on the
    # battlefield without it, so no attack declaration and no summoning-sickness
    # check can fall in between. Emptied as it is read, because the promise
    # belongs to this arrival -- a permanent that leaves and comes back is a new
    # object and nobody paid Arena of Glory for that one.
    #
    # `until_eot` and not `granted_keywords`, which is where riot's haste goes:
    # the printed clause says "until end of turn" and riot's says nothing, and
    # `clear_until_eot` sweeps only the one that asked to be swept.
    granted = obj.mana_granted_keywords
    obj.mana_granted_keywords = set()
    if granted:
        # Local: `primitives` imports `zones` for `move_object`.
        from .primitives import grant_keyword

        for keyword in sorted(granted):
            grant_keyword(state, obj.oid, keyword)

    # "…it gains haste and "At the beginning of the end step, sacrifice this
    # creature."" (Strago and Relm): the free cast's rider, cashed beside Arena
    # of Glory's and emptied for the same reason. Permanent rather than until
    # end of turn, because the printed sentence names no duration.
    rider = obj.cast_rider
    obj.cast_rider = None
    if rider is not None:
        # Local: `primitives` imports `zones` for `move_object`.
        from .primitives import grant_ability, grant_keyword

        for keyword in rider.keywords:
            grant_keyword(state, obj.oid, keyword, permanent=True)
        for index in rider.abilities:
            grant_ability(state, obj.oid, index, rider.source, permanent=True)

    # 303.4f: an Aura put onto the battlefield without being cast enters
    # attached to the host `offer_aura_host` had its controller choose a moment
    # ago, before ENTERS_BATTLEFIELD goes out, so no enters trigger and no
    # state-based action sees it enchanting nothing. Read and cleared here for
    # `riot_choice`'s reason: the answer belongs to this arrival.
    host, seat = obj.enters_attached_to, obj.enters_attached_to_player
    obj.enters_attached_to = obj.enters_attached_to_player = None
    if host is not None or seat is not None:
        # Local: `primitives` imports `zones` for `move_object`.
        from .primitives import attach, attach_to_player

        if host is not None:
            attach(state, obj.oid, host)
        else:
            attach_to_player(state, obj.oid, seat)

    # 708.2: a morph or a manifest **enters** face down -- it is never on the
    # battlefield face up, so the arrival event must already see the shell.
    # `stack._place_after_resolution` and `ops_counters.op_manifest` mark it
    # again after the move; marking it here, before ENTERS_BATTLEFIELD, is
    # what lets "whenever a face-down creature enters" match it, keeps
    # "whenever a land enters" from hearing a manifested land, and silences
    # the hidden card's own enters abilities, which it does not have.
    if obj.pending_face_down or cause == "manifest":
        obj.face_down = True

    state.bump_chars()
    fire(
        state,
        EventType.ENTERS_BATTLEFIELD,
        player=obj.controller,
        source=obj.oid,
        oid=obj.oid,
        card=card.id,
        was_creature="Creature" in card.types,
        # How it got here.  Kodama of the East Tree reads "if it wasn't put onto
        # the battlefield with this ability", and without the cause it has no
        # way to tell its own output from anything else's -- it would trigger on
        # the permanent it just put down, and again on that one's, forever.
        cause=cause,
        # **Where** it came from, which `cause` does not say: that names the
        # mechanism (`put_onto_battlefield`, `manifest`, `meld`) and the same
        # mechanism reaches the battlefield from any zone. Celes, Rune Knight
        # asks "if one or more of them **entered from a graveyard**", which is a
        # question about the zone and covers every route out of it --
        # reanimation, `return_from_graveyard`, a cast from the yard.
        #
        # The origin was on the separate ZONE_CHANGE event all along, and no
        # trigger maps to that one, so nothing could reach it.
        from_zone=from_zone.value if from_zone is not None else None,
        # One firing per **simultaneous** batch, for "whenever one or more
        # creatures enter". `permanent_enters` fires once per permanent, so a
        # mass reanimation would put three counters where the card prints one.
        # See `triggers._queue`; without this the batched flag had nothing to
        # group by on this event.
        batch=state.event_batch,
    )
    _fire_entered_with_counters(state, obj, counters_before)
    # A Saga entered with its first lore counter (714.2b), so chapter I triggers
    # (714.2c). The counter itself was put on by the replacement loop above, which
    # writes to the object directly -- its COUNTER_PLACED is the one just fired,
    # which reaches no chapter comparison -- so unlike every other route to a
    # lore counter there is no `add_counters` call to reach the chapter
    # comparison through, and this is the one place that says so. A Saga that
    # read ahead skipped every chapter below the one chosen (702.155).
    sagas.entered(state, obj, skipped=(read_ahead or 1) - 1)


# ----------------------------------------------------------------------
# convenience wrappers
# ----------------------------------------------------------------------


def destroy(
    state: GameState,
    oid: int,
    *,
    cause: str = "destroyed",
    by: int | None = None,
    no_regeneration: bool = False,
) -> bool:
    """Destroy a permanent unless something replaces the destruction.

    Four things can stop it, and they are four different mechanisms rather
    than one with a parameter:

    | | |
    |---|---|
    | `indestructible` | the destruction simply does not happen |
    | a **shield counter** (122.1c) | one counter is removed and nothing else changes |
    | a **regeneration** shield (701.15) | it is tapped, removed from combat and its damage removed, and one shield is spent |
    | **totem armor** (702.88a) | its damage is removed and the *Aura* is destroyed instead |

    A shield counter is checked **after** indestructible and **before**
    regeneration, and both halves of that are deliberate. Indestructible is not
    a replacement that consumes anything -- the destruction never happens -- so
    a permanent that survives on it must not be charged a counter, exactly as it
    is not charged a regeneration shield. Against regeneration, 616.1 would let
    the affected player choose between two replacements of the same event and
    the engine does not model that choice; the counter goes first because it is
    strictly the cheaper one, costing no tap, no removal from combat and no
    marked damage, so it is the one its controller would pick.

    It is **not indestructible**: a shielded permanent whose counters have run
    out falls straight through to the destruction. `no_regeneration` does not
    touch it either -- "it can't be regenerated" names regeneration, and a
    shield counter is a different replacement, the same way indestructible and
    totem armor are. Nor does a shield counter save anything from **sacrifice**
    (701.16b) or from 0 toughness, which is the absence of a rule rather than
    one: neither destroys, so neither reaches this function.

    Regeneration and totem armor are checked here rather than as `replacements`
    entries because that whitelist is about a permanent *entering the
    battlefield*, and this is the moment one leaves. Everything that destroys --
    the lethal-damage state-based action, the `destroy` op, deathtouch -- already
    routes through this function, which is what makes one check enough.

    Regeneration is checked **before** totem armor: a regenerating creature does
    not leave the battlefield at all, so nothing has happened for the Aura to
    replace. Ordered the other way, a Rancor-style shield would be eaten by a
    creature that was going to survive anyway.

    ``no_regeneration`` is the printed "It can't be regenerated." -- 701.15c:
    regeneration shields are simply **not applied** to this destruction. Note
    what it does *not* touch, because each is a card that would otherwise read
    wrong: the shield is not spent (the effect stops it applying, it does not
    consume it, so a creature that survives on indestructible keeps it);
    indestructible still saves the permanent, because that is a different
    replacement and Terminate has never beaten it; and totem armor still
    applies, for the same reason.

    A parameter rather than a mark on the object, and that is the whole reading
    of the sentence: "it can't be regenerated" belongs to *this* destruction.
    Marked on the permanent for the turn it would also cover the destruction
    that never happened -- an indestructible creature Terminated would go on
    being unregeneratable afterwards, which the printed card does not say. The
    turn-long form ("a creature dealt damage this way can't be regenerated this
    turn") is a different sentence and is not implemented.

    Returns True only if the permanent actually died.
    """
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    if "indestructible" in chars(state, oid).keywords:
        return False
    # A shield counter (122.1c). Imported here rather than at the top because
    # `primitives` imports *this* module for `move_object`; the cycle is real and
    # the function is the natural home for a counter mutation.
    from .primitives import spend_shield_counter

    if spend_shield_counter(state, oid, source=by):
        return False
    if obj.regeneration_shields > 0 and not no_regeneration:
        obj.regeneration_shields -= 1
        # 701.15a in order: tap it, remove it from combat, remove all damage.
        obj.tapped = True
        if state.combat is not None:
            state.combat.remove(oid)
        obj.damage = 0
        obj.deathtouched = False
        state.bump_chars()
        state.emit("regenerated", player=obj.controller, source=by, oid=oid)
        return False
    if (shield := _totem_armor(state, oid)) is not None:
        obj.damage = 0
        obj.deathtouched = False
        state.emit("totem_armor", player=obj.controller, source=by, oid=oid, aura=shield)
        # The Aura is *destroyed*, not sacrificed, so it goes through this same
        # function -- which is how an indestructible totem-armour Aura keeps
        # protecting, and how a second Aura on the same creature is not spent.
        destroy(state, shield, cause="totem_armor", by=by)
        return False
    move_object(state, oid, Zone.GRAVEYARD, cause=cause, by=by)
    return True


def _totem_armor(state: GameState, oid: int) -> int | None:
    """An Aura attached to ``oid`` whose controller printed totem armor, if any.

    Read off *derived* keywords, so an Aura granted totem armor by something
    else counts -- the same rule every other keyword check in the engine
    follows.
    """
    for other in state.battlefield:
        aura = state.objects.get(other)
        if aura is None or aura.attached_to != oid:
            continue
        if Keyword.TOTEM_ARMOR.value in chars(state, other).keywords:
            return other
    return None


def sacrifice(state: GameState, oid: int, *, by: int | None = None) -> bool:
    """Sacrifice ignores indestructible."""
    obj = state.objects.get(oid)
    if obj is None or not obj.on_battlefield:
        return False
    move_object(state, oid, Zone.GRAVEYARD, cause="sacrificed", by=by)
    return True


def exile(state: GameState, oid: int, *, cause: str = "exiled", by: int | None = None) -> bool:
    obj = state.objects.get(oid)
    if obj is None:
        return False
    # Where it came from, for the exile-until effects that give it back: "return
    # it to the zone it came from" is one sentence covering a card taken out of
    # a hand and a permanent taken off the battlefield, and nothing else on the
    # object remembers which. Read before the move and written after, because
    # `move_object` runs `reset_permanent_state` in between -- the same order
    # `op_exile` writes `exiled_by` in, for the same reason.
    origin = obj.zone
    move_object(state, oid, Zone.EXILE, cause=cause, by=by)
    if (moved := state.objects.get(oid)) is not None:
        moved.exiled_from = origin.value
    return True


def link_exiled(state: GameState, oid: int, source_oid: int) -> None:
    """Record that ``source_oid`` exiled ``oid`` -- "…exiled with this creature".

    Both ends of the link (607.2a): `exiled_by` on the card, which the
    `exiled_with` selector reads, and the source's ordered `exiled_cards`,
    which says which card came **last** and belongs to the source's current
    incarnation (Duplicant). Called after the move, since `move_object` runs
    `reset_permanent_state` on the card on the way and would wipe the link if
    it were set first.

    A card exiled with the same source twice moves to the end: it is the last
    one exiled. Bumps the characteristics cache, because a static reading the
    link (Duplicant's size) may have been computed during the move.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return
    obj.exiled_by = source_oid
    source = state.objects.get(source_oid)
    if source is not None:
        if oid in source.exiled_cards:
            source.exiled_cards.remove(oid)
        source.exiled_cards.append(oid)
    state.bump_chars()


UNTIL_NEXT_EXILE = "until_next_exile_by_source"


def end_permissions_until_next_exile(state: GameState, source_oid: int | None) -> None:
    """End the permissions ``source_oid`` granted "until you exile another card".

    Superior Foes of Spider-Man: "you may play that card until you exile
    another card with this creature." Called by every exiling op whose source
    this is, *once* and before it moves anything, so the cards one resolution
    exiles together are granted together and only a later exile ends them.

    Each card is checked against `playable_source` as well as the list: a card
    this source exiled may since have left exile and been exiled again by
    something else, and that newer permission is not this source's to end.
    """
    if source_oid is None:
        return
    source = state.objects.get(source_oid)
    if source is None or not source.playable_grants:
        return
    for oid in source.playable_grants:
        obj = state.objects.get(oid)
        if (
            obj is None
            or obj.playable_duration != UNTIL_NEXT_EXILE
            or obj.playable_source != source_oid
        ):
            continue
        obj.playable_by = None
        obj.playable_source = None
        obj.playable_any_type = False
        obj.playable_any_color = False
        obj.playable_free = False
        obj.playable_cast_only = False
        obj.playable_exiles = False
        obj.playable_cast_trigger = None
        obj.playable_alt_cost = None
        obj.playable_cost_reduction = 0
        obj.playable_pay_life = False
    source.playable_grants = []


def record_playable_source(state: GameState, oid: int, source_oid: int | None) -> None:
    """Tie a freshly granted permission to the object that granted it.

    Only the ``"until_next_exile_by_source"`` duration reads the tie, so every
    grant site calls this after writing `playable_duration` and it does
    nothing for the others.
    """
    obj = state.objects.get(oid)
    if obj is None or source_oid is None or obj.playable_duration != UNTIL_NEXT_EXILE:
        return
    obj.playable_source = source_oid
    source = state.objects.get(source_oid)
    if source is not None and oid not in source.playable_grants:
        source.playable_grants.append(oid)


def cast_this_way_link(
    state: GameState, source_oid: int | None, controller: int, reflex_id: Any
) -> CastThisWayLink | None:
    """The `CastThisWayLink` a permission's ``playable_cast_trigger`` names.

    ``None`` for a permission that prints no "when you cast a spell this way",
    and for a source with no reflexive ability of that id (the loader refuses
    the second).
    """
    if not reflex_id or source_oid is None:
        return None
    source = state.objects.get(source_oid)
    if source is None:
        return None
    ability = next(
        (a for a in state.card_of(source).abilities if a.reflex_id == str(reflex_id)), None
    )
    if ability is None:  # pragma: no cover -- the loader refuses this
        return None
    return CastThisWayLink(
        source=source_oid,
        def_id=source.def_id,
        ability_index=ability.index,
        controller=controller,
    )


def bounce(state: GameState, oid: int, *, by: int | None = None) -> bool:
    """Return a permanent to its owner's hand."""
    obj = state.objects.get(oid)
    if obj is None:
        return False
    move_object(state, oid, Zone.HAND, cause="returned", by=by)
    return True


def snapshot(state: GameState, oid: int) -> dict[str, Any]:
    """Capture last-known information about an object.

    The DSL's ``snapshot`` op uses this so a card like Swords to Plowshares can
    read the exiled creature's power *after* it has left the battlefield, without
    the engine needing a general LKI system.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return {}
    c = chars(state, oid)
    card = state.card_of(obj)
    return {
        "oid": oid,
        "def_id": obj.def_id,
        "name": card.name,
        "controller": obj.controller,
        "owner": obj.owner,
        "power": c.power,
        "toughness": c.toughness,
        # A spell's, read while it is still on the stack, counts its X
        # (202.3e) -- "that spell's mana value" after Plasm Capture countered it.
        "mana_value": object_mana_value(state, obj),
        "types": sorted(c.types),
        "subtypes": sorted(c.subtypes),
        "colors": sorted(c.colors),
        # Wickersmith's Tools: "X is the number of charge counters on this
        # artifact", read after the artifact was sacrificed to pay for the
        # ability. Its counters are gone once it moves (400.7), so the number
        # is fixed here, as it last existed on the battlefield (608.2h).
        "counters": {kind: n for kind, n in obj.counters.items() if n > 0},
    }


def _release_delayed_subject(state: GameState, oid: int, *, look_back: bool) -> None:
    """Strike a departing permanent out of every delayed ability watching it.

    "Whenever **that creature** deals combat damage" names an *object*, and a
    permanent that leaves the battlefield and comes back is a new one (400.7) --
    but an oid survives every zone change, so a subscription still holding it
    would go on watching the reanimated creature. Harmless while every scoped
    subscription ended at cleanup; not once "until your next turn" (Tamiyo,
    Field Researcher) lets one outlive the turn the creature died in.

    A subscription whose last subject has left is dropped outright: an empty
    scope would otherwise read as "no scope", which is every creature.

    Called twice per departure, either side of the leave events. With
    ``look_back`` the call is the first one, and it **spares** a subscription
    whose event is its subject's own departure -- "when **the creature an
    opponent controls** dies this turn" (Fight for the Throne). That ability
    triggers on the object leaving, and 603.10a has the game look back in time
    for it; released here it would be gone before the dies event it exists to
    hear, and the card would load and never fire. The second call, after the
    events, strikes those too, so only the departure that was watched is ever
    heard. A subscription about anything else -- "whenever that creature deals
    combat damage" -- is released at the first call as before, so nothing else
    outlives its subject.

    The leave events are collected as they fire: `triggers.entering_together`,
    the only thing that holds events back, wraps moves *onto* the battlefield.
    """
    if not state.delayed_triggers:
        return

    kept = []
    for delayed in state.delayed_triggers:
        if look_back and delayed_watches_departure(delayed):
            kept.append(delayed)
            continue
        # The permanent being hit is released the same way as the one hitting:
        # a Vraska that died and was recast is a new Vraska, and the old +1's
        # subscription is not hers.
        for field in ("subject_oids", "recipient_oids"):
            scope = getattr(delayed, field)
            if scope is None or oid not in scope:
                continue
            remaining = tuple(s for s in scope if s != oid)
            delayed = replace(delayed, **{field: remaining}) if remaining else None
            if delayed is None:
                break
        if delayed is not None:
            kept.append(delayed)
    state.delayed_triggers = kept
