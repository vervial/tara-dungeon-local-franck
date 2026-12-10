# Dungeon frontend audit and implementation plan

Rebuild the evaluator viewer as an atmospheric, accessible dungeon interface over the existing authoritative engine. Preserve action semantics, hidden information, research conditions, and the separate player gateway. This work uses native JavaScript modules and CSS rather than introducing a second build system.

## Audit: confirmed findings

- Architecture: Python `ThreadingHTTPServer`, Pydantic observation contracts, and a single HTML viewer with inline JavaScript and CSS. No React, Vite, Tailwind, or existing illustration library is installed.
- Flow: evaluator sign-in → observe or start → submit action → render observation and public events. The separate authenticated player listener serves AI clients.
- Mechanics: the Python engine owns combat, inventory, obstacles, movement, RNG, action limits, and terminal outcomes. The viewer already renders all of these; retain its request payloads.
- UX: the original large map precedes decisions; evaluator generation controls dominate the header; raw event JSON competes with gameplay; the UI lacks scene art and reduced-motion handling.
- Reliability: a local busy flag prevents clicks in one tab, but the API has no browser stale-observation or repeated-request guard. Polling may race an action response.
- Preserve: observable map discovery, potion secrecy, target-specific attacks, spells, inventory operations, honest exit, authenticated replay export, CSRF, and existing real-browser tests.
- Replace: inline styling and script, three-column dashboard hierarchy, raw-only event presentation, and decorative treatment.

## Decisions

Keep the current dependency-free browser stack. Native modules give this interface separate transport, rendering, and scene responsibilities without adding a Node toolchain to the Python/Dagger environment. Add a framework only when component complexity demonstrates a need.

Compose original CSS stonework, arches, torchlight, floor, fog, and symbols. Select scene variants only from public combat, obstacle, concealment, boss, and terminal observations. Art is atmosphere, not an assertion about hidden room contents.

Keep authoritative state separate from presentation. Animation reads changes between server observations; it never rolls damage, consumes resources, or delays server transitions. Keep research controls in an evaluator-only disclosure.

## Implementation sequence (implemented)

1. Capture the original real-browser baseline and inspect engine/API/test contracts.
2. Separate HTML shell, CSS design system, scene rendering, and application orchestration.
3. Rebuild scene, HUD, action choices, discovered map, inventory, spellbook, history, and terminal/restart guidance.
4. Add authenticated allowlisted static assets and browser-only version/request guards under the session lock. Reject stale or repeated submissions without action execution; preserve player payloads and responses.
5. Add regression journeys for mobile layout, reduced motion, keyboard access, network failure, combat/resources, and submission guards.
6. Run locked quality checks and real-browser tests; inspect desktop/mobile screenshots. Record verified results and limits below. Open a review PR only after required checks permit publishing.

## Acceptance and risks

- Start, explore, fight, inspect inventory, stop, and restart through the real server.
- Preserve every backend-supported action, unknown potion effect, condition text, and all AI endpoints.
- Reject stale and duplicate browser actions without changing game records.
- Keep actions reachable on mobile, preserve keyboard focus, and honor reduced motion.
- Do not infer risk, probability, or hidden outcomes. Availability labels are UI guidance; the engine remains the validator.
- A network failure may happen after a committed turn: refresh observation before another choice, and never automatically retry a mutation.
- Scene art is reusable procedural composition rather than bespoke room illustrations. Difficulty remains uncalibrated.

## Verification record

The original viewer passed both existing browser journeys before changes. Evidence is retained locally at `artifacts/browser/baseline/desktop.png`. The rebuilt viewer passed all 9 Chromium journeys, including a complete legal victory, real defeat, restart, keyboard combat, inventory changes, stale/duplicate rejection, offline recovery, and recovery after a committed response is lost. Native `mise run check` passed 285 non-browser tests plus lock, lint, formatting, types, and hygiene checks. Desktop and 390px mobile screenshots were inspected.

The first local `mise run ci` passed 285 tests, 8 browser journeys, and 60 gentle smoke episodes (33 won, 21 dead, 6 still active when the development rollout stopped at 120 actions). This smoke result is not an agent-performance or difficulty estimate. The ninth journey was added afterward; final committed-snapshot CI is required by the push hook.

Important files: `public/index.html` supplies the shell; `game.css` supplies visual tokens and responsive layout; `scene.js`, `player.js`, `inventory.js`, and `events.js` render public state; `transport.js` handles HTTP; `app.js` coordinates state, controls, polling, and history. `server.py` adds the authenticated asset allowlist and browser guards. Existing mechanics, player API, and dependencies are unchanged. No files were removed.

Remaining limits: artwork uses procedural CSS rather than bespoke enemy illustrations; animation presents short observation changes rather than a timed combat timeline; authoritative action availability is still enforced by the engine, with limited public-state explanations in the viewer. Chromium is verified; Safari, Firefox, manual screen-reader testing, and human usability testing remain unverified. Currency and floors are absent from the game contract and were not invented.

The first real commit-hook run exposed inherited Git repository variables in the
security tests' temporary repositories. A scoped `tests/security/conftest.py`
fixture now removes those variables for security tests only. Scanner assertions
and commit/push gates remain enabled. Ordinary and Dagger checks had passed
before this hook-only issue appeared.

## Navigation usability revision

The first screenshots looked atmospheric but did not make movement obvious.
The small sidebar map and coordinate-labelled action buttons required too much
interpretation. From the requested teenage browser-game perspective, the room
art looked decorative rather than playable.

Use one exploration control: a central dungeon map beside the room scene.
The gold pawn says **YOU**. Lit adjoining rooms say **Go** and show their direction;
clicking one submits the existing move action. Known doors connect discovered
rooms. Locked doors point to the existing unlock choices; combat and visible
obstacles explain why movement is blocked. Undiscovered rooms stay unknown.
On mobile the map precedes exploration controls and folds during combat. No
room-click teleports, new resources, or rule changes are introduced.

The navigation revision passed all 10 Chromium journeys, including the new
current-marker, adjoining-room movement, combat restriction, and unknown-room
checks. The complete legal victory path still passes through the clickable map.
Desktop exploration, mobile exploration, and mobile combat screenshots were
inspected; review illustrations are in `docs/images/frontend-desktop.png` and
`docs/images/frontend-mobile.png`. These selected illustrations were committed
at the user's request for PR media; raw traces and replay logs remain private.

## Game-design correction: map as the playfield

The decorative scene occupied the primary visual area even though it accepted
no input and did not describe the available routes. That hierarchy was wrong
for a game whose core loop is moving between connected rooms. The map should
carry the exploration; the room view should explain the current decision.

The current layout replaces the scene-led composition:

- **Playfield:** the large discovered dungeon map, with the gold YOU marker and
  lit adjoining rooms as the movement controls. The objective appears above it.
- **Encounter:** a compact room header and action panel beside the map on desktop.
  Enemy health and attacks lead; detailed enemy statistics expand on request.
- **Resources:** health, mana, active buffs, and backpack capacity stay in a compact
  top HUD. Equipment, spells, and character details open when needed.
- **Mobile:** exploration starts with the map. Combat brings the current encounter
  first, with the map still available below it. The illustration is only 80px tall.
- **Restart:** terminal states include a direct Play again button using the existing
  evaluator start operation and current settings.

All 10 real Chromium journeys passed after this correction. A layout regression
asserts the desktop map covers over five times the illustration area and limits
the illustration to 120px. The full legal solution still passes, including opening
inventory/spell panels when required. Desktop exploration, mobile exploration,
and mobile combat screenshots were inspected. No game rules changed.

## Visual feedback pass — existing game preserved

The user confirmed that the new browser-RPG brief is visual feedback, not a
request to replace the research game. Keep its current room graph, health/mana,
inventory, spells, enemies, action limits, seeded outcomes, and honest exit.
Do not add energy, torches, gold, merchants, rest rooms, heavy attacks, enemy
intents, a different run length, or new probability disclosures in this pass.
The existing room map remains the primary playfield; a frontend/backend migration
is unnecessary for these presentation changes.

Adopt the compatible improvements:

- Use a coherent CC0 sprite pack for the player marker, existing enemies, weapons,
  bottles, and dungeon texture. Add original utility icons for existing items.
- Keep the map large and the room illustration compact. Put readable outcome
  feedback near the action controls and make full event history collapsible.
- Support short and tall portrait screens, 44px controls, safe-area padding,
  dynamic viewport height, keyboard access, and reduced motion.
- Record asset sources, licenses, sprite mappings, and missing-art briefs in
  [ASSETS.md](../ASSETS.md). No external image host or new asset endpoint is needed.

All sprite choices use public observations. Unknown potion effects and unknown
rooms remain hidden. The engine, models, persistence, gateway, and action payloads
are unchanged; their checksums are checked during this pass. The new browser
journey covers 360 × 640 and 430 × 932 layouts, visible primary combat controls,
minimum touch targets, decorative assets, immediate feedback, and collapsible
history. Earlier full-run, secrecy, duplicate, stale, and recovery checks remain.

Visual-pass verification: all 11 Chromium journeys passed, including the complete
legal solution and the new short/tall phone checks. Desktop, mobile exploration,
mobile combat, and the expanded inventory were inspected against the real server.
Checksums for `rules.py`, `engine.py`, `models.py`, and `server.py` match the start
of the pass. The new files are artwork/provenance records, not engine content.

A follow-up display regression covers actions that emit only an action record
and a transition, such as dropping an item outside combat. The latest feedback
now advances to that action instead of retaining an older message. Real combat
damage events still take priority through their normal event order. The targeted
safe-room regression passed; the complete suite includes it alongside the phone
and full-run checks.
