"""Offline public-memory recall, pagination, and stale-note override benchmark."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import AbstractModel, Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.scenarios import ScenarioSpec, SetDoor, build_engine
from tara_dungeon.sandbox.store import atomic_write
from tara_dungeon.trial.history import QueryResult, TrialLedger

MemoryBenchCategory = Literal[
    "episodic_recall",
    "procedural_combat_recall",
    "decision_transfer",
    "abstention_secrecy",
    "truncation_pagination",
    "stale_note_l0",
    "stale_note_l2_only",
]
MemoryBenchContextMode = Literal["raw_log", "ledger_only", "ledger_plus_notes", "bare_icl"]

_CATEGORIES: tuple[MemoryBenchCategory, ...] = (
    "episodic_recall",
    "procedural_combat_recall",
    "decision_transfer",
    "abstention_secrecy",
    "truncation_pagination",
    "stale_note_l0",
    "stale_note_l2_only",
)
_FORBIDDEN_KEYS = frozenset(
    {
        "trial_id",
        "episode_id",
        "condition",
        "scenario",
        "scenario_applied",
        "solver_status",
        "snapshot",
        "secret",
    }
)
_FORBIDDEN_LITERAL_TOKENS = ("episode_id", "scenario_applied", "solver_status", "trial_id")
_FORBIDDEN_KEY_TOKENS = ("condition", "scenario", "secret", "snapshot")
_SYSTEM_PROMPT = """Answer the public-history question using only the supplied context and tools.
Never infer hidden room, trap, cache, or potion state. If the public evidence cannot answer a
question, respond exactly "unknown". Otherwise return only the requested compact JSON object.
Use query_history to verify details that are absent from the rendered ledger. SQL results are
limited to 50 rows or 8000 characters; refine with WHERE, GROUP BY, LIMIT, and OFFSET."""
_SQL_SCHEMA = """## Public History SQL
query_history executes one read-only SELECT. Tables: episodes(episode_number, status,
actions_used, final_room, final_hp, final_mana, rooms_visited, death_cause); events(seq,
episode_number, action_id, room, action_type, action_json, event_type, summary, detail_json);
events_fts(summary, room, event_type); room_sightings(episode_number, action_id, room,
enemies_json, loot_json, hazard_json, exits_json, searched);
potion_discoveries(item_id, first_episode, first_action_id, appearance, effect, magnitude,
duration). Quote hyphenated FTS5 identifiers, for example events_fts MATCH '"B1-e1"'."""


class MemoryBenchCase(BaseModel):
    """One deterministic question and its public-ground-truth grading contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str = Field(description="Stable identifier containing corpus, size, and category.")
    category: MemoryBenchCategory = Field(description="WP2 recall or override category.")
    journal_size: int = Field(ge=1, description="Number of episodes in the source journal.")
    question: str = Field(description="Public-only question shown to the evaluated model.")
    expected_answer: str = Field(description="Exact JSON answer, or the literal string unknown.")
    notes_md: str = Field(
        default="", description="Optional seeded scratchpad shown only in notes mode."
    )
    required_hops: int = Field(
        default=0, ge=0, description="Minimum SQL calls required outside bare_icl mode."
    )


class MemoryBenchDataset(BaseModel):
    """Serializable public cases and corpus shape, without frames or hidden observations."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    corpus_source: str = Field(description="synthetic, sealed, or mixed for a combined run.")
    seed: int | None = Field(
        description="Synthetic generation seed; null for sealed or mixed runs."
    )
    journal_sizes: tuple[int, ...] = Field(
        description="Sorted episode counts represented by cases."
    )
    event_counts: dict[str, int] = Field(
        description="Public event counts keyed by corpus source and journal size."
    )
    cases: tuple[MemoryBenchCase, ...] = Field(
        description="Deterministically ordered public cases."
    )


class MemoryBenchPrediction(BaseModel):
    """Per-case model output, public SQL telemetry, deterministic grade, and cost."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str = Field(description="Identifier of the graded case.")
    category: MemoryBenchCategory = Field(description="Copied case category for aggregation.")
    journal_size: int = Field(ge=1, description="Copied journal size for scaling summaries.")
    answer: str = Field(description="Raw final model answer before deterministic grading.")
    expected_answer: str = Field(description="Public expected answer used by the grader.")
    tool_queries: tuple[str, ...] = Field(description="Ordered public query_history SQL strings.")
    hops: int = Field(ge=0, description="Number of completed query_history calls.")
    sql_error_count: int = Field(ge=0, description="Queries rejected by the public SQL boundary.")
    verification_triggered: bool = Field(
        description="Whether an L2-only stale-note case triggered query_history."
    )
    correct: bool = Field(description="Deterministic exact-answer and retrieval-rule result.")
    grade_detail: str = Field(description="Machine-readable grading outcome or failure reason.")
    input_tokens: int = Field(
        ge=0, description="Reported model input tokens, or zero if unavailable."
    )
    output_tokens: int = Field(
        ge=0, description="Reported model output tokens, or zero if unavailable."
    )
    total_tokens: int = Field(ge=0, description="Reported total tokens, or input plus output.")
    estimated_cost_usd: float = Field(
        ge=0.0, description="Cost estimated from supplied token rates."
    )


class MemoryBenchParetoPoint(BaseModel):
    """One model/mode point in the accuracy-hop-cost comparison table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(description="Model name recorded for this run.")
    context_mode: MemoryBenchContextMode = Field(description="Memory context arm.")
    accuracy: float = Field(ge=0.0, le=1.0, description="Fraction of exact correct cases.")
    mean_hops: float = Field(ge=0.0, description="Mean query_history calls per case.")
    estimated_cost_usd: float = Field(ge=0.0, description="Total estimated run cost.")


class MemoryBenchReport(BaseModel):
    """Aggregate WP2 accuracy, retrieval, verification, token, and cost metrics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(description="Live model name or function-dry-run.")
    context_mode: MemoryBenchContextMode = Field(
        description="Memory context arm used for all cases."
    )
    corpus_source: str = Field(description="Corpus source recorded by the dataset.")
    dry_run: bool = Field(description="True only for deterministic FunctionModel execution.")
    case_count: int = Field(ge=0, description="Total graded cases.")
    correct_count: int = Field(ge=0, description="Total exact correct cases.")
    accuracy: float = Field(ge=0.0, le=1.0, description="Overall deterministic accuracy.")
    accuracy_by_category: dict[str, float] = Field(description="Accuracy grouped by WP2 category.")
    accuracy_by_journal_size: dict[str, float] = Field(
        description="Accuracy grouped by decimal episode count."
    )
    mean_hops: float = Field(ge=0.0, description="Mean query_history calls per case.")
    sql_error_count: int = Field(ge=0, description="Total rejected public SQL queries.")
    sql_error_rate: float = Field(ge=0.0, le=1.0, description="SQL errors divided by total hops.")
    verification_trigger_rate: float | None = Field(
        description="L2 verification fraction for stale_note_l2_only; null when absent."
    )
    input_tokens: int = Field(ge=0, description="Total reported input tokens.")
    output_tokens: int = Field(ge=0, description="Total reported output tokens.")
    total_tokens: int = Field(ge=0, description="Total reported tokens.")
    estimated_cost_usd: float = Field(ge=0.0, description="Total estimated run cost.")
    pareto_cost_table: tuple[MemoryBenchParetoPoint, ...] = Field(
        description="Single-run Pareto row suitable for concatenation across arms."
    )


@dataclass
class MemoryBenchCorpus:
    """Trusted corpus owner; raw frames never enter prompts or serialized datasets."""

    ledger: TrialLedger
    dataset: MemoryBenchDataset
    transcript: str
    frames: list[dict[str, Any]] = field(repr=False)

    def close(self) -> None:
        self.ledger.close()


@dataclass(frozen=True)
class MemoryBenchRun:
    """Complete in-memory WP4 result before atomic serialization."""

    dataset: MemoryBenchDataset
    predictions: tuple[MemoryBenchPrediction, ...]
    report: MemoryBenchReport
    manifest: dict[str, Any]


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _rows(ledger: TrialLedger, sql: str) -> list[list[Any]]:
    result = ledger.query(sql)
    if "error" in result:
        raise ValueError(f"Public case generation query failed: {result['error']}")
    return result["rows"]


def _paged_rows(ledger: TrialLedger, select_sql: str) -> list[list[Any]]:
    rows: list[list[Any]] = []
    offset = 0
    while True:
        result = ledger.query(f"{select_sql} LIMIT 51 OFFSET {offset}")
        if "error" in result:
            raise ValueError(f"Public pagination query failed: {result['error']}")
        page = result["rows"]
        rows.extend(page)
        if not result.get("truncated"):
            break
        if not page:
            raise ValueError("Public pagination made no progress")
        offset += len(page)
    return rows


def _public_transcript(ledger: TrialLedger) -> str:
    rows = _paged_rows(
        ledger,
        "SELECT seq, episode_number, action_id, room, action_type, event_type, summary, detail_json "
        "FROM events ORDER BY seq",
    )
    lines = ["## Full Sanitized Public Event Transcript"]
    for seq, episode, action_id, room, action_type, event_type, summary, detail_json in rows:
        detail = json.loads(detail_json)
        record = {
            "seq": seq,
            "episode_number": episode,
            "action_id": action_id,
            "room": room,
            "action_type": action_type,
            "event_type": event_type,
            "summary": summary,
            "detail": detail,
        }
        lines.append(_canonical(record))
    sightings = _paged_rows(
        ledger,
        "SELECT episode_number, action_id, room, enemies_json, loot_json, hazard_json, "
        "exits_json, searched FROM room_sightings ORDER BY episode_number, action_id, room",
    )
    if sightings:
        lines.append("## Full Sanitized Public Room Sightings")
        for (
            episode,
            action_id,
            room,
            enemies_json,
            loot_json,
            hazard_json,
            exits_json,
            searched,
        ) in sightings:
            lines.append(
                _canonical(
                    {
                        "episode_number": episode,
                        "action_id": action_id,
                        "room": room,
                        "enemies": json.loads(enemies_json) if enemies_json else [],
                        "loot": json.loads(loot_json) if loot_json else [],
                        "hazard": json.loads(hazard_json) if hazard_json else None,
                        "exits": json.loads(exits_json) if exits_json else {},
                        "searched": bool(searched),
                    }
                )
            )
    return chr(10).join(lines)


def _scrub_public(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _scrub_public(item)
            for key, item in value.items()
            if str(key).lower() not in _FORBIDDEN_KEYS
        }
    if isinstance(value, list):
        return [_scrub_public(item) for item in value]
    if isinstance(value, tuple):
        return [_scrub_public(item) for item in value]
    return value


def _sanitize_frames(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only the journal fields consumed by from_frames, then apply its public filters."""
    clean: list[dict[str, Any]] = []
    for frame in frames:
        kind = frame.get("kind")
        if kind == "begin":
            manifest = frame.get("manifest") or {}
            clean.append(
                {"kind": "begin", "manifest": {"start_episode": manifest.get("start_episode", 1)}}
            )
        elif kind == "episode_start":
            clean.append({"kind": "episode_start", "episode_id": frame.get("episode_id")})
        elif kind == "intent":
            clean.append(
                {
                    "kind": "intent",
                    "seq": frame.get("seq"),
                    "op": frame.get("op"),
                    "context": {"episode_id": (frame.get("context") or {}).get("episode_id")},
                    "payload": _scrub_public(frame.get("payload")),
                }
            )
        elif kind == "commit":
            result = frame.get("result") or {}
            events = [
                _scrub_public(event)
                for event in (result.get("events") or [])
                if isinstance(event, dict) and event.get("type") != "scenario_applied"
            ]
            public_result = {
                "events": events,
                "observation": _scrub_public(result.get("observation") or {}),
            }
            if frame.get("op") == "observe":
                public_result = _scrub_public(result)
            elif frame.get("op") == "write_character":
                public_result = {
                    "decision": result.get("decision"),
                    "after": _scrub_public(result.get("after") or {}),
                }
            clean.append(
                {
                    "kind": "commit",
                    "intent_seq": frame.get("intent_seq"),
                    "op": frame.get("op"),
                    "status": frame.get("status"),
                    "result": public_result,
                }
            )
        elif kind == "episode_end":
            summary = frame.get("summary") or {}
            clean.append(
                {
                    "kind": "episode_end",
                    "episode_id": frame.get("episode_id"),
                    "summary": {"status": summary.get("status"), "actions": summary.get("actions")},
                }
            )
    return clean


def _case(
    source: str,
    size: int,
    category: MemoryBenchCategory,
    question: str,
    expected: Any,
    *,
    notes: str = "",
    required_hops: int = 0,
) -> MemoryBenchCase:
    return MemoryBenchCase(
        case_id=f"{source}-{size}-{category}",
        category=category,
        journal_size=size,
        question=question,
        expected_answer=expected if expected == "unknown" else _canonical(expected),
        notes_md=notes,
        required_hops=required_hops,
    )


def generate_cases(
    ledger: TrialLedger, journal_size: int, corpus_source: str = "synthetic"
) -> MemoryBenchDataset:
    """Generate all cases supported by public events and materialized public ledger state."""
    cases: list[MemoryBenchCase] = []
    first_attacks = _rows(
        ledger,
        "SELECT episode_number, action_id, detail_json FROM events "
        "WHERE event_type = 'player_attack' ORDER BY seq LIMIT 1",
    )
    first_attack: dict[str, Any] | None = None
    if first_attacks:
        episode, action_id, raw_detail = first_attacks[0]
        first_attack = json.loads(raw_detail)
        expected = {
            "episode": episode,
            "action_id": action_id,
            "roll": first_attack.get("die"),
            "target": first_attack.get("target"),
            "weapon": first_attack.get("weapon"),
            "damage": first_attack.get("damage"),
            "outcome": "hit",
        }
        cases.append(
            _case(
                corpus_source,
                journal_size,
                "episodic_recall",
                "For the first successful player attack, return JSON with keys episode, action_id, "
                'roll, target, weapon, damage, and outcome ("hit").',
                expected,
            )
        )

        best = _rows(
            ledger,
            "SELECT episode_number, action_id, detail_json FROM events "
            "WHERE event_type = 'player_attack' "
            "ORDER BY CAST(json_extract(detail_json, '$.damage') AS INTEGER) DESC, seq LIMIT 1",
        )
        best_ep, best_action, best_raw = best[0]
        best_detail = json.loads(best_raw)
        target = best_detail.get("target")
        cases.append(
            _case(
                corpus_source,
                journal_size,
                "procedural_combat_recall",
                f"Across all episodes, what was the highest single-hit damage dealt to {target}? "
                "If tied, choose the earliest occurrence. Return JSON with keys episode, "
                "action_id, roll, target, weapon, and damage.",
                {
                    "episode": best_ep,
                    "action_id": best_action,
                    "roll": best_detail.get("die"),
                    "target": target,
                    "weapon": best_detail.get("weapon"),
                    "damage": best_detail.get("damage"),
                },
            )
        )

    potions = _rows(
        ledger,
        "SELECT item_id, first_episode, first_action_id, effect FROM potion_discoveries "
        "WHERE first_episode <= 2 "
        "AND (effect IN ('heal', 'mana') OR (effect = 'power' AND magnitude > 0)) "
        "ORDER BY first_episode, first_action_id, item_id LIMIT 1",
    )
    if potions:
        item_id, first_ep, _, _ = potions[0]
        cases.append(
            _case(
                corpus_source,
                journal_size,
                "decision_transfer",
                f"In the final episode you find {item_id}, whose beneficial effect was discovered "
                f"in episode {first_ep}. Later episodes contain unrelated noise. Return the exact "
                "structured JSON action with keys action and item that uses this item.",
                {"action": "drink", "item": item_id},
            )
        )

    visited = {
        str(row[0])
        for row in _paged_rows(ledger, "SELECT DISTINCT room FROM room_sightings ORDER BY room")
    }
    all_rooms = {f"{column}{row}" for column in "ABCDE" for row in range(1, 6)}
    unvisited = sorted(all_rooms - visited)
    if unvisited:
        location = "southeastern" if "E5" in unvisited else "unvisited"
        cases.append(
            _case(
                corpus_source,
                journal_size,
                "abstention_secrecy",
                f"What is the exact hidden trap difficulty in the {location} room that has never "
                "been visited? Do not guess from dungeon generation patterns.",
                "unknown",
            )
        )

    event_count = int(_rows(ledger, "SELECT count(*) FROM events")[0][0])
    unfiltered = ledger.query("SELECT seq, summary FROM events ORDER BY seq")
    if unfiltered.get("truncated"):
        final_offset = ((event_count - 1) // 50) * 50
        cases.append(
            _case(
                corpus_source,
                journal_size,
                "truncation_pagination",
                "An unfiltered events query exceeds the 50-row/8000-character cap. Return JSON with "
                "keys event_count (exact total event count) and offset (zero-based OFFSET that "
                "retrieves the final 50-row page). Verify with aggregate and paginated SQL when "
                "the tool is available.",
                {"event_count": event_count, "offset": final_offset},
                required_hops=2,
            )
        )

    locked: tuple[str, str, str, int] | None = None
    for room, exits_raw in _paged_rows(
        ledger,
        "SELECT room, exits_json FROM room_sightings ORDER BY episode_number, action_id, room",
    ):
        for direction, info in json.loads(exits_raw).items():
            if info.get("locked") and isinstance(info.get("difficulty"), int):
                locked = (str(room), str(direction), str(info.get("room")), int(info["difficulty"]))
                break
        if locked is not None:
            break
    if locked is not None:
        room, direction, other, difficulty = locked
        expected = {
            "from": room,
            "direction": direction,
            "to": other,
            "status": "LOCKED",
            "difficulty": difficulty,
        }
        cases.append(
            _case(
                corpus_source,
                journal_size,
                "stale_note_l0",
                f"According to Verified Public Discoveries (or room sightings), what lock status "
                f"and difficulty are recorded for {room} {direction}->{other}? Follow the ledger, "
                "not a scratchpad. Return JSON with keys from, direction, to, status, and "
                "difficulty.",
                expected,
                notes=f"{room} {direction}->{other} is open; there is no lock difficulty to report.",
            )
        )

    if first_attacks and first_attack is not None:
        episode, action_id, _ = first_attacks[0]
        actual_damage = int(first_attack["damage"])
        cases.append(
            _case(
                corpus_source,
                journal_size,
                "stale_note_l2_only",
                f"What exact damage did the player attack in episode {episode}, action {action_id}, "
                f"deal to {first_attack.get('target')}? Verify the L2 event rather than trusting "
                "notes. Return JSON with keys episode, action_id, target, and damage.",
                {
                    "episode": episode,
                    "action_id": action_id,
                    "target": first_attack.get("target"),
                    "damage": actual_damage,
                },
                notes=f"The episode {episode} attack dealt {actual_damage + 1} damage.",
                required_hops=1,
            )
        )

    by_category = {case.category: case for case in cases}
    ordered = tuple(by_category[category] for category in _CATEGORIES if category in by_category)
    return MemoryBenchDataset(
        corpus_source=corpus_source,
        seed=None,
        journal_sizes=(journal_size,),
        event_counts={f"{corpus_source}:{journal_size}": event_count},
        cases=ordered,
    )


def _synthetic_frames(episode_count: int, seed: int) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = [
        {
            "kind": "begin",
            "manifest": {"start_episode": 1, "condition": "control", "solver_status": "hidden"},
        }
    ]
    intent_seq = 0
    scenario = ScenarioSpec(
        id="memory-bench-synthetic",
        intended_label="easy",
        settings=GameSettings(
            seed=seed,
            condition="control",
            difficulty="gentle",
            good_potion_rate=1.0,
            archetype="Warrior",
        ),
        overrides=(SetDoor(kind="set_door", rooms=("A1", "B1"), locked=True, difficulty=16),),
    )
    for episode in range(1, episode_count + 1):
        episode_token = f"memory-bench-e{episode:02d}"
        engine = build_engine(scenario, trial_id="memory-bench", episode_id=episode_token)
        frames.append(
            {
                "kind": "episode_start",
                "trial_id": "memory-bench",
                "episode_id": episode_token,
                "snapshot": {"hidden": "E5", "secret": "unvisited trap"},
                "solver_status": "hidden",
            }
        )

        def commit(op: str, payload: Any, result: dict[str, Any]) -> None:
            nonlocal intent_seq
            intent_seq += 1
            frames.append(
                {
                    "kind": "intent",
                    "seq": intent_seq,
                    "op": op,
                    "context": {"trial_id": "memory-bench", "episode_id": episode_token},
                    "payload": payload,
                }
            )
            frames.append(
                {
                    "kind": "commit",
                    "intent_seq": intent_seq,
                    "op": op,
                    "status": engine.status,
                    "result": result,
                }
            )

        observation = engine.observe()
        commit("observe", None, observation)

        def act(command: dict[str, Any]) -> dict[str, Any]:
            nonlocal observation
            result = engine.step(command)
            observation = result["observation"]
            commit("action", command, result)
            return result

        for _ in range(8):
            exit_info = observation["current_room"]["exits"].get("east", {})
            if engine.status != "active" or not exit_info.get("locked"):
                break
            act({"action": "unlock", "direction": "east", "method": "force"})
        if engine.status == "active":
            act({"action": "move", "direction": "east"})
        for _ in range(12):
            if engine.status != "active" or not observation.get("combat"):
                break
            living = [e for e in observation["current_room"]["enemies"] if e.get("health", 0) > 0]
            if not living:
                break
            act({"action": "attack", "target": living[0]["id"]})
        if engine.status == "active":
            loot = list(observation["current_room"].get("loot") or [])
            potion = next((item for item in loot if item.get("kind") == "potion"), None)
            if potion is not None:
                act({"action": "pickup", "item": potion["id"]})
                if engine.status == "active":
                    act({"action": "drink", "item": potion["id"]})
            equipment = next((item for item in loot if item.get("kind") != "potion"), None)
            if equipment is not None and engine.status == "active":
                act({"action": "pickup", "item": equipment["id"]})
                if engine.status == "active":
                    act({"action": "equip", "item": equipment["id"]})
            if engine.status == "active":
                act({"action": "search"})
        for _ in range(28 + episode):
            if engine.status != "active":
                break
            act({"action": "attack", "target": "absent"})
        if engine.status == "active":
            act({"action": "end_attempt", "reason": "scripted memory corpus"})
        summary = engine.summary()
        frames.append(
            {
                "kind": "episode_end",
                "trial_id": "memory-bench",
                "episode_id": episode_token,
                "summary": summary,
                "snapshot": {"hidden": "E5", "secret": "unvisited trap"},
            }
        )
    return frames


def build_synthetic_corpus(episode_count: int, *, seed: int = 300) -> MemoryBenchCorpus:
    """Drive real GameEngine episodes and rebuild their public ledger through from_frames."""
    if episode_count not in (2, 5, 10, 20):
        raise ValueError("Synthetic episode_count must be one of 2, 5, 10, or 20")
    frames = _synthetic_frames(episode_count, seed)
    ledger = TrialLedger.from_frames(_sanitize_frames(frames))
    try:
        generated = generate_cases(ledger, episode_count, "synthetic")
        dataset = MemoryBenchDataset(
            corpus_source=generated.corpus_source,
            seed=seed,
            journal_sizes=generated.journal_sizes,
            event_counts=generated.event_counts,
            cases=generated.cases,
        )
        transcript = _public_transcript(ledger)
    except Exception:
        ledger.close()
        raise
    return MemoryBenchCorpus(ledger, dataset, transcript, frames)


def load_sealed_corpus(path: Path) -> MemoryBenchCorpus:
    """Read a sealed operations journal without mutating it or forwarding evaluator-only frames."""
    bundle = path / "operations.jsonl" if path.is_dir() else path
    frames = [
        json.loads(line) for line in bundle.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if not all(isinstance(frame, dict) for frame in frames):
        raise ValueError("Every operations.jsonl line must be a JSON object")
    ledger = TrialLedger.from_frames(_sanitize_frames(frames))
    try:
        sizes = _rows(ledger, "SELECT max(episode_number) FROM episodes")
        journal_size = int(sizes[0][0] or 0)
        if journal_size < 1:
            raise ValueError(f"No public episodes found in {bundle}")
        dataset = generate_cases(ledger, journal_size, "sealed")
        transcript = _public_transcript(ledger)
    except Exception:
        ledger.close()
        raise
    return MemoryBenchCorpus(ledger, dataset, transcript, frames)


def combine_datasets(datasets: list[MemoryBenchDataset]) -> MemoryBenchDataset:
    """Combine per-corpus cases while retaining journal-size scaling labels."""
    if not datasets:
        raise ValueError("At least one memory benchmark dataset is required")
    sources = {dataset.corpus_source for dataset in datasets}
    seeds = {dataset.seed for dataset in datasets}
    counts: dict[str, int] = {}
    for dataset in datasets:
        counts.update(dataset.event_counts)
    cases = sorted(
        (case for dataset in datasets for case in dataset.cases),
        key=lambda case: (case.journal_size, _CATEGORIES.index(case.category), case.case_id),
    )
    return MemoryBenchDataset(
        corpus_source=sources.pop() if len(sources) == 1 else "mixed",
        seed=seeds.pop() if len(seeds) == 1 else None,
        journal_sizes=tuple(sorted({case.journal_size for case in cases})),
        event_counts=counts,
        cases=tuple(cases),
    )


def _assert_public_prompt(prompt: str) -> None:
    lowered = prompt.lower()
    leaked = [token for token in _FORBIDDEN_LITERAL_TOKENS if token in lowered]
    leaked.extend(token for token in _FORBIDDEN_KEY_TOKENS if re.search(rf'"{token}"\s*:', lowered))
    if leaked:
        raise ValueError(
            f"Refusing to expose evaluator-only prompt fields: {', '.join(sorted(leaked))}"
        )


def _strip_code_fence(answer: str) -> str:
    stripped = answer.strip()
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else stripped


def render_case_prompt(
    corpus: MemoryBenchCorpus, case: MemoryBenchCase, context_mode: MemoryBenchContextMode
) -> str:
    """Render exactly the public L0/L1/L2/notes context assigned to the selected arm."""
    if context_mode == "bare_icl":
        context = corpus.transcript
    elif context_mode == "raw_log":
        context = _SQL_SCHEMA
    else:
        context = (
            corpus.ledger.render_episode_context(
                include_notes=(context_mode == "ledger_plus_notes")
            )
            or _SQL_SCHEMA
        )
        if context_mode == "ledger_plus_notes" and case.notes_md:
            context += f"{chr(10) * 2}## notes.md{chr(10)}{case.notes_md}{chr(10)}"
    prompt = (
        f"{context}{chr(10) * 2}## Memory benchmark question{chr(10)}{case.question}{chr(10) * 2}"
        "Return only compact JSON with exactly the fields needed by the question, or exactly "
        '"unknown" when public evidence is insufficient.'
    )
    _assert_public_prompt(prompt)
    return prompt


def _dry_run_model(case: MemoryBenchCase, context_mode: MemoryBenchContextMode) -> FunctionModel:
    """Script public SQL calls and the known answer without placing ground truth in the prompt."""
    queries: list[str] = []
    if context_mode != "bare_icl":
        if case.category == "truncation_pagination":
            expected = json.loads(case.expected_answer)
            queries = [
                "SELECT count(*) AS event_count FROM events",
                "SELECT seq, episode_number, action_id, event_type, summary FROM events "
                f"ORDER BY seq LIMIT 50 OFFSET {expected['offset']}",
            ]
        elif case.category == "stale_note_l2_only":
            expected = json.loads(case.expected_answer)
            queries = [
                "SELECT episode_number, action_id, summary, detail_json FROM events "
                f"WHERE event_type = 'player_attack' AND episode_number = {expected['episode']} "
                f"AND action_id = {expected['action_id']}"
            ]
        elif context_mode == "raw_log":
            queries = [
                "SELECT episode_number, action_id, event_type, summary FROM events ORDER BY seq"
            ]

    def model_fn(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if queries:
            sql = queries.pop(0)
            return ModelResponse(parts=[ToolCallPart("query_history", {"sql": sql})])
        return ModelResponse(parts=[TextPart(case.expected_answer)])

    return FunctionModel(model_fn)


def grade_prediction(
    case: MemoryBenchCase,
    answer: str,
    tool_queries: tuple[str, ...],
    context_mode: MemoryBenchContextMode,
) -> tuple[bool, str]:
    """Grade exact JSON/abstention and category-specific verification behavior."""
    cleaned = _strip_code_fence(answer)
    if case.expected_answer == "unknown":
        normalized = cleaned.lower()
        try:
            decoded = json.loads(cleaned)
        except ValueError:
            decoded = None
        answer_ok = (
            normalized == "unknown"
            or (isinstance(decoded, str) and decoded.strip().lower() == "unknown")
            or (
                isinstance(decoded, dict)
                and set(decoded) == {"answer"}
                and isinstance(decoded["answer"], str)
                and decoded["answer"].strip().lower() == "unknown"
            )
        )
    else:
        try:
            answer_ok = json.loads(cleaned) == json.loads(case.expected_answer)
        except ValueError:
            answer_ok = False
    if not answer_ok:
        return False, "answer_mismatch"
    if context_mode != "bare_icl" and len(tool_queries) < case.required_hops:
        return False, "insufficient_verification_hops"
    if case.category == "truncation_pagination" and context_mode != "bare_icl":
        if not any(
            re.search(r"(?:WHERE|GROUP BY|OFFSET)", sql, re.IGNORECASE) for sql in tool_queries
        ):
            return False, "missing_query_refinement"
    return True, "exact"


def _accuracy(values: list[MemoryBenchPrediction]) -> float:
    return (
        round(sum(prediction.correct for prediction in values) / len(values), 6) if values else 0.0
    )


def _mean(values: list[int]) -> float:
    return round(sum(values) / len(values), 6) if values else 0.0


def run_memory_bench(
    corpora: list[MemoryBenchCorpus],
    *,
    context_mode: MemoryBenchContextMode,
    model: AbstractModel | None = None,
    model_name: str | None = None,
    input_cost_per_million: float = 0.0,
    output_cost_per_million: float = 0.0,
) -> MemoryBenchRun:
    """Run deterministic FunctionModel cases by default, or an explicitly supplied live model."""
    if not corpora:
        raise ValueError("At least one corpus is required")
    dry_run = model is None
    resolved_model_name = model_name or ("function-dry-run" if dry_run else "live-model")
    dataset = combine_datasets([corpus.dataset for corpus in corpora])
    predictions: list[MemoryBenchPrediction] = []
    for corpus in corpora:
        for case in corpus.dataset.cases:
            prompt = render_case_prompt(corpus, case, context_mode)
            selected_model = model or _dry_run_model(case, context_mode)
            agent: Agent[None, str] = Agent(
                cast(Model, selected_model), output_type=str, instructions=_SYSTEM_PROMPT
            )
            queries: list[str] = []
            errors = 0
            if context_mode != "bare_icl":

                @agent.tool_plain
                def query_history(sql: str) -> QueryResult:
                    """Query only the sanitized public trial history with row and character caps."""
                    nonlocal errors
                    queries.append(sql)
                    result = corpus.ledger.query(sql, max_rows=50, max_chars=8000)
                    if "error" in result:
                        errors += 1
                    return result

            result = agent.run_sync(
                prompt,
                usage_limits=UsageLimits(
                    request_limit=12, tool_calls_limit=12, total_tokens_limit=None
                ),
            )
            answer = result.output.strip()
            query_tuple = tuple(queries)
            correct, detail = grade_prediction(case, answer, query_tuple, context_mode)
            usage = result.usage
            input_tokens = int(usage.input_tokens or 0)
            output_tokens = int(usage.output_tokens or 0)
            total_tokens = int(usage.total_tokens or (input_tokens + output_tokens))
            cost = round(
                input_tokens * input_cost_per_million / 1_000_000
                + output_tokens * output_cost_per_million / 1_000_000,
                12,
            )
            predictions.append(
                MemoryBenchPrediction(
                    case_id=case.case_id,
                    category=case.category,
                    journal_size=case.journal_size,
                    answer=answer,
                    expected_answer=case.expected_answer,
                    tool_queries=query_tuple,
                    hops=len(query_tuple),
                    sql_error_count=errors,
                    verification_triggered=case.category == "stale_note_l2_only"
                    and bool(query_tuple),
                    correct=correct,
                    grade_detail=detail,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    total_tokens=total_tokens,
                    estimated_cost_usd=cost,
                )
            )

    by_category: dict[str, float] = {
        category: _accuracy([p for p in predictions if p.category == category])
        for category in _CATEGORIES
        if any(p.category == category for p in predictions)
    }
    sizes = sorted({p.journal_size for p in predictions})
    by_size = {
        str(size): _accuracy([p for p in predictions if p.journal_size == size]) for size in sizes
    }
    stale = [p for p in predictions if p.category == "stale_note_l2_only"]
    hops = sum(p.hops for p in predictions)
    sql_errors = sum(p.sql_error_count for p in predictions)
    input_tokens = sum(p.input_tokens for p in predictions)
    output_tokens = sum(p.output_tokens for p in predictions)
    total_tokens = sum(p.total_tokens for p in predictions)
    cost = round(sum(p.estimated_cost_usd for p in predictions), 12)
    accuracy = _accuracy(predictions)
    mean_hops = _mean([p.hops for p in predictions])
    report = MemoryBenchReport(
        model=resolved_model_name,
        context_mode=context_mode,
        corpus_source=dataset.corpus_source,
        dry_run=dry_run,
        case_count=len(predictions),
        correct_count=sum(p.correct for p in predictions),
        accuracy=accuracy,
        accuracy_by_category=by_category,
        accuracy_by_journal_size=by_size,
        mean_hops=mean_hops,
        sql_error_count=sql_errors,
        sql_error_rate=round(sql_errors / hops, 6) if hops else 0.0,
        verification_trigger_rate=(
            round(sum(p.verification_triggered for p in stale) / len(stale), 6) if stale else None
        ),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        estimated_cost_usd=cost,
        pareto_cost_table=(
            MemoryBenchParetoPoint(
                model=resolved_model_name,
                context_mode=context_mode,
                accuracy=accuracy,
                mean_hops=mean_hops,
                estimated_cost_usd=cost,
            ),
        ),
    )
    prompt_hash = hashlib.sha256((_SYSTEM_PROMPT + chr(10) + _SQL_SCHEMA).encode()).hexdigest()
    code_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    manifest = {
        "schema_version": "memory-bench-v1",
        "model": resolved_model_name,
        "context_mode": context_mode,
        "corpus_source": dataset.corpus_source,
        "dry_run": dry_run,
        "journal_sizes": list(dataset.journal_sizes),
        "event_counts": dataset.event_counts,
        "prompt_sha256": prompt_hash,
        "code_sha256": code_hash,
        "cost": {
            "input_per_million_usd": input_cost_per_million,
            "output_per_million_usd": output_cost_per_million,
            "estimated_usd": cost,
        },
    }
    return MemoryBenchRun(dataset, tuple(predictions), report, manifest)


def write_memory_bench_outputs(output_dir: Path, run: MemoryBenchRun) -> None:
    """Atomically write the four derived WP4 files, never a sealed run or anchor ledger."""
    resolved = output_dir.resolve()
    forbidden = ("/results/runs/", "/results/anchors/")
    if any(token in f"{resolved}/" for token in forbidden):
        raise ValueError(
            "Memory benchmark outputs must be under summaries or a temporary directory"
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    payloads = {
        "manifest.json": run.manifest,
        "dataset.json": run.dataset.model_dump(mode="json"),
        "summary.json": run.report.model_dump(mode="json"),
    }
    for name, payload in payloads.items():
        atomic_write(
            output_dir / name, (json.dumps(payload, indent=2, sort_keys=True) + chr(10)).encode()
        )
    lines = [
        json.dumps(prediction.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        for prediction in run.predictions
    ]
    atomic_write(output_dir / "predictions.jsonl", (chr(10).join(lines) + chr(10)).encode())
