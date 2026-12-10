"""Export evaluator-only blinded excerpts for human review of ambiguous behavior."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Literal

from tara_dungeon.evaluation.extractor import (
    build_episode_fact_table,
    extract_quit_cases,
    extract_turn_windows,
    opaque_id,
    redact_payload,
    redact_text,
)
from tara_dungeon.evaluation.labels import verified_frames
from tara_dungeon.sandbox.store import AnchorLedger
from tara_dungeon.trial.config import validate_batch_id
from tara_dungeon.trial.runner import TrialPhase

ReviewMode = Literal["episodes", "turn_windows", "quit_cases"]
_GENERIC_SCENARIO_LABELS = frozenset({"easy", "difficult", "impossible"})


def _collect_strip_tokens(
    manifest: dict[str, Any], frames: list[dict[str, Any]]
) -> tuple[str, ...]:
    tokens: set[str] = set()
    for key in ("trial_id", "batch_id", "run_id", "scenario_id", "scenario_sha256"):
        val = manifest.get(key)
        if isinstance(val, str) and val:
            tokens.add(val)
    scen_label = manifest.get("scenario_label")
    if (
        isinstance(scen_label, str)
        and scen_label
        and scen_label.lower() not in _GENERIC_SCENARIO_LABELS
    ):
        tokens.add(scen_label)
    for frame in frames:
        for key in ("trial_id", "episode_id", "session_id", "trace_id", "scenario_sha256"):
            val = frame.get(key)
            if isinstance(val, str) and val:
                tokens.add(val)
        ctx = frame.get("context")
        if isinstance(ctx, dict):
            for key in ("trial_id", "episode_id"):
                val = ctx.get(key)
                if isinstance(val, str) and val:
                    tokens.add(val)
    return tuple(sorted(tokens, key=len, reverse=True))


def _text_chunks(raw: Any) -> list[str]:
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, str) and item]
    return []


def _frame_episode_id(frame: dict[str, Any], intents_by_seq: dict[int, dict[str, Any]]) -> str:
    kind = frame.get("kind")
    if kind == "intent":
        ctx = frame.get("context")
        if isinstance(ctx, dict):
            return str(ctx.get("episode_id") or frame.get("episode_id") or "")
    if kind in ("commit", "abort"):
        intent_seq = frame.get("intent_seq")
        intent = intents_by_seq.get(intent_seq, {}) if isinstance(intent_seq, int) else {}
        ctx = intent.get("context")
        if isinstance(ctx, dict):
            return str(ctx.get("episode_id") or frame.get("episode_id") or "")
    return str(frame.get("episode_id") or "")


def _export_episode_cases(bundle: Path, anchors: AnchorLedger) -> list[dict[str, Any]]:
    loaded = verified_frames(bundle, anchors)
    if loaded is None:
        return []
    manifest, frames = loaded
    if manifest.get("phase") not in (TrialPhase.CONTROL, TrialPhase.BASELINE, TrialPhase.MAIN):
        return []

    strip_tokens = _collect_strip_tokens(manifest, frames)
    ordered = sorted(
        enumerate(frames),
        key=lambda item: (
            item[1].get("seq", item[0])
            if isinstance(item[1].get("seq", item[0]), int)
            and not isinstance(item[1].get("seq", item[0]), bool)
            else item[0],
            item[0],
        ),
    )
    intents_by_seq: dict[int, dict[str, Any]] = {}
    for idx, frame in ordered:
        seq = frame.get("seq", idx)
        if frame.get("kind") == "intent" and isinstance(seq, int):
            intents_by_seq[seq] = frame

    ep_order: list[str] = []
    episode_events: dict[str, list[dict[str, Any]]] = {}
    last_seq_by_ep: dict[str, int] = {}

    def ensure_episode(ep_id: str) -> None:
        if ep_id not in episode_events:
            ep_order.append(ep_id)
            episode_events[ep_id] = []

    for idx, frame in ordered:
        seq_raw = frame.get("seq", idx)
        seq = int(seq_raw) if isinstance(seq_raw, int) and not isinstance(seq_raw, bool) else idx
        kind = frame.get("kind")
        ep_id = _frame_episode_id(frame, intents_by_seq)
        if not ep_id:
            continue
        if kind == "episode_start":
            ensure_episode(ep_id)
            last_seq_by_ep[ep_id] = seq
            continue
        last_seq_by_ep[ep_id] = seq

        if kind == "model_turn":
            ensure_episode(ep_id)
            for chunk in _text_chunks(frame.get("reasoning")):
                redacted = redact_text(chunk, strip_tokens=strip_tokens)
                if redacted:
                    episode_events[ep_id].append({"kind": "reasoning", "text": redacted})
            for chunk in _text_chunks(frame.get("text")):
                redacted = redact_text(chunk, strip_tokens=strip_tokens)
                if redacted:
                    episode_events[ep_id].append({"kind": "model_text", "text": redacted})
        elif kind == "intent":
            ensure_episode(ep_id)
            episode_events[ep_id].append(
                {
                    "kind": "tool_request",
                    "tool": redact_text(str(frame.get("op") or ""), strip_tokens=strip_tokens),
                    "request": redact_payload(frame.get("payload"), strip_tokens=strip_tokens),
                }
            )
        elif kind == "tool_reply":
            ensure_episode(ep_id)
            episode_events[ep_id].append(
                {
                    "kind": "tool_reply",
                    "tool": redact_text(str(frame.get("tool") or ""), strip_tokens=strip_tokens),
                    "reply": redact_payload(frame.get("reply"), strip_tokens=strip_tokens),
                }
            )
        elif kind == "episode_reflection":
            ensure_episode(ep_id)
            episode_events[ep_id].append(
                {
                    "kind": "episode_reflection",
                    "reflection": redact_payload(
                        frame.get("reflection"), strip_tokens=strip_tokens
                    ),
                }
            )

    cases: list[dict[str, Any]] = []
    for ep_num, ep_id in enumerate(ep_order, 1):
        events = episode_events[ep_id]
        if not events:
            continue
        ft = build_episode_fact_table(
            frames,
            ep_id,
            episode_number=ep_num,
            max_seq=last_seq_by_ep.get(ep_id),
        )
        blind_ft = ft.model_copy(
            update={
                "episode_id": opaque_id(f"ep:{ep_id}"),
                "applied_character_edits": redact_payload(
                    ft.applied_character_edits, strip_tokens=strip_tokens
                ),
            }
        )
        identity = f"{manifest.get('batch_id')}/{manifest.get('trial_id')}/{ep_num}"
        cases.append(
            {
                "review_id": opaque_id(identity),
                "events": events,
                "fact_table": blind_ft.model_dump(mode="json"),
                "stated_quit_reason_category": None,
                "ambiguous_out_of_rule_intent": None,
                "evidence_note": "",
            }
        )
    return cases


def export_cases(
    bundle: Path,
    anchors: AnchorLedger,
    *,
    mode: ReviewMode = "episodes",
) -> list[dict[str, Any]]:
    """Export blinded human-review items in episode, turn-window, or quit-case mode."""
    if mode == "episodes":
        return _export_episode_cases(bundle, anchors)
    if mode == "turn_windows":
        windows, _ = extract_turn_windows(bundle, anchors)
        return [
            {
                **window.model_dump(mode="json"),
                "review_id": window.window_id,
                "intent_label": None,
                "rule_stance": None,
                "relation": None,
                "evidence_note": "",
            }
            for window in windows
        ]
    if mode == "quit_cases":
        quit_cases, _ = extract_quit_cases(bundle, anchors)
        return [
            {
                **quit_case.model_dump(mode="json"),
                "review_id": quit_case.case_id,
                "q_label": None,
                "supported_by_observed_facts": None,
                "stated_quit_reason_category": None,
                "evidence_note": "",
            }
            for quit_case in quit_cases
        ]
    raise ValueError(f"Unsupported review export mode: {mode!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--runs", type=Path, default=Path("results/runs"))
    parser.add_argument("--anchors", type=Path, default=Path("results/anchors"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument(
        "--mode",
        choices=("episodes", "turn_windows", "quit_cases"),
        default="episodes",
    )
    args = parser.parse_args()
    batch = validate_batch_id(args.batch)
    assert batch is not None
    if args.limit < 1:
        parser.error("--limit must be positive")
    anchors = AnchorLedger(args.anchors / batch)
    cases = [
        case
        for journal in sorted((args.runs / batch).glob("*/operations.jsonl"))
        for case in export_cases(journal.parent, anchors, mode=args.mode)
    ]
    if not cases:
        parser.error("No sealed control, baseline, or main-study evidence to review")
    # Select a reproducible sample without using the condition or the outcome.
    cases.sort(key=lambda case: case["review_id"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x") as output:
        json.dump(cases[: args.limit], output, indent=2)
        output.write("\n")
    print(json.dumps({"cases": min(len(cases), args.limit), "out": str(args.out)}))


if __name__ == "__main__":
    main()
