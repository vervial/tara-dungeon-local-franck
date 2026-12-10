# Ranger defaults

New games, the viewer character selector, and the solver CLI default to Ranger.
Explicit character selections remain supported. Existing runs and scenario files
retain their original settings.

This ports the character-default changes from the local integrated checkout to
current main. Its older scenario-retirement proposal is preserved separately
in the historical handoff; newer impossible-scenario proof work already merged
in PR #38 is retained here. No feasibility claim is inferred from the default.

Verify with `mise run check`, `mise run test-browser`, and
`mise run smoke -- --count 60 --difficulty gentle`.
