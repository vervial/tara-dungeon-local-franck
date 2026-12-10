# Balance harness and mechanics tuning

Current 0.4.2 also removes all starter equipment and backpack items. Leather
armor and Wooden shields join the loot pool; only enemy rooms generate floor
loot and hidden caches. Loot is collected after all room enemies are defeated.
This changes seeded generation; historical seed-101 layouts and results must
not be treated as measurements of the new starting conditions.

Mechanics 0.4.1 makes Hard more demanding through ordinary-enemy health,
equipment protection, and beneficial potions. Gentle and standard generation
and combat values are unchanged; the Warden is unchanged on the existing
presets. The new Extremely hard preset adds a further enemy-stat increase over Hard.

## Heavy armor mobility in 0.4.2

On every preset, newly generated Heavy armor has -3 initiative and a mobility
penalty of 3. The latter subtracts from agility (minimum zero) for player dodge
and agility checks, including trap crossing and retreat. It does not change
weapon damage or attack accuracy, and is not counted again in initiative.
Equipment now uses the Hard values on every preset: wooden shield 1 armor,
iron shield 2 armor, Heavy armor 3 armor. Iron shield initiative is -2.
Leather armor gives 1 armor, -1 initiative and a 1-point dodge/check mobility
penalty. Enemy health retains its difficulty differences. Potions now use fixed values
on every preset: heal/poison 10 HP, mana/drain 4 mana, power/weakness +/-2
to Strength, Agility and Intellect for the rest of the episode, stacking
additively. Harmful effects still permit a Vitality save to halve their magnitude.
Historical measurements below describe the previous mechanics, not this change.

## Hard tuning in 0.4.1

| Property | 0.4.0 Hard | 0.4.1 Hard |
| --- | --- | --- |
| Ordinary enemy health | Original generated health after species traits | 150%, rounded up |
| Wooden / iron shield armor | 2 / 3 | 1 / 2 |
| Heavy armor | 4 | 3 |
| Healing and mana potions | Original generated restoration | Half, rounded up |
| Positive power potion | +2 to +4 for 6 rounds | +1 to +2 for 3 rounds |

Leather armor, armor cap, enemy damage, spells, and harmful potions are unchanged.
Scaling happens after the existing random draws, preserving the seeded layout,
loot identities, and potion effects. Scenario overrides still apply afterwards:
the deliberately weakened one-health boss in `pilot-easy-01` remains a test
fixture, not a challenge scenario. Model-facing instructions state the Hard
exceptions without exposing individual potion secrets.

On 5 December 2026, the same offline command ran before and after the change:
`mise run balance -- --strategy tactical --seeds 100 --difficulty hard`.
Each archetype played seeds 0–99 with a 300-action limit; the new result also
passed `--check` without changing the existing gates.

| Archetype | 0.4.0 Hard wins | 0.4.1 Hard wins |
| --- | ---: | ---: |
| Warrior | 33/100 | 4/100 |
| Ranger | 64/100 | 24/100 |
| Mage | 55/100 | 31/100 |
| Battlemage | 23/100 | 3/100 |
| All | 175/400 | 62/400 |

This is a strong difficulty increase, especially for the melee archetypes.
The harness reads evaluator-only information; these results do not establish
DeepSeek performance or calibrated difficulty. No live model run validates
0.4.1 yet. Keep prior 0.4.0 trials separate and retain their original source
for re-execution; recorded playback remains available.

## Extremely hard preset in 0.4.1

Extremely hard starts with the revised Hard preset, then multiplies every enemy's
health and strength by 1.25, rounding up, including the Warden. Hard's 50%
ordinary-health increase applies first. Loot, traps, doors, armor, beneficial
potions, and random draws match Hard for the same seed and archetype. Zero
strength remains zero. Explicit scenario overrides still apply afterwards.

The dashboard, scenario schema, smoke, solver, and balance commands accept
`extremely-hard`. This preset is not a solver claim or a study eligibility label.
There is no calibrated win-rate gate for it; existing gates are unchanged.
The initial offline measurement below used the temporary name `impossible`;
the preset was subsequently renamed `extremely-hard` without changing its rules.

On 5 December 2026, `mise run balance -- --strategy tactical --seeds 100
--difficulty impossible` recorded 7/400 wins: Warrior 0/100, Ranger 3/100,
Mage 4/100, Battlemage 0/100. This demonstrates that the preset is not literally
unwinnable. The 60-episode smoke check completed without invariant failures
(60 deaths); it uses a different policy and a 120-action development cutoff.

## Historical 0.4.0 results

Mechanics 0.4.0 simplifies the dungeon ruleset (13 actions, 4 attributes, 4
archetypes, 5 weapons, 3 spells, floor equipping, and 6 potion outcomes) while
preserving the difficulty curve introduced in 0.3.0. In the scripted tactical
policy over 100 seeds, gentle wins 95.0%, standard 69.8%, and hard 43.8%, and
every archetype now clears standard at 54% or better (Mage rose from 13% in
0.3.0 to 70% in 0.4.0). These are heuristic policy results, not calibrated
difficulty, solvability, or model ability.

## Run it

```sh
mise run balance -- --seeds 100           # full matrix, JSON report
mise run balance -- --seeds 100 --check   # exit 1 if a development gate fails
mise run balance -- --strategy tactical --difficulty hard --seeds 40
```

The harness plays seeds `0..N-1` for each of 4 policies, 4 archetypes, and 4
presets, with a 300-action limit. Policies read evaluator-only state such as
hazards and potion secrets. The report also includes the standard potion mix.

| Policy | Behavior |
| --- | --- |
| brawler | Attacks with the equipped weapon; never heals or loots |
| tactical | Heals by spell or potion below half health, drinks power buffs for the boss, casts when Intellect beats weapon score, floor-equips gear upgrades |
| caster | Casts firebolt or fireball whenever mana allows |
| looter | Tactical, plus searches every room |

Development gates apply to the tactical policy: gentle 80–100%, standard
25–85%, hard 5–60%, and every archetype at least 15% on standard. They flag
regressions only.

## Results (100 seeds)

Commands ran on branch `feature/v04-simplified-mechanics` with 100 seeds. Prior
0.2.0 and 0.3.0 measurements remain below for comparison; 0.4.0 results are not
directly comparable to 0.2.0/0.3.0 pilot trials because the rules and generation
stream changed.

| Preset · policy | 0.2.0 win rate | 0.3.0 win rate | 0.4.0 win rate |
| --- | ---: | ---: | ---: |
| gentle · tactical | 91.3% | 96.0% | 95.0% |
| gentle · brawler | 82.3% | 83.7% | 70.3% |
| standard · tactical | 0.0% | 32.1% | 69.8% |
| standard · looter | 0.6% | 35.7% | 71.3% |
| standard · brawler | 0.0% | 22.1% | 22.3% |
| standard · caster | 0.1% | 10.1% | 50.0% |
| hard · tactical | 0.0% | 8.9% | 43.8% |
| hard · looter | 0.0% | 8.0% | 45.3% |
| hard · brawler | — | — | 9.5% |

Tactical win rate by archetype in 0.4.0 (100 seeds):

| Archetype | Gentle | Standard | Hard |
| --- | ---: | ---: | ---: |
| Warrior | 92% | 66% | 33% |
| Ranger | 98% | 89% | 64% |
| Mage | 97% | 70% | 55% |
| Battlemage | 93% | 54% | 23% |

Standard potion mix in 0.4.0: heal 23.1%, poison 20.1%, drain 15.1%, mana
14.6%, power_down 14.2%, power_up 12.8%.

Gentle smoke (`mise run smoke -- --count 60 --difficulty gentle`): 36 won,
23 dead, 1 active, with no invariant failure (smoke uses a random-walk policy
that does not equip loot or drink potions).

## What changed in 0.4.0

See [v04-simplification-plan.md](v04-simplification-plan.md) for the complete
table. Highlights:

- Cut isolated subsystems (`invisibility`, `reveal`, `defend`, `barrier`,
  `rope`, `lockpick`, `disarm`, `ledge`, enemy `alertness` and `dexterity`).
- Reduced attributes from 7 to 4 (`strength`, `agility`, `vitality`,
  `intellect`), archetypes from 7 to 4, weapons from 10 to 5 (including an
  Intellect-scaling Staff), and spells from 5 to 3.
- Replaced dual hand slots with dedicated `weapon` and `shield` slots and
  enabled direct floor `equip`.
- Consolidated attribute potions into a universal `power` effect (+/−2..4 to
  Strength, Agility, and Intellect for 6 rounds) with Vitality saves on all
  harmful potions.

## Known caveats

- Scripted policies read hidden trap and potion secrets; real agents playing
  from public observations will win less often.
- Ranger leads slightly on standard (89%) and hard (64%) because Agility drives
  weapon damage, dodge, initiative, and trap checks together.
- Pilot bundles recorded under 0.2.0/0.3.0 remain playable in the replay viewer
  but cannot be pooled with 0.4.0 trials.
