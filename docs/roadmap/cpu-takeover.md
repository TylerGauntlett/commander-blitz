---
id: cpu-takeover
title: CPU takeover and reconnection
area: play
effort: M
impact: medium
why: every multi-human game somebody drops from; required before strangers share a table
depends_on: []
status: proposed
---

## Today

A seat whose human stops answering holds the table. The pod sweep already
evicts an idle chair before the deal; after it, the sweep ends the whole
session when it goes idle, and there is no middle state. Rejoining with the
same token is already the reconnect story, so a player who comes back finds
their seat if the game is still there, and nothing if it is not.

## The change

Once sessions persist, a seat idle past a threshold is piloted by the
strategy CPU for the deck it holds, the human may reclaim it with the same
token, and the table is told both times. The threshold is a constant on
`GameSession` beside the TTLs, the takeover is the existing `drive_ai` over
one more seat, and the handback is one tape entry that records the switch so
undo and replay see it. The pod view and the game view each carry the seat's
state, so an orb can say "away". This is the precondition for matchmaking
with strangers, where leaving is normal.

## Gate

A multiplayer server test that lets one seat go idle, asserts the CPU acts
for it and the others are told, then rejoins with the token and asserts the
human is back in control with the tape intact; and the pod e2e spec driving
two browsers through the same.

## Open questions

- **Today has moved on.** The change opens with "once sessions persist"; they
  do. `GameSession.to_record` writes every bump to the `JsonStore`, and
  `SessionRegistry.get` restores a game by replaying its tape
  ([ADR 0023](../adr/0023-games-outlive-the-process.md)), and `depends_on` is
  already empty. Recommended: drop the clause; the takeover builds on the
  store as it stands.
- **What "idle" is measured on.** `GameSession.last_seen` is one clock for the
  whole game, moved by any seat's authenticated read, so a table where three
  people poll never looks idle while the fourth has left. Recommended: a
  per-seat clock on `GameSession`, moved by an authenticated read or action
  from that seat's token (the check in `routes.py` that stamps `last_seen`
  today), and not written to the record, because a restore is a new process
  whose clocks start fresh.
- **When a seat counts as idle.** Being gone and thinking long look the same
  to the server. Recommended: idle means no request from the seat's token
  for the threshold, not "has not acted": the client long-polls while a
  person is at the table, so a silent poll is a closed tab. One constant on
  `GameSession` beside `SESSION_TTL_SECONDS`, sized like `PLAYER_TTL_SECONDS`
  in the lobby (a missed poll or two, not a long turn), and a seat that is
  merely slow to decide is never taken over.
- **Who notices.** There is no reaper thread on purpose (`SessionRegistry.sweep`
  and the lobby's `sweep` are opportunistic). Recommended: the same pattern,
  checked at the top of every request on the session, the other seats' long
  polls included, so a table with anyone still at it notices within one poll;
  a table where everyone has gone is left to the session TTL as today.
- **Which CPU pilots the seat.** Recommended: `agent_by_name("heuristic")`,
  which already plays each deck with its strategy, seeded the way
  `_start_locked` seeds an AI seat, kept in `GameSession.agents` while the
  seat is away and removed on reclaim, so `drive_ai` needs no change beyond
  the seat being in that map.
- **How the switch is recorded.** The tape holds `Action`s, and both undo and
  a restore match each entry against `legal_actions`, so an entry that is not
  an action would stop the replay. Recommended: the CPU's moves are ordinary
  entries with `human=False` on the human seat, which is already what the
  replay needs; the switch itself lives in the session record as the seat's
  current pilot (`piloted: {seat: agent}`), restored with the rest, so a
  restarted process keeps a seat on autopilot. If the item's "one tape entry"
  is meant literally, it needs a non-action entry kind that the replay skips,
  which is a change to ADR 0023's record and wants an ADR.
- **What the other seats see.** Recommended: an `away` flag per seat on the
  game view (beside the seat's name, which the orb already reads) and on the
  pod view, plus one engine-independent event line in the log on each switch,
  "X stepped away; the CPU plays for them" and "X is back", so a table that
  is not watching the orbs still learns it.
- **Reclaiming mid-decision.** The human may come back while the CPU is
  between steps of a multi-step decision. Recommended: reclaim takes effect
  at the next decision boundary under the session lock, as `drive_ai` already
  stops at one, so the human never inherits half a choice; and any read with
  the token reclaims, so reopening the tab is enough.
- **Single-player and the CPU-only cases.** Recommended: only a session with a
  token map (a pod game) ever takes a seat over; a single-player game with no
  tokens keeps today's behaviour, since its one human leaving means nobody is
  there to be held up.
- **Is it an ADR.** A seat changing pilot is a new fact in the session record
  that a restore must honour. Recommended: yes, a short ADR that a seat's
  pilot is part of the record and that the CPU's moves on a human seat are
  ordinary tape entries, with its line in `docs/README.md`.
