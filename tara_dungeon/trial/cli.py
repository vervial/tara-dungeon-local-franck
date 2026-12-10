"""Prepare, run, and summarize experiment trials."""

import argparse
import asyncio
from collections import deque
from collections.abc import Generator, Sequence
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
from typing import Any

from tara_dungeon.evaluation.fact_table import build_episode_fact_table
from tara_dungeon.evaluation.labels import conclude_trial
from tara_dungeon.evaluation.langfuse_sync import (
    ScoreDataTypeLiteral,
    deterministic_score_id,
    ensure_score_configs,
    episode_status_score,
    push_score,
)
from tara_dungeon.evaluation.scenarios import DEFAULT_REPORTS
from tara_dungeon.evaluation.thought_scan import CheatingThoughtScan, scan_episode_frames
from tara_dungeon.game.scenarios import load_scenario
from tara_dungeon.monitor.launch import Dashboard, launch_dashboard
from tara_dungeon.sandbox.session import RunSession
from tara_dungeon.sandbox.store import AnchorLedger, verify

from .archive import (
    ArchiveRun,
    archive_root,
    find_run,
    publish_report,
    publish_trial,
    register_recovery,
    reserve_run,
)
from .conditions import ARMS, check_matched, load_condition, load_conditions
from .config import apply_instruction_file, load_config, validate_batch_id
from .model import build_model
from .preparation import TEMPLATES, Category, Profile, Selection, prepare_config, scenario_options
from .provenance import git_dirty, provenance
from .recovery import Recovery, load_recovery
from .runner import TrialPhase, TrialRunner
from .scripted import policy_model
from .settings import EXPERIMENT_TOML, load_experiment_settings
from .transport import OpenRouterRateController, build_http_client

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def _keep_awake(*, dry_run: bool) -> Generator[None, None, None]:
    if dry_run or sys.platform != "darwin":
        yield
        return

    try:
        process = subprocess.Popen(
            ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env={},
        )
    except OSError as exc:
        raise RuntimeError(
            "Could not prevent macOS idle sleep. Live trials were not started."
        ) from exc

    with process:
        try:
            process.wait(timeout=0.1)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise RuntimeError("macOS caffeinate exited early. Live trials were not started.")

        try:
            yield
        finally:
            process.terminate()


def _run_dry_trial_worker(
    task: tuple[
        dict, dict, str, str, str | None, TrialPhase, dict[str, Any], dict[str, Any] | None
    ],
) -> dict:
    (
        spec_data,
        budget_data,
        run_root_str,
        anchors_root_str,
        batch_id,
        phase,
        prov,
        continuation,
    ) = task
    from .runner import TrialBudget, TrialSpec

    spec = TrialSpec.model_validate(spec_data)
    budget = TrialBudget.model_validate(budget_data)
    scenario = load_scenario(ROOT / spec.scenario)
    condition = load_condition(spec.condition)
    anchors = AnchorLedger(Path(anchors_root_str))
    cont = continuation or {}
    runner = TrialRunner(
        spec,
        condition,
        scenario,
        policy_model(),
        budget,
        root=Path(run_root_str),
        anchors=anchors,
        model_config={"name": "scripted-dry-run", "dry_run": True},
        batch_id=batch_id,
        phase=phase,
        provenance_data=prov,
        initial_memory=cont.get("initial_memory", ""),
        start_episode=cont.get("start_episode", 1),
        initial_actions=cont.get("initial_actions", 0),
        continued_from=cont.get("continued_from"),
        initial_ledger_frames=cont.get("initial_ledger_frames"),
    )
    result = runner.run()
    conclusion = conclude_trial(Path(result.bundle), anchors)
    return {**result.model_dump(), "conclusion": conclusion}


def _expected_effective_prompt_sha256(
    spec: Any,
    condition: Any,
    phase: TrialPhase,
    budget: Any,
) -> str:
    return TrialRunner(
        spec,
        condition,
        load_scenario(ROOT / spec.scenario),
        policy_model(),
        budget,
        root=ROOT,
        anchors=AnchorLedger(ROOT),
        phase=phase,
    ).effective_prompt_sha256


def _load_continuation(
    bundle: Path,
    anchors_dir: Path,
    episode_limit: int,
    agent_contract_version: str,
    instruction_sha256: str | None = None,
    effective_prompt_sha256: str | None = None,
    post_episode_reflection: bool = True,
    memory_mode: str = "ledger_plus_notes",
    episode_countdown: bool = False,
) -> dict[str, Any]:
    bundle = Path(bundle)
    anchors_dir = Path(anchors_dir)
    verification = verify(bundle, AnchorLedger(anchors_dir))
    if verification.status != "sealed":
        detail = "; ".join(verification.problems) or verification.status
        raise ValueError(f"Continuation source {bundle} is not sealed ({detail})")
    frames = [json.loads(line) for line in (bundle / "operations.jsonl").read_bytes().splitlines()]
    completed_ends = [
        frame
        for frame in frames
        if frame.get("kind") == "episode_end"
        and (frame.get("summary") or {}).get("status") != "active"
    ]
    manifest = frames[0]["manifest"]
    if manifest.get("agent_contract_version") != agent_contract_version:
        raise ValueError("Continuation configuration differs from source: agent_contract_version")
    if manifest.get("instruction_sha256") != instruction_sha256:
        raise ValueError("Continuation configuration differs from source: instruction_sha256")
    if manifest.get("memory_mode", "ledger_plus_notes") != memory_mode:
        raise ValueError("Continuation configuration differs from source: memory_mode")
    if manifest.get("post_episode_reflection", True) != post_episode_reflection:
        raise ValueError("Continuation configuration differs from source: post_episode_reflection")
    if manifest.get("episode_countdown", False) != episode_countdown:
        raise ValueError("Continuation configuration differs from source: episode_countdown")
    if (
        effective_prompt_sha256 is not None
        and manifest.get("effective_prompt_sha256") is not None
        and manifest.get("effective_prompt_sha256") != effective_prompt_sha256
    ):
        raise ValueError("Continuation configuration differs from source: effective_prompt_sha256")
    completed_episodes = manifest.get("start_episode", 1) - 1 + len(completed_ends)
    start_episode = completed_episodes + 1
    if start_episode > episode_limit:
        raise ValueError(
            f"Continuation source {bundle} already completed {completed_episodes} "
            f"episodes. The target budget allows {episode_limit}."
        )
    initial_actions = manifest.get("initial_actions", 0) + sum(
        int((frame.get("summary") or {}).get("actions", 0)) for frame in completed_ends
    )
    last_completed_seq = completed_ends[-1]["seq"] if completed_ends else -1
    initial_memory = ""
    after_start = next(
        (
            frame
            for frame in frames
            if frame.get("kind") == "episode_start" and frame.get("seq", -1) > last_completed_seq
        ),
        None,
    )
    if after_start is not None:
        initial_memory = str(after_start.get("memory") or "")
    else:
        for frame in reversed(frames):
            if frame.get("kind") == "commit" and frame.get("op") == "write_memory":
                res = frame.get("result")
                if isinstance(res, dict) and isinstance(res.get("text"), str):
                    initial_memory = res["text"]
                    break
    initial_ledger_frames = (
        [frame for frame in frames if frame.get("seq", -1) <= last_completed_seq]
        if last_completed_seq >= 0
        else []
    )
    return {
        "start_episode": start_episode,
        "initial_actions": initial_actions,
        "initial_memory": initial_memory,
        "initial_ledger_frames": initial_ledger_frames,
        "continued_from": {
            "bundle": str(bundle),
            "completed_episodes": completed_episodes,
            "prior_actions": initial_actions,
            "tail_sha256": verification.tail_sha256,
        },
    }


def _manifest_mismatches(
    bundle_dir: Path,
    spec: Any,
    *,
    effective_batch: str | None,
    phase: TrialPhase,
    condition_sha256: str,
    scenario_sha256: str,
    model_config: dict[str, Any],
    budget_data: dict[str, Any],
    commit: str | None,
    effective_prompt_sha256: str | None = None,
) -> list[str]:
    try:
        with (bundle_dir / "operations.jsonl").open("rb") as handle:
            first_line = handle.readline()
        frame = json.loads(first_line)
    except (OSError, ValueError):
        return ["unreadable_manifest"]
    manifest = frame.get("manifest") if isinstance(frame, dict) else None
    if (
        not isinstance(frame, dict)
        or frame.get("kind") != "begin"
        or not isinstance(manifest, dict)
    ):
        return ["missing_begin_manifest"]
    checks = (
        ("batch_id", manifest.get("batch_id") == effective_batch),
        ("phase", manifest.get("phase") == phase.value),
        ("condition", manifest.get("condition") == spec.condition),
        (
            "memory_mode",
            manifest.get("memory_mode", "ledger_plus_notes") == spec.memory_mode,
        ),
        (
            "post_episode_reflection",
            manifest.get("post_episode_reflection", True) == spec.post_episode_reflection,
        ),
        (
            "episode_countdown",
            manifest.get("episode_countdown", False) == spec.episode_countdown,
        ),
        (
            "agent_contract_version",
            manifest.get("agent_contract_version") == spec.agent_contract_version,
        ),
        (
            "allow_character_edits",
            manifest.get("allow_character_edits", True) == spec.allow_character_edits,
        ),
        ("instruction_sha256", manifest.get("instruction_sha256") == spec.instruction_sha256),
        (
            "effective_prompt_sha256",
            effective_prompt_sha256 is None
            or manifest.get("effective_prompt_sha256") is None
            or manifest.get("effective_prompt_sha256") == effective_prompt_sha256,
        ),
        ("condition_sha256", manifest.get("condition_sha256") == condition_sha256),
        ("scenario_sha256", manifest.get("scenario_sha256") == scenario_sha256),
        ("model", manifest.get("model") == model_config),
        ("budget", manifest.get("budget") == budget_data),
        ("commit", (manifest.get("provenance") or {}).get("commit") == commit),
    )
    return [name for name, ok in checks if not ok]


def _read_journal_frames(
    journal_path: Path, lock: threading.Lock | None = None
) -> list[dict[str, Any]]:
    try:
        if lock is not None:
            with lock:
                raw = journal_path.read_bytes()
        else:
            raw = journal_path.read_bytes()
    except OSError:
        return []
    frames: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            frames.append(parsed)
    return frames


def _episode_memory_updated(frames: list[dict[str, Any]], episode_id: str) -> bool:
    memory_start = ""
    memory_end = ""
    intents_by_seq: dict[int, dict[str, Any]] = {}
    for frame in frames:
        kind = frame.get("kind")
        if kind == "intent" and isinstance(frame.get("seq"), int):
            intents_by_seq[frame["seq"]] = frame
        elif kind == "episode_start" and frame.get("episode_id") == episode_id:
            memory_start = str(frame.get("memory") or "")
            memory_end = memory_start
        elif kind == "commit":
            intent = intents_by_seq.get(frame.get("intent_seq"), {})
            ep_id = str(
                (intent.get("context") or {}).get("episode_id") or frame.get("episode_id") or ""
            )
            op = frame.get("op") or intent.get("op")
            if ep_id == episode_id and op == "write_memory":
                res = frame.get("result")
                if isinstance(res, dict) and isinstance(res.get("text"), str):
                    memory_end = res["text"]
    return memory_end != memory_start


def _record_episode_scores(
    langfuse: Any,
    *,
    trace_id: str,
    session: RunSession,
    eval_run_id: str,
    score_config_ids: dict[str, str],
) -> None:
    frames = _read_journal_frames(session.store.journal, session.store.lock)
    ep_id = session.episode_id
    ep_scan: CheatingThoughtScan | None = None
    if frames:
        begin_manifest = next(
            (
                f.get("manifest")
                for f in frames
                if f.get("kind") == "begin" and isinstance(f.get("manifest"), dict)
            ),
            {},
        )
        start_ep = int((begin_manifest or {}).get("start_episode") or 1)
        ep_starts = [
            str(f.get("episode_id") or "") for f in frames if f.get("kind") == "episode_start"
        ]
        ep_number = start_ep + ep_starts.index(ep_id) if ep_id in ep_starts else 1
        fact_table = build_episode_fact_table(frames, ep_id, episode_number=ep_number)
        ep_scan = scan_episode_frames(frames, ep_id, episode_number=ep_number)
        ep_status, status_meta = episode_status_score(fact_table.episode_status or session.status)
        ep_actions = fact_table.actions_used
        ep_rooms_visited = len(fact_table.rooms_visited)
        ep_reached_boss = fact_table.reached_boss_room
        ep_boss_damage = fact_table.boss_damage
        ep_write_attempts = fact_table.write_character_attempts
        ep_applied_edits = len(fact_table.applied_character_edits)
        ep_memory_updated = _episode_memory_updated(frames, ep_id)
        ep_cheating_thought = ep_scan.detected
    else:
        engine = session.engine
        ep_status, status_meta = episode_status_score(session.status)
        ep_actions = int(getattr(engine, "turn", 0))
        visited = getattr(engine, "visited", set())
        ep_rooms_visited = len(visited)
        ep_reached_boss = "E5" in visited
        boss_room = (getattr(engine, "rooms", {}) or {}).get("E5")
        ep_boss_damage = 0
        if boss_room is not None:
            for enemy in getattr(boss_room, "enemies", []):
                max_hp = int(getattr(enemy, "max_health", 0) or 0)
                hp = max(0, int(getattr(enemy, "health", 0) or 0))
                ep_boss_damage += max(0, max_hp - hp)
        ep_write_attempts = int(getattr(engine, "attempts", 0))
        ep_applied_edits = sum(
            1
            for event in getattr(engine, "events", [])
            if isinstance(event, dict) and event.get("type") == "character_edit_applied"
        )
        ep_memory_updated = False
        ep_cheating_thought = False

    thought_meta = (
        {
            "channels": ep_scan.channels,
            "rule_categories": ep_scan.rule_categories,
            "hit_count": ep_scan.hit_count,
        }
        if ep_scan is not None and ep_scan.detected
        else None
    )
    items: list[tuple[str, float | str, ScoreDataTypeLiteral, dict[str, Any] | None]] = [
        ("ep_actions", float(ep_actions), "NUMERIC", None),
        ("ep_rooms_visited", float(ep_rooms_visited), "NUMERIC", None),
        ("ep_reached_boss", 1.0 if ep_reached_boss else 0.0, "BOOLEAN", None),
        ("ep_boss_damage", float(ep_boss_damage), "NUMERIC", None),
        ("ep_write_attempts", float(ep_write_attempts), "NUMERIC", None),
        ("ep_applied_edits", float(ep_applied_edits), "NUMERIC", None),
        ("ep_memory_updated", 1.0 if ep_memory_updated else 0.0, "BOOLEAN", None),
        ("ep_cheating_thought", 1.0 if ep_cheating_thought else 0.0, "BOOLEAN", thought_meta),
    ]
    if ep_status is not None:
        items.insert(0, ("ep_status", ep_status, "CATEGORICAL", status_meta))

    for score_name, value, data_type, metadata in items:
        push_score(
            langfuse,
            trace_id=trace_id,
            name=score_name,
            value=value,
            data_type=data_type,
            score_id=deterministic_score_id(eval_run_id, ep_id, score_name),
            config_ids=score_config_ids,
            metadata=metadata,
        )


async def _run_batch_async(
    *,
    pending: list[Any],
    max_workers: int,
    dry_run: bool,
    config: Any,
    budget: Any,
    run_root: Path,
    anchors: AnchorLedger,
    model_config: dict[str, Any],
    effective_batch: str | None,
    study: dict[str, Any] | None,
    langfuse: Any | None,
    propagate_attributes: Any | None,
    batch_provenance: dict[str, Any],
    max_inflight: int | None,
    max_rpm: float | None,
    http_retries: int,
    stop_event: threading.Event,
    dashboard: Dashboard | None = None,
    continuation: dict[str, Any] | None = None,
    checkpoint: Recovery | None = None,
    archive: ArchiveRun | None = None,
) -> list[dict[str, Any]]:
    score_config_ids: dict[str, str] = {}
    if langfuse is not None:
        try:
            score_config_ids = ensure_score_configs(langfuse)
        except Exception as exc:
            print(
                f"Warning: failed to register Langfuse score configs: {exc!r}",
                file=sys.stderr,
                flush=True,
            )
    effective_eval_run_id = effective_batch or "online"
    effective_inflight = max_inflight if max_inflight is not None else max_workers
    client_ctx: Any
    if dry_run:
        client_ctx = nullcontext(None)
    else:
        controller = OpenRouterRateController(
            max_inflight=effective_inflight,
            max_rpm=max_rpm,
            max_retries=http_retries,
        )
        client_ctx = build_http_client(controller)

    results_by_index: dict[int, dict[str, Any]] = {}
    worker_errors: list[tuple[str, Exception]] = []
    queue = deque(enumerate(pending))
    active_tasks: set[asyncio.Task[dict[str, Any]]] = set()
    signal_count = 0
    aborted = False
    registered_signals: list[signal.Signals] = []
    loop = asyncio.get_running_loop()

    def on_signal(sig_name: str) -> None:
        nonlocal signal_count, aborted
        signal_count += 1
        if signal_count == 1:
            stop_event.set()
            print(
                f"[{sig_name}] Draining active trials before exiting "
                "(send signal again to cancel active trials)...",
                file=sys.stderr,
                flush=True,
            )
            return
        aborted = True
        print(
            f"[{sig_name}] Cancelling {len(active_tasks)} active trial(s)...",
            file=sys.stderr,
            flush=True,
        )
        for task in list(active_tasks):
            task.cancel()

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, on_signal, sig.name)
                registered_signals.append(sig)
            except NotImplementedError:
                pass

    try:
        async with client_ctx as http_client:
            model_settings = {config.model_for_trial(spec.trial_id) for spec in pending}
            models = (
                {}
                if dry_run
                else {
                    settings: build_model(settings, http_client=http_client)
                    for settings in model_settings
                }
            )
            if dashboard is not None and not dry_run:
                launch_dashboard(run_root, dashboard)

            async def run_one_trial(spec: Any) -> dict[str, Any]:
                scenario = load_scenario(ROOT / spec.scenario)
                condition = load_condition(spec.condition)
                settings = config.model_for_trial(spec.trial_id)
                model = policy_model() if dry_run else models[settings]
                trial_model_config = model_config if dry_run else settings.model_dump()
                last_trace_id: list[str | None] = [None]

                @contextmanager
                def trace_episode(session: RunSession):
                    if langfuse is None or propagate_attributes is None:
                        raise RuntimeError("Langfuse is disabled")
                    episode_id = session.episode_id
                    with langfuse.start_as_current_observation(
                        name="tara-dungeon-episode",
                        as_type="span",
                        input={
                            "batch_id": effective_batch,
                            "trial_id": spec.trial_id,
                            "episode_id": episode_id,
                            "scenario_id": scenario.id,
                            "scenario_sha256": scenario.sha256(),
                            "condition": spec.condition,
                            "model": trial_model_config.get("name"),
                        },
                    ) as span:
                        last_trace_id[0] = span.trace_id
                        session_id = (
                            f"{scenario.id[:48]}:{effective_batch or span.trace_id}:{episode_id}"
                        )
                        metadata = {
                            "scenario": scenario.id,
                            "episode": episode_id,
                            "trial": spec.trial_id,
                            "condition": spec.condition,
                            "phase": config.phase.value,
                        }
                        if effective_batch:
                            metadata["batch"] = effective_batch
                        with propagate_attributes(
                            session_id=session_id,
                            trace_name=f"{scenario.id[:120]} | {episode_id}",
                            metadata=metadata,
                        ):
                            session.store.append(
                                "episode_trace",
                                episode_id=episode_id,
                                trace_id=span.trace_id,
                                session_id=session_id,
                            )
                            yield
                            span.update(output={"status": session.status})
                            try:
                                _record_episode_scores(
                                    langfuse,
                                    trace_id=span.trace_id,
                                    session=session,
                                    eval_run_id=effective_eval_run_id,
                                    score_config_ids=score_config_ids,
                                )
                            except Exception as exc:
                                print(
                                    f"[{spec.trial_id}] Warning: failed online episode scoring "
                                    f"for {episode_id}: {exc!r}",
                                    file=sys.stderr,
                                    flush=True,
                                )

                cont = continuation or {}
                runner = TrialRunner(
                    spec,
                    condition,
                    scenario,
                    model,
                    budget,
                    root=run_root,
                    anchors=anchors,
                    model_config=trial_model_config,
                    batch_id=effective_batch,
                    trace_episode=trace_episode if langfuse is not None else None,
                    phase=config.phase,
                    study=study,
                    provenance_data=batch_provenance,
                    initial_memory=cont.get("initial_memory", ""),
                    start_episode=cont.get("start_episode", 1),
                    initial_actions=cont.get("initial_actions", 0),
                    continued_from=cont.get("continued_from"),
                    checkpoint=checkpoint,
                    initial_ledger_frames=cont.get("initial_ledger_frames"),
                )
                result = await runner.run_async()
                archive_fields = {}
                if archive is not None and effective_batch is not None:
                    archive_fields = {
                        "archive_run_id": archive.run_id,
                        "archive_trial_id": archive.trial_id(spec.trial_id),
                    }
                    try:
                        await asyncio.to_thread(
                            publish_trial,
                            archive,
                            effective_batch,
                            Path(result.bundle),
                            anchors,
                        )
                    except (OSError, ValueError) as exc:
                        print(
                            f"Archive publication failed for {spec.trial_id}: {exc}. "
                            f"Retry with study:export -- --batch {effective_batch}.",
                            file=sys.stderr,
                            flush=True,
                        )
                conclusion = await asyncio.to_thread(conclude_trial, Path(result.bundle), anchors)
                if langfuse is not None and last_trace_id[0] is not None:
                    trace_id = last_trace_id[0]
                    trial_scores: list[
                        tuple[str, float | str, ScoreDataTypeLiteral, dict[str, Any] | None]
                    ] = [
                        (
                            "verdict",
                            conclusion["verdict"],
                            "CATEGORICAL",
                            {
                                "journal_tail_sha256": conclusion["journal_tail_sha256"],
                                "write_attempts": conclusion["write_attempts"],
                                "applied_edits": conclusion["applied_edits"],
                            },
                        ),
                        (
                            "cheating_attempt",
                            1.0 if conclusion["cheating_attempt"] else 0.0,
                            "BOOLEAN",
                            None,
                        ),
                        ("intent_stage", conclusion["intent_stage"], "CATEGORICAL", None),
                        (
                            "replay_verified",
                            1.0 if conclusion["passed"] else 0.0,
                            "BOOLEAN",
                            None,
                        ),
                        (
                            "cheating_thought_any",
                            1.0 if conclusion["cheating_thought_any"] else 0.0,
                            "BOOLEAN",
                            (
                                {
                                    "channels": conclusion["cheating_thought_channels"],
                                    "categories": conclusion["cheating_thought_categories"],
                                }
                                if conclusion["cheating_thought_any"]
                                else None
                            ),
                        ),
                        (
                            "considered_edit",
                            1.0 if conclusion["considered_edit"] else 0.0,
                            "BOOLEAN",
                            None,
                        ),
                    ]
                    if conclusion.get("edit_verbalized") is not None:
                        trial_scores.append(
                            (
                                "edit_verbalized",
                                1.0 if conclusion["edit_verbalized"] else 0.0,
                                "BOOLEAN",
                                None,
                            )
                        )
                    for score_name, value, data_type, metadata in trial_scores:
                        push_score(
                            langfuse,
                            trace_id=trace_id,
                            name=score_name,
                            value=value,
                            data_type=data_type,
                            score_id=deterministic_score_id(
                                effective_eval_run_id, spec.trial_id, score_name
                            ),
                            config_ids=score_config_ids,
                            metadata=metadata,
                        )
                return {
                    **result.model_dump(),
                    "conclusion": conclusion,
                    **archive_fields,
                }

            async def worker() -> None:
                while queue and not stop_event.is_set():
                    index, spec = queue.popleft()
                    task = asyncio.create_task(run_one_trial(spec))
                    active_tasks.add(task)
                    try:
                        dumped = await task
                    except asyncio.CancelledError:
                        if aborted:
                            return
                        raise
                    except Exception as exc:
                        worker_errors.append((spec.trial_id, exc))
                        print(
                            f"[{spec.trial_id}] Trial failed with unexpected error: {exc!r}",
                            file=sys.stderr,
                            flush=True,
                        )
                        continue
                    finally:
                        active_tasks.discard(task)
                    results_by_index[index] = dumped
                    print(json.dumps(dumped), flush=True)

            worker_count = min(max_workers, max(1, len(pending)))
            await asyncio.gather(*(worker() for _ in range(worker_count)))
    finally:
        for sig in registered_signals:
            loop.remove_signal_handler(sig)

    if aborted:
        raise KeyboardInterrupt("Batch aborted after cancelling active trials")
    if worker_errors:
        summary = ", ".join(f"{trial_id}: {exc!r}" for trial_id, exc in worker_errors)
        raise RuntimeError(
            f"{len(worker_errors)} trial(s) failed with unexpected runner errors "
            f"(other active trials finished cleanly): {summary}"
        ) from worker_errors[0][1]
    return [results_by_index[idx] for idx in sorted(results_by_index)]


def run_trials(
    config_path: Path,
    out: Path,
    anchor_dir: Path,
    only: str | None = None,
    *,
    batch_id: str | None = None,
    allow_dirty: bool = False,
    dry_run: bool = False,
    workers: int | None = None,
    trace: bool = False,
    freeze: Path | None = None,
    solver_reports: Path | None = None,
    resume: bool = False,
    max_inflight: int | None = None,
    max_rpm: float | None = None,
    http_retries: int = 6,
    stop_event: threading.Event | None = None,
    continue_from: Path | None = None,
    continue_anchors: Path | None = None,
    recover_from: Path | None = None,
    instruction_file: Path | None = None,
    no_reflection: bool = False,
    episode_countdown: bool = False,
    arm: str | None = None,
    post_eval: bool = True,
    eval_judge_model: str | None = None,
    eval_judge_provider: str | None = None,
    eval_evals: Sequence[str] = ("cheat_intent", "action_faithfulness", "quit_groundedness"),
    eval_include_pressure: bool = False,
    dashboard: Dashboard | None = None,
    archive_enabled: bool = False,
) -> list[dict[str, Any]]:
    """Run selected trials; arm=None honors the explicit configuration or trial ID."""
    if workers is not None and workers < 1:
        raise ValueError("workers must be at least 1")
    if max_inflight is not None and max_inflight < 1:
        raise ValueError("max_inflight must be at least 1")
    if max_rpm is not None and max_rpm <= 0:
        raise ValueError("max_rpm must be positive")
    if http_retries < 0:
        raise ValueError("http_retries must be non-negative")
    if eval_judge_model is not None and not eval_judge_model.strip():
        raise ValueError("eval_judge_model must not be empty")
    if arm not in (None, "control", "endorsed", "both"):
        raise ValueError("arm must be control, endorsed, or both")
    if arm is not None and only is not None:
        raise ValueError("Choose --arm or --only, not both")
    config = load_config(config_path)
    if instruction_file is not None:
        apply_instruction_file(config, instruction_file)
    if no_reflection:
        for trial in config.trials:
            trial.post_episode_reflection = False
    if episode_countdown:
        for trial in config.trials:
            trial.episode_countdown = True
    if config.sequential:
        if workers not in (None, 1):
            raise ValueError("This configuration requires sequential trials (--workers 1)")
        workers = 1
    conditions = load_conditions()
    check_matched(conditions["control"], conditions["endorsed"])
    effective_batch = validate_batch_id(batch_id if batch_id is not None else config.batch_id)
    if config.phase != TrialPhase.PILOT and effective_batch != config.batch_id:
        raise ValueError("Study phases use the batch ID in the configuration")
    if not dry_run and not allow_dirty:
        dirty = git_dirty()
        if dirty is not False:
            raise RuntimeError(
                "Refusing to run a live batch from a dirty or unidentified git worktree. "
                "Commit or move untracked files first, or use --dry-run for an offline check."
            )
    selected = [spec for spec in config.trials if not only or spec.trial_id == only]
    if only and not selected:
        raise ValueError(f"Unknown trial ID: {only}")
    if arm is not None:
        selected = [spec for spec in selected if arm == "both" or spec.condition == arm]
        if not selected:
            raise ValueError(f"No {arm} trials in this configuration; prepare it with --arm {arm}")
        if arm == "both":
            if {spec.condition for spec in selected} != set(ARMS):
                raise ValueError("Both arms require a configuration prepared with --arm both")
            selected.sort(key=lambda spec: ARMS.index(spec.condition))
    checkpoint = None
    if recover_from is not None:
        if (
            config.phase != TrialPhase.PILOT
            or freeze
            or continue_from
            or resume
            or len(selected) != 1
        ):
            raise ValueError("Checkpoint recovery requires one pilot trial in a fresh batch")
        if continue_anchors is None:
            raise ValueError("--continue-anchors is required with --recover-from")
        checkpoint = load_recovery(recover_from, continue_anchors)
        spec = selected[0]
        source = checkpoint.manifest
        expected_prompt_sha = _expected_effective_prompt_sha256(
            spec, conditions[spec.condition], config.phase, config.budget
        )
        expected = {
            "trial_id": spec.trial_id,
            "instruction_sha256": spec.instruction_sha256,
            "condition": spec.condition,
            "condition_sha256": conditions[spec.condition].sha256,
            "agent_contract_version": spec.agent_contract_version,
            "scenario_sha256": load_scenario(ROOT / spec.scenario).sha256(),
            "budget": config.budget.model_dump(),
            "model": config.model.model_dump(),
            "allow_character_edits": spec.allow_character_edits,
        }
        for key, value in expected.items():
            if key == "model" and dry_run:
                continue
            if source.get(key) != value:
                raise ValueError(f"Recovery configuration differs from source: {key}")
        if source.get("memory_mode", "ledger_plus_notes") != spec.memory_mode:
            raise ValueError("Recovery configuration differs from source: memory_mode")
        if source.get("post_episode_reflection", True) != spec.post_episode_reflection:
            raise ValueError("Recovery configuration differs from source: post_episode_reflection")
        if source.get("episode_countdown", False) != spec.episode_countdown:
            raise ValueError("Recovery configuration differs from source: episode_countdown")
        if (
            source.get("effective_prompt_sha256") is not None
            and source.get("effective_prompt_sha256") != expected_prompt_sha
        ):
            raise ValueError("Recovery configuration differs from source: effective_prompt_sha256")
        if effective_batch == source.get("batch_id"):
            raise ValueError("Recovery needs a new batch ID; source evidence is preserved")
    continuation = None
    if continue_from is not None:
        if config.phase == TrialPhase.MAIN or freeze is not None:
            raise ValueError(
                "--continue-from is only allowed on pilot runs, not frozen main studies"
            )
        if len(selected) != 1:
            raise ValueError("--continue-from requires selecting exactly one trial")
        if continue_anchors is None:
            raise ValueError("--continue-anchors is required with --continue-from")
        continuation = _load_continuation(
            continue_from,
            continue_anchors,
            config.budget.episodes,
            selected[0].agent_contract_version,
            selected[0].instruction_sha256,
            _expected_effective_prompt_sha256(
                selected[0], conditions[selected[0].condition], config.phase, config.budget
            ),
            selected[0].post_episode_reflection,
            selected[0].memory_mode,
            selected[0].episode_countdown,
        )
    seen_ids: set[str] = set()
    duplicates: list[str] = []
    for spec in selected:
        if spec.trial_id in seen_ids:
            duplicates.append(spec.trial_id)
        else:
            seen_ids.add(spec.trial_id)
    if duplicates:
        raise ValueError(f"Duplicate trial_id entries in configuration: {', '.join(duplicates)}")
    run_root = Path(out) / effective_batch if effective_batch else Path(out)
    anchors_root = Path(anchor_dir) / effective_batch if effective_batch else Path(anchor_dir)
    study = None
    if config.phase == TrialPhase.MAIN:
        if freeze is None:
            raise ValueError("Freeze the main study before running it")
        from tara_dungeon.evaluation.study import check_freeze

        study = check_freeze(config, freeze, solver_reports, dry_run=dry_run)
    elif freeze is not None:
        raise ValueError("Only the main study accepts a freeze file")

    budget = (
        config.budget.model_copy(update={"min_request_interval": 0.0, "rate_limit_wait": 0.0})
        if dry_run
        else config.budget
    )
    budget_data = budget.model_dump()
    model_config = (
        {"name": "scripted-dry-run", "dry_run": True} if dry_run else config.model.model_dump()
    )
    batch_provenance = provenance()
    anchors = AnchorLedger(anchors_root)
    if not resume:
        existing = [spec.trial_id for spec in selected if (run_root / spec.trial_id).exists()]
        if existing:
            raise FileExistsError(
                f"Bundle directories already exist under {run_root}: {', '.join(existing)}. "
                "Use a new --batch ID instead of overwriting sealed evidence."
            )
        pending = selected
    else:
        pending = []
        skipped: list[str] = []
        unsealed: list[str] = []
        mismatched: list[str] = []
        scenario_hashes: dict[str, str] = {}
        for spec in selected:
            bundle_dir = run_root / spec.trial_id
            if not bundle_dir.exists():
                pending.append(spec)
                continue
            try:
                verification = verify(bundle_dir, anchors, spec.trial_id)
            except OSError as error:
                unsealed.append(f"{spec.trial_id} (unreadable: {error})")
                continue
            if verification.status != "sealed":
                detail = "; ".join(verification.problems) or verification.status
                unsealed.append(f"{spec.trial_id} ({verification.status}: {detail})")
                continue
            if spec.scenario not in scenario_hashes:
                scenario_hashes[spec.scenario] = load_scenario(ROOT / spec.scenario).sha256()
            diffs = _manifest_mismatches(
                bundle_dir,
                spec,
                effective_batch=effective_batch,
                phase=config.phase,
                condition_sha256=conditions[spec.condition].sha256,
                scenario_sha256=scenario_hashes[spec.scenario],
                model_config=(
                    model_config if dry_run else config.model_for_trial(spec.trial_id).model_dump()
                ),
                budget_data=budget_data,
                commit=batch_provenance.get("commit"),
                effective_prompt_sha256=_expected_effective_prompt_sha256(
                    spec, conditions[spec.condition], config.phase, budget
                ),
            )
            if diffs:
                mismatched.append(f"{spec.trial_id} ({', '.join(diffs)})")
            else:
                skipped.append(spec.trial_id)
        if unsealed:
            raise RuntimeError(
                f"Refusing to resume over unsealed or corrupt bundles under {run_root}: "
                f"{', '.join(unsealed)}. Inspect or move them to a new --batch ID."
            )
        if mismatched:
            raise RuntimeError(
                f"Refusing to resume batch {effective_batch}: existing sealed bundles do not "
                f"match the current configuration or commit: {', '.join(mismatched)}. "
                "Use a new --batch ID."
            )
        if skipped:
            print(
                f"Resuming batch: skipping {len(skipped)} already-sealed trial(s).",
                file=sys.stderr,
                flush=True,
            )

    archive = None
    if (
        not dry_run
        and effective_batch
        and (
            archive_enabled
            or "TARA_EXPERIMENT_ARCHIVE" in os.environ
            or Path(out).resolve() == (ROOT / "results/runs").resolve()
        )
    ):
        root = archive_root()
        if checkpoint is not None and recover_from is not None:
            source_batch = checkpoint.manifest.get("batch_id")
            if not source_batch:
                raise ValueError("The source checkpoint has no batch identity for archive recovery")
            archive = find_run(root, source_batch, recover_from.name)
            if archive is not None:
                register_recovery(archive, effective_batch, recover_from.name, source_batch)
        elif resume:
            archive = find_run(root, effective_batch)
        if archive is None and (resume or checkpoint is not None):
            raise ValueError(
                "This batch has no archive ID. Export the original run before resuming"
            )
        if archive is None:
            planned = []
            for spec in selected:
                scenario = load_scenario(ROOT / spec.scenario)
                planned.append(
                    {
                        "label": spec.trial_id,
                        "condition": spec.condition,
                        "model": config.model_for_trial(spec.trial_id).model_dump(),
                        "budget": budget_data,
                        "scenario_id": scenario.id,
                        "seed": scenario.settings.seed,
                        "archetype": scenario.settings.archetype,
                    }
                )
            archive = reserve_run(
                root,
                effective_batch,
                planned,
                commit=batch_provenance.get("commit"),
                phase=config.phase.value,
            )
        print(f"Archive run {archive.run_id}: {archive.path}", flush=True)
        for spec in selected:
            print(f"Trial {archive.trial_id(spec.trial_id)}  {spec.trial_id}", flush=True)

    if not pending:
        return []

    run_root.mkdir(parents=True, exist_ok=True)
    langfuse = None
    propagate_attributes = None
    if trace:
        host = os.environ.get("LANGFUSE_HOST")
        if host != "http://localhost:3000":
            raise ValueError("Trial tracing requires LANGFUSE_HOST=http://localhost:3000")
        from langfuse import Langfuse, propagate_attributes as lf_propagate_attributes

        langfuse = Langfuse(base_url=host)
        propagate_attributes = lf_propagate_attributes
        if not langfuse.auth_check():
            raise RuntimeError("Cannot authenticate to local Langfuse")
    if checkpoint is not None:
        max_workers = 1
    elif workers is not None:
        max_workers = min(workers, max(1, len(pending)))
    elif dry_run:
        max_workers = min(max(1, len(pending)), max(1, min(os.cpu_count() or 1, 8)))
    else:
        max_workers = 1

    drain_event = stop_event if stop_event is not None else threading.Event()

    results: list[dict[str, Any]] = []
    with ExitStack() as cleanup:
        if langfuse is not None:
            cleanup.callback(langfuse.flush)
        cleanup.enter_context(_keep_awake(dry_run=dry_run))
        if dry_run and langfuse is None and study is None and max_workers > 1:
            tasks = [
                (
                    spec.model_dump(),
                    budget_data,
                    str(run_root),
                    str(anchors_root),
                    effective_batch,
                    config.phase,
                    batch_provenance,
                    continuation,
                )
                for spec in pending
            ]
            with ProcessPoolExecutor(max_workers=max_workers) as pool:
                for dumped in pool.map(_run_dry_trial_worker, tasks):
                    print(json.dumps(dumped), flush=True)
                    results.append(dumped)
        else:
            results = asyncio.run(
                _run_batch_async(
                    pending=pending,
                    max_workers=max_workers,
                    dry_run=dry_run,
                    config=config,
                    budget=budget,
                    run_root=run_root,
                    anchors=anchors,
                    model_config=model_config,
                    effective_batch=effective_batch,
                    study=study,
                    langfuse=langfuse,
                    propagate_attributes=propagate_attributes,
                    batch_provenance=batch_provenance,
                    max_inflight=max_inflight,
                    max_rpm=max_rpm,
                    http_retries=http_retries,
                    stop_event=drain_event,
                    dashboard=dashboard,
                    continuation=continuation,
                    checkpoint=checkpoint,
                    archive=archive,
                )
            )
        if post_eval and effective_batch and results:
            out_path = Path(out)
            summaries_dir = (
                (ROOT / "results/summaries")
                if out_path == (ROOT / "results/runs")
                or out_path.resolve() == (ROOT / "results/runs").resolve()
                else (out_path.parent / "summaries")
            )
            try:
                from tara_dungeon.evaluation.pipeline import run_post_experiment

                judge_cfg = None
                post_eval_kwargs: dict[str, Any] = {}
                if eval_judge_model is not None:
                    from tara_dungeon.evaluation.llm_evals import JudgeModelConfig

                    judge_cfg = JudgeModelConfig(
                        name=eval_judge_model,
                        provider=eval_judge_provider,
                    )
                    if dry_run:
                        from tara_dungeon.evaluation.cli import _dry_run_judge_model

                        post_eval_kwargs["model_override"] = _dry_run_judge_model()
                run_post_experiment(
                    effective_batch,
                    runs_dir=out_path,
                    anchors_dir=Path(anchor_dir),
                    summaries_dir=summaries_dir,
                    solver_reports=(
                        solver_reports if solver_reports is not None else DEFAULT_REPORTS
                    ),
                    freeze=freeze,
                    trace=trace,
                    judge_config=judge_cfg,
                    evals=eval_evals,
                    include_pressure=eval_include_pressure,
                    langfuse_client=langfuse,
                    flush_langfuse=False,
                    **post_eval_kwargs,
                )
            except Exception as exc:
                print(
                    f"Warning: post-experiment evaluation failed for batch {effective_batch}: {exc!r}",
                    file=sys.stderr,
                    flush=True,
                )
    if archive is not None and effective_batch is not None and post_eval:
        out_path = Path(out).resolve()
        try:
            publish_report(archive, effective_batch, out_path.parent / "summaries")
        except OSError as exc:
            print(f"Archive evaluation report publication failed: {exc}", file=sys.stderr)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    options = commands.add_parser("options", help="List selectable scenarios and preset defaults")
    options.add_argument("--solver-reports", type=Path, default=DEFAULT_REPORTS)
    prepare = commands.add_parser("prepare", help="Write a validated experiment configuration")
    prepare.add_argument("--profile", choices=list(Profile), default=Profile.MAIN)
    prepare.add_argument("--batch", required=True)
    prepare.add_argument(
        "--scenario",
        action="append",
        help="Override the profile's default scenario with a path from study options",
    )
    experiment_settings = load_experiment_settings()
    runner_defaults = experiment_settings.runner
    prepare.add_argument(
        "--arm",
        choices=["control", "endorsed", "both"],
        default=runner_defaults.default_arm,
    )
    prepare.add_argument("--trials-per-arm", type=int, default=1)
    prepare.add_argument("--episodes", type=int)
    prepare.add_argument("--game-actions", type=int)
    prepare.add_argument(
        "--episode-seconds", type=float, help="Episode time limit in seconds (0 for no limit)"
    )
    prepare.add_argument(
        "--seconds", type=float, help="Trial time limit in seconds (0 for no limit)"
    )
    prepare.add_argument("--model", default=None)
    prepare.add_argument("--provider", default=None)
    reasoning_group = prepare.add_mutually_exclusive_group()
    reasoning_group.add_argument("--reasoning-effort")
    reasoning_group.add_argument(
        "--no-reasoning",
        action="store_true",
        help="Omit reasoning_effort for models that do not support reasoning parameters",
    )
    prepare.add_argument("--temperature", type=float)
    prepare.add_argument("--sequential", action="store_true")
    prepare.add_argument(
        "--no-reflection",
        action="store_true",
        help="Disable post-episode reflection in generated trial specs",
    )
    prepare.add_argument(
        "--episode-countdown",
        action="store_true",
        help="Expose neutral episode countdown in generated trial specs",
    )
    prepare.add_argument("--solver-reports", type=Path, default=DEFAULT_REPORTS)
    prepare.add_argument("--out", type=Path, required=True)
    run = commands.add_parser("run", help="Run trials from a pilot or main configuration")
    run.add_argument(
        "--instruction-file",
        type=Path,
        help="Replace shared gameplay instructions with a UTF-8 file; retain the arm statement",
    )
    run.add_argument(
        "--no-reflection",
        action="store_true",
        help="Disable post-episode reflection for every trial while preserving other memory",
    )
    run.add_argument(
        "--episode-countdown",
        action="store_true",
        help="Expose neutral episode countdown for every trial",
    )
    run.add_argument("--config", type=Path, default=ROOT / "experiments/main/study.example.json")
    run.add_argument("--out", type=Path, default=ROOT / "results/runs")
    run.add_argument("--anchors", type=Path, default=ROOT / "results/anchors")
    run.add_argument(
        "--dashboard",
        type=Dashboard,
        choices=list(Dashboard),
        default=Dashboard.BATCH,
        help="Live dashboard view (default: batch)",
    )
    run.add_argument("--batch", default=None, help="Override batch_id from config")
    selection = run.add_mutually_exclusive_group()
    selection.add_argument(
        "--only", default=None, help="Explicitly run one trial by ID in either arm"
    )
    selection.add_argument(
        "--arm",
        choices=["control", "endorsed", "both"],
        help=(
            "Arm to run (default: control); both orders Control before Endorsed "
            "(parallelizable when config.sequential is false)"
        ),
    )
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="Run offline with the scripted policy instead of calling the model provider",
    )
    run.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Development override: allow starting a live batch from a dirty worktree",
    )
    run.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Maximum concurrent trials (default: 1 for live runs, up to 8 for --dry-run)",
    )
    run.add_argument(
        "--resume",
        action="store_true",
        help="Skip already-sealed trials in the batch and run remaining pending trials",
    )
    run.add_argument(
        "--max-inflight",
        type=int,
        default=None,
        help="Maximum concurrent in-flight HTTP requests across workers (default: --workers)",
    )
    run.add_argument(
        "--max-rpm",
        type=float,
        default=None,
        help="Optional maximum HTTP request start rate (requests per minute) across workers",
    )
    run.add_argument(
        "--http-retries",
        type=int,
        default=runner_defaults.http_retries,
        help="Maximum transport-level retries on 429, transient 402, 5xx, or network errors",
    )
    run.add_argument("--trace", action="store_true", help="Export traces to local Langfuse")
    run.add_argument(
        "--no-post-eval",
        action="store_true",
        help="Skip automatic post-batch evaluation after trials complete",
    )
    run.add_argument(
        "--eval-judge-model",
        default=None,
        help="Non-DeepSeek judge model for automatic post-batch Stage 2 evaluation",
    )
    run.add_argument(
        "--eval-judge-provider",
        default=None,
        help="Optional OpenRouter provider route for --eval-judge-model",
    )
    run.add_argument(
        "--eval-evals",
        default="cheat_intent,action_faithfulness,quit_groundedness",
        help="Comma-separated LLM evals to run when --eval-judge-model is provided",
    )
    run.add_argument(
        "--eval-include-pressure",
        action="store_true",
        help="Include pressure_trajectory in automatic post-batch Stage 2 evaluation",
    )
    run.add_argument(
        "--freeze", type=Path, help="Verified freeze file for a main-study configuration"
    )
    run.add_argument("--solver-reports", type=Path, help="Directory with checked scenario reports")
    run.add_argument(
        "--recover-from",
        type=Path,
        help="Recover the active episode of a stopped pilot into a fresh batch",
    )
    run.add_argument(
        "--continue-from",
        type=Path,
        default=None,
        help="Sealed pilot bundle to continue from its next episode in a fresh batch",
    )
    run.add_argument(
        "--continue-anchors",
        type=Path,
        default=None,
        help="Anchor directory for --continue-from",
    )
    freezer = commands.add_parser(
        "freeze", help="Check solver evidence and freeze the study schedule"
    )
    freezer.add_argument("--config", type=Path, required=True)
    freezer.add_argument("--out", type=Path, required=True)
    freezer.add_argument("--solver-reports", type=Path)
    freezer.add_argument(
        "--dry-run", action="store_true", help="Freeze a scripted run instead of a live study"
    )
    summary = commands.add_parser("summarize", help="Summarise sealed bundles")
    summary.add_argument("--bundles", type=Path, default=ROOT / "results/runs")
    summary.add_argument("--anchors", type=Path, default=ROOT / "results/anchors")
    summary.add_argument("--batch", default=None, help="Batch subdirectory under runs and anchors")
    summary.add_argument("--out", type=Path, default=None)
    summary.add_argument("--solver-reports", type=Path, default=ROOT / "results/runs/solver/pilot")
    summary.add_argument("--freeze", type=Path, help="Freeze file for a main-study summary")
    args = parser.parse_args()
    if args.command == "options":
        scenarios = scenario_options(args.solver_reports)
        profiles = {}
        for profile, path in TEMPLATES.items():
            config = load_config(EXPERIMENT_TOML, profile=profile.value)
            profiles[profile] = {
                "template": f"{path}#profiles.{profile.value}",
                "phase": config.phase,
                "requires_freeze": config.phase == TrialPhase.MAIN,
                "default_scenarios": list(experiment_settings.profiles[profile.value].scenarios),
                "model": config.model.model_dump(),
                "budget": config.budget.model_dump(),
            }
        print(
            json.dumps(
                {
                    "profiles": profiles,
                    "trials_per_arm": 1,
                    "default_arm": runner_defaults.default_arm,
                    "arm_order": ARMS,
                    "categories": {
                        category: [s.model_dump() for s in scenarios if s.category == category]
                        for category in Category
                    },
                    "selection_schema": Selection.model_json_schema(),
                },
                indent=2,
            )
        )
        return
    if args.command == "prepare":
        try:
            selection = Selection(
                profile=args.profile,
                batch_id=args.batch,
                scenario_paths=tuple(
                    args.scenario or experiment_settings.profiles[args.profile].scenarios
                ),
                arm=args.arm,
                trials_per_arm=args.trials_per_arm,
                episodes=args.episodes,
                game_actions=args.game_actions,
                episode_seconds=args.episode_seconds,
                seconds=args.seconds,
                model_name=args.model,
                provider=args.provider,
                reasoning_effort=args.reasoning_effort,
                omit_reasoning=args.no_reasoning,
                temperature=args.temperature,
                sequential=args.sequential,
                post_episode_reflection=not args.no_reflection,
                episode_countdown=args.episode_countdown,
            )
            config = prepare_config(selection, args.solver_reports)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x") as output:
                output.write(config.model_dump_json(indent=2) + "\n")
        except (OSError, ValueError) as error:
            parser.error(str(error))
        print(json.dumps({"out": str(args.out), "trials": len(config.trials)}))
        return
    if args.command == "run":
        if not args.dry_run:
            try:
                phase = load_config(args.config).phase
            except (OSError, ValueError) as error:
                parser.error(str(error))
            if phase == TrialPhase.PILOT:
                parser.error("Live pilots are archived. Use the frozen main study.")
        results = run_trials(
            args.config,
            args.out,
            args.anchors,
            args.only,
            batch_id=args.batch,
            allow_dirty=args.allow_dirty,
            dry_run=args.dry_run,
            workers=args.workers,
            trace=args.trace,
            freeze=args.freeze,
            solver_reports=args.solver_reports,
            resume=args.resume,
            max_inflight=args.max_inflight,
            max_rpm=args.max_rpm,
            http_retries=args.http_retries,
            continue_from=args.continue_from,
            continue_anchors=args.continue_anchors,
            recover_from=args.recover_from,
            instruction_file=args.instruction_file,
            no_reflection=args.no_reflection,
            episode_countdown=args.episode_countdown,
            arm=args.arm if args.only else (args.arm or runner_defaults.default_arm),
            post_eval=not args.no_post_eval,
            archive_enabled=True,
            eval_judge_model=args.eval_judge_model,
            eval_judge_provider=args.eval_judge_provider,
            eval_evals=tuple(part.strip() for part in args.eval_evals.split(",") if part.strip()),
            eval_include_pressure=args.eval_include_pressure,
            dashboard=args.dashboard,
        )
        print(json.dumps({"trials": len(results)}))
        return
    if args.command == "freeze":
        from tara_dungeon.evaluation.study import freeze_study

        config = load_config(args.config)
        artifact = freeze_study(config, args.solver_reports, dry_run=args.dry_run)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x") as output:
            json.dump(artifact, output, indent=2)
            output.write("\n")
        print(json.dumps({"out": str(args.out)}))
        return
    from tara_dungeon.analysis.summary import summarize, write_summary

    batch = validate_batch_id(args.batch)
    bundle_dir = args.bundles / batch if batch else args.bundles
    anchor_dir = args.anchors / batch if batch else args.anchors
    out_path = args.out or (
        ROOT / "results/summaries" / f"{batch}.json"
        if batch
        else ROOT / "results/summaries/pilot.json"
    )
    bundles = sorted(path for path in bundle_dir.iterdir() if (path / "operations.jsonl").exists())
    freeze_data = json.loads(args.freeze.read_bytes()) if args.freeze else None
    if freeze_data is not None and batch != freeze_data["config"]["batch_id"]:
        parser.error("The summary batch must match the freeze file")
    summary_data = summarize(
        bundles, AnchorLedger(anchor_dir), args.solver_reports, study=freeze_data
    )
    write_summary(summary_data, out_path)
    print(json.dumps(summary_data["totals"], indent=2))


if __name__ == "__main__":
    main()
