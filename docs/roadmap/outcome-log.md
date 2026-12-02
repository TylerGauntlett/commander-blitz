---
id: outcome-log
title: Outcomes as data
area: site
effort: M
impact: medium
why: nothing a player sees, and everything brackets, matchmaking and the CPU need to be tuned from real play
depends_on: []
status: proposed
---

## Today

Several items want to know what actually happens at the table: how long
games run, which decks win, how often a draw is a `RulesLoopError`, how often
a seat is abandoned. `/health` counts live games and nothing else, and the
arena is the only source of outcomes, which measures the CPU against itself.

## The change

One structured log line per game end, carrying deck ids, seats, turns, the
outcome and its reason, and never a name or a token; and one per
abandonment. Written by `GameSession` at the moment it already emits
`GAME_OVER`, read by nothing in the request path, and rotated by the
container's log driver as every other line is. Opt-in on the desktop, where
the player's machine is the server and the line would otherwise go nowhere.
A small script under `scripts/` folds a log into the per-deck table the
arena already prints, so the two can be read side by side.

## Gate

A server test that plays a game to its end and asserts one line with the
documented fields and nothing identifying; the scripts table in
[scripts.md](../scripts.md) gains the folding script's row.

## Open questions

- **Which moment writes the line?** **Today** says `GameSession` already
  emits `GAME_OVER`; it does not. The engine emits it, from
  `sba.check_game_over`, and the session only sees `Game.over` turn true
  after `apply_action_id` or `drive_ai`. A restore from disk
  (`GameSession.restore`) and an undo both replay the tape and reach the same
  end again, so a hook on the event would log one game several times.
  Recommended: the session logs on its own transition from not over to over
  in the live request path, and the session record carries a flag that the
  line was written, so a restore or a replay never writes a second one.
- **What is an abandonment?** Two things end a game early: `SessionRegistry.sweep`
  dropping an unfinished session after `SESSION_TTL_SECONDS`, and
  `Lobby.leave` emptying a seat mid-game while the game goes on.
  Recommended: only the sweep is an abandonment line, carrying the turn it
  stopped on; a seat left mid-game is a field on the end line (which seats
  ended with nobody in them), not a line of its own.
- **Is a rules loop an outcome?** In the arena, `RulesLoopError` is caught
  and scored as a draw; in the server nothing catches it, so it surfaces from
  `Game.apply` as a server error and the game is not over. Recommended: the
  session catches it where it applies an action, writes a `rules_loop` line
  with the decks and the turn, and re-raises unchanged; turning it into a
  draw in a live game is a rules decision for its own item and ADR.
- **What does "reason" hold?** `state.result` is only `win` or `draw`, and
  the turn cap's draw is a free-text string from `declare_draw`.
  Recommended: a small closed set the log owns (`last_standing`,
  `all_eliminated`, `turn_cap`, `abandoned`, `rules_loop`), derived in the
  session, with no engine change.
- **Is a deck id identifying?** Promoted decks have repository ids, but an
  imported deck's id comes from `deck_id_for` its Moxfield public id, which
  leads back to a person's public deck page. Recommended: promoted decks by
  id; an imported deck as `imported` with its commander's card ids, which is
  what bracket and CPU tuning need from it.
- **Which seat facts go in?** Recommended: per seat its `SeatConfig.kind`
  and `agent`, its deck as above, whether it won, and the turn it was
  eliminated; never `name`, a token or a pod code. Without kind and agent
  the line cannot tell CPU-versus-CPU from a person's game, which is the
  whole point against the arena.
- **How does the line reach stdout?** The site runs plain `uvicorn`, which
  configures only its own loggers; a `commanderblitz` logger at `INFO`
  prints nothing today. Recommended: one dedicated `commanderblitz.outcomes`
  logger with its own stdout handler writing one JSON object per line,
  attached in `create_app`, so no other logger's level changes and the
  container's log driver rotates it as it does everything else.
- **What does the desktop do?** On the Deck the sidecar is the server and
  the line would land in a local log nobody reads; "opt-in" would need a
  setting, a place to write and, to be useful, a way to send it, which is a
  privacy decision. Recommended: the hosted mode only; the desktop
  (`ServerSettings.mode == "desktop"`) writes nothing and offers no toggle in
  this item, and sending desktop outcomes home is a later item with its own
  ADR.
- **What does the folding script read?** Recommended:
  `scripts/fold_outcomes.py` reads JSON lines on stdin or from a file
  (so `docker compose logs app | python scripts/fold_outcomes.py` works),
  skips any line that is not an outcome, and prints the same per-deck
  markdown table `run_arena.py` prints through `render_markdown`, reused
  rather than copied.
