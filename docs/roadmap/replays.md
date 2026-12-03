---
id: replays
title: Replays and sharing
area: play
effort: M
impact: medium
why: every bug report becomes a tape and every CPU misplay becomes a training position
depends_on: []
status: proposed
---

## Today

The seed and the tape are a replay ([ADR 0005](../adr/0005-no-state-cloning.md)),
and undo already rebuilds a game from them, but nothing exposes them: a game
ends and its tape goes with the session, so a bug seen at the table cannot be
handed to anybody, and a CPU misplay cannot be pointed at by the arena.

## The change

A "share this game" link that serves the seed and the tape to a replay
viewer. The viewer is the existing table in a read-only mode, stepping the
narration beat by beat with the playback controls that already exist, with
every seat's hand hidden as `player_view` hides it today unless the sharer
chose to reveal their own. A tape file is also what a bug report attaches
and what `run_arena.py` accepts as a starting position, so a misplay seen
once becomes a seeded test. Persisted sessions make the tape durable past
the game; this item makes it a URL.

## Gate

A server test that a shared tape replays to the same final state and the
same event log as the game that produced it; a client test that the viewer
sends no action; and the arena accepting a tape as a position under test.

## Open questions

- **Today has moved on.** Persisted sessions have landed
  ([ADR 0023](../adr/0023-games-outlive-the-process.md)):
  `GameSession.to_record` already writes the seed and the tape to a
  `JsonStore` file, and `GameSession.restore` replays it all or nothing. But
  `SessionRegistry.sweep` deletes a record idle past `SESSION_TTL_SECONDS`,
  so a finished game's tape still goes. Recommended: proceed on the new facts;
  the share link snapshots `to_record` into a separate replay store at the
  moment of sharing, kept out of the session sweep, so sharing is what makes
  a tape outlive the game, and the item's last sentence goes.
- **What a shared tape leaves out.** `to_record` carries `tokens`, the pod
  seat tokens that let a client act for a seat. Recommended: a replay record
  is its own shape, built from `to_record` minus `tokens` and `game_id`,
  under a fresh unguessable replay id, so holding a replay link never lets
  anyone act in the live game.
- **Imported decks.** A seat names a deck id, and imported decks live in a
  per-browser library (`X-Library-Id`); the viewer's server may not hold the
  deck, and a re-import changes what deals. Recommended: the replay record
  carries each seat's resolved decklist and is dealt from that rather than
  the registry, so a replay never depends on the sharer's library; a tape
  that no longer replays under a later build answers with `RestoreError`'s
  reason, not a half game.
- **How long a replay lives.** Recommended: the replay store keeps a record
  until it is unread for a long TTL named beside `SESSION_TTL_SECONDS`, swept
  the way `JsonStore.sweep` sweeps games; no accounts and no deletion route.
- **The viewer's controls.** "The playback controls that already exist" are
  the beat skip on `ToolStrip`; there is no step back or forward.
  Recommended: the viewer gets step forward, step back (the state at an
  earlier tape index, which the server rebuilds by replay) and play/pause,
  each one control under ADR 0015 with a story per layout mode and its floor
  assertion, and the table shows no action surface.
- **Which hands are shown.** Recommended: every hand hidden as `player_view`
  hides it, from a neutral seat; the sharer may reveal their own seat only,
  chosen when sharing and recorded in the replay, never another player's.
  Pod games share the same way, and any seat may share.
- **The arena's half.** `run_arena.py` and `ai.arena.run_game` start only
  from a seed and decks. Recommended: `run_game` takes an optional tape,
  replays it, then hands every seat to the matchup's agents from there;
  `run_arena.py --tape <file>` plays that position under every seed, and the
  share link offers the same file as a download. Split it into its own item
  if the owner wants the viewer to land first.
- **Is it an ADR.** Recommended: yes, a short one: a replay record is a
  snapshot stripped of seat tokens and carrying its decklists, kept apart
  from the session store, since a later change that shared the live record
  would leak seat control.
