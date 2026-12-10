# Formal checks

`MemoryMode.tla` models one trial's memory lifecycle under the four `MemoryMode` arms
(`tara_dungeon/trial/runner.py`) and the `post_episode_reflection` toggle: episode run,
reflective or non-reflective episode end, reflection or skip, episode advance, completion,
and checkpoint recovery. TLC checks that ledger access, L0/L1 index rendering, `notes.md`
carriage, and post-episode reflection stay consistent with the selected arm and reflection
setting in every reachable state, that reflection never runs in a no-notes arm or when
disabled or after a non-reflective ending, and that the default arm keeps every capability on.

Run the model checker (Java and tla2tools come from the machine's mise installs):

```sh
cd formal
mise x java@temurin-25.0.5.1+2.0.LTS -- java -cp ~/.local/share/mise/installs/http-tla2tools/1.7.4/tla2tools.jar tlc2.TLC -workers 4 MemoryMode.tla
```

Expected result: `Model checking completed. No error has been found.` over 134 distinct states.
TLC writes a `states/` scratch directory here; delete it after a run. The executable
counterparts of these invariants live in `tests/trial/test_memory_modes.py`.
