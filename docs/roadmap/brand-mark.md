---
id: brand-mark
title: A mark, a wordmark, and the surfaces that carry them
area: brand
effort: M
impact: medium
why: the first impression for a stranger; nothing for the games already being played
depends_on: []
status: proposed
---

## Today

The door's room art, the Steam capsule and hero and the OG card all exist and
are drawn from the same scene, and the board's look is settled by
[ADR 0011](../adr/0011-the-card-is-the-illustration.md): the card is the
illustration, and type is never carried by colour. What is missing is an
identity that holds at every size the project needs: a mark that survives a
favicon and a Steam library icon, a wordmark for the door and the README, and
the rule for how each sits over art it must not fight.

## The change

- The mark and wordmark as SVG under `frontend/public/`, with the Steam
  assets regenerated from them by `frontend/scripts/make-icons.mjs` rather
  than drawn again.
- A short `docs/brand.md` naming the type pair, the signal tokens already in
  `theme.css` that the brand may use, and where the mark may and may not sit
  (never over a card face).
- The splash the desktop shell shows until the sidecar prints READY, the
  game-over screen and the not-found screen, which are the three places a
  player looks at nothing but the brand.
- Store-page material in the README: screenshots per layout mode and a short
  capture of a turn, since the Steam Deck install is the project's front door
  for a stranger.

## Gate

The icon script regenerates every raster from the one SVG with no hand-drawn
file left in `frontend/public/`; the three brand-only screens have stories
under both layout modes; and the legibility spec covers the wordmark
wherever it sits over art.

## Open questions

- **Today has moved on.** The mark exists: `frontend/public/favicon.svg` is
  the one geometry, `components/lobby/Mark.tsx` restates its paths in
  `currentColor`, and `frontend/scripts/make-icons.mjs` already renders every
  raster in `frontend/public/` and, with `--steam`, the whole
  `desktop/steam/grid/` set from it. What is still missing is a wordmark as a
  file, `docs/brand.md`, and the three brand-only screens. Recommended:
  proceed on the new facts; the first bullet of **The change** narrows to the
  wordmark, and the gate's first clause becomes a regression check that
  already passes.
- **What the wordmark is.** Today it is live text: `make-icons.mjs`'s
  `wordmark()` sets "Commander Blitz" in its `FONT` stack, which resolves
  "Segoe UI" from the host, so the OG card and the Steam art differ by the
  machine that ran the script; the door's `door__word` heading and
  `desktop/splash.html` each set it again in their own CSS. Recommended: an
  outlined-path `frontend/public/wordmark.svg`, inlined by `make-icons.mjs`
  in place of `wordmark()` so every raster is identical on any host, with a
  `Wordmark.tsx` twin beside `Mark.tsx` under the same "edit together" rule,
  used by the door in place of its heading text (keeping an accessible name).
- **The type pair.** No webfont ships; `theme.css` sets the system stack
  "Segoe UI", Inter, system-ui. Recommended: no font is added (the Deck runs
  offline and every byte ships in its package); `docs/brand.md` names the
  outlined wordmark as the display face and the existing stack as the text
  face, and names `--void-0` and `--gold` as the brand's only signal tokens.
- **How many layout modes.** The gate says "both layout modes", but
  [ADR 0025](../adr/0025-phone-is-a-layout-mode-touch-an-input-mode.md) made
  three peers: desktop, handheld and phone. Recommended: a story per mode
  for each brand screen, under the floors `story-layout-audit.mjs` holds.
- **The splash is not a React screen.** `desktop/splash.html` is a static
  file `main.ts` `showSplash` loads before the server exists, so it can have
  no story. Recommended: `make-icons.mjs` writes the mark and wordmark SVG
  into the splash between markers, and the splash's gate is a desktop vitest
  test that its inlined paths match `favicon.svg` and `wordmark.svg`; the
  game-over screen (`GameOverScreen`, which has stories) and `NotFound`
  (which has none) get the per-mode stories.
- **Store-page material.** `docs/images/` holds one door, one lobby and one
  board shot at a single size, taken by hand. Recommended: the screenshots
  per layout mode come from a seeded Playwright script beside
  `make-icons.mjs` so they can be regenerated rather than retaken; the "short
  capture of a turn" is left out of this item, since a video in git has no
  gate and weighs on every clone, and is planned separately if wanted.
- **The legibility clause.** `e2e/legibility.spec.ts` measures card scrims
  and frames, not anything at the door. Recommended: a contrast assertion in
  `legibilityAssert.ts` for the wordmark against the room art behind it at
  the door, in each layout mode; the splash and the rasters sit on flat
  `--void-0` and need none.
- **Is it an ADR.** Recommended: no; "never over a card face" follows from
  [ADR 0011](../adr/0011-the-card-is-the-illustration.md), and
  `docs/brand.md` is the one owner of the rest. One pull request.
