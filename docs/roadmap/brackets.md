---
id: brackets
title: Brackets, derived from the list
area: matchmaking
effort: M
impact: medium
why: a filter and a signal on every tile; the precondition for the queue
depends_on: []
status: proposed
---

## Today

Nothing on a tile or in a dossier says how strong a deck is beyond the
editorial ratings a person wrote for a shipped deck, and an import has none.
The Commander Brackets, one to five, are defined by what a list contains:
Game Changers, mass land denial, chained extra turns, two-card infinite
combos, and tutors, with the thresholds per bracket set by the format's own
rules and revised by its stewards from time to time.

## The change

Most of a bracket can be read off a deck at request time, beside the curve,
so it cannot drift:

- a hand-kept `data/catalog/game_changers.json`, with the same discipline as
  `art_pins.json`: a named list, a test that every entry resolves in the
  catalog, and a note on where the list comes from;
- counts over the list for extra turns, tutors and land destruction, from
  oracle text and the engine's own vocabulary where a card is native;
- a hand-kept table of two-card combos, from the community's combo database,
  which the arena can go on to verify as the pairs become native.

The derived bracket is a suggestion, because the format defines a bracket as
a conversation, not a measurement, and an editorial `bracket` on a shipped
deck overrides it where the heuristic misreads a list. It is shown on the
tile and in the dossier, filters the shelf, and is what the queue matches
on. It waits on the precon data model because the deck file's fields and
the shelf's filters are settled there.

## Gate

A test that every Game Changer and every combo entry resolves in the
catalog; `deckinfo.py` tests pinning the bracket each shipped deck derives;
and the shelf's filter in a story and the e2e catalogue spec.

## Open questions

- **Today has moved on.** The change says the item waits on the precon data
  model; that model has landed (`ReleaseModel`, `DeckModel.archetype`,
  `DeckModel.starred`, the release-grouped shelf of
  [ADR 0024](../adr/0024-precon-means-the-product.md)), and
  `depends_on` is already empty. Recommended: drop the sentence and proceed on
  the new facts; the deck file's fields and the shelf's filters are settled.
- **Where the Game Changers come from.** The item asks for a hand-kept
  `data/catalog/game_changers.json`. Scryfall's card objects carry a
  `game_changer` flag, and `scripts/build_card_index.py` already rebuilds the
  index from that bulk dump, though it does not keep the flag today.
  Recommended: keep the flag as a column of the card index, so a revision of
  the list arrives with the next index build and nobody edits a file by hand;
  the gate becomes a test that the index carries the flag and that a known
  Game Changer reads true.
- **How tutors, extra turns and land destruction are counted.** Oracle text
  for every card, or the engine's vocabulary (`search_library`, `extra_turn`,
  a mass destroy over lands) where a card is native and oracle text only for
  the rest? Recommended: oracle text for every card, one reader for native
  cards and proxies alike, so an import and a shipped deck are judged the
  same way; the native DSL is a cross-check in tests, not a second source.
- **How far the combo table reaches.** A mirror of the community combo
  database is large and changes under it. Recommended: a hand-kept file of
  two-card pairs, each with where it came from, limited to pairs whose cards
  are both in the catalog, read at request time and never fetched over the
  network; the arena verifying pairs as they become native is a later item,
  not this pull request.
- **Where the thresholds live, and the floor.** Recommended: one named table
  in the module that derives the bracket, citing the revision of the format's
  rules it encodes, pinned by a test; and a list with nothing flagged derives
  bracket two, because bracket one is defined by intent, which a list cannot
  show, so only an editorial `bracket` says one.
- **The editorial override.** Recommended: an optional `bracket` (one to five)
  on `DeckModel`, written by hand on a favorite and from `sources.json` by
  `scripts/sync_precons.py` for a precon, whose box prints one; never written
  on an import, which only ever shows the derived suggestion.
- **Summary or dossier.** `deck_summary` backs every tile and is fetched many
  times; `deck_detail` is one deck at a time. Recommended: the number on the
  summary, because the tile shows it and the shelf filters on it, and the
  dossier adds the cards that set it (which Game Changers, which pair, how many
  tutors), so a misread can be argued with rather than just disagreed with.
- **The shelf's filter.** Recommended: a single-select segment, any or one of
  one to five, matching exactly as the queue will; an upcoming shell with no
  list is hidden while a bracket is chosen unless it carries an editorial one.
- **Is it an ADR.** The queue will pair strangers on this number, so making
  the derivation authoritative later would be a quiet change with
  consequences. Recommended: yes, a short ADR that the derived bracket is a
  suggestion an editorial one overrides, with its line in `docs/README.md`.
