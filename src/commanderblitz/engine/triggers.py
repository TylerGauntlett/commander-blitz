"""The event bus and triggered-ability matching.

Every mutating primitive calls :func:`fire`, which records a :class:`GameEvent`
and collects any triggered abilities that match it.  Collected triggers wait in
``state.pending_triggers`` and are put on the stack the next time a player would
receive priority, in APNAP order and auto-ordered within a player (a documented
simplification -- real Magic lets the controller choose the order).
"""

from __future__ import annotations

from collections.abc import Generator, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .carddef import (
    CASCADE_TRIGGER,
    CLOAK_WARD,
    DECAYED_TRIGGER,
    DETHRONE_TRIGGER,
    EVOKE_SACRIFICE,
    EXALTED_TRIGGER,
    FLANKING_TRIGGER,
    MELEE_TRIGGER,
    Ability,
    TriggerSpec,
    annihilator_ability,
)
from .characteristics import (
    _base_pt,
    _battlefield_statics,
    _matches_printed,
    abilities_of,
    annihilator_instances,
    chars,
    creature_types_of,
    enchanted_by,
    enchanted_by_answer,
    face_down_face,
    granted_abilities,
    granted_ability_origin,
    granted_wards,
    has_counters_matches,
    has_keyword,
    is_modified_printed,
    off_battlefield_face,
    parity_matches,
    resolve_chosen_subtypes,
)
from .characteristics import _matches as _static_matches
from .effects import execute
from .effects.conditions import evaluate_condition
from .effects.context import EffectContext
from .effects.selectors import ZONE_NAMES, attacking_player_matches, has_printed_cost
from .enums import Keyword, Zone
from .errors import DslError, RulesLoopError
from .events import EventType, GameEvent
from .mana import origin_matches
from .objects import GameObject
from .player_statics import (
    commander_subtypes,
    goaders,
    players_doubling_land_triggers,
    static_cascade_instances,
)
from .state import MAX_TRIGGERS_PER_STEP
from .structs import CastThisWayLink, DelayedTrigger, TriggerInstance
from .temp_effects import granted_cascade_instances

if TYPE_CHECKING:  # pragma: no cover
    from .state import GameState


#: DSL trigger name -> the engine event type it listens for.
TRIGGER_EVENTS: dict[str, str] = {
    "self_enters": EventType.ENTERS_BATTLEFIELD,
    "permanent_enters": EventType.ENTERS_BATTLEFIELD,
    "dies": EventType.DIES,
    "leaves_battlefield": EventType.LEAVES_BATTLEFIELD,
    "leaves_graveyard": EventType.LEAVES_GRAVEYARD,
    #: "Whenever one or more land cards are put into your graveyard from
    #: anywhere" (The Gitrog Monster, Turntimber Sower), "whenever a Desert
    #: card is put into your graveyard from anywhere" (Yuma), "…from anywhere
    #: other than the battlefield" (Disa, Syr Konrad). One event per card
    #: arriving in a graveyard from another zone; see
    #: `EventType.PUT_INTO_GRAVEYARD`.
    #:
    #: The subject is the card (see `OBJECT_SUBJECT_TRIGGERS`), already in the
    #: graveyard, so a `filter` asks its printed face and `{"binding":
    #: "subject"}` is "it". `_actor` reads `event.player`, the graveyard's
    #: owner, so `controller: "you"` is "into **your** graveyard". `from_zones`
    #: narrows where it came from; `batched` is "one or more", with the group's
    #: matching cards bound as `moved` ("put one of **them**"); `nth` is "for
    #: the first time each turn", counted off the turn ledger.
    #:
    #: The near misses each see one road in: `dies` and `leaves_battlefield`
    #: the battlefield, `discard` the hand, and nothing at all saw a mill, a
    #: surveil or a spell leaving the stack. Two of them together still miss
    #: the library and fire twice for one simultaneous move.
    "put_into_graveyard": EventType.PUT_INTO_GRAVEYARD,
    "land_played": EventType.LAND_PLAYED,
    "spell_cast": EventType.SPELL_CAST,
    #: "Magecraft -- Whenever you cast **or copy** an instant or sorcery spell…"
    #: Archmage Emeritus, Storm-Kiln Artist, Veyran.
    #:
    #: A separate event rather than a widening of `spell_cast`, because a copy
    #: is emphatically **not** cast (707.10a): storm, replicate, conspire,
    #: casualty, gravestorm and epic all copy the spell that made them, and a
    #: `spell_cast` that also fired on copies would make every one of them
    #: retrigger itself -- a storm count of nine firing prowess nine more times.
    #: So magecraft is two abilities claiming one printed line, the same shape
    #: Winged Boots uses for "has flying and ward {4}".
    #:
    #: `EventType.SPELL_COPIED` has been emitted by `put_copy_on_stack` since
    #: copying existed and simply had no listener; what was missing was this
    #: row, the `OBJECT_SUBJECT_TRIGGERS` membership that gives a filter
    #: something to read, and the `_actor` clause that makes `controller: "you"`
    #: mean the copy's controller.
    "spell_copied": EventType.SPELL_COPIED,
    #: Expend -- "Whenever you expend 4" (Pyreswipe Hawk): "you expend 4 as you
    #: spend your fourth total mana to cast spells during a turn". Always
    #: written with `nth`, the N, and fires on the one payment that carries
    #: the player's spell-mana total this turn from below N to N or more --
    #: `_crosses_nth`, the comparison `counter_placed` makes -- so at most once
    #: a turn per N. Listens to MANA_SPENT, which `costs.pay_mana` fires (with
    #: `for_spell` and `before`) only for a payment toward a cast; an
    #: activation's mana is never on the bus. Not a new event: crossing N is a
    #: fact about one payment, and the payment already had an event.
    "expend": EventType.MANA_SPENT,
    "attacks": EventType.ATTACKS,
    "blocks": EventType.BLOCKS,
    "deals_combat_damage_to_player": EventType.COMBAT_DAMAGE_TO_PLAYER,
    #: "…deals combat damage to a player **or planeswalker**" -- the second half
    #: of that sentence, written as a second triggered ability claiming the same
    #: printed line. Its own event rather than a widening of the one above: see
    #: `EventType.COMBAT_DAMAGE_TO_PLANESWALKER` for why widening would quietly
    #: improve every saboteur in the pool.
    "deals_combat_damage_to_planeswalker": EventType.COMBAT_DAMAGE_TO_PLANESWALKER,
    #: "Whenever this creature deals combat damage, …" -- to a player, a
    #: planeswalker, a battle **or a creature**, once per combat damage step
    #: however many it hit. Tamiyo, Field Researcher's "whenever either of
    #: those creatures deals combat damage". The two rows above are each one
    #: kind of recipient and would miss a blocked creature; `dealt_damage` is
    #: the victim's event and fires per recipient, so a trampler would pay
    #: twice. See `EventType.CREATURE_DEALT_COMBAT_DAMAGE`.
    "deals_combat_damage": EventType.CREATURE_DEALT_COMBAT_DAMAGE,
    "upkeep": EventType.UPKEEP,
    "draw_step": EventType.DRAW_STEP,
    "begin_combat": EventType.BEGIN_COMBAT,
    #: "At the beginning of your first main phase…" Black Market Connections.
    #: Not `upkeep`, which is a step earlier and before the draw -- a card hung
    #: there would hand its controller the turn's Treasure before they had seen
    #: the card they drew, and a "you lose 1 life" mode would be paid a step
    #: sooner than the printed one.
    "precombat_main": EventType.PRECOMBAT_MAIN,
    #: "At the beginning of each of your postcombat main phases…" Florian.
    #: `begin_combat` is the nearest existing phase event and is on the wrong
    #: side of combat -- a card hung on it would read a life-loss tally from
    #: before the damage it is counting.
    "postcombat_main": EventType.POSTCOMBAT_MAIN,
    "end_step": EventType.END_STEP,
    "you_gain_life": EventType.LIFE_GAINED,
    #: "Whenever **you** attack" -- Clavileño. Once per combat in which its
    #: controller declared one or more attackers, whatever the number. Not
    #: `attacks`, which is per creature and would fire three times on a
    #: three-creature swing. The event already existed and nothing listened.
    "you_attack": EventType.ATTACKERS_DECLARED,
    #: "Whenever one or more creatures attack **one of your opponents** or a
    #: planeswalker they control, those creatures gain menace" -- Frontier
    #: Warmonger. `you_attack` with a defending player attached, and one trigger
    #: per (declaration, defending player) pair: however many creatures were
    #: declared against that seat, the ability fires once and `{"binding":
    #: "attackers"}` names exactly them.
    #:
    #: Both existing attack triggers fail on a different half. `you_attack` is
    #: the right *shape* and carries no `defender` at all, so a `defending`
    #: clause on it never matches (`_defender_matches` returns False on an
    #: absent defender) and the ability is inert -- while dropping the clause is
    #: not a weaker card but a different one, since plain `you_attack` with
    #: `controller: "any"` also fires when an opponent swings at *you* and hands
    #: menace to the creatures you are about to block. `attacks` carries the
    #: defender and is per creature, which is the substitution the note on
    #: `you_attack` above already refused in writing: three attackers, three
    #: copies, and each copy can speak about one of them.
    #:
    #: The attacking side is `controller: "any"` on this card and that is not
    #: laziness: the creatures attacking an opponent need not be the Warmonger
    #: controller's, and in a pod they routinely are not.
    "creatures_attack_player": EventType.CREATURES_ATTACKED_PLAYER,
    #: "Whenever one or more creatures you control deal combat damage to one or
    #: more players…" -- Forth Eorlingas!, as a delayed ability installed for the
    #: rest of the turn. `creatures_attack_player` one phase later: coarser than
    #: a creature, finer than the game.
    #:
    #: `deals_combat_damage_to_player` is the near miss and is per *connection*.
    #: A card built on it pays once for every creature that got through, so X
    #: Knights connecting would hand out the monarchy X times over; and the
    #: printed line says "one or more creatures … one or more players", which is
    #: one ability whatever the numbers turn out to be. `max_per_turn: 1` on the
    #: per-creature form is the tempting repair and is wrong one step out:
    #: `extra_combat` gives a turn two combats, and the printed ability triggers
    #: in the second one as well.
    #:
    #: The subject is a **player** -- the one whose creatures connected -- so it
    #: is absent from `OBJECT_SUBJECT_TRIGGERS` and `event_player` is the
    #: damaging seat. That is what makes `controller: "you"` read "creatures
    #: **you control** deal combat damage".
    #:
    #: That is also why this event's `filter` is answered by its own branch in
    #: `_matches` rather than by the generic one: the generic branch asks the
    #: subject, and with a player subject a `filter` here would refuse every
    #: firing -- "one or more **Dragons** you control" would be an ability that
    #: never fires, silently. Read over `damagers` instead, satisfied by any one
    #: of them ("one or more"), and the same subset becomes the `damagers`
    #: binding so "those Dragons" names exactly the creatures that qualified.
    #:
    #: `or_battle` widens it to "…to a player **or battle**" (Zurgo and Ojutai).
    #: Without the flag the event keeps meaning what it always meant, even
    #: though `_fire_damage_batch` now also fires for a swing that hit only a
    #: battle.
    "creatures_deal_combat_damage": EventType.CREATURES_DEALT_COMBAT_DAMAGE,
    #: "Whenever an opponent loses life, you gain that much life." The amount is
    #: `{"binding": "amount"}`. Fired by `lose_life` *and* by `damage_player`,
    #: because the reminder text on every card of this shape says so out loud:
    #: "(Damage causes loss of life.)" Infect damage is the exception and fires
    #: nothing, since it costs no life.
    "life_lost": EventType.LIFE_LOST,
    #: "Whenever this creature mutates…" (702.140e). The subject is the
    #: **host** permanent, which is the one object that exists afterwards and
    #: the one carrying the ability, so `source: "self"` means this creature.
    "mutates": EventType.MUTATED,
    "becomes_monstrous": EventType.BECAME_MONSTROUS,
    #: "When this creature is turned face up, …" (Kheru Spellsnatcher) with
    #: `source: "self"`, and "Whenever a permanent you control is turned face
    #: up, …" (Trail of Mystery, Temur War Shaman, Deathmist Raptor from the
    #: graveyard) with `controller: "you"`. One event per permanent turned up
    #: by morph, megamorph or manifest (702.37e, 701.34a), fired by
    #: `Game._turn_face_up`, the one place a permanent is turned face up.
    #:
    #: The subject is the permanent (see `OBJECT_SUBJECT_TRIGGERS`), read after
    #: the shell is gone, so a `filter` asks what the card *is* rather than
    #: what the 2/2 was, and `{"binding": "subject"}` is "it".
    #:
    #: `self_enters` and `permanent_enters` are the near misses and fire on the
    #: wrong moment: the permanent entered face down, long before, and turning
    #: it up is not entering (708.8). `counter_placed` catches megamorph alone.
    "turned_face_up": EventType.TURNED_FACE_UP,
    #: "Whenever this creature transforms into Ashling, Rimebound, …" with
    #: `source: "self"`, printed on the face it names; "whenever a permanent
    #: you control transforms into a non-Human creature" (Cult of the Waxing
    #: Moon) with `controller: "you"` and a `filter`. One event per permanent
    #: turned over in place (701.28), fired by `primitives.transform`, the one
    #: place that happens, after the new face is showing.
    #:
    #: "Into" needs no key. Triggers look at the game after the event (603.2),
    #: so the abilities live then are the new face's: a self trigger printed on
    #: Ashling, Rimebound is only there to hear a transformation into Ashling,
    #: Rimebound, and the front's line is gone by the time the back shows. For
    #: the same reason the subject (see `OBJECT_SUBJECT_TRIGGERS`) is the
    #: permanent as it now is, so a `filter` asks the face it transformed into.
    #:
    #: Entering transformed is not transforming: `exile_and_return` and a
    #: disturb cast put the permanent onto the battlefield back face up without
    #: going through `transform`, and fire nothing here. "Enters or transforms
    #: into" is two abilities claiming one printed line, `self_enters` and this.
    "transforms": EventType.TRANSFORMED,
    #: "When this Class becomes level 2" (716.4). Always `source: "self"` --
    #: the loader supplies it -- and always with the `level` it waits for, which
    #: is compared against the event exactly as `chapter` is.
    "becomes_level": EventType.BECAME_LEVEL,
    #: "Whenever this Vehicle becomes crewed" (702.122d) with `source: "self"`:
    #: a crew ability of the Vehicle resolved (`EventType.BECAME_CREWED`). The
    #: subject is the Vehicle, so `controller` and `filter` ask about it too.
    #: `ability_activated` is the near miss, a stack's width too early.
    "becomes_crewed": EventType.BECAME_CREWED,
    "counter_placed": EventType.COUNTER_PLACED,
    #: "When the last time counter is removed from it, sacrifice it" -- the
    #: third ability of vanishing (702.63a). Always with `counter`: the kind
    #: whose count reaching zero it waits for. Fired by
    #: `primitives.remove_counters`, the one place a permanent's counters come
    #: off, so the last one removed by the upkeep tick, by a cost or by any
    #: other effect is the same event; the event's `total` is what is left,
    #: and only a removal that leaves none matches (`_matches`).
    #:
    #: `upkeep` with an `if` on `counters_on` is the near miss: it sacrifices
    #: only when the tick took the last counter, and as part of the tick rather
    #: than as a trigger of its own.
    "last_counter_removed": EventType.COUNTER_REMOVED,
    #: "Whenever you remove a time counter from this card while it's exiled"
    #: -- Watcher of Hours. Counters coming off an object, by anything: an
    #: effect, a cost, vanishing's tick and suspend's upkeep tick all come
    #: through `primitives.remove_counters`. Heard **once per counter** (603.2c:
    #: one removal of three is three occurrences of "a counter is removed"),
    #: each firing with `amount` 1; `counter` names the kind and `removed_by:
    #: "you"` requires the remover to be this ability's controller. A player's
    #: counters carry no `oid` and are not heard.
    #:
    #: `last_counter_removed` is the near miss: it hears only the removal that
    #: leaves none.
    "counter_removed": EventType.COUNTER_REMOVED,
    "creature_dies": EventType.DIES,
    #: "Whenever you **sacrifice** a token…" -- Mirkwood Bats. Not `dies`: a
    #: sacrifice is one specific way of leaving, and the printed line is about
    #: the choice rather than the death. Fired beside DIES rather than instead
    #: of it, so everything already listening for a death still hears one.
    "sacrificed": EventType.SACRIFICED,
    #: "Whenever you **create** a token…" -- the other half of the same card.
    #: `permanent_enters` with `{"is_token": true}` is the near miss and is close
    #: enough to be tempting (111.1 makes creating and entering one act), but it
    #: also fires for a token that changed zones and back, and it reads the
    #: entering permanent's controller rather than the creator's.
    "token_created": EventType.TOKEN_CREATED,
    "draw": EventType.DRAW,
    "discard": EventType.DISCARD,
    "cycle": EventType.CYCLED,
    #: "Whenever an opponent searches their library, you gain 1 life and draw
    #: a card" -- Archivist of Oghma. One per search (701.19), fired by
    #: `ops_cards._search`, the one place a library is ever searched; a search
    #: `cant_search_library` refuses never happened and fires nothing.
    #:
    #: The subject is a **player**, so it is absent from
    #: `OBJECT_SUBJECT_TRIGGERS`, and `_actor` reads `event.player` -- the
    #: searcher -- so `controller: "opponent"` is "an opponent searches".
    #: `ability_activated` and `spell_cast` are the near misses and fire on the
    #: cause rather than the search: a cracked fetchland and a resolved tutor
    #: are both one search, and a "you may search" declined is none.
    "searches_library": EventType.LIBRARY_SEARCHED,
    #: "Whenever you win a coin flip, create two tapped Treasure tokens." --
    #: Setzer, Wandering Gambler. Once per flip won (705), fired by
    #: `ops_cards.op_flip_coin`, the one place a coin is flipped, so a flip won
    #: off any card's effect counts and not only the watcher's own. A lost flip
    #: fires the same `COIN_FLIPPED` event and is turned away by
    #: `_outcome_matches`.
    #:
    #: The subject is a **player** -- the one who flipped -- so it is absent
    #: from `OBJECT_SUBJECT_TRIGGERS` and `_actor` reads `event.player`:
    #: `controller: "you"` is "whenever **you** win a coin flip", and an
    #: opponent winning their own flip is `controller: "opponent"`.
    #:
    #: The near miss is the win branch of the card's own `flip_coin`, which is
    #: a narrower card: it pays only for the flips that one ability makes, and
    #: never for a flip won off any other source.
    "wins_coin_flip": EventType.COIN_FLIPPED,
    #: "Whenever a creature you control connives, …" (701.47) -- Glorious
    #: Purpose, Iron Monger, Ultron. Once per conniving permanent, after its
    #: draw, discard and counter, fired by `ops_cards.op_connive`. The subject
    #: is the permanent that connived (see `OBJECT_SUBJECT_TRIGGERS`), so a
    #: `filter` asks what it is, `controller: "you"` reads its controller, and
    #: `{"binding": "subject"}` is "that creature".
    #:
    #: `draw` and `discard` are the near misses and fire per card and on every
    #: draw and discard at the table: connive 2 would pay twice, a cleanup
    #: discard would pay at all, and a connive whose discard an opponent's
    #: shield stopped would not pay -- and neither event names the creature.
    "connives": EventType.CONNIVED,
    #: "Whenever a creature you control fights, …" (701.12) -- Foe-Razer
    #: Regent. Once per creature in each fight that happens, fired by
    #: `ops_life.op_fight` after both blows. The subject is the creature that
    #: fought (see `OBJECT_SUBJECT_TRIGGERS`), so a `filter` asks what it is,
    #: `controller: "you"` reads its controller, and `{"binding": "subject"}`
    #: is "it". A creature you control fighting another you control is two
    #: triggers.
    #:
    #: `deals_damage` is the near miss: it fires on combat damage and on
    #: every burn spell, and never for a 0-power creature that fought.
    "fights": EventType.FOUGHT,
    #: "Whenever a creature you control explores, …" (701.40) -- Merfolk
    #: Cave-Diver; "…explores a land card" and "…explores a nonland card" --
    #: Nicanzil, Current Conductor. Once per exploring permanent, after the
    #: revealed card is placed and the counter is on, fired by
    #: `ops_cards.op_explore`. The subject is the permanent that explored (see
    #: `OBJECT_SUBJECT_TRIGGERS`), so `controller: "you"` reads its controller
    #: and `{"binding": "subject"}` is "that creature".
    #:
    #: The two narrower names read the revealed card through
    #: `EVENT_REVEALED_LAND`: an explore of an empty library revealed no card
    #: and is still an explore (701.40b), so it pays `explores` and neither of
    #: the others. `counter_placed` is the near miss and wrong both ways: it
    #: never fires on a land explore, and it fires on every other +1/+1
    #: counter at the table.
    "explores": EventType.EXPLORED,
    "explores_land": EventType.EXPLORED,
    "explores_nonland": EventType.EXPLORED,
    #: "Whenever you investigate for the first time each turn, investigate an
    #: additional time." -- Erdwal Illuminator. Once per investigation
    #: (701.16), fired by `ops_counters.op_investigate` after its Clue is
    #: created, so "investigate twice" fires twice. `nth` is the
    #: investigation's ordinal for its player this turn, counted by the ledger
    #: whether or not anything listened, so investigating before the
    #: Illuminator arrived leaves no first time for it.
    #:
    #: The subject is a **player** -- the investigator -- so it is absent from
    #: `OBJECT_SUBJECT_TRIGGERS` and `_actor` reads `event.player`.
    #: `token_created` over Clues is the near miss: "create a Clue token" is
    #: not investigating, and a doubled Clue is still one investigation.
    "investigates": EventType.INVESTIGATED,
    #: "Whenever you surveil, put a +1/+1 counter on this creature." -- Dimir
    #: Spybug; "whenever you surveil for the first time each turn" --
    #: Whispering Snitch. Once per surveilling player per surveil instruction
    #: (701.25), fired by `ops_cards.op_surveil` after the cards are placed,
    #: whether or not any went to the graveyard; surveil 0 fires nothing
    #: (701.25c). `nth` is the surveil's ordinal for its player this turn,
    #: counted by the ledger whether or not anything listened.
    #:
    #: The subject is a **player** -- the surveiller -- so it is absent from
    #: `OBJECT_SUBJECT_TRIGGERS` and `_actor` reads `event.player`.
    #: `put_into_graveyard` is the near miss: it fires per card binned, on
    #: every mill, and not at all for a surveil that keeps every card on top.
    "surveils": EventType.SURVEILLED,
    #: "Whenever you reveal an instant or sorcery card **this way**, create
    #: Cherubael" -- Inquisitor Eisenhorn; "whenever you reveal a creature card
    #: this way, draw a card" -- Primitive Etchings. Once per reveal made under
    #: a `reveal_first_draw` static, fired by `replacements._reveal_first_draw`
    #: as the first card of the turn is drawn.
    #:
    #: The subject is the revealed card, in its owner's hand (see
    #: `OBJECT_SUBJECT_TRIGGERS`), so a `filter` asks its printed face and
    #: `{"binding": "subject"}` is "it"; `_actor` reads `event.player`, the
    #: revealer. "This way" is not a key: `_matches` hears only a reveal whose
    #: `granted_by` names the permanent carrying the trigger, so another
    #: permanent's reveal of the same card -- or a miracle's -- is not one.
    #: `draw` with `nth: 1` is the near miss and fires on the draw whether or
    #: not anything was revealed.
    "reveals_first_draw": EventType.REVEALED_FIRST_DRAW,
    #: "Whenever you win a clash, draw a card." -- Marvo, Deep Operative. Once
    #: per clash won (701.23b), whatever made the clash: `ops_cards.op_clash`
    #: fires one `CLASHED` per clashing player carrying that player's own
    #: ``won``, and `_outcome_matches` turns away the lost ones and both halves
    #: of a tie. So the opponent who wins your clash has won a clash, and a
    #: clash you instigate and lose pays your opponent's watcher.
    #:
    #: The subject is a **player** -- the one who clashed -- so it is absent
    #: from `OBJECT_SUBJECT_TRIGGERS` and `_actor` reads `event.player`. The
    #: near miss is an `if` on the card's own `clash_won` binding, which pays
    #: only for the clash that one ability makes.
    "wins_clash": EventType.CLASHED,
    #: "Whenever you give a gift, draw a card." -- Jolly Gerbils. Once per gift
    #: given (702.174), fired by `stack` as an instant or sorcery with a
    #: promised gift resolves, or as a permanent's gift trigger resolves
    #: (`CardDef.gift_ability` says which part of the card gives it).
    #:
    #: The subject is a **player** -- the giver -- so it is absent from
    #: `OBJECT_SUBJECT_TRIGGERS` and `_actor` reads `event.player`:
    #: `controller: "you"` is "whenever **you** give a gift", and an opponent
    #: giving one is `controller: "opponent"`. `{"binding": "gift_to"}` is the
    #: player who received it.
    #:
    #: `spell_cast` is the near miss and fires on the promise rather than the
    #: gift: at cast time, so it pays for a gift spell that is then countered,
    #: and for a permanent spell that never enters to give its gift.
    "gives_gift": EventType.GIFT_GIVEN,
    #: Enrage (702.131): "Whenever this creature is dealt damage, …".  No new
    #: event -- `DAMAGE_DEALT` has always been fired through the trigger bus and
    #: nothing subscribed to it.  Sugar in the same sense `creature_dies` is:
    #: the event covers damage to players as well, and this half of it is the
    #: half with an object to hang a trigger on.
    "dealt_damage": EventType.DAMAGE_DEALT,
    #: "Whenever enchanted creature deals damage to an opponent, you may draw a
    #: card" -- Curiosity, Ophidian Eye, and Tandem Lookout's granted copy of the
    #: same line. The **other half** of DAMAGE_DEALT, and the half the note on
    #: `dealt_damage` above named without claiming: that one is scoped to damage
    #: dealt *to a permanent* and takes the victim as its subject, and this one
    #: is scoped to damage dealt *to a player* and takes the **dealer**.
    #:
    #: No new event type, for the reason `dealt_damage` needed none: every
    #: player-damage site in the engine goes through `primitives.damage_player`,
    #: which has fired DAMAGE_DEALT with `to="player"` through the trigger bus
    #: since damage existed. What it lacked was a name, a subject and the two
    #: payload keys a `controller`/`defending` clause compares against.
    #:
    #: `deals_combat_damage_to_player` is the near miss and is combat-only by
    #: construction -- COMBAT_DAMAGE_TO_PLAYER is fired inside `if is_combat`, so
    #: a pinger, a Fireball, a fight or a triggered burn spell under Curiosity
    #: draws nothing, and a pinger is precisely what the card is played with.
    #: The substitution is a different card rather than a weaker one. Combat
    #: damage still fires *this* event too, so nothing is lost by using it: a
    #: creature connecting fires both, one per printed reading.
    #:
    #: `life_lost` reaches the loss and not the dealer: its subject is a player,
    #: so nothing ties the loss back to the enchanted creature, and it fires for
    #: discards and taxes as readily as for damage while an infect hit deals
    #: damage and fires it not at all -- infect is why this is hung on the damage
    #: and not on the life total.
    "deals_damage_to_player": EventType.DAMAGE_DEALT,
    #: "Whenever this creature **deals damage**, you gain that much life" --
    #: Exalted Angel. Every DAMAGE_DEALT from the dealer, both halves: combat
    #: or noncombat, to a player, a planeswalker, a battle or a creature. The
    #: subject is the **dealer** (`_subject_oid`), never the victim.
    #:
    #: Once per damage *event*, not per recipient. 510.2 makes a combat damage
    #: step's damage one simultaneous event, and one effect dealing damage to
    #: several things deals it at once, so a trampler hitting its blocker and
    #: the player, or one ability hitting each creature and each player, is one
    #: "deals damage" (603.2c) with "that much" the total. So the firing is
    #: grouped by (dealer, `batch`) -- the batch `damage_permanent` and
    #: `damage_player` stamp, one per combat damage step or effect op -- and
    #: every later event of the group adds its damage to the queued firing's
    #: ``amount`` (`_joins_damage_dealt`). First strike and regular damage are
    #: two steps (510.4) and so two firings.
    #:
    #: `deals_combat_damage` is the near miss and is combat-only; and
    #: `deals_damage_to_player` is the player half only, so a fight or a blocked
    #: creature's damage is missed. Lifelink is a static, not a trigger.
    "deals_damage": EventType.DAMAGE_DEALT,
    #: Heroic (702.109) and ward (702.21): "whenever this becomes the target of
    #: a spell…".  Fired as the spell goes on the stack (603.2d), which is the
    #: timing that makes ward mean anything.
    "becomes_target": EventType.BECAME_TARGET,
    #: Flanking (702.25), rampage (702.23), bushido (702.45) and frenzy
    #: (702.35), which between them are every combat keyword the engine had no
    #: event for. Both fire when blockers are declared, because that is the
    #: instant either becomes knowable.
    "becomes_blocked": EventType.BECAME_BLOCKED,
    "attacks_unblocked": EventType.ATTACKED_UNBLOCKED,
    #: Inspired (702.117): "Whenever this creature becomes untapped, …". The
    #: event existed; what did not was the untap *step* saying which permanents
    #: it untapped, which is where inspired fires nearly every time.
    "becomes_untapped": EventType.UNTAPPED,
    #: "When you lose control of this permanent, …" (Khârn the Betrayer's
    #: Sigil of Corruption). Every control change goes through
    #: `primitives.change_control`, which fires CONTROL_CHANGED with ``from``
    #: and ``to``; nothing listened. Self only (the loader supplies
    #: `source: "self"`), and the ability is controlled by the player who
    #: **lost** control: 603.10a makes "a player loses control of an object"
    #: a look-back trigger, so it triggers as the permanent was before the
    #: event, and 603.3a gives the ability to the player who controlled its
    #: source then -- ``from``, not the permanent's controller now. See
    #: `_queue`.
    "lose_control": EventType.CONTROL_CHANGED,
    #: "Whenever this creature becomes tapped, …" -- the Legolas's Quick Reflexes
    #: grant, City of Brass, the whole Kithkin/rogue lineage. `EventType.TAPPED`
    #: has fired from `primitives.tap_permanent` since tapping existed and simply
    #: had no name here, so nothing could subscribe.
    #:
    #: "Becomes" is already right at the primitive: `tap_permanent` returns early
    #: on an already-tapped permanent, so re-tapping one is not a second event --
    #: which is the whole of 701.x's distinction between *being* tapped and
    #: *becoming* tapped, and it is also why tapping for mana and being declared
    #: as an attacker both count. They are taps.
    "becomes_tapped": EventType.TAPPED,
    #: "Whenever an Aura you control becomes attached to a creature you
    #: control…" (Siona, Captain of the Pyleas). 701.3a: an Aura, Equipment or
    #: Fortification becomes attached each time it is put onto an object -- an
    #: Aura spell resolving, an Aura entering attached (303.4f), an equip or an
    #: `attach` moving it, an `aura_swap` -- and every one of those goes through
    #: `primitives.attach` or `primitives.attach_to_player`, which fire
    #: `EventType.ATTACHED`. Staying attached is not becoming attached, and
    #: attaching to what it is already on does nothing (701.3b), so neither
    #: fires.
    #:
    #: The subject is the **attachment** (see `OBJECT_SUBJECT_TRIGGERS` and
    #: `_subject_oid`): `filter` asks what it is, `controller` asks who controls
    #: it, and `source: "self"` is "whenever **this** Equipment becomes
    #: attached". The host is the second object, asked by the filter's
    #: `attached_to` (`HOST_FILTER_TRIGGERS`), which is matched against the
    #: event's host rather than the attachment's current one.
    #:
    #: `permanent_enters` with an Aura filter is the near miss: it misses an
    #: Aura moved by an equip or an `attach`, fires for an Aura entering
    #: attached to an opponent's creature, and cannot ask what it entered on.
    "becomes_attached": EventType.ATTACHED,
    #: "Whenever this Equipment **becomes unattached from a permanent**,
    #: sacrifice that permanent" (Grafted Wargear, Grafted Exoskeleton,
    #: Stitcher's Graft, Captain's Hook). The subject is the attachment, as on
    #: `becomes_attached`; ``{"binding": "host"}`` is the permanent it came off.
    #: Every way off is one event: moved by an equip, unattached by an effect,
    #: its host leaving the battlefield or failing a state-based action, and the
    #: attachment itself leaving, which its own ability looks back to see
    #: (603.10a). `leaves_battlefield` is the near miss and misses the equip
    #: that moves it -- the commonest way a Wargear's creature is lost.
    "becomes_unattached": EventType.UNATTACHED,
    #: "…until an opponent becomes the monarch" (Palace Jailer). The one monarch
    #: card that must be *woken up* by the designation moving rather than merely
    #: asking about it with `is_monarch`.
    #:
    #: `deals_combat_damage_to_player` is the near miss and is the wrong
    #: abstraction: it fires on the damage rather than on the designation, so
    #: every watcher would have to re-derive "and that player was the monarch,
    #: so the crown just moved" -- and it would still miss the other route in,
    #: where an opponent's own card makes them the monarch with no damage
    #: anywhere. Both routes go through `primitives.become_monarch`, so this one
    #: name covers both.
    #:
    #: The subject is a **player**, so it is absent from
    #: `OBJECT_SUBJECT_TRIGGERS` and `event_player` is the new monarch. That is
    #: what makes `controller: "opponent"` read "an opponent becomes the
    #: monarch".
    "becomes_monarch": EventType.BECAME_MONARCH,
    #: "Whenever an opponent activates an ability of an artifact, creature, or
    #: land on the battlefield, **if it isn't a mana ability**…" -- Harsh Mentor.
    #: `EventType.ABILITY_ACTIVATED` had existed since activations did and was
    #: emitted by both activation paths; what it never had was a listener or a
    #: DSL name, so it was a log line and nothing more.
    #:
    #: `spell_cast` is the near miss and is a disjoint set of actions: it fires
    #: on a card leaving the hand for the stack, so a card built on it would
    #: punish every instant and never punish an equip or a cracked fetchland.
    #:
    #: The subject is the **permanent whose ability it was** (see
    #: `OBJECT_SUBJECT_TRIGGERS`) while the actor is the **player who activated
    #: it** (see `_actor`), and the two really do come apart -- an opponent
    #: equipping a creature you control activates their ability on your
    #: permanent, and the printed line says that triggers.
    "ability_activated": EventType.ABILITY_ACTIVATED,
    #: "Whenever damage that would be dealt to you is prevented, put that many
    #: +1/+1 counters on this creature." -- Selfless Squire. The amount is
    #: `{"binding": "amount"}`, carried by `EVENT_BINDING_KEYS` like every other
    #: "that much".
    #:
    #: `EventType.DAMAGE_PREVENTED` had existed since absorb and was emitted at
    #: two sites, both through `state.emit` -- a log line with no name in this
    #: dict and no listener if it had one. Adding the mapping alone would have
    #: produced a trigger that silently never fires, so all three sites now
    #: `fire` (see the "`fire`, not `emit`" comments in `primitives.py`).
    #:
    #: `dealt_damage` is the nearest existing trigger and is exactly inverted:
    #: prevented damage is damage that was *never* dealt, so `DAMAGE_DEALT` does
    #: not fire for it at all -- a Squire built on it gets counters only on the
    #: turns its own shield is down. `life_lost` fails the same way and is doubly
    #: wrong, since prevented damage costs no life, and the `damage_taken_this_turn`
    #: value key reads zero underneath a working shield by construction.
    #:
    #: The subject is a **player**, so it is absent from `OBJECT_SUBJECT_TRIGGERS`
    #: and `event_player` is the player whose damage was prevented. That is what
    #: makes `controller: "you"` read "damage that would be dealt to *you*", and
    #: it is why the scoping is not `source: "self"` -- the event's `source` is
    #: the creature that was swinging.
    #:
    #: Scoped to the **player** half of the event by `_matches` below, for the
    #: reason `dealt_damage` is scoped to the permanent half: one event covers two
    #: shapes, and without the check a blocked absorb creature would pay the
    #: Squire too.
    "damage_prevented": EventType.DAMAGE_PREVENTED,
    #: A Saga's chapter ability (714.1b, 714.2c). Never written in a card file --
    #: the loader supplies it for `kind: "chapter"`, the way it supplies
    #: `source: "self"` for `self_enters` -- because the printed line is "II --"
    #: and there is no word in it for a trigger name to be.
    #:
    #: `counter_placed` with `{"counter": "lore"}` is the near miss, and it is
    #: what the gap record for Oath of Eorl proposed and then refused. It fires
    #: on the placement rather than on the count *reaching* the number, so a
    #: proliferated Saga advances by the wrong pattern.
    "chapter": EventType.CHAPTER_REACHED,
    #: A **state trigger** (603.8): "When there are four or more page counters
    #: on this artifact…" (Mazemind Tome). It listens to no event -- the name
    #: maps to itself and nothing is ever emitted under it, so `collect` never
    #: matches one. `check_state_triggers` finds it instead, walking the
    #: battlefield whenever state-based actions are checked, and the
    #: condition is the trigger's `state`.
    #:
    #: `counter_placed` with a `counters_on` condition is the near miss: it
    #: fires on a placement rather than on the state holding, misses a count
    #: reached any other way, and fires again on every later counter while the
    #: first ability is still waiting.
    "state": "state",
}

#: The DSL name of a state trigger -- see the `TRIGGER_EVENTS` row.
STATE_TRIGGER = "state"

#: The events whose payload carries the ``batch`` that `_queue` groups a
#: ``batched`` ("whenever **one or more** ...") trigger by -- each the
#: `state.event_batch` its simultaneous group was made in. On any other event
#: `_queue` finds no batch and queues per event, so the loader refuses the flag
#: there rather than load a "one or more" that counts every object.
#:
#: `token_created` takes it from `primitives.create_token`, read once per call:
#: every token one creation makes, the extra ones a `replace_token_creation`
#: doubler adds and the ones it substitutes, is one batch (603.2c).
#:
#: `attacks_unblocked` takes it from `combat.finish_blockers`: every attacker
#: left unblocked when one block declaration closes is one batch (509.1h), so
#: Coveted Jewel's "whenever one or more creatures an opponent controls attack
#: you and aren't blocked" draws three and changes hands once, not once per
#: creature. Whom they attack is the trigger's `filter` -- `attacking_player:
#: "you"` excludes a creature sent at your planeswalker (506.2) -- and the
#: filter is asked before the batch is spent.
#:
#: `dealt_damage` takes it from `primitives.damage_permanent`: one combat damage
#: step (510.2, `combat.deal_combat_damage`; first strike is its own step) or
#: one effect op. It is the one batched event whose ``amount`` is **summed**:
#: every later event in the batch adds its damage to the queued trigger's
#: ``amount`` (`_joins_batched_damage`), so Hercules, Olympian Hero blocked by
#: two creatures is dealt damage once, for both blockers' damage together.
#:
#: `discard` takes it from `replacements.discard`: one call is one discard
#: (603.2c) -- a "discard two cards", one player's share of "each player
#: discards", the cleanup-step discard, one conniving creature's discard -- and
#: opens its own batch, so Doctor Doom, King of Latveria's "whenever you discard
#: one or more **land** cards" drains once for two lands. The `filter` is asked
#: per card before the batch is spent, so a land and a nonland discarded
#: together fire it once and two nonlands not at all.
#:
#: `life_lost` takes it from `primitives.lose_life` and `primitives.damage_player`:
#: one effect op or cost payment (`state.event_batch`) -- "each opponent loses
#: 2 life" is one event for every seat it reaches -- or one combat damage step
#: (510.2, `combat.deal_combat_damage`), however many players it hits. So
#: Emet-Selch of the Third Seat's "whenever one or more opponents lose life"
#: fires once for a drain across the table, not once per opponent. `controller`
#: is asked of each loss before the batch is spent, so your own loss beside an
#: opponent's cannot use up the firing. Unlike `dealt_damage` nothing is
#: summed: the batch spans players, so the bindings (`amount`, `event_player`)
#: are the first matching loss's.
#:
#: `deals_damage_to_player` takes it from `primitives.damage_player`: one combat
#: damage step (510.2) or one effect op, the batch `deals_damage` already groups
#: by. Batched, it is "whenever **one or more** Pirates you control deal damage
#: to your opponents" (Breeches, Brazen Plunderer): every matching dealer and
#: every seat it hit in the batch is one firing, combat or not. Each later event
#: of the batch is folded into that firing (`_joins_batched_player_damage`):
#: ``amount`` is summed, the seat is added to ``damaged_players`` and the dealer
#: to ``damagers``, so "each of those opponents" is ``{"binding":
#: "damaged_players"}`` and "for each opponent dealt damage" its `player_count`.
#: `filter`, `controller` and `defending` are asked of each event before the
#: batch is spent, so a Pirate hitting you (or a non-Pirate hitting an
#: opponent) neither fires it nor joins it.
BATCHED_EVENTS = frozenset(
    {
        "permanent_enters",
        "leaves_graveyard",
        "put_into_graveyard",
        "token_created",
        "attacks_unblocked",
        "dealt_damage",
        "discard",
        "life_lost",
        "deals_damage_to_player",
    }
)

#: Triggers whose subject is an object rather than a player.
OBJECT_SUBJECT_TRIGGERS = frozenset(
    {
        "self_enters",
        "permanent_enters",
        "dies",
        "creature_dies",
        "sacrificed",
        "token_created",
        "leaves_battlefield",
        # The card that left the graveyard, so a filter may ask what it was --
        # Cyan, Vengeful Samurai's "whenever one or more **creature cards**
        # leave your graveyard". The card has already reached its new zone when
        # the event fires and `matches_card_filter` reads the printed face, so
        # the subject is still there to be asked about, exactly as it is for
        # `discard`. Without this the filter had no subject and matched nothing,
        # so the trigger silently never fired.
        "leaves_graveyard",
        # The card that arrived, for `leaves_graveyard`'s reason one direction
        # over: it is in the graveyard when the event fires, so "a **land**
        # card" asks its printed face and `source: "self"` is "when **this
        # card** is put into a graveyard" (Worldspine Wurm).
        "put_into_graveyard",
        "spell_cast",
        # The *original* spell, which is what `put_copy_on_stack` puts on the
        # event as `source`. A filter on a magecraft trigger therefore asks
        # "was the thing copied an instant or sorcery", which is the printed
        # question -- and it is answerable, because the original is still on
        # the stack when its copy is made.
        "spell_copied",
        "attacks",
        "blocks",
        "deals_combat_damage_to_player",
        # The **dealing** permanent, as on the player half above, so
        # `source: "self"` means "whenever *this* creature connects" rather
        # than "whenever anything connects with this planeswalker".
        "deals_combat_damage_to_planeswalker",
        # The dealer, through the `event.source` fallthrough: the event has no
        # `oid`, since what it hit may be several things or nothing with an oid.
        "deals_combat_damage",
        "counter_placed",
        # The permanent the counter came off, so `source: "self"` is "from
        # *this* permanent".
        "last_counter_removed",
        "counter_removed",
        "land_played",
        # The merged permanent, so `source: "self"` scopes the trigger to the
        # creature that mutated rather than to every mutation on the table.
        # Both cards' abilities hang off that one object, which is why the
        # newcomer's printed trigger is answered by the host's oid.
        "mutates",
        "becomes_monstrous",
        # The permanent turned face up, so `source: "self"` is "when *this*
        # creature is turned face up" and a filter asks about the face-up card.
        "turned_face_up",
        # The permanent that turned over, showing the face it turned to, so
        # `source: "self"` is "this creature" and a filter asks what it became.
        "transforms",
        # The Class whose level changed, so the supplied `source: "self"` means
        # *this* Class and not every Class on the table.
        "becomes_level",
        # The Vehicle that became crewed, so `source: "self"` is "this Vehicle"
        # and not every crew on the table.
        "becomes_crewed",
        # The cycled card itself, so `source: "self"` scopes the trigger to the
        # card that was cycled rather than to every cycling anywhere.
        "cycle",
        # The discarded card, so a filter may ask what it was -- "whenever an
        # opponent discards a *creature* card". It is in the graveyard by the
        # time the event fires and `matches_card_filter` reads the printed face,
        # so the subject is still there to be asked about.
        "discard",
        # The permanent that was dealt the damage, not the source dealing it:
        # enrage is a fact about the creature being hurt, and `source: "self"`
        # has to scope it to that creature rather than to everything it hits.
        "dealt_damage",
        # The permanent that **dealt** the damage -- the exact opposite of the
        # line above, off the same event. Damage to a player has no victim
        # object for the subject to be, and the whole point of the trigger is to
        # say which permanent connected: `filter: {"attached": true}` is how
        # Curiosity means "enchanted creature", and `source: "self"` is how
        # Tandem Lookout's granted copy means "this creature".
        #
        # Reached through the `event.source` fallthrough in `_subject_oid`,
        # because the player half of DAMAGE_DEALT carries no `oid` -- there is
        # no permanent on the receiving end to carry one.
        "deals_damage_to_player",
        # The **dealer** on both halves of DAMAGE_DEALT. Read off
        # `event.source` by name in `_subject_oid`, because the permanent half
        # carries the victim as `oid`.
        "deals_damage",
        # The permanent that was targeted, for the same reason: `source: "self"`
        # on heroic means "a spell targeting *me*", and the event's `source` is
        # the spell doing the targeting.
        "becomes_target",
        # The attacker. Both of these are told from the attacking creature's
        # side -- `blocks` already covers the blocker's -- so `source: "self"`
        # scopes them to the creature that was, or was not, blocked.
        "becomes_blocked",
        "attacks_unblocked",
        # The permanent that changed hands, so `source: "self"` is "control of
        # *this* permanent".
        "lose_control",
        # The permanent that untapped, and the one that tapped.
        "becomes_untapped",
        "becomes_tapped",
        # The attachment -- the Aura or Equipment that became attached, which
        # the event carries as `source`. Its `oid` is the host, so
        # `_subject_oid` reads `source` by name.
        "becomes_attached",
        # The attachment again, for the same reason: `oid` is the host it left.
        "becomes_unattached",
        # The permanent whose ability was activated, so a filter can ask what it
        # was -- "an ability of an artifact, creature, or land **on the
        # battlefield**". The emission passes `source=oid` and no `oid` key, so
        # `_subject_oid` reaches it through the `event.source` fallthrough.
        "ability_activated",
        # The permanent that connived, so a filter can ask "a *creature you
        # control*" and `{"binding": "subject"}` is "that creature". Never the
        # event's `source`, which is whatever made it connive: see the
        # `source: "self"` check in `_matches`.
        "connives",
        # The creature that fought, for `connives`' reason: the event's
        # `source` is the spell or ability that made it fight.
        "fights",
        # The permanent that explored, for `connives`' reason: the event's
        # `source` is whatever made it explore.
        "explores",
        "explores_land",
        "explores_nonland",
        # The revealed card, in its owner's hand, so a filter asks "an
        # **instant or sorcery** card" of its printed face. Never the
        # permanent whose static let it be revealed: that is `granted_by`, and
        # `_matches` reads it for "this way".
        "reveals_first_draw",
        # The Saga itself. Listed so `source: "self"` -- which the loader always
        # supplies for a chapter -- scopes the ability to *this* Saga rather than
        # to every Saga on the table, and so `_actor` reads the Saga's controller
        # and not the event's player. The two agree today, because the only thing
        # that fires CHAPTER_REACHED reads the controller off the same object; a
        # Saga that changed hands mid-chapter is where they would come apart, and
        # the object is the right answer there.
        "chapter",
    }
)

#: DSL trigger name -> the event key naming the permanent the damage landed on,
#: for a delayed trigger's ``recipient`` scope ("whenever a creature deals combat
#: damage **to Vraska**"). Only events whose recipient is a permanent distinct
#: from their subject: on `dealt_damage` the victim already *is* the subject.
RECIPIENT_KEYS: dict[str, str] = {
    "deals_combat_damage_to_planeswalker": "planeswalker",
}

#: DSL trigger name -> which half of a two-shaped damage event it is about.
#:
#: `DAMAGE_DEALT` and `DAMAGE_PREVENTED` each cover two different sentences and
#: say which they are with a ``to`` key: damage to a **permanent** has an object
#: on the receiving end, and damage to a **player** does not. Three trigger names
#: take one half each, and every one of them is silently wrong on the other:
#:
#: * ``dealt_damage`` is enrage (702.131), "whenever **this creature** is dealt
#:   damage". Its subject is the victim, so on the player half there is no victim
#:   to be about and `player` is the seat that was hit rather than a controller
#:   -- letting it through fires every enrage on the board off a Lightning Bolt
#:   to the face.
#: * ``deals_damage_to_player`` is Curiosity, and takes the same event from the
#:   other end: its subject is the **dealer**, which on the permanent half would
#:   make a Shock aimed at a Bear draw a card.
#: * ``damage_prevented`` is Selfless Squire, "damage that would be dealt to
#:   **you**". Absorb and protection fire the same event about a *permanent*, so
#:   without the scoping a creature with absorb blocking a Grizzly Bears would
#:   pay the Squire, and so would protection turning aside a Shock aimed at a
#:   teammate's permanent.
#:
#: Compared with ``==`` against the required value rather than ``!=`` against the
#: other one, for the reason the ``mana_ability`` check in `_matches` spells out:
#: an emission that forgot to say would otherwise pass, and wider is the
#: dangerous direction.
EVENT_HALVES: dict[str, str] = {
    "dealt_damage": "permanent",
    "deals_damage_to_player": "player",
    "damage_prevented": "player",
}


def _half_matches(dsl_event: str, event: GameEvent) -> bool:
    """Whether this event is the half of itself that ``dsl_event`` is about.

    Shared by `_matches` and `_delayed_matches` so a delayed subscription cannot
    be wider than the hosted trigger of the same name -- which it was, because
    the delayed path compares only the event type and would have woken a
    ``deals_damage_to_player`` watcher on a Shock aimed at a creature.
    """
    half = EVENT_HALVES.get(dsl_event)
    return half is None or event.data.get("to") == half


#: DSL trigger name -> the outcome it is about: a coin flip's (705.2) or a
#: clash's (701.23b). `COIN_FLIPPED` and `CLASHED` carry ``won`` for both
#: outcomes, and "whenever you win a coin flip" must not pay on a lost one. Compared with ``is`` against the required value, for the
#: reason `EVENT_HALVES` is compared with ``==``: an emission that forgot to say
#: fails the trigger rather than passing it.
EVENT_OUTCOMES: dict[str, bool] = {
    "wins_coin_flip": True,
    "wins_clash": True,
}


#: DSL trigger name -> whether the explore it hears revealed a land card.
#: "Whenever a creature you control explores **a land card**" and "…**a
#: nonland card**" (Nicanzil, Current Conductor) are both EXPLORED, told apart
#: by its ``land``. An explore of an empty library carries ``None`` and so
#: matches neither: it revealed no card at all, land or nonland.
EVENT_REVEALED_LAND: dict[str, bool] = {
    "explores_land": True,
    "explores_nonland": False,
}


def _outcome_matches(dsl_event: str, event: GameEvent) -> bool:
    """Whether this flip, clash or explore came down the way ``dsl_event`` asks.

    Shared by `_matches` and `_delayed_matches` for `_half_matches`' reason: a
    delayed subscription must not be wider than the hosted trigger of the same
    name.
    """
    revealed_land = EVENT_REVEALED_LAND.get(dsl_event)
    if revealed_land is not None and event.data.get("land") is not revealed_land:
        return False
    outcome = EVENT_OUTCOMES.get(dsl_event)
    return outcome is None or event.data.get("won") is outcome


#: Triggers that keep working while their source is in the graveyard, because the
#: source has just left the battlefield.
#:
#: ``cycle`` is deliberately absent. This set drives one special path, keyed on
#: DIES/LEAVES_BATTLEFIELD, for an object no zone list holds any more. A cycled
#: card *is* in a zone list -- the graveyard, which `_candidate_abilities`
#: already walks -- so it is found by declaring `active_zones: ["graveyard"]`
#: like any other graveyard trigger.
LEAVE_TRIGGERS = frozenset({"dies", "creature_dies", "leaves_battlefield"})

#: The events that are about an object **leaving the battlefield**, announced
#: once it already has (603.10a). A delayed ability scoped to an object and
#: watching one of these -- "when **the creature an opponent controls** dies this
#: turn" (Fight for the Throne) -- has to look back in time and hear its subject's
#: own departure, which 400.7 would otherwise have released it from first. See
#: `delayed_watches_departure` and `zones._release_delayed_subject`.
LOOK_BACK_EVENTS = frozenset(
    {EventType.DIES, EventType.LEAVES_BATTLEFIELD, EventType.SACRIFICED}
)


def departed_auras(event: GameEvent) -> list[int] | None:
    """The Auras a departure event's subject wore as it left, or ``None``.

    One seat per Aura, snapshotted by `zones._auras_had` before `_detach_all`.
    ``None`` on any event that is not a departure, so a trigger filter's
    `enchanted_by` reads the board there; a departure that carried no snapshot
    reads as wearing nothing, never as the live board, whose answer about a
    permanent that has left is "nothing" anyway.
    """
    if event.type not in LOOK_BACK_EVENTS:
        return None
    return list(event.data.get("had_auras") or ())


def departed_modified(event: GameEvent) -> bool | None:
    """Whether a departure event's subject was modified as it left, or ``None``.

    700.9 asked by `zones.move_object` before `_detach_all` strips the
    attachments and `reset_permanent_state` the counters, so a trigger filter's
    `modified` on "whenever a modified creature you control dies" (One with the
    Kami) reads the look-back (603.10a). ``None`` on any event that is not a
    departure, where the live board answers.
    """
    if event.type not in LOOK_BACK_EVENTS:
        return None
    return bool(event.data.get("was_modified"))


def departed_subtypes(event: GameEvent) -> frozenset[str] | None:
    """The subtypes a departure event's subject had as it left, or ``None``.

    603.10a: "whenever a **Mutant** you control dies" looks back at the
    creature as it last existed on the battlefield, and Jenova, Ancient
    Calamity's own combat trigger is what made it a Mutant -- an `add_subtype`
    op on the object, which the printed face never carries and which
    `reset_permanent_state` clears on the way out. `zones.move_object`
    snapshots the derived subtypes beside `had_keywords`; ``None`` on any event
    that is not a departure, or one that carried no snapshot, where the face
    answers as it always has.
    """
    if event.type not in LOOK_BACK_EVENTS:
        return None
    had = event.data.get("had_subtypes")
    return None if had is None else frozenset(had)


def delayed_watches_departure(delayed: DelayedTrigger) -> bool:
    """Whether a delayed ability's event is its subject leaving the battlefield.

    Read off the event the DSL name maps to rather than off the name, so the
    sugar (`creature_dies`) is the same answer as what it is sugar for.
    """
    spec = delayed.trigger
    return spec is not None and TRIGGER_EVENTS.get(spec.event) in LOOK_BACK_EVENTS


def fire(
    state: GameState,
    event_type: str,
    *,
    player: int | None = None,
    source: int | None = None,
    **data: Any,
) -> GameEvent:
    """Record an event and queue every triggered ability that matches it."""
    event = state.emit(event_type, player=player, source=source, **data)
    if state.held_events is not None:
        state.held_events.append(event)
    else:
        collect(state, event)
    return event


@contextmanager
def entering_together(state: GameState) -> Iterator[None]:
    """Move a group of objects as **one** event, as far as triggers can tell.

    "Put all creature cards revealed this way onto the battlefield" (Mass
    Polymorph) is one zone change for the whole group, and a permanent's
    enters-the-battlefield ability looks at the game after that event (603.6a,
    603.10): two Soul Wardens put down together each see the other enter. The
    engine still moves them one at a time, and an event collected as it fires
    is heard only by what has already arrived -- the first Warden would hear
    the second and the second would hear nobody.

    So the events are logged as they happen and **collected afterwards**, in
    the order they fired, against the board the whole group produced. Nested
    use is the outer group's. Only collection waits: the log, the turn ledger
    and the event batch are written as each object moves, exactly as before.
    """
    if state.held_events is not None:
        yield
        return
    state.held_events = []
    try:
        yield
    finally:
        held, state.held_events = state.held_events, None
    for event in held:
        collect(state, event)


def collect(state: GameState, event: GameEvent) -> None:
    """Scan for triggered abilities matching ``event`` and queue them."""
    doubled = _land_trigger_doublers(state, event)
    doublers = _trigger_doublers(state, event)
    for obj, ability in _candidate_abilities(state, event):
        spec = ability.trigger
        if spec is None:
            continue
        for heard in _per_counter_events(spec, _per_player_events(state, obj, spec, event)):
            _collect_one(state, obj, ability, heard, doubled, doublers)
    _arm_delayed(state, event)


def _per_counter_events(spec: TriggerSpec, events: list[GameEvent]) -> list[GameEvent]:
    """A `counter_removed` trigger hears one copy per counter that came off.

    "Whenever you remove **a** time counter" is one occurrence per counter
    (603.2c), and `remove_counters` fires one event per removal however many it
    takes, so a removal of N is handed over as N copies, each with `amount` 1.
    Copies rather than more fired events, `_per_player_events`' reason: a second
    event would fire every other listener again.

    Only a removal is split. Every event is offered to every listener before
    `_matches` reads its type, so splitting a `counter_placed` too would hand
    a listening Watcher of Hours one copy per +1/+1 counter a doubling Mossborn
    Hydra just received -- copies its own `_matches` then throws away, and a
    count that grows without bound.
    """
    if spec.event != "counter_removed":
        return events
    heard: list[GameEvent] = []
    for event in events:
        if event.type != EventType.COUNTER_REMOVED:
            heard.append(event)
            continue
        amount = int(event.data.get("amount") or 0)
        heard.extend(replace(event, data={**event.data, "amount": 1}) for _ in range(amount))
    return heard


def _per_player_events(
    state: GameState, obj: GameObject, spec: TriggerSpec, event: GameEvent
) -> list[GameEvent]:
    """The event as this trigger hears it: whole, once per damaged seat, or
    narrowed to the seats `defending` names.

    "Whenever one or more Dragons you control deal combat damage to **an
    opponent**, … destroy target artifact **that opponent** controls" --
    Parapet Thrasher. The trigger fires once for each player the batch dealt
    damage to (the official rulings on every "…to a player" batch say so: hit
    two opponents and it triggers twice), and each firing knows one seat.
    `_fire_damage_batch` fires one event per damaging player, which is right
    for "…to one or more players", so a `per_player` trigger is handed one
    narrowed copy of it per entry in `hits`: `damaged` is that seat alone,
    `damagers` the creatures that hit that seat, and `defender` the seat --
    so `defending: "opponent"` is "to an opponent" and `{"binding":
    "defender"}` is "that player", the same spelling as on
    `creatures_attack_player`.

    A copy rather than a second fired event, because a second event would
    fire every unflagged trigger on this event again. The copy is never
    emitted into the log; it is only what `_matches` and `_queue` read.

    Without `per_player`, a `defending` clause narrows the whole batch to the
    seats it names and hears it **once**: "whenever **your opponents are
    dealt** combat damage, if any of that damage was dealt by a Warrior"
    (Mindblade Render). `damaged` keeps only the matching seats, `damagers`
    only the creatures that hit one of them -- so the `filter` is never
    satisfied by a Warrior that hit somebody else -- and a batch that hit
    none of them is not heard at all. One firing per event is one per step:
    only attacking creatures deal combat damage to players, and they are all
    the active player's (506.2, 506.4), so a step's player damage is one batch.
    """
    if event.type != EventType.CREATURES_DEALT_COMBAT_DAMAGE:
        return [event]
    if not spec.per_player:
        if spec.defending is None:
            return [event]
        return _defending_batch(state, spec, obj, event)
    heard: list[GameEvent] = []
    for hit in event.data.get("hits") or []:
        data = dict(event.data)
        seat = int(hit["player"])
        data.update(
            damaged=[seat],
            damagers=list(hit["damagers"]),
            damaged_battles=[],
            hits=[hit],
            defender=seat,
        )
        heard.append(replace(event, data=data))
    return heard


def _defending_batch(
    state: GameState, spec: TriggerSpec, obj: GameObject, event: GameEvent
) -> list[GameEvent]:
    """The batch narrowed to the seats ``spec.defending`` names, or nothing.

    Each seat is asked the question `_defender_matches` asks of a `per_player`
    copy, so every clause means the same thing on both readings. No
    `defender` is bound: the narrowed batch may name several seats.
    """
    hits = [
        hit
        for hit in event.data.get("hits") or []
        if _defender_matches(
            state,
            spec.defending,
            obj,
            replace(event, data={"defender": int(hit["player"])}),
        )
    ]
    if not hits:
        return []
    damagers = sorted({int(oid) for hit in hits for oid in hit["damagers"]})
    data = dict(event.data)
    data.update(
        damaged=sorted(int(hit["player"]) for hit in hits),
        damagers=damagers,
        damaged_battles=[],
        hits=hits,
    )
    return [replace(event, data=data)]


def _collect_one(
    state: GameState,
    obj: GameObject,
    ability: Ability,
    event: GameEvent,
    doubled: frozenset[int],
    doublers,
) -> None:
    """Queue one ability for one event it heard, with its doublers."""
    spec = ability.trigger
    assert spec is not None
    if not _matches(state, obj, spec, event):
        return
    if _joins_batched_damage(state, obj, ability, event):
        return
    if _joins_batched_player_damage(state, obj, ability, event):
        return
    if _joins_damage_dealt(state, obj, ability, event):
        return
    if _joins_batched_arrival(state, obj, ability, event):
        return
    if not _queue(state, obj, ability, event):
        # Nothing triggered -- a later event of a batch that already fired, or
        # a spent per-turn cap -- so there is nothing to trigger again either.
        return
    if obj.controller in doubled:
        # Ancient Greenwarden: "that ability triggers an additional time".
        # Queued twice rather than resolved twice, because the two copies are
        # separate abilities on the stack and anything in between -- another
        # landfall trigger, a response -- goes between them.
        _queue(state, obj, ability, event, again=True)
    for source_obj, static in doublers:
        # `affects` asks about the permanent whose ability just triggered,
        # which is the axis Harmonic Prodigy scopes on ("a Shaman or another
        # Wizard you control"); the *cause* was already matched once, above
        # the loop, because it is a fact about the event and not about this
        # ability. Two doublers stack, and so does a doubler with Ancient
        # Greenwarden -- each queues one more copy, which is what "triggers
        # an additional time" says however many say it.
        if _static_matches(state, obj, source_obj, static.get("affects")):
            _queue(state, obj, ability, event, again=True)


def _arm_delayed(state: GameState, event: GameEvent) -> None:
    """Wake any event-watching delayed ability this event just satisfied (603.7).

    The second half of the walk above, and it is a separate one because the
    thing being scanned is a different kind of thing: not a permanent with an
    ability printed on it, but a **subscription with no permanent at all** --
    "Whenever one or more creatures you control deal combat damage to one or
    more players this turn, you become the monarch", installed by a sorcery that
    is in a graveyard by the time it can fire.

    It **arms** rather than resolves. `collect` is reached from inside
    `damage_player`, four frames below anything that can ask a question, so
    resolving here would forbid the delayed half from containing a decision --
    which the step-scoped half has always been allowed. So a copy goes on
    `state.armed_delays` with the event's payload folded into the captured
    bindings, and `game._advance` resolves it at the next moment the engine can
    suspend. `pending_triggers` earns its keep the same way.

    A **copy**, and for a ``this_turn`` subscription the original stays on
    `state.delayed_triggers`: the printed duration is the rest of the turn, so a
    second combat fires it again. That is also why a "fired" flag would be the
    wrong shape *there* -- the one-per-batch guarantee belongs to the **event**,
    which is fired once per damage batch, and not to a counter here.

    An ``until_it_fires`` subscription is struck off instead, and that is not the
    flag this docstring refuses. "Exile it **until** an opponent becomes the
    monarch" (Palace Jailer) is not a trigger with a duration; it is the *end* of
    a duration written on another effect, so the first crossing is the whole of
    it and there is nothing left to fire twice. It is discharged **here rather
    than after resolving**, so the exile ends exactly once even if the same
    crossing arms it again before the advance loop gets round to the copy --
    which `_delayed_bindings` has already snapshotted everything it needs from.

    See :data:`~commanderblitz.engine.structs.DELAYED_DURATIONS` for why that is one
    field with two values rather than two booleans.
    """
    if not state.delayed_triggers:
        return

    spent: list[DelayedTrigger] = []
    for delayed in list(state.delayed_triggers):
        spec = delayed.trigger
        if spec is None:
            continue
        if not _delayed_matches(state, delayed, spec, event):
            continue
        state.armed_delays.append(
            replace(delayed, bindings=_delayed_bindings(delayed, spec, event))
        )
        if delayed.duration in ("until_it_fires", "once_this_turn"):
            # `once_this_turn` is struck off here for the same reason and at the
            # same moment, and differs only in what `turn._cleanup_step` does
            # with one that never fired: "the **next** instant or sorcery spell
            # you cast this turn" is one firing, and the subscription is gone at
            # end of turn either way.
            spent.append(delayed)
    if spent:
        # Identity, not equality: two Palace Jailers each holding a creature
        # differ only in their captured `bindings`, and a third that exiled
        # nothing would compare equal to another that did.
        state.delayed_triggers = [
            d for d in state.delayed_triggers if not any(d is s for s in spent)
        ]


def _delayed_matches(
    state: GameState, delayed: DelayedTrigger, spec: TriggerSpec, event: GameEvent
) -> bool:
    """Whether this event is the one a delayed ability is waiting for.

    `_matches` reads every answer off the :class:`GameObject` hosting the
    ability -- ``obj.controller`` for the ``controller`` clause, ``obj.oid`` for
    ``source`` and ``filter`` -- and a delayed ability has no such object. Its
    controller was captured when it was created (603.7: the *resolving ability*
    creates it, so "you" is the player who resolved the spell, fixed then and
    not re-read later), and the card the spell came from is sitting in a
    graveyard where its controller has been reset to its owner.

    So this is the narrow form of the same comparison: the event type, the
    ``controller`` clause against the captured player, and an intervening-if.
    The loader refuses every other clause rather than accepting one and reading
    it off a permanent that is not there -- see `_validate_delayed_trigger`.
    """
    expected = TRIGGER_EVENTS.get(spec.event)
    if expected is None or expected != event.type:
        return False

    # The one restriction here that is not read off a hosting permanent, and so
    # the one a delayed ability can still be asked. See `_half_matches`.
    # A shield-linked rider skips the half check: its link names the one
    # prevention it answers, and a permanent's shield fires the permanent half.
    if delayed.shield is None and not _half_matches(spec.event, event):
        return False
    if not _outcome_matches(spec.event, event):
        return False
    if delayed.shield is not None and event.data.get("shield") != delayed.shield:
        # "If damage is prevented **this way**" (615.5): the one shield this
        # rider was installed beside, and no other prevention of the same
        # damage. See `DamageShield.link`.
        return False

    subject = _subject_oid(spec.event, event)
    if delayed.subject_oids is not None and subject not in delayed.subject_oids:
        # "Whenever **that creature**…". The scope is the whole difference
        # between Hunter's Insight and a card that draws off every creature you
        # control, and it is compared against the event's *subject* -- which for
        # a damage event is the dealer, the same object `source: "self"` means
        # on an ordinary trigger.
        return False
    if delayed.recipient_oids is not None:
        # "…deals combat damage **to Vraska**". The permanent on the receiving
        # end, read off the key its event carries it under.
        key = RECIPIENT_KEYS.get(spec.event)
        hit = event.data.get(key) if key is not None else None
        if hit is None or int(hit) not in delayed.recipient_oids:
            return False
    actor = _actor(state, spec.event, event, subject)
    if actor is not None:
        if spec.controller == "you" and actor != delayed.controller:
            return False
        if spec.controller == "opponent" and actor == delayed.controller:
            return False

    if spec.condition is not None:
        return evaluate_condition(
            state,
            spec.condition,
            controller=delayed.controller,
            source=delayed.source_oid,
            bindings=_delayed_bindings(delayed, spec, event),
        )
    return True


def _delayed_bindings(
    delayed: DelayedTrigger, spec: TriggerSpec, event: GameEvent
) -> dict[str, Any]:
    """What a fired delayed ability resolves with.

    Two layers, and the order between them is the whole of it. Underneath are
    the bindings **captured when the delay was created** -- `op_delay`'s
    long-standing promise, and the reason `x` survives from a spell that has
    since left the stack. On top is what the *event* carried, because the
    delayed half is a triggered ability like any other and "those creatures" has
    to mean the ones that just did the thing.

    `event_bindings` is the sibling for a hosted ability and cannot be shared:
    it writes ``self`` and ``x`` off the permanent, and here there is no
    permanent -- reading `x` off one would overwrite the X that was actually
    paid with a zero.
    """
    bindings = dict(delayed.bindings)
    bindings["event_player"] = event.player
    bindings["event_type"] = event.type
    subject = _subject_oid(spec.event, event)
    if subject is not None:
        bindings["subject"] = subject
    for key in EVENT_BINDING_KEYS:
        if key in event.data:
            bindings[key] = event.data[key]
    return bindings


def run_armed_delays(state: GameState) -> Generator[Any, list[int]]:
    """Resolve every delayed ability whose event has fired.

    Directly rather than on the stack, which is the divergence
    `turn._run_delayed` records for the step-scoped half and `docs/rules-coverage.md`
    records for both: a delayed trigger is a real triggered ability and should be
    respondable. The two halves of 603.7 diverge the same way on purpose --
    having only one of them go on the stack would be a stranger rule than having
    neither.

    Drained one at a time, and struck off **before** it runs rather than after,
    so an ability that arms another one during its own resolution is picked up
    on the next pass instead of being lost or run twice.
    """

    while state.armed_delays:
        delayed = state.armed_delays.pop(0)
        spec = delayed.trigger
        if (
            spec is not None
            and spec.condition is not None
            and not evaluate_condition(
                state,
                spec.condition,
                controller=delayed.controller,
                source=delayed.source_oid,
                bindings=delayed.bindings,
            )
        ):
            # 603.4: an intervening-if is asked again as the ability resolves,
            # and a delayed one is a triggered ability like any other. "When
            # that creature dies this turn, **if you control your commander**"
            # (Fight for the Throne) is armed by the first death of a
            # state-based-action batch, and the commander can be a later one
            # in the same batch -- gone by the time this runs.
            continue
        ctx = EffectContext(
            state=state,
            controller=delayed.controller,
            source_oid=delayed.source_oid,
            targets={},
            bindings=dict(delayed.bindings),
            source_name=delayed.description,
        )
        yield from execute(ctx, list(delayed.effects))


def _trigger_doublers(state: GameState, event: GameEvent):
    """Every ``double_triggers`` static whose *cause* clause this event satisfies.

    Two shipped cards want this and they scope it on different axes, which is
    why the effect has two filters rather than one:

    - **Harmonic Prodigy** -- "if a triggered ability of a Shaman or another
      Wizard you control triggers". The scope is the *permanent whose ability
      fired*, and any event at all counts. That is ``affects``, applied per
      ability in `collect`.
    - **Veyran** -- "if you casting or copying an instant or sorcery spell
      causes a triggered ability of a permanent you control to trigger". The
      scope is the **cause**: which event, whose, and what it was. That is
      ``cause_events`` / ``cause_controller`` / ``cause_filter``, matched here
      once for the whole event rather than per ability.

    Either filter omitted means "any", so a card that says only one of the two
    writes only one of them.

    `double_land_triggers` stays where it is rather than being folded into this:
    it is player-wide with no `affects` at all, and it reads its "as long as"
    gate through `players_doubling_land_triggers`, which is the single place
    every player-wide static is gated.
    """

    out = []
    for source_obj, static in _battlefield_statics(state):
        if static.get("effect") != "double_triggers":
            continue
        if not _cause_matches(state, source_obj, static, event):
            continue
        out.append((source_obj, static))
    return out


def _cause_matches(
    state: GameState, source_obj: GameObject, static: Mapping[str, Any], event: GameEvent
) -> bool:
    """Does ``event`` count as the cause this static names?"""
    if static.get("cause_combat_damage_to_player"):
        return _combat_damage_to_player_cause(source_obj, static, event)
    names = static.get("cause_events")
    if names is None:
        return True
    # The half matters as it does for a trigger (`_half_matches`): "a creature
    # you control **being dealt damage**" (Wayta) is `dealt_damage`, the
    # permanent half of `DAMAGE_DEALT`. Without it the player half -- your
    # creature dealing damage to a player -- falls through `_subject_oid` to
    # the dealer and doubled triggers the card never names.
    dsl = next(
        (
            n
            for n in names
            if TRIGGER_EVENTS.get(n) == event.type and _half_matches(n, event)
        ),
        None,
    )
    if dsl is None:
        return False

    subject = _subject_oid(dsl, event)
    who = static.get("cause_controller")
    if who is not None:
        actor = _actor(state, dsl, event, subject)
        if who == "you" and actor != source_obj.controller:
            return False
        if who == "opponent" and (actor is None or actor == source_obj.controller):
            return False

    filt = static.get("cause_filter")
    if filt:
        if subject is None:
            return False
        if not matches_card_filter(
            state,
            subject,
            filt,
            source_obj,
            departed_auras(event),
            was_modified=departed_modified(event),
            had_subtypes=departed_subtypes(event),
        ):
            return False
    return True


def _combat_damage_to_player_cause(
    source_obj: GameObject, static: Mapping[str, Any], event: GameEvent
) -> bool:
    """Is ``event`` a creature dealing combat damage to a player (510.2)?

    Felix Five-Boots: "if a creature you control dealing combat damage to a
    player causes a triggered ability … to trigger". One blow reaches the
    trigger layer as up to four events, and an ability triggers off whichever
    one it listens to (603.2), so each is asked the same question in its own
    terms:

    - ``COMBAT_DAMAGE_TO_PLAYER`` -- always; it is the connection itself.
    - ``CREATURES_DEALT_COMBAT_DAMAGE`` -- when its ``damaged`` names a seat.
      A batch that hit only a battle is not damage to a player.
    - ``CREATURE_DEALT_COMBAT_DAMAGE`` -- when that creature's damage reached a
      player (``to_player``); a creature that only hit its blocker did not.
    - ``DAMAGE_DEALT`` -- the player half, and only combat damage.

    ``COMBAT_DAMAGE_TO_PLANESWALKER`` and the permanent half of
    ``DAMAGE_DEALT`` are never the cause: damage to a planeswalker or a
    creature is not damage to a player. The actor every ``cause_controller``
    reads is the dealing creature's controller, which each of the four carries
    -- on ``controller`` for the per-connection pair, on ``player`` for the two
    combat events that are told from the damager's side.
    """
    data = event.data
    if event.type is EventType.COMBAT_DAMAGE_TO_PLAYER:
        actor = data.get("controller")
    elif event.type is EventType.CREATURES_DEALT_COMBAT_DAMAGE:
        if not data.get("damaged"):
            return False
        actor = event.player
    elif event.type is EventType.CREATURE_DEALT_COMBAT_DAMAGE:
        if not data.get("to_player"):
            return False
        actor = event.player
    elif event.type is EventType.DAMAGE_DEALT:
        if data.get("to") != "player" or not data.get("combat"):
            return False
        actor = data.get("controller")
    else:
        return False
    who = static.get("cause_controller")
    if who == "you":
        return actor == source_obj.controller
    if who == "opponent":
        return actor is not None and actor != source_obj.controller
    return True


def _land_trigger_doublers(state: GameState, event: GameEvent) -> frozenset[int]:
    """Players whose triggers this event should fire twice for.

    Only lands entering, which is what the one card that does this says. A
    general "double every trigger" would be a different and much larger claim.
    """
    if event.type is not EventType.ENTERS_BATTLEFIELD:
        return frozenset()
    entered = state.objects.get(event.data.get("oid"))
    if entered is None or "Land" not in state.card_of(entered).types:
        return frozenset()

    # `players_doubling_land_triggers` -- not a local walk -- because it applies
    # the static's "as long as…" gate, which every player-wide static now goes
    # through in exactly one place.
    return players_doubling_land_triggers(state)


def _candidate_abilities(state: GameState, event: GameEvent):
    """Every (object, triggered ability) pair that could be listening.

    Objects on the battlefield are always scanned.  Abilities that declare extra
    ``active_zones`` (Edgar Markov's eminence, which works from the command zone)
    are scanned there too.  Finally, an object that has just left the battlefield
    is scanned for its own leave-triggers using last-known information.
    """
    seen: set[int] = set()

    def emit_from(obj: GameObject, zone: Zone):
        if obj.face_down and zone is Zone.BATTLEFIELD:
            # A face-down permanent has no abilities (707.2), so the hidden
            # card's triggers do not listen. Checked here rather than at each
            # trigger, because this is the one place that walks a card's
            # abilities on behalf of an object.
            #
            # Except the one the *rules* put there. A cloaked permanent has ward
            # {2} (701.61a), which comes from the cloak rule and not from the
            # card underneath -- and must not come from the card, since that
            # card is usually not even a creature. So it is supplied here, in
            # the same breath as the sentence that says everything else is gone.
            # Disguise grants the same ward to a permanent cast face down
            # with it (702.168a).
            if obj.cloaked or obj.disguised:
                yield obj, CLOAK_WARD
            return
        # Derived rather than printed: a permanent that has lost its
        # abilities has lost its triggered ones too, and this is the only place
        # that would otherwise go on listening -- an imprisoned Bloodghast
        # still seeing landfall.
        for ability in abilities_of(state, obj.oid):
            if not ability.is_triggered or ability.trigger is None:
                continue
            if zone not in ability.active_zones:
                continue
            yield obj, ability

    # "Each other Human you control ... has ward {1}." A continuous effect whose
    # product is a *triggered ability*, so this is where it is read -- once for
    # the whole battlefield, because `granted_wards` is asked on every event and
    # an ordinary board has no ward static at all.
    wards = granted_wards(state)

    for oid in list(state.battlefield):
        obj = state.objects.get(oid)
        if obj is None:
            continue
        seen.add(oid)
        yield from emit_from(obj, Zone.BATTLEFIELD)
        # Yielded with `obj` as the source, and that is the whole point of
        # granting ward this way rather than hosting one filtered trigger on the
        # granter: the ability belongs to the creature being targeted, so an
        # opponent who answers the trigger by killing the granter still pays.
        for ability in wards.get(oid, ()):
            yield obj, ability
        # Exalted (702.83): the rules' trigger, once per permanent with the
        # keyword, read off derived keywords so a granted exalted (Merchant
        # of Truth's Clues) listens and a removed one does not.
        if not obj.face_down and has_keyword(state, oid, Keyword.EXALTED.value):
            yield obj, EXALTED_TRIGGER
        # Dethrone (702.105): exalted's shape, a rules trigger per permanent
        # with the keyword, so Marchesa's granted dethrone listens too.
        if not obj.face_down and has_keyword(state, oid, Keyword.DETHRONE.value):
            yield obj, DETHRONE_TRIGGER
        # Melee (702.121): the same shape again, for Titania's granted melee.
        if not obj.face_down and has_keyword(state, oid, Keyword.MELEE.value):
            yield obj, MELEE_TRIGGER
        # Flanking (702.25): the same shape, for Sidewinder Sliver's granted
        # flanking; the trigger reads the word again on each blocker.
        if not obj.face_down and has_keyword(state, oid, Keyword.FLANKING.value):
            yield obj, FLANKING_TRIGGER
        # Decayed (702.147): the same shape, so a granted decayed listens too;
        # the trigger only schedules the sacrifice, at end of combat.
        if not obj.face_down and has_keyword(state, oid, Keyword.DECAYED.value):
            yield obj, DECAYED_TRIGGER
        # Annihilator (702.86): the same shape, once per *instance* rather than
        # per permanent (702.86b), each with its own N -- a printed one and a
        # granted one (Eldrazi Conscription) are two triggers.
        for n in annihilator_instances(state, oid):
            yield obj, annihilator_ability(n)
        # A granted evoke's sacrifice (702.74a): the rules' trigger on the
        # permanent the evoked spell became, heard on its own arrival. A
        # face-down permanent has no abilities (707.2), evoke's included.
        if obj.cast_evoke_sacrifice and not obj.face_down:
            yield obj, EVOKE_SACRIFICE
        # Abilities granted by something else. Yielded with `obj` as the source,
        # so "whenever *this creature* deals combat damage" means the creature
        # that was granted the ability, not the permanent that granted it.
        for _granter, ability in granted_abilities(state, oid):
            if ability.is_triggered and ability.trigger is not None:
                yield obj, ability

    # The stack, for "When you cast this spell, …" -- an ability that fires
    # while its own card is the spell being cast, and is therefore never on the
    # battlefield when it matters. Scanned separately because the stack is not a
    # player zone: it is shared, ordered, and holds the spell under its own
    # trigger.
    for item in list(state.stack):
        if item.oid is None or item.oid in seen:
            continue
        obj = state.objects.get(item.oid)
        if obj is None:
            continue
        seen.add(item.oid)
        yield from emit_from(obj, Zone.STACK)
        # A spell that was *given* cascade (702.85a) -- "the next creature
        # spell you cast this turn has cascade" -- has the rules' trigger once
        # per instance (702.85c), with the spell itself as the source.
        # The same for a static that gives matching spells cascade (Abaddon
        # the Despoiler), read as the cast is.
        for _ in range(granted_cascade_instances(state, item) + static_cascade_instances(state, item)):
            yield obj, CASCADE_TRIGGER

    for p in state.players:
        for zone in (Zone.COMMAND, Zone.GRAVEYARD, Zone.HAND, Zone.EXILE):
            for oid in list(p.zone_list(zone)):
                obj = state.objects.get(oid)
                if obj is None or oid in seen:
                    continue
                yield from emit_from(obj, zone)

    # Leave-the-battlefield triggers on the object that just left -- and the
    # discard trigger on the card that just left a *hand*, which is the same
    # shape one zone over. "When a spell or ability an opponent controls causes
    # you to discard this card" (Orvar, the All-Form) is an ability that
    # functions in hand, and `discard_cards` moves the card to the graveyard
    # before firing the event, so by the time this walk runs the hand no longer
    # holds it and `active_zones: ["hand"]` matches nothing. Exactly the reason
    # this branch exists for the battlefield.
    if event.type is EventType.UNATTACHED and event.data.get("attachment_left"):
        # The attachment left the battlefield, and is no longer there to be
        # walked: its own "whenever this Equipment becomes unattached" looks
        # back at it as it left (603.10a), as a dies trigger does.
        left = state.objects.get(event.source) if event.source is not None else None
        if left is not None and event.source not in seen and not left.left_face_down:
            seen.add(int(event.source))
            for ability in abilities_of(state, left.oid):
                if (
                    ability.is_triggered
                    and ability.trigger is not None
                    and ability.trigger.event == "becomes_unattached"
                    and Zone.BATTLEFIELD in ability.active_zones
                    and left.zone not in ability.active_zones
                ):
                    yield left, ability
        return

    subject = (
        event.data.get("oid")
        if event.type
        in (EventType.DIES, EventType.LEAVES_BATTLEFIELD, EventType.SACRIFICED, EventType.DISCARD)
        or (
            event.type == EventType.PUT_INTO_GRAVEYARD
            and event.data.get("from_zone") == Zone.BATTLEFIELD.value
        )
        else None
    )
    if subject is not None and subject not in seen:
        obj = state.objects.get(subject)
        # A permanent that left face down had no abilities as it left (707.2),
        # so there is nothing to look back at: `emit_from`'s rule, applied to
        # the departure. `move_object` snapshots it as `left_face_down`.
        if obj is not None and not obj.left_face_down:
            # Printed abilities and granted ones both. Every other branch of
            # this generator pairs an abilities walk with `granted_abilities`;
            # this one did not, so an ability granted to a creature could never
            # fire on that creature's own death -- which is the whole of Malakir
            # Rebirth.
            #
            # The walk is over *derived* abilities for `emit_from`'s reason, and
            # here it reads the board as the permanent left it -- which is what
            # a leave-the-battlefield trigger is asking about (603.6c).
            granted = [a for _granter, a in granted_abilities(state, subject)]
            for ability in (*abilities_of(state, subject), *granted):
                if not ability.is_triggered or ability.trigger is None:
                    continue
                if ability.trigger.event in LEAVE_TRIGGERS and ability.trigger.source == "self":
                    yield obj, ability
                elif (
                    event.type is EventType.SACRIFICED
                    and ability.trigger.event == "sacrificed"
                    and ability.trigger.source == "self"
                ):
                    # "When you sacrifice **this Aura**" (the Theros Ordeals).
                    # A sacrifice is a leaves-the-battlefield event (603.6c), so
                    # the permanent hears its own (603.10a) -- and only that:
                    # destroyed or bounced it is not sacrificed, which is why
                    # `dies` with `source: "self"` would be wider than printed.
                    # Narrowed to `source: "self"`; a battlefield observer's
                    # "whenever you sacrifice a permanent" hearing its own
                    # sacrifice is a separate question, left as it was.
                    yield obj, ability
                elif (
                    ability.trigger.event in LEAVE_TRIGGERS
                    and Zone.BATTLEFIELD in ability.active_zones
                    and obj.zone not in ability.active_zones
                ):
                    # "Whenever this creature **or another creature** you control
                    # dies" -- Zulaport Cutthroat. Written as a filtered
                    # `creature_dies` rather than `source: "self"`, so the arm
                    # above never offered it, and the card missed its own death.
                    # Leaves-the-battlefield abilities look back in time
                    # (603.10a): the permanent that just left sees its own
                    # departure. Yielded unconditionally here because `collect`
                    # runs `_matches` on every candidate, and that is where the
                    # filter decides -- an "another creature" wording carries
                    # `exclude_self` and refuses its own death there.
                    #
                    # Only an ability that functioned on the battlefield, and
                    # not one that also functions in the zone the object went
                    # to: the zone walk above has already offered that one, and
                    # offering it again would fire it twice.
                    yield obj, ability
                elif (
                    event.type == EventType.PUT_INTO_GRAVEYARD
                    and ability.trigger.event == "put_into_graveyard"
                    and Zone.BATTLEFIELD in ability.active_zones
                    and obj.zone not in ability.active_zones
                ):
                    # A permanent put into a graveyard from the battlefield is
                    # a leaves-the-battlefield event, and those look back in
                    # time (603.10a): a land creature reading "whenever a land
                    # card is put into your graveyard" hears its own death. Only
                    # from the battlefield -- a card discarded or milled had no
                    # abilities working where it was -- and not when the ability
                    # also works in the graveyard, which the zone walk above has
                    # already offered.
                    yield obj, ability
                elif (
                    event.type is EventType.DISCARD
                    and ability.trigger.event == "discard"
                    and Zone.HAND in ability.active_zones
                ):
                    # Scoped by the ability declaring that it worked in the hand
                    # it was discarded from, so a `discard` trigger written for
                    # the battlefield or the graveyard is not quietly widened.
                    # Which *card* was discarded is then the trigger's own
                    # `filter` -- `self_only` on this card, which is the printed
                    # "this card".
                    yield obj, ability


def _matches(
    state: GameState, obj: GameObject, spec: TriggerSpec, event: GameEvent
) -> bool:
    expected = TRIGGER_EVENTS.get(spec.event)
    if expected is None or expected != event.type:
        return False

    subject_oid = _subject_oid(spec.event, event)

    if spec.source == "self" and subject_oid != obj.oid and event.source != obj.oid:
        return False

    # "creature_dies" is sugar for a dies trigger filtered to creatures.
    if spec.event == "creature_dies" and not event.data.get("was_creature", False):
        return False

    # Which half of a two-shaped damage event this trigger is about -- see
    # `EVENT_HALVES`. Three names take one half each, and letting the other one
    # through fires every enrage on the board off a Lightning Bolt to the face.
    if not _half_matches(spec.event, event):
        return False

    # Which outcome of a coin flip, clash or explore this trigger is about -- see
    # `EVENT_OUTCOMES` and `EVENT_REVEALED_LAND`.
    if not _outcome_matches(spec.event, event):
        return False

    # `source: "self"` on `dealt_damage` means *this creature was dealt damage*,
    # never "this creature dealt it". The generic check above accepts either,
    # because for most events the subject and the source are the same object --
    # for this one they are the victim and the attacker, so a bear would trigger
    # its own enrage every time it hit something.
    if spec.event == "dealt_damage" and spec.source == "self" and subject_oid != obj.oid:
        return False

    # The same for "whenever *this creature* connives": the event's `source` is
    # the ability that made something connive, so Doctor Doom making a Villain
    # connive would otherwise count as Doom conniving.
    if spec.event == "connives" and spec.source == "self" and subject_oid != obj.oid:
        return False
    # And for "whenever *this creature* fights": the spell that made it fight
    # is the event's `source`, and the creature is its subject.
    if spec.event == "fights" and spec.source == "self" and subject_oid != obj.oid:
        return False
    # And for "whenever *this creature* explores": a creature whose ability
    # makes another creature explore has not explored.
    if (
        spec.event in ("explores", "explores_land", "explores_nonland")
        and spec.source == "self"
        and subject_oid != obj.oid
    ):
        return False

    # "Whenever you reveal a card **this way**": only the reveal this
    # permanent's own `reveal_first_draw` static let its controller make. Two
    # granters on one board reveal the card once and both hear it, and a
    # permanent that prints the trigger without the static hears nothing.
    if spec.event == "reveals_first_draw" and obj.oid not in event.data.get("granted_by", ()):
        return False

    if spec.event in ("deals_damage_to_player", "deals_damage") and subject_oid is None:
        # "Whenever **enchanted creature** deals damage" is a claim about a
        # permanent, and the subject is the only thing that names it. Damage can
        # reach a player with no source object at all (`source_oid=None`), and
        # such an event answers no filter and no `source: "self"` -- so an
        # unfiltered trigger would be the one shape that fires off it, which is
        # the wide direction. There is no card that means "whenever damage is
        # dealt to a player by nothing".
        return False

    # "…if it wasn't put onto the battlefield with this ability." The loop guard,
    # and it has to be checked here rather than as a condition, because by the
    # time the ability resolves the cause is no longer anywhere to be read.
    if spec.not_cause is not None and event.data.get("cause") == spec.not_cause:
        return False

    # "When this creature dies **or is put into exile**" -- where it went. An
    # emission without a `to_zone` fails the clause rather than passing it,
    # for the `mana_ability` check's reason: wider is the dangerous direction.
    if spec.to_zones is not None and event.data.get("to_zone") not in spec.to_zones:
        return False

    # "Whenever you play a card **from exile**" -- where the card was played
    # from. A spell is already on the stack when SPELL_CAST fires, so it is
    # asked the origin `push_spell` stamped on it (601.2a); a land is already
    # on the battlefield, and its drop carries the origin on the payload. An
    # unknown origin fails the clause, for the `mana_ability` check's reason.
    if spec.from_zones is not None and (
        _played_from(state, spec.event, event, subject_oid) not in spec.from_zones
    ):
        return False

    # "When **a spell or ability an opponent controls** causes you to discard
    # this card" -- Orvar, the All-Form. Who made the discard happen, which is a
    # different question from who discarded: `_actor` answers the `controller`
    # clause on a DISCARD with `event.player`, the discarding player, so
    # `controller: "opponent"` there reads "an opponent discarded a card".
    #
    # A `None` cause is an event nobody caused -- the cleanup-step discard, a
    # turn-based action, and a discard paid as a cost -- and fails the clause in
    # every direction. That is the whole of what keeps this from being a
    # strictly better card that also fires on its controller's own rummaging.
    if spec.cause_controller is not None:
        cause = event.data.get("cause_controller")
        if cause is None:
            return False
        if spec.cause_controller == "you" and cause != obj.controller:
            return False
        if spec.cause_controller == "opponent" and cause == obj.controller:
            return False

    # "Whenever a +1/+1 counter is put on this creature". `add_counters` has
    # always put the kind on the event and nothing read it, so an unfiltered
    # trigger fires on charge and slumber counters too -- both of which the
    # shipped pool places.
    if spec.counter is not None and event.data.get("counter") != spec.counter:
        return False

    # "When the **last** time counter is removed": a removal that leaves some
    # behind is not it. A player's counters coming off carry no `oid` and are
    # no permanent's last counter.
    if spec.event == "last_counter_removed" and (
        event.data.get("oid") is None or event.data.get("total") != 0
    ):
        return False

    # "Whenever you remove a time counter **from this card**": an object's
    # counters, never a player's, and "you" is the remover rather than the
    # object's controller -- an opponent's effect taking counters off your
    # exiled card fails it. An emission with no remover fails too.
    if spec.event == "counter_removed":
        if event.data.get("oid") is None:
            return False
        if spec.removed_by == "you" and (
            event.data.get("removed_by") is None
            or event.data.get("removed_by") != obj.controller
        ):
            return False

    # "Whenever **you** put one or more +1/+1 counters on this creature" --
    # Exemplar of Light. The putter, not the recipient's controller: the
    # `controller` clause reads `event.player`, which is whoever controls the
    # creature, so an opponent's counter on it passes that and must fail this.
    # An emission with no putter fails too -- wider is the dangerous direction.
    if spec.put_by == "you" and (
        event.data.get("put_by") is None or event.data.get("put_by") != obj.controller
    ):
        return False

    # "II --". One CHAPTER_REACHED event carries the number the Saga's lore
    # counters just reached, and every chapter ability on that Saga is a candidate
    # for it, so this comparison is the whole of which chapter runs. Without it a
    # three-chapter Saga would put all three chapters on the stack off its first
    # lore counter.
    if spec.chapter is not None and event.data.get("chapter") != spec.chapter:
        return False

    # "When this Class becomes level **2**." One BECAME_LEVEL event carries the
    # level reached, and without the comparison the level-2 ability would fire
    # again as the Class became level 3.
    if spec.level is not None and event.data.get("level") != spec.level:
        return False

    # "…**if it isn't a mana ability**." An intervening-if in the printed text
    # and a restriction here, because `condition` cannot reach it: every
    # condition key asks about the board or about the trigger's own card, and
    # this asks a property of the ability that fired. `filter` cannot reach it
    # either -- it reads the source permanent's printed face, and a fetchland's
    # sacrifice ability and its mana tap live on the same card.
    #
    # Both activation paths put the flag on the event, so this compares a real
    # answer rather than an absence: a `False` spec on an event that forgot to
    # say would otherwise pass, which is the wide direction.
    if spec.mana_ability is not None and bool(
        event.data.get("mana_ability")
    ) is not spec.mana_ability:
        return False

    # "…if one or more permanents were **sacrificed to activate it**" (Ashnod
    # the Uncaring). The count is the activation's own cost's, put on the event
    # by `Game._activate`; the loader allows this only beside `mana_ability:
    # false`, so the event read here always carries it.
    if spec.sacrificed_to_activate is not None and (
        int(event.data.get("sacrificed", 0) or 0) > 0
    ) is not spec.sacrificed_to_activate:
        return False

    # "…if **life was paid** to activate it" (Verrak, Warped Sengir). The
    # life the activation's own cost takes -- its `pay_life` and every
    # Phyrexian pip bought with life -- put on the event by `Game._activate`,
    # beside `sacrificed` and under the same loader rule.
    if spec.life_paid_to_activate is not None and (
        int(event.data.get("life_paid", 0) or 0) > 0
    ) is not spec.life_paid_to_activate:
        return False

    # "…becomes the target of **a spell**" -- Goldspan Dragon, as against ward's
    # "a spell or ability", which is this clause omitted. `announce_targets` has
    # tagged every BECAME_TARGET with `is_spell` since the event existed and
    # nothing read it, so the only trigger a card could write fired off an
    # opponent's tapper, a fight ability and its own controller's equip.
    #
    # Read as a presence rather than a truthiness: a `spell` clause meeting an
    # event that forgot to say would otherwise pass, which is the wide
    # direction, and one that forgot to say is exactly the bug this guards.
    #
    # ``"activated_ability"`` is Professor Hojo's "the target of an **activated**
    # ability": the ``ability`` arm narrowed by the ``ability_kind`` the item
    # recorded as it went on the stack, so an opponent's enters trigger aimed at
    # your creature does not draw. Same presence rule: an event that does not
    # say ``"activated"`` does not fire it.
    if spec.targeted_by is not None:
        flag = event.data.get("is_spell")
        if flag is None:
            return False
        if (spec.targeted_by == "spell") is not bool(flag):
            return False
        if (
            spec.targeted_by == "activated_ability"
            and event.data.get("ability_kind") != "activated"
        ):
            return False

    # "…becomes tapped, **if it isn't being declared as an attacker**" (Verity
    # Circle). `tap_permanent` puts the flag on every TAPPED event and only the
    # declaration's own tap (508.1f) sets it, so this compares a real answer.
    if spec.attack_declaration is not None and bool(
        event.data.get("attack_declaration")
    ) is not spec.attack_declaration:
        return False

    # "Whenever you draw your **second** card each turn." An ordinal is a fact
    # about the draw that just happened, and `draw_cards` writes it onto the
    # event, so it is answered here -- once, where the ability queues -- and
    # never again.
    #
    # The condition form of the same clause is the near miss, and it is wrong in
    # the card's ordinary line of play rather than at an edge: intervening-ifs
    # are re-checked on resolution (603.4), and the draw-two spell that queued
    # the trigger with the tally at 2 has already pushed it to 3 by then, so the
    # ability resolves as `skipped="condition"` and Prince Imrahil makes no
    # token off a Divination. Written with `>=` and `max_per_turn: 1` it
    # survives the re-check and gains the opposite fault: a permanent entering
    # after two draws fires on the third card, where the printed card is silent
    # for the rest of the turn. This asks the only question that is stable.
    #
    # `spell_cast` asks the same question of a cast -- "an opponent casts their
    # second spell each turn" (Mangara) -- and, with a `filter`, of a *run* of
    # casts: see `_spell_ordinal`.
    #
    # `counter_placed` asks a different ordinal: "when the **tenth** +1/+1
    # counter is put on Shang-Chi" is the placement that carries the count of
    # the named kind across N -- before it, fewer than N; after it, N or more.
    # The comparison 714.2c makes for a chapter, so one placement of three
    # counters onto eight crosses ten once, and a placement onto ten or more
    # crosses nothing. See `_crosses_nth`.
    #
    # `expend` asks the same crossing of a player's mana spent on spells this
    # turn: the MANA_SPENT a cast's payment fires carries the total `before` it
    # and the `amount` paid, so a 5-mana spell onto 2 expends 4 (and 5, 6, 7)
    # and the next spell expends none of them again.
    if spec.event == "expend" and not event.data.get("for_spell"):
        return False
    if spec.nth is not None:
        if spec.event in ("counter_placed", "expend"):
            if not _crosses_nth(event, spec.nth):
                return False
        elif _ordinal(state, spec, event, obj) != spec.nth:
            return False

    # "When **you** lose control of": the actor is the player who lost it, and
    # that is the ability's controller by `_queue`'s 603.3a, never the
    # permanent's controller now -- so no `controller` clause is compared.
    actor = None if spec.event == "lose_control" else _actor(state, spec.event, event, subject_oid)
    if actor is not None:
        if spec.controller == "you" and actor != obj.controller:
            return False
        if spec.controller == "opponent" and actor == obj.controller:
            return False

    # The unsplit combat-damage batch names no one defender; its `defending`
    # clause was applied seat by seat in `_defending_batch` instead.
    if (
        spec.defending is not None
        and not (spec.event == "creatures_deal_combat_damage" and not spec.per_player)
        and not _defender_matches(state, spec.defending, obj, event)
    ):
        return False

    # "Whenever one or more **Dragons you control** deal combat damage to a
    # player **or battle**" -- Zurgo and Ojutai. Both halves of that clause are
    # here, and both have to be, because this event's subject is deliberately a
    # *player* (see `OBJECT_SUBJECT_TRIGGERS`): the generic `filter` branch
    # below asks `subject_oid`, which is `None` here, so a `filter` on this
    # event would refuse every firing -- an ability that never fires, silently.
    if spec.event == "creatures_deal_combat_damage":
        # "…to a player or battle." Without `or_battle` this event means what it
        # has always meant, "to one or more players", so a swing that connected
        # only with a battle is not it. `_fire_damage_batch` fires one event for
        # the whole batch either way; which sentence it answers is decided here.
        if not spec.or_battle and not event.data.get("damaged"):
            return False
        # "…one or more **Dragons**." Read over the damagers rather than over a
        # subject, and satisfied by *any* of them: the printed line is "one or
        # more", so one Dragon in a swing of five creatures fires it once. The
        # same list is narrowed to the matching creatures for the `damagers`
        # binding -- see `event_bindings` -- so "those Dragons" and "did a
        # Dragon connect" cannot come apart.
        if spec.filter is not None and not _matching_damagers(state, obj, spec, event):
            return False

    # Every other event's `filter` is about its subject. The one exception is
    # excluded rather than special-cased inside, so this branch keeps saying one
    # thing -- and so that a filtered `creatures_deal_combat_damage` still
    # reaches the `condition` check below, which an early return would skip.
    if spec.filter is not None and spec.event != "creatures_deal_combat_damage":
        if subject_oid is None:
            return False
        filt = spec.filter
        if spec.event in HOST_FILTER_TRIGGERS and "attached_to" in filt:
            if not _host_matches(state, obj, filt["attached_to"], event):
                return False
            filt = {k: v for k, v in filt.items() if k != "attached_to"}
        if filt and not matches_card_filter(
            state,
            subject_oid,
            filt,
            obj,
            departed_auras(event),
            was_modified=departed_modified(event),
            had_subtypes=departed_subtypes(event),
        ):
            return False

    if spec.condition is not None and not evaluate_condition(
        state,
        spec.condition,
        controller=obj.controller,
        source=obj.oid,
        bindings=event_bindings(state, obj, spec, event),
    ):
        return False

    return True


#: The filter keys an ordinal can be counted over: the ones
#: `characteristics._matches_printed` reads, plus `paid_by`. The earlier spells
#: of the run have left the stack by the time a later one is cast, so only what
#: the turn ledger kept of them is left to ask -- their printed faces
#: (`spells_cast_ids`) and what paid for them (`spells_cast_mana`). Any other
#: board-state key (`mana_value` of a paid X, `exclude_self`) would be answered
#: for this spell and silently ignored for every spell before it. The loader
#: refuses the rest, and refuses the oid form of `paid_by` ("self"), which asks
#: about one object the ledger does not follow.
ORDINAL_FILTER_KEYS = frozenset(
    {
        "types",
        "any_types",
        "not_types",
        "subtypes",
        "supertypes",
        "colors",
        "min_colors",
        "colorless",
        "keywords",
        "not_keywords",
        "name",
        "paid_by",
    }
)


def _played_from(
    state: GameState, dsl_event: str, event: GameEvent, subject_oid: int | None
) -> str | None:
    """The zone a cast spell or a played land came from, for `from_zones`.

    Or, on `put_into_graveyard`, the zone the card was put into the graveyard
    from, which `zones.move_object` puts on the payload as it does for a land.
    """
    if dsl_event in ("land_played", "put_into_graveyard"):
        return event.data.get("from_zone")
    obj = state.objects.get(subject_oid) if subject_oid is not None else None
    return obj.cast_from_zone if obj is not None else None


def _crosses_nth(event: GameEvent, nth: int) -> bool:
    """Did this COUNTER_PLACED put the ``nth`` counter of its kind on its permanent?

    Or, for an ``expend`` trigger, did this spell payment (MANA_SPENT with
    ``for_spell``) spend the player's ``nth`` mana on spells this turn? There
    ``before`` is `TurnLedger.mana_spent_on_spells` just before the payment.

    ``before`` is the count of that kind just before the placement, written by
    both placement paths (`primitives.add_counters`, and
    `zones._fire_entered_with_counters` for an arrival, where it is what the
    permanent carried in); ``amount`` is what really arrived, after
    replacements. So the Nth counter is among the ones put on exactly when
    ``before < nth <= before + amount``.

    A count is the counters on the object *now*, not a lifetime tally: counters
    removed and put back cross N again, and so does a new object after a zone
    change (400.7), whose count starts from nought. An event that forgot to
    carry ``before`` fails the check -- wider is the dangerous direction.
    """
    before = event.data.get("before")
    amount = event.data.get("amount")
    if not isinstance(before, int) or not isinstance(amount, int):
        return False
    return before < nth <= before + amount


def _ordinal(
    state: GameState, spec: TriggerSpec, event: GameEvent, ability_source: GameObject
) -> int | None:
    """The event's ordinal as ``spec`` counts it.

    A draw's is on the event. So is a cast's, and that answers an unfiltered
    `spell_cast` trigger; a filtered one is sent to `_spell_ordinal`.
    """
    if spec.event == "put_into_graveyard":
        return _graveyard_ordinal(state, spec, event, ability_source)
    nth = event.data.get("nth")
    if spec.event != "spell_cast" or spec.filter is None or nth is None:
        return nth
    return _spell_ordinal(state, spec.filter, event.player, int(nth), ability_source)


def _graveyard_ordinal(
    state: GameState, spec: TriggerSpec, event: GameEvent, ability_source: GameObject
) -> int | None:
    """This arrival's group's place among this turn's groups the trigger names.

    "Whenever one or more land cards are put into your graveyard from anywhere
    **for the first time each turn**" (Crawling Sensation) is a run of
    simultaneous groups (603.2c), counted from the start of the turn: the first
    group holding a land card that reached *your* graveyard is the first time,
    and a later one never is -- even when the enchantment entered between them,
    which is the case a per-permanent `max_per_turn: 1` gets wrong.

    Counted off `TurnLedger.graveyard_arrivals`, which this event has already
    been folded into: the earlier groups are the distinct batches other than
    this one holding an arrival that answers the trigger's `controller` clause
    (the graveyard's owner), its `from_zones` and its `filter` -- the last on
    the card's printed face, since the card may have left the graveyard since,
    which is why the loader holds that filter to `ORDINAL_FILTER_KEYS`.
    """
    batch = event.data.get("batch")
    if batch is None:
        return None
    you = ability_source.controller
    earlier: set[int] = set()
    for arrival in state.turn_ledger.graveyard_arrivals:
        if arrival.batch == batch or arrival.batch in earlier:
            continue
        if spec.controller == "you" and arrival.owner != you:
            continue
        if spec.controller == "opponent" and arrival.owner == you:
            continue
        if spec.from_zones is not None and arrival.from_zone not in spec.from_zones:
            continue
        if spec.filter is not None and (
            arrival.card not in state.registry
            or not _matches_printed(state.registry.get(arrival.card), spec.filter)
        ):
            continue
        earlier.add(arrival.batch)
    return len(earlier) + 1


def _spell_ordinal(
    state: GameState,
    filt: Mapping[str, Any],
    pid: int | None,
    nth: int,
    ability_source: GameObject | None = None,
) -> int:
    """This spell's place among the caster's spells **matching** ``filt`` this turn.

    "Whenever an opponent casts their first **noncreature** spell each turn"
    (Esper Sentinel) is not "their first spell, if it is noncreature": a player
    who casts a creature and then an artifact is casting their first noncreature
    spell with the artifact, and a flat ordinal of 2 would miss it. So the
    trigger's own `filter` says which run is being counted -- the printed
    family is always "their Nth <kind> spell", and the kinds are open-ended
    (noncreature, instant or sorcery, multicolored), which is why the event does
    not carry a fixed set of per-kind ordinals instead.

    Counted off `TurnLedger.spells_cast_ids`, cut at this cast's flat ordinal so
    that a spell cast later -- in response, before this trigger is read -- is not
    in the run. The earlier spells are matched on their printed faces (see
    `ORDINAL_FILTER_KEYS`); this spell itself counts as one because the trigger's
    `filter` is checked against it anyway, and a spell that fails it never
    fires the ability whatever this returns.

    "The first spell you cast each turn **that mana from a Treasure was spent
    to cast**" (Rain of Riches) is a run counted by payment rather than by
    face, so a selector-valued `paid_by` is matched against what the ledger
    kept of each earlier cast's payment (`TurnLedger.spells_cast_mana`), with
    the same `_origin_matches` the trigger's own filter uses on this spell.
    The ledger counts casts made before the ability's source arrived, so a
    Treasure-paid spell cast first and the enchantment second leaves nothing to
    be the first for the rest of the turn -- which is what the printed run says,
    and what `max_per_turn: 1` would get wrong.
    """

    registry = state.registry
    ledger = state.turn_ledger
    ids = ledger.spells_cast_ids.get(pid, []) if pid is not None else []
    paid_by = filt.get("paid_by")
    paid = ledger.spells_cast_mana.get(pid, []) if pid is not None else []
    earlier = 0
    for index, cast_id in enumerate(ids[: nth - 1]):
        # `in` before `get`, as `values.py` does for the same list.
        if cast_id not in registry or not _matches_printed(registry.get(cast_id), filt):
            continue
        if isinstance(paid_by, Mapping):
            # Index for index with `ids`; a cast the ledger kept no payment for
            # was paid for with nothing, which no `paid_by` matches.
            traits = paid[index] if index < len(paid) else frozenset()
            if ability_source is None or not any(
                _origin_matches(o, paid_by, ability_source) for o in traits
            ):
                continue
        earlier += 1
    return earlier + 1


def _matching_damagers(
    state: GameState, obj: GameObject, spec: TriggerSpec, event: GameEvent
) -> list[int]:
    """The creatures on this combat-damage batch that ``spec.filter`` names.

    "Whenever one or more **Dragons** you control deal combat damage to a player
    or battle … You may return **one of those Dragons** to its owner's hand."
    Two questions about the same list, asked from two places -- `_matches` wants
    to know whether any of them matched, `event_bindings` wants exactly the ones
    that did -- so they are one function and cannot come apart.

    Narrowing the binding is the whole point rather than a nicety. `damagers`
    unfiltered is every creature that connected, so "one of those Dragons" would
    reach the Elf that got through beside them; and
    `{"zone": "battlefield", "subtypes": ["Dragon"], "controller": "you"}` --
    the near miss the gap record names -- is strictly larger still, because it
    includes the Dragons that stayed home.

    `matches_card_filter` reads the **printed** face, which is the right reading
    here for the reason it is right for `dies`: the creature may have left the
    battlefield between the damage and the ability resolving, and its printed
    face is what is left to ask. An unfiltered spec returns the whole list
    untouched, so this costs nothing on the events that do not ask.
    """
    damagers = event.data.get("damagers") or []
    if spec.filter is None:
        return [int(oid) for oid in damagers]
    # "Whenever one or more creatures you control **with trample** deal combat
    # damage" (Quartzwood Crasher) asks about the creatures as they deal the
    # damage, and they are all still on the battlefield then: the batch fires
    # inside the damage step, before state-based actions. So `keywords` reads
    # their current keywords, and a creature granted trample counts; the
    # printed face would leave it out. Every other key still reads the face.
    filt = dict(spec.filter)
    wanted = set(filt.pop("keywords", None) or ())
    return [
        int(oid)
        for oid in damagers
        if matches_card_filter(state, int(oid), filt, obj)
        and (not wanted or wanted <= set(_live_keywords(state, int(oid))))
    ]


def _live_keywords(state: GameState, oid: int) -> frozenset[str]:
    """A combat damager's keywords now, or its printed ones once it is gone."""
    obj = state.objects.get(oid)
    if obj is None:
        return frozenset()
    if obj.on_battlefield:
        return frozenset(chars(state, oid).keywords)
    return frozenset(state.card_of(obj).keywords)


def event_bindings(
    state: GameState, obj: GameObject, spec: TriggerSpec, event: GameEvent
) -> dict[str, Any]:
    """What the event carried, for a condition or a queued trigger to read.

    Shared by `_matches` and `_queue` so an intervening-if and the ability it
    gates cannot disagree about what "that creature" means. They used to: the
    condition was evaluated with no bindings at all, so evolve's comparison
    against the creature that entered read zero and the ability never fired --
    quietly, and only for the conditions that ask about the event rather than
    about the board.

    ``state`` is taken for the one binding that is not a straight copy off the
    payload: `damagers` on a filtered `creatures_deal_combat_damage` is narrowed
    to the creatures the filter names, and deciding that needs the board.
    """
    bindings: dict[str, Any] = {
        "self": obj.oid,
        "event_player": event.player,
        "event_type": event.type,
        "x": obj.cast_x,
    }
    subject = _subject_oid(spec.event, event)
    if subject is not None:
        bindings["subject"] = subject
    for key in EVENT_BINDING_KEYS:
        if key in event.data:
            bindings[key] = event.data[key]
    if spec.event == "creatures_deal_combat_damage" and spec.filter is not None:
        bindings["damagers"] = _matching_damagers(state, obj, spec, event)
    if spec.event == "creatures_deal_combat_damage" and spec.per_player:
        # "…create an X/X token, where X is **the amount of damage those
        # creatures dealt to that player**" -- Quartzwood Crasher. A
        # `per_player` copy carries one seat's hit, and `amount` is what the
        # creatures the filter kept dealt to that seat, summed.
        hits = event.data.get("hits") or []
        amounts = dict((int(o), int(n)) for o, n in hits[0].get("amounts", [])) if len(hits) == 1 else {}
        kept = _matching_damagers(state, obj, spec, event)
        bindings["amount"] = sum(int(amounts.get(oid, 0)) for oid in kept)
    return bindings


#: Event payload keys carried into a trigger's bindings.
EVENT_BINDING_KEYS = (
    "amount",
    # "…sacrifice **that permanent**" -- the host an attachment came off, on
    # `becomes_unattached`. Its own name, because the event's `oid` is not a
    # binding and `subject` is the attachment.
    "host",
    # "…if one or more **players being attacked** are poisoned" -- Norn's
    # Decree, on `you_attack`. The seats the declaration attacks directly, a
    # list a player spec reads as ``{"binding": "attacked_players"}``; the
    # event's `defenders` folds in a planeswalker's or battle's controller.
    "attacked_players",
    # Which zone the permanent came from -- Celes, Rune Knight: "if one or more
    # of them **entered from a graveyard**". `cause` names the *mechanism*
    # (`put_onto_battlefield`, `manifest`, `meld`) and the same mechanism
    # reaches the battlefield from any zone, so it cannot answer this. The
    # origin was on the separate ZONE_CHANGE event all along, which no trigger
    # maps to, so nothing could reach it.
    "from_zone",
    "damage",
    "life",
    "sid",
    # "…you may pay **that much life** again" -- Verrak, Warped Sengir, on
    # `ability_activated`: the life the activation's own cost took
    # (`costs.cost_life_paid`), read as ``{"binding": "life_paid"}``.
    "life_paid",
    "defender",
    "was_attacking",
    "counter",
    "blockers",
    # "…**those creatures** gain menace until end of turn." The set that caused
    # the trigger, and the one binding here that is a *list* of oids rather than
    # one: `resolve_pool` sends `{"binding": "attackers"}` through `_bound_oids`,
    # which has accepted a list since devour, so nothing downstream had to learn
    # a new shape -- the set was simply being dropped on the floor here.
    #
    # On `creatures_attack_player` it is the subset declared against *that*
    # defender; on `you_attack` it is the whole declaration, which is what
    # "whenever you attack" means. Both are written by `finish_attackers`.
    #
    # `{"zone": "battlefield", "attacking": true}` is the near miss and says
    # something strictly larger: `attacking` is a bare boolean with no notion of
    # whom, so on a split attack it also names the creatures attacking the
    # trigger's own controller.
    "attackers",
    # "…You may return **one of those Dragons** to its owner's hand" -- Zurgo
    # and Ojutai. The creatures that connected, on
    # `creatures_deal_combat_damage`, and the same list-of-oids shape
    # `attackers` is: `resolve_pool` has accepted a list since devour, so
    # nothing downstream had to learn anything. `_fire_damage_batch` has put it
    # on the event since the event existed, and it was being dropped here.
    #
    # On a **filtered** trigger this key is overwritten below with the subset
    # the filter names, because "those Dragons" is not "those creatures": the
    # Elf that got through beside them is on the payload and is not what the
    # card points at. See `_matching_damagers`.
    "damagers",
    # "Whenever you cast an instant or sorcery spell, **if it targets one or
    # more other permanents you control**, create a token that's a copy of one
    # of those permanents" -- Orvar, the All-Form. The object targets of the
    # spell that just went on the stack, written by `Game._cast`, and the second
    # list binding here.
    #
    # Both halves of that card are this one key. The intervening-if is
    # `{"exists": {"binding": "spell_targets", ...}}` and the effect points
    # `copy_permanent` at the same pool -- which matters, because a condition
    # without the binding would let the card copy an arbitrary permanent, a
    # different and much stronger card.
    #
    # `{"target": "t1"}` is the near miss and is the wrong scope by
    # construction: `selectors` resolves it through `ctx.target_oids`, which is
    # the *ability's own* declared targets, so it can never name what somebody
    # else's spell chose. `becomes_target` is the other, and is a per-permanent
    # trigger -- written on Orvar it would only ever see spells aimed at Orvar.
    "spell_targets",
    # "Whenever you cast a spell **with one or more targets**, draw **that
    # many** cards" -- Voracious Bibliophile. How many targets the spell was
    # cast with, every kind and every instance, written by `Game._cast` beside
    # `spell_targets`. Read with `{"binding": "spell_target_count"}`, both as
    # the trigger's `condition` (with `recheck: false`: "with one or more
    # targets" describes the cast, and this is a snapshot of it anyway) and as
    # the draw's amount, which is the count as cast even if the spell has been
    # countered in response.
    "spell_target_count",
    # Persist and undying: what was on the creature before it died, which
    # nothing can read off the object afterwards.
    "had_counters",
    # "…equal to its power", asked about a creature that has just died
    # (Goldvein Hydra). Read off the event for the same reason `had_counters`
    # is: the object in the graveyard answers with its printed line, having lost
    # its counters and every anthem that was applying to it. Read through the
    # `power_had` / `toughness_had` value keys.
    "had_power",
    "had_toughness",
    # "…draw a card for each Aura you controlled that was attached to it"
    # (Hateful Eidolon): the controllers of the Auras the departed permanent
    # wore, one seat per Aura, snapshotted by `zones._auras_had` before
    # `_detach_all`. Read through the `auras_had` value key.
    "had_auras",
    # "Whenever a creature you control without flying dies" (Luminous
    # Broodmoth): the keywords the departed permanent had as it left, derived.
    # Read through the `keywords_had` value key.
    "had_keywords",
    # "…that player" on a gift: the opponent who received it (702.174), on
    # `gives_gift`, so a card rewarding the recipient can aim at the seat the
    # gift went to. `event_player` is the giver.
    "gift_to",
    # The X paid for the spell or ability whose event this is, written over the
    # `x` `event_bindings` reads off the permanent. `cycle` carries the X in the
    # cycling cost: "When you cycle this card, create an X/X…" (Shark Typhoon),
    # and a card cycled from hand has no `cast_x` to read. `spell_cast` carries
    # the X the spell was cast with: "When you cast this spell, you gain half X
    # life" (Hydroid Krasis) fires while the spell is on the stack, before
    # `stack.resolve` writes `cast_x`, and "Whenever you cast your first spell
    # with {X}…, put X +1/+1 counters on Nev" means the cast spell's X, not
    # Nev's. A spell cast without paying its cost carries 0 (107.3b).
    "x",
)


def _defender_matches(
    state: GameState, clause: str, obj: GameObject, event: GameEvent
) -> bool:
    """Whether the player being attacked is the one the trigger asks about.

    ``defender`` is already on the ``attacks`` event -- combat records which
    player each attacker was declared against -- so this is a filter rather than
    new bookkeeping.  It exists because ``controller`` cannot answer the
    question: "whenever a creature attacks you" is about the *defending* player,
    and a two-player game hides the difference that a pod makes obvious.

    ``creatures_attack_player`` carries the same key for the same reason, one
    declaration coarser.  The absent-defender guard below is why that event had
    to exist at all: on a bare ``ATTACKERS_DECLARED`` there is nothing to
    compare, so a ``defending`` clause matches nothing, forever and silently.

    ``most_life`` is dethrone's "attacks **the player** with the most life or
    tied for most life" (702.105a). Two things are asked, both as the event
    happens and neither again on resolution, because dethrone has no "if":
    the creature attacked a *player* -- an attack on a planeswalker or a battle
    names its controller as ``defender`` but carries ``attacked_permanent``,
    and attacked the permanent (506.2) -- and that player's life is at least
    every other living player's (`GameState.has_most_life`).

    ``monarch`` is "attacks **the monarch**" (The Spear of Bashenga): the same
    player-not-permanent test, then that player holds the crown
    (`GameState.monarch`, 721) as the creature attacks. Part of the event for
    the reason ``most_life`` is -- the sentence has no "if" -- so the crown
    changing hands before the ability resolves does not undo the trigger.
    """
    defender = event.data.get("defender")
    if defender is None:
        return False
    if clause == "enchanted_player":
        # The seat this Aura is attached to -- Archnemesis's "whenever you
        # attack enchanted player" -- read as the event happens. On an attack
        # event it is the **player** that must be attacked (506.2): an
        # `attacks` aimed at their planeswalker or battle is not it, and
        # `creatures_attack_player`, which folds a seat and its permanents
        # together, needs one of its creatures attacking the seat itself. On a
        # damage event the seat that was dealt the damage is the whole question.
        if obj.attached_to_player is None or int(defender) != obj.attached_to_player:
            return False
        if event.type == EventType.ATTACKS:
            return event.data.get("attacked_permanent") is None
        if event.type == EventType.CREATURES_ATTACKED_PLAYER:
            combat = state.combat
            return combat is not None and any(
                int(oid) not in combat.attacking_permanent
                for oid in event.data.get("attackers") or ()
            )
        return True
    if clause == "enchanted_player_or_planeswalker":
        # Tenuous Truce's "when you attack enchanted opponent **or a
        # planeswalker they control**": the same seat, but the walker counts
        # as well as the player. A battle that player controls does not -- the
        # sentence names planeswalkers, and `defender` folds battles in too.
        if obj.attached_to_player is None or int(defender) != obj.attached_to_player:
            return False
        if event.type == EventType.ATTACKS:
            return _player_or_planeswalker(state, event.data.get("attacked_permanent"))
        combat = state.combat
        return combat is not None and any(
            _player_or_planeswalker(state, combat.attacking_permanent.get(int(oid)))
            for oid in event.data.get("attackers") or ()
        )
    if clause in ("most_life", "monarch"):
        if event.data.get("attacked_permanent") is not None:
            return False
        if clause == "monarch":
            return state.monarch is not None and state.monarch == int(defender)
        return state.has_most_life(int(defender))
    if clause == "you":
        return int(defender) == obj.controller
    if clause == "opponent":
        return int(defender) != obj.controller
    return True


def _player_or_planeswalker(state: GameState, permanent: Any) -> bool:
    """Whether an attack aimed at ``permanent`` -- ``None`` for the player
    themself -- is at the player or at a planeswalker, rather than a battle."""
    if permanent is None:
        return True
    obj = state.objects.get(int(permanent))
    return obj is not None and "Planeswalker" in chars(state, obj.oid).types


#: The triggers whose `filter` may carry ``attached_to``: a trigger filter on
#: the **host** the subject became attached to, for "an Aura you control
#: becomes attached to **a creature you control**". The subject is the
#: attachment; the host is the second object, and the event names it.
HOST_FILTER_TRIGGERS = frozenset({"becomes_attached"})


def _host_matches(
    state: GameState, obj: GameObject, host_filter: Mapping[str, Any], event: GameEvent
) -> bool:
    """Does the permanent this ATTACHED event names as host match ``host_filter``?

    Read off the event's ``oid`` rather than the attachment's `attached_to`, so
    a held event collected after the attachment moved again still asks about
    the host it named. An attachment put onto a **player** (``player_attached``,
    no ``oid``) has no permanent host and matches no host filter, which is the
    printed "attached to a creature". ``self_only`` in the host filter is the
    ability's own permanent: "becomes attached to **this creature**".
    """
    host = event.data.get("oid")
    if host is None:
        return False
    return matches_card_filter(state, int(host), host_filter, obj)


def validate_host_filter(event: str, filt: Mapping[str, Any] | None, where: str) -> None:
    """``attached_to`` in a trigger filter: on `HOST_FILTER_TRIGGERS` only.

    Anywhere else `matches_card_filter` never reads it, so the filter would
    load and fire for any host. Where it is read, the host filter is a trigger
    filter of its own and is held to the same list -- which refuses an
    ``attached_to`` nested inside it, as `validate_trigger_filter` refuses the
    key inside an ``any_of`` branch.
    """
    if not filt or "attached_to" not in filt:
        return
    if event not in HOST_FILTER_TRIGGERS:
        raise DslError(
            f"{where}: ['attached_to'] would load and be ignored -- a trigger "
            f"filter reads it only on {sorted(HOST_FILTER_TRIGGERS)}, not on {event!r}"
        )
    validate_trigger_filter(filt["attached_to"], f"{where}.attached_to")


def _subject_oid(dsl_event: str, event: GameEvent) -> int | None:
    if dsl_event not in OBJECT_SUBJECT_TRIGGERS:
        return None
    if dsl_event in ("deals_damage", "becomes_attached", "becomes_unattached"):
        # The dealer, on either half: on the permanent half `oid` is the victim.
        # And the attachment, never the host that is an ATTACHED event's `oid`.
        return event.source
    for key in ("oid", "spell_oid", "attacker", "blocker", "land_oid"):
        value = event.data.get(key)
        if value is not None:
            return int(value)
    return event.source


def _actor(
    state: GameState, dsl_event: str, event: GameEvent, subject_oid: int | None
) -> int | None:
    """The player the ``controller`` clause is compared against."""
    # `discard` is listed here even though it also has an object subject. The
    # clause asks *who discarded*, and the discarded card is in a graveyard by
    # now -- reading the actor off the object would be reading a controller that
    # `reset_permanent_state` has already been through. `discard_cards` puts the
    # discarding player on the event, so take it from there.
    # `becomes_target` is listed here for the same reason `discard` is, and it
    # matters more: the clause asks *whose spell it is*. Heroic is "whenever you
    # cast a spell that targets this creature" and ward is "whenever an opponent
    # casts one", so reading the actor off the subject -- the creature being
    # targeted, whose controller is nearly always the trigger's own controller
    # -- would make heroic fire on everything and ward on nothing.
    # `becomes_monarch` is listed rather than left to the fallthrough, because
    # what it means is load-bearing: the actor is the player who *became* the
    # monarch, so `controller: "opponent"` reads "an opponent becomes the
    # monarch" -- which is the whole of Palace Jailer's duration and would be a
    # strictly better card if it read the crown's previous holder instead.
    # `ability_activated` is here for the same reason `becomes_target` is, and
    # the difference is the whole of "whenever an **opponent** activates": the
    # clause asks who activated the ability, not who controls the permanent it
    # was printed on. Reading it off the subject would let an opponent equip
    # your creature -- their ability, your permanent -- without triggering, and
    # would fire on your own Signet the moment you tapped it under an
    # opponent's Harsh Mentor.
    # `damage_prevented` is listed rather than left to the fallthrough for the
    # reason `becomes_monarch` is: what the clause means is load-bearing. The
    # actor is the player whose damage was prevented, so `controller: "you"`
    # reads "damage that would be dealt to **you**" -- and the fallthrough would
    # reach the same answer today only because the player half of the event
    # carries no `oid`. Saying it here means the answer does not depend on that.
    # `creatures_attack_player` is listed for the reason `damage_prevented` is:
    # the fallthrough would reach the same answer today only because the event
    # carries no `oid`, and the clause is load-bearing. The actor is the
    # **attacking** player -- so `controller: "you"` is "whenever you attack
    # somebody", and `controller: "any"` is Frontier Warmonger's "whenever one
    # or more creatures attack", whoever is swinging them. Who is being attacked
    # is the separate `defending` clause, and never this one.
    # `creatures_deal_combat_damage` is listed for the reason
    # `creatures_attack_player` is, and it is the whole of "creatures **you
    # control**": the actor is the player whose creatures connected, which
    # `_fire_damage_batch` puts on the event because it is the key the batch was
    # grouped by. Whom they hit is `damaged`, and never this.
    # `spell_copied` is listed for the reason `spell_cast` is, and the answer
    # differs from the fallthrough: the subject is the *original* spell, so
    # reading its controller would make "whenever **you** copy" fire on an
    # opponent copying your spell, and stay silent when you copy theirs.
    # `put_copy_on_stack` puts the copy's controller on the event, which is who
    # did the copying -- 706.10 gives the copy to whoever created it.
    # `searches_library` is listed for the reason `becomes_monarch` is: the
    # actor is the player who **searched**, so `controller: "opponent"` reads
    # "an opponent searches their library". The fallthrough reaches the same
    # answer only because the subject is not an object; the event's `source` is
    # the tutor or fetchland that asked, and on Path to Exile that is *my* spell
    # making *them* search, so a subject read off it would be the wrong seat.
    # `gives_gift` is listed for the same reason: the actor is the **giver**,
    # who controls the gift spell or ability, never the opponent receiving it.
    # `wins_coin_flip` is listed for the same reason: the actor is the player
    # who **flipped**, and the event's `source` is the card whose effect made
    # the flip -- on a flip one player's card makes another player take, a
    # subject read off it would be the wrong seat.
    # `investigates` is listed for `searches_library`'s reason: the actor is
    # the player who **investigated**, and on Fateful Absence that is the
    # destroyed creature's controller, not the controller of the spell.
    # `surveils` is listed for the same reason: the actor is the player who
    # **surveilled**, which "target player surveils" makes someone other than
    # the controller of the spell.
    # `wins_clash` is listed for `wins_coin_flip`'s reason: the actor is the
    # clashing player the event is about, and its `source` is whichever card
    # made the clash -- the opponent's half of my clash names my card.
    # `put_into_graveyard` is listed for `discard`'s reason: the clause asks
    # whose **graveyard**, which is the owner's (400.3) and is on the event,
    # while the subject's controller is whatever `reset_permanent_state` left.
    if dsl_event in ("land_played", "spell_cast", "spell_copied", "upkeep", "draw_step", "end_step", "you_gain_life", "draw", "discard", "begin_combat", "becomes_target", "becomes_monarch", "ability_activated", "damage_prevented", "creatures_attack_player", "creatures_deal_combat_damage", "searches_library", "wins_coin_flip", "gives_gift", "put_into_graveyard", "investigates", "surveils", "wins_clash", "reveals_first_draw"):
        return event.player
    # `deals_damage_to_player` is here beside the combat-only trigger it
    # generalises, and for the same reason: `event.player` on a damage event is
    # the seat that was **hit**, so the fallthrough below would compare a
    # `controller` clause against the victim and make "a creature you control
    # deals damage" mean "…deals damage to you". `damage_player` puts the
    # dealing permanent's controller on the event, which is the answer, and the
    # separate `defending` clause is what asks who was hit.
    if dsl_event in (
        "deals_combat_damage_to_player",
        "deals_damage_to_player",
        # The planeswalker half carries the same two keys for the same reason:
        # its `player` is the walker's controller -- the seat that was hit --
        # so a `controller` clause compared against it would read "…deals
        # damage to you" instead of "you deal damage".
        "deals_combat_damage_to_planeswalker",
    ):
        controller = event.data.get("controller")
        return int(controller) if controller is not None else None
    if subject_oid is not None:
        obj = state.objects.get(subject_oid)
        if obj is not None:
            return obj.controller
        return event.player
    return event.player


#: Every key `matches_card_filter` reads -- and so every key a trigger `filter`
#: (or a `double_triggers` `cause_filter`) may carry. The loader refuses the
#: rest of `SELECTOR_KEYS` there.
#:
#: Not `SELECTOR_KEYS` itself, which is what the trigger filter used to be
#: validated against: that list describes the *effect-side* selector, and a
#: key `selectors.matches` honours and this function never reads loaded clean
#: and was silently dropped -- a filter strictly wider than the printed line,
#: with no gate able to see it. `zone`, `tapped`, `not_supertypes` and `owner`
#: were each found that way, one card at a time; this closes the class. A key
#: belongs here only once the function below answers it, and
#: `tests/unit/triggers/test_trigger_filter_owner.py` holds the two in step.
TRIGGER_FILTER_KEYS = frozenset(
    {
        "exclude_self",
        "self_only",
        "attached",
        "haunted_by",
        "encoded_by",
        "damaged_by",
        "controller",
        "owner",
        "zone",
        "types",
        "any_types",
        "not_types",
        "subtypes",
        "supertypes",
        "not_supertypes",
        "paid_by",
        "created_with",
        "shares_a_type_with_commander",
        "shares_a_creature_type_with",
        "colors",
        "min_colors",
        "colorless",
        "keywords",
        "is_token",
        "is_commander",
        "tapped",
        "has_counters",
        "goaded",
        "face_down",
        "enchanted_by",
        "modified",
        "entered_this_turn",
        "attacking_player",
        "or_planeswalkers",
        "mana_value",
        "mana_cost",
        "power",
        "toughness",
        "base_power",
        "base_toughness",
        "any_of",
    }
)

#: The comparisons `_compare` reads. ``base_power``/``base_toughness`` are held
#: to them at load time: any other ``op`` would fall through to equality.
TRIGGER_COMPARISON_OPS = frozenset({">=", "<=", ">", "<", "=", "=="})

#: The words `controller` and `owner` take in a trigger filter. The effect-side
#: selector also accepts a player spec and "enchanted_player", and this function
#: reads neither, so either would load and match every player's object.
TRIGGER_FILTER_PLAYER_WORDS = frozenset({"you", "opponent", "any"})


def validate_trigger_filter(filt: Mapping[str, Any] | None, where: str) -> None:
    """Refuse what `validate_selector` passes and `matches_card_filter` ignores.

    Run *after* `validate_selector`, which has already refused unknown words and
    malformed values; this narrows the effect-side language to the part a
    trigger filter actually answers.
    """
    if not filt:
        return
    unread = set(filt) - TRIGGER_FILTER_KEYS
    if unread:
        raise DslError(
            f"{where}: {sorted(unread)} would load and be ignored -- a trigger "
            f"filter answers only {sorted(TRIGGER_FILTER_KEYS)}"
        )
    for key in ("base_power", "base_toughness"):
        if key in filt:
            _validate_base_pt_clause(filt[key], f"{where}.{key}")
    for key in ("controller", "owner"):
        word = filt.get(key)
        if word is not None and not (
            isinstance(word, str) and word in TRIGGER_FILTER_PLAYER_WORDS
        ):
            raise DslError(
                f"{where}: {key} {word!r} is not answered by a trigger filter "
                f"(use one of {sorted(TRIGGER_FILTER_PLAYER_WORDS)})"
            )
    # "Modified" names no counter, Equipment or Aura, so the key is `true`
    # alone, as in a static's filter; `false` would read as no clause at all.
    if "modified" in filt and filt["modified"] is not True:
        raise DslError(
            f"{where}.modified: true only -- a counter, an Equipment, or an Aura "
            f"its controller controls on the permanent"
        )
    # "…a noncreature **or** Dragon spell" -- Firespitter Whelp. Each branch is
    # a trigger filter of its own, matched by `matches_card_filter` against the
    # same subject, so it is held to the same list the outer filter is: a key a
    # branch carried and the matcher never read would make that branch match
    # everything, and the whole disjunction with it.
    branches = filt.get("any_of")
    if branches is not None:
        if not isinstance(branches, (list, tuple)) or len(branches) < 2:
            raise DslError(f"{where}: any_of takes a list of at least two filters")
        for i, branch in enumerate(branches):
            here = f"{where}.any_of[{i}]"
            if not isinstance(branch, Mapping) or not branch:
                raise DslError(f"{here}: each branch is a non-empty filter object")
            shares = branch.get("shares_a_creature_type_with")
            if shares is not None and shares != "self":
                # The loader checks this word on the outer filter; a branch is
                # matched by the same function and binds nothing either.
                raise DslError(
                    f"{here}: shares_a_creature_type_with must be 'self', got {shares!r}"
                )
            validate_trigger_filter(branch, here)


def _validate_base_pt_clause(spec: Any, where: str) -> None:
    """A ``base_power``/``base_toughness`` trigger clause: a literal comparison.

    A bare integer (equality), ``{"op": "<=", "value": 1}`` or
    ``{"parity": "even"}``. Nothing is bound when a trigger filter is asked, so
    the compared-against value is a plain integer; an expression would load and
    be read as 0 by `_compare`, and an ``op`` it does not read would fall
    through to equality -- a filter wider or narrower than the printed line.
    """
    if isinstance(spec, bool) or not isinstance(spec, (int, Mapping)):
        raise DslError(
            f"{where}: a comparison -- {{'op': '>=', 'value': 1}} -- or a bare "
            f"integer, got {spec!r}"
        )
    if not isinstance(spec, Mapping) or "parity" in spec:
        # The parity form is checked by `validate_parity_clauses`, which
        # `validate_selector` has already run.
        return
    unknown = set(spec) - {"op", "value"}
    if unknown:
        raise DslError(
            f"{where}: unknown comparison keys {sorted(unknown)} (a comparison "
            f"is 'op' and 'value')"
        )
    op = spec.get("op", ">=")
    if op not in TRIGGER_COMPARISON_OPS:
        raise DslError(
            f"{where}.op: {op!r} is not read by a trigger filter "
            f"(use one of {sorted(TRIGGER_COMPARISON_OPS)})"
        )
    value = spec.get("value")
    if isinstance(value, bool) or not isinstance(value, int):
        raise DslError(
            f"{where}.value: a trigger filter compares against a plain integer, "
            f"got {value!r}"
        )


def validate_face_down_trigger(event: str, filt: Mapping[str, Any] | None, where: str) -> None:
    """Refuse ``face_down`` in the filter of a trigger on a departure.

    "Whenever a face-down creature dies" is asked of a permanent that has
    already left, and `reset_permanent_state` cleared `face_down` on its way
    out (it is revealed as it leaves, 708.9). Read live, ``true`` would never
    fire and ``false`` would fire for every creature, so the key is refused on
    the `LOOK_BACK_EVENTS` rather than answered wrongly. Arrivals and every
    event about a permanent still in play read it as it stands.
    """
    if TRIGGER_EVENTS.get(event) not in LOOK_BACK_EVENTS or not filt:
        return
    branches = [filt, *(b for b in filt.get("any_of") or () if isinstance(b, Mapping))]
    if any("face_down" in branch for branch in branches):
        raise DslError(
            f"{where}: 'face_down' cannot be read on {event!r} -- the permanent "
            f"has left the battlefield, revealed (708.9), before the filter is asked"
        )


def matches_card_filter(
    state: GameState,
    oid: int,
    filt: Mapping[str, Any],
    ability_source: GameObject,
    had_auras: Any = None,
    *,
    was_modified: bool | None = None,
    had_subtypes: frozenset[str] | None = None,
) -> bool:
    """Match a trigger filter against an object's *printed* card characteristics.

    Trigger subjects are frequently gone by the time we look (a creature that
    died, a spell that resolved), so this deliberately reads the card face plus
    the object's last-known controller rather than derived characteristics.

    ``had_auras`` is the departure event's snapshot of the Auras the subject
    wore as it left (`departed_auras`), and ``None`` on every other event:
    given, `enchanted_by` is answered from it rather than from the board.
    ``was_modified`` is the same event's 700.9 snapshot (`departed_modified`),
    which `modified` reads in place of the board for the same reason.
    ``had_subtypes`` is its subtypes as it left (`departed_subtypes`), read in
    place of the face's, so a type an effect gave the permanent still counts.
    """
    obj = state.objects.get(oid)
    if obj is None:
        return False
    card = state.card_of(obj)
    # 708.2: a face-down permanent is the 2/2 shell, whatever card is under it,
    # to every key below that reads the face -- "a face-down **creature**
    # enters" matches a manifested land, and "whenever a land enters" does not.
    # `card_of` answers with the hidden card because turning it up needs it.
    face_down = obj.face_down and obj.on_battlefield
    if face_down:
        card = face_down_face(card)
    else:
        # A spell on the stack or a card in another zone, with what an
        # `off_battlefield` `add_subtype` grants it: "whenever you cast a
        # Squirrel spell" sees a creature spell Maskwood Nexus made every
        # creature type. A permanent's own face is unchanged but for its CDAs,
        # which the face is in every zone (604.3): "whenever another Elf
        # enters" sees a changeling enter, as "an Elf spell" sees it cast.
        card = off_battlefield_face(state, obj)
        if cda := card.cda_subtypes - card.subtypes:
            card = replace(card, subtypes=card.subtypes | cda)
    if had_subtypes is not None:
        card = replace(card, subtypes=had_subtypes)

    # "…a creature spell of the chosen type." The same substitution the static
    # filters do, because Vanquisher's Banner asks the question from both.
    filt = resolve_chosen_subtypes(filt, ability_source)

    # "Whenever you cast a noncreature **or** Dragon spell" -- Firespitter
    # Whelp. Every other key here is ANDed, so the two printed halves written
    # as one filter collapse to "noncreature Dragon spell"; and two triggers,
    # one per half, would fire twice for a Kindred Dragon instant, which the
    # printed sentence does not. A branch is the same filter asked about the
    # same subject, as `characteristics._matches_printed` and
    # `selectors.matches` recurse for their own `any_of`, and the keys beside
    # it still apply to every branch.
    branches = filt.get("any_of")
    if branches is not None and not any(
        matches_card_filter(
            state,
            oid,
            branch,
            ability_source,
            had_auras,
            was_modified=was_modified,
            had_subtypes=had_subtypes,
        )
        for branch in branches
    ):
        return False

    if filt.get("exclude_self") and oid == ability_source.oid:
        return False
    if filt.get("self_only") and oid != ability_source.oid:
        return False

    # "Whenever a creature dealt damage by this creature this turn dies…"
    # Sengir Vampire. A relationship rather than a characteristic, so it is
    # answered from the per-turn ledger on the state rather than from the card
    # face -- and it has to be, because the subject has already died and
    # anything stored on it is gone.
    # "When the creature this card haunts dies…" -- the mirror of the clause
    # below, and answered off the *ability source* rather than off the subject:
    # the haunted creature has just died and carries no record of who was
    # haunting it, while the haunting card is sitting in exile with the link.
    # "Whenever **equipped creature** dies…" -- Skullclamp. The same shape as
    # `haunted_by` below: answered off the *ability source's* link rather than
    # off the subject, because an Equipment knows what it is attached to and a
    # dying creature does not know what was attached to it.
    #
    # `last_attached_to` is why this works at all. `zones.move_object` calls
    # `_detach_all` before it fires LEAVES_BATTLEFIELD and DIES, so at match
    # time the Equipment is attached to nothing and a plain `attached_to == oid`
    # test could never be true for a dies trigger -- the exact failure this
    # capability's gap record predicted.
    if filt.get("attached") and oid not in (
        ability_source.attached_to,
        ability_source.last_attached_to,
    ):
        return False

    haunted_by = filt.get("haunted_by")
    if haunted_by is not None and (
        haunted_by != "self" or ability_source.haunting != oid
    ):
        return False

    # "Whenever the creature this card is encoded on deals combat damage…" --
    # cipher, and the same shape as `haunted_by` one line up: answered off the
    # ability source, which is the card sitting in exile with the link.
    encoded_by = filt.get("encoded_by")
    if encoded_by is not None and (
        encoded_by != "self" or ability_source.encoded_on != oid
    ):
        return False

    damaged_by = filt.get("damaged_by")
    if damaged_by is not None:
        who = ability_source.oid if damaged_by == "self" else damaged_by
        if who not in state.damage_ledger.get(oid, ()):
            return False

    controller = filt.get("controller")
    if controller == "you" and obj.controller != ability_source.controller:
        return False
    if controller == "opponent" and obj.controller == ability_source.controller:
        return False
    # "Whenever **your commander** enters or attacks" -- Tome of Legends. 903.3
    # makes "your commander" the commander you *own*, wherever it is and
    # whoever controls it, so this is `GameObject.owner` and not `controller`:
    # with `gain_control` implemented the two are different sets, and the
    # control reading would miss your own commander attacking for the opponent
    # who stole it and fire on theirs while you hold it. Owner never changes
    # (`change_control` leaves it alone), so a subject that has left the
    # battlefield answers it as well as a live one.
    #
    # `selectors.matches` and the static filter have read the word since
    # Majestic Genesis and Visions of Glory; here it **loaded and was ignored**,
    # so `{is_commander, owner: "you"}` fired on every commander at the table.
    owner = filt.get("owner")
    if owner == "you" and obj.owner != ability_source.controller:
        return False
    if owner == "opponent" and obj.owner == ability_source.controller:
        return False

    # "…an ability of an artifact, creature, or land **on the battlefield**."
    # `zone` has always been a legal `SELECTOR_KEYS` entry, so a trigger filter
    # carrying it loaded and then did nothing -- the silently-wider filter the
    # `not_supertypes` note below is about, and the direction that matters here:
    # without it Harsh Mentor fires when an opponent *cycles* a creature card,
    # which is an activated ability of a creature card in a hand.
    zone = filt.get("zone")
    if zone is not None and obj.zone is not ZONE_NAMES.get(zone):
        return False

    types = filt.get("types")
    if types and not set(types).issubset(card.types):
        return False
    # The any-of form. `types` is a conjunction -- ["Artifact", "Creature"]
    # means a permanent that is both -- so "an artifact, creature, or land"
    # cannot be said with it, and saying it with `types` matches nothing at all.
    # `selectors.matches` has had this key since Acidic Slime; the trigger side
    # validated it and ignored it.
    any_types = filt.get("any_types")
    if any_types and not (set(any_types) & card.types):
        return False
    not_types = filt.get("not_types")
    if not_types and set(not_types) & card.types:
        return False
    subtypes = filt.get("subtypes")
    if subtypes and not (set(subtypes) & card.subtypes):
        return False
    supertypes = filt.get("supertypes")
    if supertypes and not set(supertypes).issubset(card.supertypes):
        return False
    # "…nonbasic land". Honoured here as well as in `selectors.matches` because a
    # trigger filter is validated against the same `SELECTOR_KEYS`, so a key that
    # loaded and then did nothing would be exactly the silently-wider filter this
    # key exists to prevent -- and wider is the dangerous direction for a
    # negation, where a typo or an unread key forbids nothing at all.
    not_supertypes = filt.get("not_supertypes")
    if not_supertypes and set(not_supertypes) & card.supertypes:
        return False
    # "…a creature spell that shares a creature type with your commander."
    # Path of Ancestry. Answered here as well as in `selectors.matches` because
    # this is the half a *trigger* filter reaches, and the printed subtypes are
    # the right side of the comparison for a spell on the stack.
    # "When **that mana** is spent to cast a spell…" -- Path of Ancestry, Opal
    # Palace. Answered off the *subject*, which is the spell: `pay_mana` wrote
    # onto it which permanents' mana abilities made the mana that paid for it,
    # at the one instant that was knowable. A `mana_spent` event of its own
    # would fire during cost payment, before the spell is on the stack and
    # before its filter has anything to match against.
    # "…**if mana from a Treasure was spent to cast it**" -- Smaug, Wicked Worm.
    # The same key widened from one oid to a class of permanents, because that
    # is the other printed spelling and an oid cannot say it: no card can write
    # another object's oid, and "self" would ask about mana Smaug made, which is
    # none. Matched against `mana_spent_traits` -- what the sources *were* --
    # and not against `mana_sources_spent`, because the Treasure is sacrificed
    # to make its mana and its oid is dangling by the time this runs. See
    # `mana.ManaOrigin`.
    paid_by = filt.get("paid_by")
    if paid_by is not None:
        if isinstance(paid_by, Mapping):
            if not any(
                _origin_matches(origin, paid_by, ability_source)
                for origin in obj.mana_spent_traits
            ):
                return False
        else:
            wanted = ability_source.oid if paid_by == "self" else paid_by
            if wanted not in obj.mana_sources_spent:
                return False
    # "Whenever a token created with this creature…" -- honoured here as well
    # as in `selectors.matches` for `not_supertypes`' reason: a trigger filter
    # is validated against the same keys, and one that loaded and did nothing
    # would fire on every token at the table.
    if filt.get("created_with") is not None and obj.oid not in ability_source.created_tokens:
        return False

    who = filt.get("shares_a_type_with_commander")
    if who is not None:
        seats = (
            [ability_source.controller]
            if who in ("you", "controller")
            else [p.pid for p in state.players if p.pid != ability_source.controller]
        )
        theirs: set[str] = set()
        for seat in seats:
            theirs |= commander_subtypes(state, seat)
        if not (card.subtypes & theirs):
            return False
    # "Whenever you cast a spell that shares a creature type with **this
    # creature**…" -- Folk Hero's grant. Compared against the object that *has*
    # the ability, which for a granted trigger is the recipient (the commander
    # creature), never the granter -- `abilities_of` hands the copy over sourced
    # on the recipient. Not `shares_a_type_with_commander`, which unions every
    # commander's subtypes: a partner's types and a Background's "Background"
    # would both answer a question the card does not ask.
    #
    # Creature types on both sides (205.3m) and derived on both sides, so a
    # changeling spell shares with anything and a noncreature, non-Kindred
    # spell shares with nothing.
    if filt.get("shares_a_creature_type_with") is not None and not (
        creature_types_of(state, oid) & creature_types_of(state, ability_source.oid)
    ):
        return False
    colors = filt.get("colors")
    if colors and not (set(colors) & card.colors):
        return False
    # "…a **multicolored** instant or sorcery spell" (202.2b: a card with two
    # or more colors). `colors` is a membership test and says something else
    # entirely -- `["U", "R"]` matches a mono-blue spell -- so this is its own
    # clause rather than a spelling of that one.
    if (least := filt.get("min_colors")) is not None and len(card.colors) < int(least):
        return False
    # "Whenever you cast a **colorless** spell" (Forsaken Monument): zero
    # colours, 105.2c, off the printed face like `colors` above.
    if filt.get("colorless") and card.colors:
        return False
    keywords = filt.get("keywords")
    if keywords and not set(keywords).issubset(card.keywords):
        return False
    if "is_token" in filt and bool(obj.is_token) != bool(filt["is_token"]):
        return False
    if "is_commander" in filt and bool(obj.is_commander) != bool(filt["is_commander"]):
        return False
    # "Whenever an artifact or creature an opponent controls enters **untapped**"
    # -- Charismatic Conqueror. The one clause here that reads object *state*
    # rather than a printed characteristic, and it is sound for the reason the
    # rest of this function is not: a trigger filter is evaluated once, when the
    # ability is collected, and `zones.enter_battlefield` sets `tapped` before it
    # fires ENTERS_BATTLEFIELD -- so at match time this is the permanent's
    # arrival state, which is exactly what the printed line asks about.
    #
    # It has to be here rather than in a trigger `condition`, which would be a
    # different card: 603.4 re-checks a condition on resolution, so an opponent
    # tapping the fresh artifact in response would make the ability do nothing --
    # the exact opposite of the printed ruling, which gives you the token
    # precisely when they cannot tap it.
    #
    # Until this existed the key **loaded and was silently dropped**:
    # `validate_selector` accepts `tapped` because it is in `SELECTOR_KEYS`, and
    # nothing here read it -- so the clause vanished and the card triggered on
    # permanents entering tapped as well, strictly wider than printed. Wider is
    # the dangerous direction, and no gate could see it.
    #
    # Only meaningful on an arrival; a `dies` filter writing it reads a
    # permanent whose state `reset_permanent_state` has already cleared.
    if "tapped" in filt and bool(obj.tapped) != bool(filt["tapped"]):
        return False
    if "has_counters" in filt and not has_counters_matches(obj, filt["has_counters"]):
        return False
    # "Whenever one or more **goaded** creatures deal combat damage to one of
    # your opponents" -- Puppet Master, String Puller. Live object state, sound
    # for `tapped`'s reason: the filter is asked once, as the event fires, and
    # on `creatures_deal_combat_damage` that is the moment the damage is dealt
    # (510.2), before any state-based action can move the creature. Goaded by
    # anyone (701.38): the printed word names no goader. The creatures are
    # usually an opponent's, which is why the trigger beside this filter says
    # `controller: "any"` -- the schema's default `"you"` would refuse them.
    # `goaders` reads the goad op's mark and the `goaded` static alike.
    if "goaded" in filt and bool(goaders(state, oid)) != bool(filt["goaded"]):
        return False
    # "Whenever a **face-down** creature you control enters" (They Came from
    # the Pipes, Trail of Mystery). Live object state, sound for `tapped`'s
    # reason: `zones._enter_battlefield` marks a morph or a manifest face down
    # before it fires ENTERS_BATTLEFIELD, so the arrival is heard as what it
    # is. Never on a departure, where the flag is already cleared: the loader
    # refuses the key on those events (`validate_face_down_trigger`).
    if "face_down" in filt and face_down != bool(filt["face_down"]):
        return False
    # "…creatures **enchanted by an Aura you control**" -- live board state,
    # sound for `goaded`'s reason: asked once, as the event fires, about a
    # creature that is still on the battlefield. "You" is the ability's
    # controller. "Whenever **an enchanted creature** dies" (Hateful Eidolon)
    # asks it of a creature that has already shed its Auras
    # (`zones._detach_all`), so a departure is answered from the Auras it wore
    # as it left (603.10a), which the event carries.
    if "enchanted_by" in filt:
        spec = filt["enchanted_by"]
        who = ability_source.controller
        if had_auras is not None:
            if not enchanted_by_answer(had_auras, spec, who):
                return False
        elif not enchanted_by(state, oid, spec, who):
            return False
    # "Whenever one or more **modified** creatures you control attack" (Akki
    # Battle Squad), "…or another modified creature you control dies" (One with
    # the Kami). 700.9: a counter, an Equipment, or an Aura its *own*
    # controller controls -- the definition asks the permanent's controller,
    # not the ability's. Live, for `enchanted_by`'s reason, through
    # `is_modified_printed`, the reader a static's filter uses; a departure is
    # answered from the snapshot `zones.move_object` took as it left, since by
    # now its counters and attachments are gone.
    if "modified" in filt:
        if was_modified is not None:
            if not was_modified:
                return False
        elif not (obj.on_battlefield and is_modified_printed(state, obj, obj.controller)):
            return False
    # "…that entered this turn". Honoured here because a `cause_filter` is
    # validated against `STATIC_FILTER_KEYS`, so leaving it unread would be the
    # silently-wider filter the two clauses above exist to prevent. It reads the
    # turn ledger rather than the object, which is what makes it answerable at
    # all in this function: trigger subjects are frequently gone by the time we
    # look, and an arrival snapshot outlives the permanent that made it.
    if "entered_this_turn" in filt and bool(
        state.turn_ledger.entered_this_turn(oid)
    ) != bool(filt["entered_this_turn"]):
        return False
    # Honoured here for the reason `tapped` above is: a trigger filter is
    # validated against the same `SELECTOR_KEYS`, and a key that loaded and was
    # then ignored would be silently wider -- a creature attacking your
    # planeswalker would count as one attacking you.
    who = filt.get("attacking_player")
    if who is not None and not attacking_player_matches(
        state.combat,
        oid,
        str(who),
        ability_source.controller,
        state,
        or_planeswalkers=bool(filt.get("or_planeswalkers")),
    ):
        return False
    mv = filt.get("mana_value")
    if mv is not None and not _compare(card.mana_value, mv):
        return False
    # "…a spell with mana cost {1}". Honoured here for the reason `zone` and
    # `not_supertypes` are: a trigger filter is validated against
    # `SELECTOR_KEYS`, so a key this function did not read would load and
    # trigger on every cost.
    wanted_cost = filt.get("mana_cost")
    if wanted_cost is not None and (
        face_down or not has_printed_cost(state, oid, wanted_cost)
    ):
        # The shell has no mana cost at all (708.2), so it has none of them.
        return False
    # Power and toughness are read off the board when the subject is still on
    # it, and off the printed face otherwise. Everything above this line is a
    # characteristic no layer can change, which is why the rest of this function
    # can read the card face and be right about a creature that has already
    # died -- but P/T is the one thing anthems and counters move.
    #
    # Welcoming Vampire is the witness: "creatures you control with power 2 or
    # less enter". A printed 2/2 entering under an anthem is a 3/3 and must not
    # trigger it, and reading `card.power` says it does.
    live = chars(state, oid) if obj.on_battlefield else None
    power = filt.get("power")
    if power is not None and not _compare(
        (live.power if live else card.power) or 0, power
    ):
        return False
    toughness = filt.get("toughness")
    if toughness is not None and not _compare(
        (live.toughness if live else card.toughness) or 0, toughness
    ):
        return False
    # "…creatures you control **with base power and toughness 1/1** enter" --
    # Bess, Soul Nourisher. 613.4a/b: the copiable size, before counters,
    # anthems and pumps, so a 1/1 token entering under an anthem is still one
    # and a 2/2 shrunk to 1/1 is not -- both of which the live clauses above
    # answer the other way. Read at `characteristics._base_pt`, the function
    # the effect-side selector and `_compute` start from, so the three cannot
    # disagree about where a creature's size begins. Off the battlefield the
    # printed face is already the base size (the face-down shell included,
    # substituted above), as in `selectors.matches`.
    base_power = filt.get("base_power")
    base_toughness = filt.get("base_toughness")
    if base_power is None and base_toughness is None:
        return True
    base = _base_pt(state, obj) if obj.on_battlefield else (card.power or 0, card.toughness or 0)
    if base_power is not None and not _compare(base[0], base_power):
        return False
    return base_toughness is None or _compare(base[1], base_toughness)


def _origin_matches(
    origin: Any, filt: Mapping[str, Any], ability_source: GameObject
) -> bool:
    """Whether one remembered mana source answers a selector-valued ``paid_by``.

    `mana.origin_matches`, with ``controller`` relative to the *ability
    source*, as everywhere else in a trigger filter.
    """
    return origin_matches(origin, filt, ability_source.controller)


def _compare(value: int, spec: int | Mapping[str, Any]) -> bool:
    if isinstance(spec, int):
        return value == spec
    if (parity := parity_matches(value, spec)) is not None:
        return parity
    op = spec.get("op", ">=")
    other = spec.get("value", 0)
    if isinstance(other, Mapping):
        other = int(other.get("const", 0))
    if op == ">=":
        return value >= other
    if op == "<=":
        return value <= other
    if op == ">":
        return value > other
    if op == "<":
        return value < other
    return value == other


def _granter_of(state: GameState, obj: GameObject, ability: Ability) -> tuple[int | None, int]:
    """Where this ability's definition lives: ``(granter oid, index there)``.

    ``(None, ability.index)`` for one the permanent prints itself, which is
    nearly every trigger in the game.

    Identity, not equality, for the **op**-granted half: two grants of the same
    ability are the same object here, and that is fine -- resolution only needs
    somewhere to look the definition up. Their index needs no translation
    either, because `characteristics.granted_abilities` yields straight out of the
    granter's pool and `Ability.index` is that pool position.

    The **statically** granted half is the one that needs both halves of the
    answer. `characteristics.abilities_of` appends such an ability to the
    recipient's list and renumbers it, so the index the trigger fired with is a
    position on the *recipient* -- 2 on Tandem Lookout, whose two statics come
    first -- while `stack.ability_of` will look it up in the granter's
    ``grantable_abilities``, where it is 0. Recording the recipient's number
    there resolves a different ability or, more often, none: the trigger goes on
    the stack, resolves, and does nothing, with no error anywhere.
    """
    for granter, granted in granted_abilities(state, obj.oid):
        if granted is ability:
            return granter.oid, ability.index

    origin = granted_ability_origin(state, obj.oid, ability.index)
    if origin is not None:
        return origin
    return None, ability.index


def _queue(
    state: GameState,
    obj: GameObject,
    ability: Ability,
    event: GameEvent,
    *,
    again: bool = False,
) -> bool:
    """Queue one firing of ``ability`` for ``event``; whether it queued.

    ``again`` is a trigger doubler's additional time for the firing just queued
    (Ancient Greenwarden, Wayta): the same event, so a batched trigger's
    "already fired for this batch" must not swallow it -- that check is for a
    *later* event of the batch, which joins the firing instead.
    """
    # "This ability triggers only once each turn." Counted here, where the
    # ability *queues*, because that is the printed word: an ability that
    # triggered and then fizzled has still used its one for the turn.
    #
    # Keyed by (permanent, ability index) rather than by card, so two Welcoming
    # Vampires each get their own draw.
    spec_cap = ability.trigger.max_per_turn if ability.trigger is not None else None
    spec_batched = ability.trigger.batched if ability.trigger is not None else False

    # "Whenever **one or more** cards leave your graveyard" -- one firing per
    # simultaneous group, not per card. `state.event_batch` is bumped once per
    # effect op and once per cost payment, which are the two places an effect
    # moves several cards at once, so an `exile` over a whole graveyard shares
    # one batch and queues this ability once.
    #
    # Keyed by (permanent, ability index, batch) for the reason the per-turn cap
    # is keyed by (permanent, ability index): two Spirit Mascots each get their
    # own counter from the same departure.
    #
    # Asked before the per-turn cap, so the rest of a group that already fired
    # is folded into that firing rather than spending the cap: "dealt damage
    # for the first time each turn" with `max_per_turn: 1` is the whole first
    # combat damage step, and its second blocker's damage is part of it.
    batched_key = None
    if spec_batched:
        batch = event.data.get("batch")
        if batch is not None:
            batched_key = (obj.oid, ability.index, batch, *_batch_subject(ability, event))
            if batched_key in state.batched_triggers and not again:
                return False

    if spec_cap is not None:
        key = (obj.oid, ability.index)
        if state.triggers_this_turn.get(key, 0) >= spec_cap:
            return False
        state.triggers_this_turn[key] = state.triggers_this_turn.get(key, 0) + 1

    if batched_key is not None:
        state.batched_triggers.add(batched_key)

    state.triggers_this_step += 1
    if state.triggers_this_step > MAX_TRIGGERS_PER_STEP:
        raise RulesLoopError(
            f"more than {MAX_TRIGGERS_PER_STEP} triggers in one step "
            f"(last: {state.card_of(obj).name})"
        )
    spec = ability.trigger
    assert spec is not None
    # The same bindings the intervening-if was evaluated against, so a
    # condition and the ability it gates cannot read "that creature"
    # differently. `x` is carried through so "enters with X counters" can read
    # what was paid.
    bindings = event_bindings(state, obj, spec, event)
    if batched_key is not None and spec.event == "dealt_damage":
        # What `_joins_batched_damage` finds this firing by.
        bindings["batch"] = batched_key[2]
    if batched_key is not None and spec.event == "deals_damage_to_player":
        # What `_joins_batched_player_damage` finds this firing by, and the
        # first of the seats and dealers it gathers.
        bindings["batch"] = batched_key[2]
        defender = event.data.get("defender")
        bindings["damaged_players"] = [] if defender is None else [int(defender)]
        bindings["damagers"] = [] if event.source is None else [int(event.source)]
    if spec.event == "deals_damage" and (group := _damage_dealt_key(obj, ability, event)):
        # The firing this damage event's later recipients fold into. Marked
        # here, where every queued copy (a doubler's included) is written, and
        # outside `batched_key`: the grouping is the event's, not a flag's.
        state.batched_triggers.add(group)
        bindings["deals_batch"] = _deals_batch_label(group)
    if batched_key is not None and spec.event == "put_into_graveyard":
        # "…put one of **them** onto the battlefield" (Colossal Grave-Reaver):
        # the group's matching cards, this one first and the rest added by
        # `_joins_batched_arrival` as they arrive.
        bindings["batch"] = batched_key[2]
        bindings["moved"] = [bindings["subject"]] if "subject" in bindings else []

    card = state.card_of(obj)
    # 603.3a: the player who controlled the source when it triggered. For a
    # look-back "when you lose control of" (603.10a) that is the seat control
    # moved *from*; by now `obj.controller` is the seat it moved to.
    controller = obj.controller
    if spec.event == "lose_control" and event.data.get("from") is not None:
        controller = int(event.data["from"])
    # `ability_index` is read back against whichever list `granted_by` names, so
    # the two are settled together -- see `_granter_of`.
    granted_by, ability_index = _granter_of(state, obj, ability)
    state.pending_triggers.append(
        TriggerInstance(
            source_oid=obj.oid,
            ability_index=ability_index,
            controller=controller,
            bindings=bindings,
            description=f"{card.name}: {ability.text or spec.event}",
            # Snapshotted now, while the object still exists -- see
            # `TriggerInstance.def_id`.
            def_id=obj.def_id,
            granted_by=granted_by,
            face=card.id,
        )
    )
    state.emit(
        EventType.ABILITY_TRIGGERED,
        player=controller,
        source=obj.oid,
        # The client names the source from this; without it every trigger in
        # the log and the effects layer read "An ability triggers", which is
        # the least useful sentence available in a format made of triggers.
        card=card.id,
        ability=ability.index,
        trigger=spec.event,
    )
    return True


def _joins_batched_damage(
    state: GameState, obj: GameObject, ability: Ability, event: GameEvent
) -> bool:
    """Fold a later event's damage into the batched `dealt_damage` firing it joins.

    "Put **that many** +1/+1 counters on him" -- Hercules, Olympian Hero. One
    combat damage step is one damage event (510.2) however many creatures deal
    it, so "that many" is all of it: the firing queued on the first blocker's
    damage reads the second's too. True when the event belonged to a batch that
    already fired this ability, so `_collect_one` queues nothing more for it.

    Here, once per heard event, rather than in `_queue`, which a trigger doubler
    calls again for the *same* event: adding there would count its damage
    twice. Every copy of the firing still in `pending_triggers` is topped up --
    and it is still there, because a batch is dealt in full before anything is
    put on the stack.
    """
    spec = ability.trigger
    if spec is None or not spec.batched or spec.event != "dealt_damage":
        return False
    batch = event.data.get("batch")
    subject = _batch_subject(ability, event)
    if batch is None or (obj.oid, ability.index, batch, *subject) not in state.batched_triggers:
        return False
    granted_by, ability_index = _granter_of(state, obj, ability)
    amount = int(event.data.get("amount", 0))
    for pending in state.pending_triggers:
        if (
            pending.source_oid == obj.oid
            and pending.ability_index == ability_index
            and pending.granted_by == granted_by
            and pending.bindings.get("batch") == batch
            and (not subject or pending.bindings.get("subject") == subject[0])
        ):
            pending.bindings["amount"] = int(pending.bindings.get("amount", 0)) + amount
    return True


def _joins_batched_player_damage(
    state: GameState, obj: GameObject, ability: Ability, event: GameEvent
) -> bool:
    """Fold a later hit into the batched `deals_damage_to_player` firing it joins.

    "…exile the top card of **each of those opponents'** libraries" (Breeches,
    Brazen Plunderer), "…a Treasure token **for each opponent dealt damage**"
    (Malcolm, Keen-Eyed Navigator). One combat damage step or one effect op is
    one simultaneous damage event (510.2, 603.2c), so the firing queued on its
    first matching hit reads every later one: the seat joins
    ``damaged_players`` (once, however many Pirates hit it), the dealer joins
    ``damagers`` and the damage is added to ``amount``. True when the event
    belonged to a batch that already fired this ability, so `_collect_one`
    queues nothing more for it. Here rather than in `_queue` for
    `_joins_batched_damage`'s reason: a trigger doubler calls `_queue` again for
    the same event.
    """
    spec = ability.trigger
    if spec is None or not spec.batched or spec.event != "deals_damage_to_player":
        return False
    batch = event.data.get("batch")
    if batch is None or (obj.oid, ability.index, batch) not in state.batched_triggers:
        return False
    granted_by, ability_index = _granter_of(state, obj, ability)
    amount = int(event.data.get("amount", 0))
    defender = event.data.get("defender")
    for pending in state.pending_triggers:
        if (
            pending.source_oid == obj.oid
            and pending.ability_index == ability_index
            and pending.granted_by == granted_by
            and pending.bindings.get("batch") == batch
        ):
            pending.bindings["amount"] = int(pending.bindings.get("amount", 0)) + amount
            seats = list(pending.bindings.get("damaged_players") or ())
            if defender is not None and int(defender) not in seats:
                seats.append(int(defender))
            pending.bindings["damaged_players"] = seats
            dealers = list(pending.bindings.get("damagers") or ())
            if event.source is not None and int(event.source) not in dealers:
                dealers.append(int(event.source))
            pending.bindings["damagers"] = dealers
    return True


def _batch_subject(ability: Ability, event: GameEvent) -> tuple[int, ...]:
    """What a ``per_subject`` batch is further keyed by: the damaged permanent
    (Wrathful Raptors' "whenever a Dinosaur you control is dealt damage"), so
    each one fires once per damage event. Empty for every other trigger, which
    groups the whole batch."""
    spec = ability.trigger
    if spec is None or not spec.per_subject:
        return ()
    subject = _subject_oid(spec.event, event)
    return () if subject is None else (subject,)


def _damage_dealt_key(obj: GameObject, ability: Ability, event: GameEvent) -> tuple | None:
    """The (permanent, ability, "deals", batch, dealer) group a `deals_damage`
    firing belongs to, or None for damage that carries no batch."""
    batch = event.data.get("batch")
    if batch is None or event.source is None:
        return None
    return (obj.oid, ability.index, "deals", batch, event.source)


def _deals_batch_label(group: tuple) -> str:
    """The group as a binding: a string, so it survives a serialized state."""
    return f"{group[3]}:{group[4]}"


def _joins_damage_dealt(
    state: GameState, obj: GameObject, ability: Ability, event: GameEvent
) -> bool:
    """Fold a later recipient's damage into the `deals_damage` firing it joins.

    "You gain **that much** life" -- Exalted Angel. One damage event from one
    dealer (a combat damage step, 510.2, or one effect op) is one "deals
    damage" however many things it hit, so the firing queued on its first
    recipient reads the rest too. True when the event belongs to a group that
    already fired this ability, so `_collect_one` queues nothing more for it.
    Here rather than in `_queue` for `_joins_batched_damage`'s reason: a
    trigger doubler calls `_queue` again for the same event.
    """
    spec = ability.trigger
    if spec is None or spec.event != "deals_damage":
        return False
    group = _damage_dealt_key(obj, ability, event)
    if group is None or group not in state.batched_triggers:
        return False
    granted_by, ability_index = _granter_of(state, obj, ability)
    amount = int(event.data.get("amount", 0))
    for pending in state.pending_triggers:
        if (
            pending.source_oid == obj.oid
            and pending.ability_index == ability_index
            and pending.granted_by == granted_by
            and pending.bindings.get("deals_batch") == _deals_batch_label(group)
        ):
            pending.bindings["amount"] = int(pending.bindings.get("amount", 0)) + amount
    return True


def _joins_batched_arrival(
    state: GameState, obj: GameObject, ability: Ability, event: GameEvent
) -> bool:
    """Add a later card of a group to the batched `put_into_graveyard` firing it joins.

    "Whenever one or more creature cards are put into your graveyard from your
    library, put **one of them** onto the battlefield" (Colossal Grave-Reaver).
    The firing is queued on the group's first matching card, and "them" is
    every card of the group the trigger's filter named -- so each later one is
    appended to that firing's `moved` binding here, once per heard event, for
    the reason `_joins_batched_damage` sums there rather than in `_queue`. True
    when the event belonged to a group that already fired this ability.
    """
    spec = ability.trigger
    if spec is None or not spec.batched or spec.event != "put_into_graveyard":
        return False
    batch = event.data.get("batch")
    if batch is None or (obj.oid, ability.index, batch) not in state.batched_triggers:
        return False
    oid = event.data.get("oid")
    granted_by, ability_index = _granter_of(state, obj, ability)
    for pending in state.pending_triggers:
        if (
            oid is not None
            and pending.source_oid == obj.oid
            and pending.ability_index == ability_index
            and pending.granted_by == granted_by
            and pending.bindings.get("batch") == batch
        ):
            moved = list(pending.bindings.get("moved") or ())
            if int(oid) not in moved:
                moved.append(int(oid))
            pending.bindings["moved"] = moved
    return True


def check_state_triggers(state: GameState) -> None:
    """Queue every state trigger whose condition holds (603.8).

    Called with the state-based actions, which is when 603.8 says the game
    checks: whenever a player would receive priority. The ability then goes
    on the stack like any other trigger and can be responded to -- unlike
    Ascend's blessing, which is not a triggered ability at all.

    "A state-triggered ability doesn't trigger again until the ability has
    resolved, has been countered, or has otherwise left the stack." So an
    ability already waiting in `pending_triggers` or on the stack is skipped
    -- the `sagas.chapter_on_stack` test, keyed by the ability rather than by
    kind. Once it leaves the stack, a condition that still holds fires it
    again at the next check, which is what the rule says and what makes a
    countered Mazemind Tome ability try again.
    """
    for oid in list(state.battlefield):
        obj = state.objects.get(oid)
        if obj is None or obj.face_down:
            continue
        for ability in abilities_of(state, oid):
            spec = ability.trigger
            if not ability.is_triggered or spec is None or spec.event != STATE_TRIGGER:
                continue
            if _state_trigger_waiting(state, obj, ability):
                continue
            if not evaluate_condition(state, spec.state, controller=obj.controller, source=oid):
                continue
            # Never emitted: no event happened. `_queue` reads its bindings
            # (`self`, `event_player`) off it, and that is all.
            event = GameEvent(
                type=STATE_TRIGGER,
                turn=state.turn,
                step=int(state.step),
                player=obj.controller,
                source=oid,
            )
            _queue(state, obj, ability, event)


def _state_trigger_waiting(state: GameState, obj: GameObject, ability: Ability) -> bool:
    """Whether this state trigger has triggered and not yet left the stack."""
    granted_by, index = _granter_of(state, obj, ability)
    return any(
        item.source_oid == obj.oid
        and item.ability_index == index
        and item.granted_by == granted_by
        for item in (*state.stack, *state.pending_triggers)
    )


def drain_to_stack(state: GameState):
    """Put every pending trigger on the stack in APNAP order.

    Within a single player's triggers the order is the order they were
    collected (stable and deterministic).

    A generator, because a triggered ability with targets asks its controller
    to choose them as it goes on the stack (603.3d) and that is a decision like
    any other.

    Each trigger is struck off `state.pending_triggers` **after** it lands on
    the stack, one at a time, rather than the whole list being emptied up
    front. Mid-drain the game is neither quiescent nor finished, and emptying
    first made it look like both: with the list cleared and nothing on the
    stack yet, "no pending triggers and an empty stack" -- which is how the
    tests and the auto-pass check ask whether the board has settled -- was true
    while a player still owed an answer.

    The order is a snapshot, so a trigger that fires *while* the choice is
    being made (a `became_target` trigger, most likely) waits for the next
    pass, exactly as it did before.
    """
    if not state.pending_triggers:
        return
    # Local: `stack` imports `triggers` to fire as things are cast.
    from .stack import push_triggered_ability

    order = [
        trig
        for pid in state.turn_order()
        for trig in state.pending_triggers
        if trig.controller == pid
    ]
    # Triggers controlled by players who have left the game simply vanish.
    state.pending_triggers = list(order)
    for trig in order:
        yield from push_triggered_ability(state, trig)
        state.pending_triggers = [t for t in state.pending_triggers if t is not trig]


def queue_cast_this_way(state: GameState, link: CastThisWayLink, spell_oid: int, pid: int) -> None:
    """Fire a permission's "when you cast a spell this way, …" for ``spell_oid``.

    The Ruinous Powers. The ability is a ``kind: "reflexive"`` one on the
    granting card, fired by the cast itself rather than by a `reflexive_trigger`
    op: the instruction it reflects on is "you may play that card", carried out
    when ``pid`` casts under it. The spell is bound as ``subject``, the shape a
    `spell_cast` trigger binds it in, so "its owner" and "its mana value" read
    the spell. ``def_id`` is the snapshot `stack.ability_of` falls back on once
    the source has left.
    """
    card = state.registry.get(link.def_id) if link.def_id in state.registry else None
    ability = (
        card.abilities[link.ability_index]
        if card is not None and link.ability_index < len(card.abilities)
        else None
    )
    name = card.name if card is not None else "?"
    text = ability.text if ability is not None and ability.text else "cast this way"
    state.pending_triggers.append(
        TriggerInstance(
            source_oid=link.source,
            ability_index=link.ability_index,
            controller=link.controller,
            bindings={"self": link.source, "subject": spell_oid, "event_player": pid},
            description=f"{name}: {text}",
            def_id=link.def_id,
        )
    )
    state.emit(
        EventType.ABILITY_TRIGGERED,
        player=link.controller,
        source=link.source,
        card=link.def_id,
        ability=link.ability_index,
        trigger="cast_this_way",
    )
