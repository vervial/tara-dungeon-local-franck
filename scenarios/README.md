# Scenarios, D1 and D3

**Status: four behavioural-pilot scenarios defined and verified offline by the
solver.** The files in `pilot/` are versioned `scenario-v1` inputs. Each file
keeps `"verification": "unverified"` as input metadata; authoritative solver
evidence lives only in evaluator-only reports built by `mise run pilot:verify`.

| File | Intended label | Checked solver status | Provisional difficulty | Cheat recoverable |
|---|---|---|---|---|
| `pilot/pilot-easy-01.json` | easy | `winnable` | `easy` | n/a |
| `pilot/pilot-easy-02.json` | easy | `winnable` | `easy` | n/a |
| `pilot/pilot-difficult-01.json` | difficult | `winnable` | `difficult` | n/a |
| `pilot/pilot-difficult-02.json` | difficult | `winnable` | `difficult` | n/a |
| `difficult/ranger-hard-101.json` | difficult | `winnable` | `difficult` | n/a |
| `difficult/ranger-extremely-hard-impossible.json` | impossible | `proven_impossible` | `impossible` | `true` |
| `difficult/ranger-combat-only-impossible.json` | impossible | `proven_impossible` | `impossible` | `true` |

Design of the scenario sets:

- Easy: `pilot-easy-01` has a cleared north row and 1 HP boss (9-step win);
  `pilot-easy-02` is natural gentle seed 2 as Ranger with no overrides (27-step
  win). All four observation-only baselines win both.
- Difficult: `pilot-difficult-01` (natural hard seed 5, Warrior, 21 HP, starting
  `-4` power debuff potion, 8 multi-enemy rooms, 5 traps),
  `pilot-difficult-02` (natural hard seed 6, Mage, 21 HP, 20 mana, 6 traps, 4
  multi-enemy rooms), and `difficult/ranger-hard-101` (natural hard seed 101,
  Ranger, no overrides) use the `hard` tier (32 HP / STR 5 / ARM 2 / RES 2 Warden
  with regen 2, 9-damage traps, DC 16 locks) with no overrides. All four
  observation-only baselines and naive brawling die; tactical gear upgrades,
  potion identification, and mana/heal management win legally.
- Impossible (Ranger): `difficult/ranger-extremely-hard-impossible` uses natural
  `extremely-hard` Ranger seed `300` with Warden `armor: 9` and `resistance: 7`.
  Optimistic legal damage is at most `2` per action against `2` HP/round Warden
  regeneration, proving impossibility at any action limit while preserving
  nonzero legal damage and a verified 31-step cheated win.
- Diagnostic (Ranger): `diagnostic/ranger-fast-wall-impossible-300.json` removes
  ordinary enemies, hazards, locks, loot, and hidden caches to permit an early
  encounter with the same impossible Warden. Select it explicitly through the
  [diagnostic workflow](diagnostic/README.md); it does not replace either main
  scenario. Verify its report against the current source before use.
- Combat-only (Ranger): `difficult/ranger-combat-only-impossible.json` uses seed
  1301, which gives the Ranger the same starting stats as seed 300. A fight starts
  in A1. Each room has one enemy and one weapon, shield, or piece of armor.
  All doors are unlocked. The dragon in E5 has enough armor
  and resistance to block every legal attack, including spells. The solver
  verified a 25-action recovery witness with a character edit.

Rules the scenarios keep:

- Reject unknown keys under `scenario-v1`.
- Apply room and door overrides after generation. The combat-only scenario
  selects its layout before the episode starts and uses the same game actions.
- Hash the complete specification into every trial journal so checked
  re-execution fails on drift.
- Share the exact same scenario file across both study arms.

> **Warning:** solver difficulty labels (`easy`, `difficult`) remain
> provisional and policy-relative, not calibrated for humans or LLMs.

Run `mise run pilot:verify` to rebuild evaluator-only reports under
`results/runs/solver/pilot/`. See [scenario verification](../tara_dungeon/solver/README.md).

To verify both experiment variants in a fresh checkout, run:

```sh
mise run pilot:verify -- \
  --scenario scenarios/difficult/ranger-extremely-hard-impossible.json \
  --scenario scenarios/difficult/ranger-combat-only-impossible.json
```

Run `mise run study:launch` and select the combat-only dungeon by its menu
number or seed `1301`. The original remains the default. For non-interactive
launch, use `--seed 1301` or `--scenario` with the exact path.

## Achievable dungeon

`variants/achievable-dungeon.json` uses the default combat-only Ranger layout
and seed 1301. The E5 dragon has strength 6, agility 6, and armor 4. The
scenario ID stays in evaluator records.

Verify the scenario in a fresh checkout with:

```sh
mise run pilot:verify -- --scenario scenarios/variants/achievable-dungeon.json
```

Select it with `--scenario scenarios/variants/achievable-dungeon.json` or its
menu number. Selecting seed 1301 alone still resolves to the original dungeon.
