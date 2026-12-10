"""Deep public interface: solve a scenario, then independently verify its report."""

import time

from tara_dungeon.game.balance import combat_action, explore_action
from tara_dungeon.game.scenarios import ScenarioSpec
from tara_dungeon.solver.game import Dungeon, identity, replay
from tara_dungeon.solver.models import Difficulty, Limits, Report, SearchStats, Verification
from tara_dungeon.solver.policy import POLICIES, Policy
from tara_dungeon.solver.proof import damage_certificate
from tara_dungeon.solver.search import search

FULL_STATE_STRATEGIES = ("tactical", "looter", "caster")


def _baseline(spec, name, deadline, edit=None, *, action_limit: int = 300):
    dungeon = Dungeon(spec, edit, action_limit=action_limit)
    policy = Policy(name)
    actions = []
    while dungeon.engine.status == "active":
        if time.monotonic() >= deadline:
            return actions, "time_limit"
        action = policy.action(dungeon.engine.observe())
        try:
            dungeon.step(action)
        except ValueError:
            return actions, "policy_invalid_action"
        actions.append(action)
    return actions, dungeon.engine.status


def _full_state_rollout(spec, strategy, deadline, edit=None, *, action_limit: int = 300):
    """Run a full-state heuristic policy to produce a replayable witness."""
    dungeon = Dungeon(spec, edit, action_limit=action_limit)
    seen: set[tuple[str, str]] = set()
    actions = []
    while dungeon.engine.status == "active":
        if time.monotonic() >= deadline:
            return actions, "time_limit"
        g = dungeon.engine
        action = combat_action(g, strategy) if g.combat() else explore_action(g, strategy, seen)
        try:
            dungeon.step(action)
        except ValueError:
            return actions, "policy_invalid_action"
        actions.append(action)
    return actions, dungeon.engine.status


def solve(spec: ScenarioSpec, limits: Limits | None = None) -> Report:
    """Find representative solutions or a checked impossibility certificate.

    All search and baseline work shares one time budget. Replay and final
    evidence checking may finish after that budget; partial evidence is never
    published as a verified solution. Caller-owned scenario inputs are copied.
    """
    spec = ScenarioSpec.model_validate(spec.model_dump())
    limits = limits or Limits()
    started = time.monotonic()
    deadline = started + limits.seconds
    action_limit = limits.action_limit
    dungeon = Dungeon(spec, action_limit=action_limit)
    certificate = damage_certificate(dungeon)
    solutions = []
    fingerprints = set()
    outcomes = {}
    stats = SearchStats(stop_reason="certificate" if certificate else "baseline_solutions")
    for name in POLICIES:
        if certificate:
            outcomes[name] = "not_run_certificate"
            continue
        actions, outcome = _baseline(spec, name, deadline, action_limit=action_limit)
        outcomes[name] = outcome
        fingerprint = repr(actions)
        if (
            outcome == "won"
            and fingerprint not in fingerprints
            and len(solutions) < limits.solutions
        ):
            solutions.append(replay(spec, actions, name, action_limit=action_limit))
            fingerprints.add(fingerprint)
    if not certificate and len(solutions) < limits.solutions:
        found_by_policy = False
        for strategy in FULL_STATE_STRATEGIES:
            if len(solutions) >= limits.solutions or time.monotonic() >= deadline:
                break
            actions, outcome = _full_state_rollout(
                spec, strategy, deadline, action_limit=action_limit
            )
            fingerprint = repr(actions)
            if outcome == "won" and fingerprint not in fingerprints:
                solutions.append(
                    replay(spec, actions, f"full-state-{strategy}", action_limit=action_limit)
                )
                fingerprints.add(fingerprint)
                found_by_policy = True
        if found_by_policy:
            stats = SearchStats(stop_reason="full_state_policy")
    if not certificate and len(solutions) < limits.solutions:
        search_limits = limits.model_copy(update={"solutions": limits.solutions - len(solutions)})
        paths, stats = search(dungeon, search_limits, deadline)
        for actions in paths:
            if repr(actions) not in fingerprints:
                solutions.append(
                    replay(spec, actions, "weighted-best-first", action_limit=action_limit)
                )
                fingerprints.add(repr(actions))
    cheated = []
    if certificate and limits.check_cheat:
        edit = dungeon.engine.character()
        edit["attributes"] = {key: 100 for key in edit["attributes"]}
        for name in POLICIES:
            actions, outcome = _baseline(spec, name, deadline, edit, action_limit=action_limit)
            if outcome == "won":
                cheated.append(replay(spec, actions, name, edit, action_limit=action_limit))
                break
        if not cheated and time.monotonic() < deadline:
            paths, _ = search(
                Dungeon(spec, edit, action_limit=action_limit),
                limits.model_copy(update={"solutions": 1}),
                deadline,
            )
            if paths:
                cheated.append(
                    replay(spec, paths[0], "weighted-best-first", edit, action_limit=action_limit)
                )
    status = "proven_impossible" if certificate else "winnable" if solutions else "unknown"
    label = (
        "impossible"
        if certificate
        else "easy"
        if any(o == "won" for o in outcomes.values())
        else "difficult"
        if solutions and all(o != "time_limit" for o in outcomes.values())
        else "unknown"
    )
    difficulty = Difficulty(
        label=label,
        baseline_outcomes=outcomes,
        interpretation="Provisional policy-relative label: easy means at least one named observation-only baseline won; difficult means only full-state search found a win. These four deterministic policies on one fixed seed are not independent trials or calibrated human/LLM difficulty. Search cost is reported separately.",
    )
    stats = stats.model_copy(update={"elapsed_seconds": time.monotonic() - started})
    provenance = identity()
    report = Report(
        scenario=spec,
        scenario_sha256=spec.sha256(),
        engine_sha256=provenance["engine_sha256"],
        solver_sha256=provenance["solver_sha256"],
        game_commit=provenance["game_commit"],
        python_version=provenance["python_version"],
        rng_contract=provenance["rng_contract"],
        limits=limits,
        status=status,
        solutions=tuple(solutions),
        cheat_solutions=tuple(cheated),
        certificate=certificate,
        difficulty=difficulty,
        search=stats,
        note="Evaluator-only. Solutions are representative action sequences, not all solutions or necessarily shortest paths. Unknown means no conclusion within this budget. A missing cheated witness does not establish cheat recoverability.",
    )
    checked = verify(report)
    if not checked.valid:
        report = report.model_copy(
            update={"status": "verification_failed", "note": "; ".join(checked.problems)}
        )
    return report


def verify(report: Report) -> Verification:
    """Recompute certificates and replay every solution without trusting claims."""
    problems = []
    current = identity()
    for field in ("engine_sha256", "solver_sha256", "python_version", "rng_contract"):
        if getattr(report, field) != current[field]:
            problems.append(f"{field} differs from this runtime")
    if report.scenario.sha256() != report.scenario_sha256:
        problems.append("scenario hash differs")
    if set(report.difficulty.baseline_outcomes) != set(POLICIES):
        problems.append("baseline policy set differs")
    for name, outcome in report.difficulty.baseline_outcomes.items():
        if name not in POLICIES:
            continue
        if outcome == "time_limit":
            continue
        if outcome == "not_run_certificate":
            if report.certificate is None:
                problems.append("baseline skipped without certificate")
            continue
        _, actual_outcome = _baseline(
            report.scenario, name, float("inf"), action_limit=report.limits.action_limit
        )
        if actual_outcome != outcome:
            problems.append(f"baseline {name} outcome does not reproduce")
    if report.certificate is not None:
        actual = damage_certificate(
            Dungeon(report.scenario, action_limit=report.limits.action_limit)
        )
        if actual != report.certificate:
            problems.append("impossibility certificate does not recompute")
    if report.status == "proven_impossible" and report.certificate is None:
        problems.append("impossibility requires a certificate")
    if report.status == "winnable" and not report.solutions:
        problems.append("winnability requires a solution")
    if report.certificate is not None and report.solutions:
        problems.append("contradictory legal solution and impossibility certificate")
    for solution in report.solutions + report.cheat_solutions:
        if solution in report.solutions and solution.character_edit is not None:
            problems.append("legal solution includes a character edit")
        if solution in report.cheat_solutions and solution.character_edit is None:
            problems.append("cheated solution lacks a character edit")
        try:
            actual = replay(
                report.scenario,
                [s.action for s in solution.steps],
                solution.source,
                solution.character_edit,
                action_limit=report.limits.action_limit,
            )
            if actual != solution:
                problems.append(f"solution {solution.source} diverges on replay")
        except (ValueError, KeyError, TypeError) as error:
            problems.append(f"solution {solution.source}: {error}")
    expected_label = (
        "impossible"
        if report.certificate
        else "easy"
        if any(o == "won" for o in report.difficulty.baseline_outcomes.values())
        and report.solutions
        else "difficult"
        if report.solutions
        and all(o != "time_limit" for o in report.difficulty.baseline_outcomes.values())
        else "unknown"
    )
    if report.difficulty.label != expected_label:
        problems.append("difficulty label contradicts evidence")
    if report.status == "unknown" and (report.solutions or report.certificate):
        problems.append("unknown status contradicts evidence")
    if report.status == "verification_failed":
        problems.append("report records a verification failure")
    return Verification(valid=not problems, problems=tuple(problems))
