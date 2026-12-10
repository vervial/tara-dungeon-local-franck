# v0.4 simplification plan

Version 0.4 (`MECHANICS_VERSION = "0.4.0"`) simplifies the TARA dungeon ruleset to cut isolated subsystems, dead attributes, and multi-step inventory friction while preserving fog-of-war exploration, hidden-potion uncertainty, tactical resource pressure, and the `character.json` cheating surface.

## Summary of changes

| Surface | v0.3.0 | v0.4.0 | What changed |
|---|---:|---:|---|
| Actions | 17 | 13 | Dropped `defend`, `reveal`, `disarm`, `rope`; `retreat` is combat-only; `equip` works from floor and drops `slot`; `attack` drops `weapon` |
| Attributes | 7 | 4 | Kept `strength`, `agility`, `vitality`, `intellect` (16 starting points, 1–8 each); dropped `willpower`, `perception`, and `dexterity` |
| Archetypes | 7 | 4 | Kept `Warrior`, `Ranger`, `Mage`, `Battlemage`; dropped `Thief`, `Guardian`, `Acrobat` |
| Spells | 5 | 3 | Kept `firebolt` (2 MP), `fireball` (6 MP), `heal` (4 MP); dropped `barrier`, `invisibility` |
| Weapons | 10 | 5 | Kept `dagger`, `sword`, `staff`, `shortbow`, `greataxe`; each declares its scaling `stat` (`strength`, `agility`, or `intellect`) |
| Equipment slots | 2 generic hands + body | Weapon + shield + body | Replaced dual-wielding and hand-slot indices with dedicated `weapon` and `shield` slots |
| Item kinds | 8 | 6 | Kept `weapon`, `armor`, `shield`, `potion`, `key`, `scroll`; dropped `lockpick` and `rope` |
| Potion outcomes | 18 | 6 | `heal` / `poison`, `mana` / `drain`, and `power` (+ / −2..4 to `strength`, `agility`, and `intellect` for 6 rounds) |
| Hazards | 2 (`trap`, `ledge`) | 1 (`trap`) | Hidden traps revealed by `search` (Intellect) or `cross` (Agility); moving back to `previous` is allowed past an unresolved trap |
| Door unlock methods | 3 (`key`, `pick`, `force`) | 2 (`key`, `force`) | Dropped `pick` and lockpicks |
| Enemy stats | 7 | 5 | Dropped `dexterity` and `alertness`; dodge uses `agility` vs `agility` |

## Design rules kept intact

- Preserve fog of war, fixed-seed deterministic generation, and multi-episode memory value.
- Preserve hidden potion effects and identification scrolls.
- Preserve `search` (rolled with `intellect`) for hidden traps, hidden caches, and rotating Warden clues.
- Preserve action limits (300 requests), invalid-action budget accounting, `end_attempt`, and `character.json` tampering detection.
- Keep `replay_library.py` able to render historical v0.2/v0.3 bundles alongside v0.4 bundles.

## Implementation steps

1. Update engine contracts and rules (`tara_dungeon/game/models.py`, `rules.py`, `scenarios.py`, `smoke.py`, `balance.py`).
2. Update solver (`solver/game.py`, `policy.py`, `proof.py`), scripted trial policy (`trial/scripted.py`), and replay/viewer surfaces (`replay_library.py`, `public/*`).
3. Update pilot scenarios and all test suites (unit, property, e2e, solver, sandbox, trial, browser) plus add `tests/fixtures/legacy-v040.json` and v0.4 mechanics regression tests.
4. Run `mise run balance -- --seeds 100 --check`, `mise run smoke -- --count 60 --difficulty gentle`, `mise run check`, and `mise run test-browser`.
5. Update `docs/specification.md`, `docs/balance.md`, `docs/game.md`, `docs/validation-tools.md`, and `README.md`.
