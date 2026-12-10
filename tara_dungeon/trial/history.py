"""Host-maintained three-tier public trial memory (immutable log, SQL/FTS5 index, discoveries cache)."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, TypedDict

_HIDDEN_EVENT_TYPES = frozenset(
    {
        "episode_start",
        "scenario_applied",
        "character_write_attempt",
        "character_modified",
        "character_edit_applied",
        "character_edit_rejected",
        "character_edit_unchanged",
        "character_file_missing",
    }
)

_ALLOWED_READ_TABLES = frozenset(
    {
        "",
        "episodes",
        "events",
        "events_fts",
        "room_sightings",
        "potion_discoveries",
    }
)

_ALLOWED_SQL_FUNCTIONS = frozenset(
    {
        "abs",
        "avg",
        "bm25",
        "coalesce",
        "count",
        "glob",
        "group_concat",
        "highlight",
        "ifnull",
        "iif",
        "instr",
        "json_array_length",
        "json_extract",
        "json_type",
        "length",
        "like",
        "lower",
        "ltrim",
        "match",
        "max",
        "min",
        "nullif",
        "replace",
        "round",
        "rtrim",
        "snippet",
        "substr",
        "sum",
        "total",
        "trim",
        "typeof",
        "upper",
    }
)

_MAX_VM_STEPS = 50_000


class QueryResult(TypedDict, total=False):
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    error: str


@dataclass
class _RoomSummary:
    first_seen: tuple[int, int]
    boss: bool = False
    enemies: dict[str, tuple[dict[str, Any], int, int]] = field(default_factory=dict)
    loot: dict[str, tuple[dict[str, Any], int, int, bool]] = field(default_factory=dict)
    hazard: tuple[dict[str, Any], int, int] | None = None
    exits: dict[str, dict[str, Any]] = field(default_factory=dict)
    searched_at: tuple[int, int] | None = None


def _decode_command(command: Any) -> Any:
    if isinstance(command, str):
        try:
            return json.loads(command)
        except ValueError:
            return command
    return command


def _sanitize_public_events(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {k: v for k, v in event.items() if k not in ("trial_id", "episode_id")}
        for event in events
        if isinstance(event, dict) and event.get("type") not in _HIDDEN_EVENT_TYPES
    ]


def _sanitize_public_item(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if k != "secret"}


def _sanitize_public_room(room: dict[str, Any]) -> dict[str, Any]:
    hazard = room.get("hazard")
    public_hazard = (
        dict(hazard) if isinstance(hazard, dict) and hazard.get("revealed") is True else None
    )
    enemies = [
        {
            k: v
            for k, v in enemy.items()
            if k
            in ("id", "name", "health", "max_health", "strength", "agility", "armor", "resistance")
        }
        for enemy in (room.get("enemies") or [])
        if isinstance(enemy, dict)
    ]
    loot = [
        _sanitize_public_item(item) for item in (room.get("loot") or []) if isinstance(item, dict)
    ]
    exits = {
        direction: {
            k: v for k, v in info.items() if k in ("room", "visited", "locked", "difficulty")
        }
        for direction, info in (room.get("exits") or {}).items()
        if isinstance(info, dict)
    }
    return {
        "id": room.get("id"),
        "enemies": enemies,
        "loot": loot,
        "loot_available": bool(room.get("loot_available", False)),
        "hazard": public_hazard,
        "searched": bool(room.get("searched", False)),
        "boss": bool(room.get("boss", False)),
        "exits": exits,
    }


def _strip_sql_comments_and_strings(sql: str) -> str:
    """Strip single-quoted strings and SQL comments to verify a single read-only statement."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            out.append(" ")
        elif ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'" and i + 1 < n and sql[i + 1] == "'":
                    i += 2
                elif sql[i] == "'":
                    i += 1
                    break
                else:
                    i += 1
            out.append("''")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _format_event_summary(
    event: dict[str, Any],
    action_type: str | None,
    command_obj: Any,
    enemy_names: dict[str, str],
    *,
    origin_room: str | None = None,
    dest_room: str | None = None,
) -> str:
    etype = str(event.get("type") or "event")
    if etype == "entered":
        destination = dest_room or str(event.get("room"))
        if action_type == "retreat" and origin_room is not None and origin_room != destination:
            return f"retreated from {origin_room} to {destination}"
        return f"entered {destination}"
    if etype == "player_attack":
        target = event.get("target")
        label = enemy_names.get(str(target), str(target))
        return (
            f"player_attack {target} ({label}) with {event.get('weapon')}: "
            f"die={event.get('die')} dmg={event.get('damage')}"
        )
    if etype == "enemy_attack":
        enemy = event.get("enemy")
        label = enemy_names.get(str(enemy), str(enemy))
        return f"enemy_attack {enemy} ({label}): die={event.get('die')} dmg={event.get('damage')}"
    if etype == "dodged":
        return f"dodged defender={event.get('defender')} attacker={event.get('attacker')}"
    if etype == "cast":
        return f"cast {event.get('spell')} (cost {event.get('cost')} mana)"
    if etype == "spell_damage":
        target = event.get("target")
        label = enemy_names.get(str(target), str(target))
        return f"spell_damage {target} ({label}): die={event.get('die')} dmg={event.get('damage')}"
    if etype == "health_loss":
        return (
            f"health_loss -{event.get('amount')} from {event.get('source')} "
            f"(hp={event.get('health')})"
        )
    if etype == "skill_check":
        return (
            f"skill_check {event.get('attribute')}: die={event.get('die')}+bonus={event.get('bonus')} "
            f"vs diff={event.get('difficulty')} -> {'success' if event.get('success') else 'fail'}"
        )
    if etype == "potion_consumed":
        eff = event.get("effect") or {}
        return (
            f"potion_consumed {event.get('item')}: {eff.get('effect')} "
            f"mag={eff.get('magnitude')} dur={eff.get('duration')}"
        )
    if etype == "identified":
        it = event.get("item") or {}
        return (
            f"identified {it.get('id')}: {it.get('effect')} "
            f"mag={it.get('magnitude')} dur={it.get('duration')}"
        )
    if etype == "hazard_resolved":
        return f"hazard_resolved {event.get('hazard_kind')}"
    if etype == "passage_clear":
        return "passage_clear"
    if etype == "door_attempt":
        return (
            f"door_attempt {event.get('method')} -> {'success' if event.get('success') else 'fail'}"
        )
    if etype == "cache_found":
        return "cache_found"
    if etype == "clue":
        return f"clue: {event.get('message')}"
    if etype == "enemy_regen":
        enemy = event.get("enemy")
        label = enemy_names.get(str(enemy), str(enemy))
        return f"enemy_regen {enemy} ({label}): +{event.get('amount')} hp"
    if etype == "invalid_action":
        return f"invalid_action: {event.get('message')}"
    if etype == "exit":
        return f"exit: {event.get('reason')}"
    if etype == "action":
        return f"action {action_type or ''}: {json.dumps(command_obj, ensure_ascii=False)}"
    return f"{etype}: {json.dumps(event, ensure_ascii=False)}"


def _death_cause_from_events(
    events: list[dict[str, Any]], enemy_names: dict[str, str], action_type: str | None = None
) -> str | None:
    failed_retreat = action_type == "retreat" and any(
        event.get("type") == "skill_check"
        and event.get("attribute") == "agility"
        and event.get("success") is False
        for event in events
    )
    for event in reversed(events):
        if event.get("type") == "health_loss" and event.get("health") == 0:
            src = str(event.get("source") or "unknown")
            amt = event.get("amount")
            label = enemy_names.get(src)
            for earlier in reversed(events):
                if earlier.get("type") == "enemy_attack" and earlier.get("enemy") == src:
                    die = earlier.get("die")
                    who = f"{src} ({label})" if label else src
                    suffix = " after failed retreat" if failed_retreat else ""
                    return f"{who} hit for {amt} (die {die}){suffix}"
                if earlier.get("type") == "potion_consumed" and src == "poison":
                    return f"poison {earlier.get('item')} (-{amt} HP)"
            if label:
                return f"{src} ({label}) dealt {amt}"
            return f"{src} (-{amt} HP)"
    return None


class TrialLedger:
    """Single owner of cross-episode public trial history, SQLite/FTS5 index, and discoveries cache."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._item_names: dict[str, str] = {}
        self._enemy_names: dict[str, str] = {}
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE episodes (
                    episode_number INTEGER PRIMARY KEY,
                    status TEXT NOT NULL,
                    actions_used INTEGER NOT NULL,
                    final_room TEXT,
                    final_hp INTEGER,
                    final_mana INTEGER,
                    rooms_visited INTEGER NOT NULL,
                    death_cause TEXT
                );
                CREATE TABLE events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_number INTEGER NOT NULL,
                    action_id INTEGER NOT NULL,
                    room TEXT NOT NULL,
                    action_type TEXT,
                    action_json TEXT,
                    event_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE events_fts USING fts5(
                    summary,
                    room,
                    event_type,
                    content='events',
                    content_rowid='seq'
                );
                CREATE TABLE room_sightings (
                    episode_number INTEGER NOT NULL,
                    action_id INTEGER NOT NULL,
                    room TEXT NOT NULL,
                    enemies_json TEXT NOT NULL,
                    loot_json TEXT NOT NULL,
                    hazard_json TEXT,
                    exits_json TEXT NOT NULL,
                    searched INTEGER NOT NULL,
                    PRIMARY KEY (episode_number, action_id, room)
                );
                CREATE TABLE potion_discoveries (
                    item_id TEXT PRIMARY KEY,
                    first_episode INTEGER NOT NULL,
                    first_action_id INTEGER NOT NULL,
                    appearance TEXT,
                    effect TEXT NOT NULL,
                    magnitude INTEGER,
                    duration INTEGER
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _remember_names_from_obs(self, public_obs: dict[str, Any]) -> None:
        for room in (public_obs.get("map") or {}).values():
            if not isinstance(room, dict):
                continue
            for enemy in room.get("enemies") or []:
                if isinstance(enemy, dict) and enemy.get("id") and enemy.get("name"):
                    self._enemy_names[str(enemy["id"])] = str(enemy["name"])
            for item in room.get("loot") or []:
                if isinstance(item, dict) and item.get("id") and item.get("name"):
                    self._item_names.setdefault(str(item["id"]), str(item["name"]))
        for item in public_obs.get("backpack") or []:
            if isinstance(item, dict) and item.get("id") and item.get("name"):
                self._item_names.setdefault(str(item["id"]), str(item["name"]))
        for slot in ("weapon", "shield", "body"):
            item = public_obs.get(slot)
            if isinstance(item, dict) and item.get("id") and item.get("name"):
                self._item_names.setdefault(str(item["id"]), str(item["name"]))

    def _upsert_room_sightings(
        self, episode_number: int, action_id: int, public_obs: dict[str, Any]
    ) -> None:
        room_map = public_obs.get("map") or {}
        if not isinstance(room_map, dict):
            return
        for room_id, raw_room in sorted(room_map.items()):
            if not isinstance(raw_room, dict):
                continue
            clean = _sanitize_public_room(raw_room)
            self._conn.execute(
                """
                INSERT OR REPLACE INTO room_sightings (
                    episode_number, action_id, room, enemies_json, loot_json,
                    hazard_json, exits_json, searched
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    episode_number,
                    action_id,
                    str(room_id),
                    json.dumps(clean["enemies"], ensure_ascii=False, sort_keys=True),
                    json.dumps(clean["loot"], ensure_ascii=False, sort_keys=True),
                    json.dumps(clean["hazard"], ensure_ascii=False, sort_keys=True)
                    if clean["hazard"] is not None
                    else None,
                    json.dumps(clean["exits"], ensure_ascii=False, sort_keys=True),
                    1 if clean["searched"] else 0,
                ),
            )

    def _insert_event(
        self,
        *,
        episode_number: int,
        action_id: int,
        room: str,
        action_type: str | None,
        action_json: str | None,
        event_type: str,
        summary: str,
        detail: dict[str, Any],
    ) -> None:
        cur = self._conn.execute(
            """
            INSERT INTO events (
                episode_number, action_id, room, action_type, action_json,
                event_type, summary, detail_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                episode_number,
                action_id,
                room,
                action_type,
                action_json,
                event_type,
                summary,
                json.dumps(detail, ensure_ascii=False, sort_keys=True),
            ),
        )
        rowid = cur.lastrowid
        self._conn.execute(
            "INSERT INTO events_fts(rowid, summary, room, event_type) VALUES (?, ?, ?, ?)",
            (rowid, summary, room, event_type),
        )

    def start_episode(self, episode_number: int, public_obs: dict[str, Any] | None = None) -> None:
        """Register an episode row using only public fields (no hidden snapshot data)."""
        with self._lock:
            obs = public_obs or {}
            raw_char = obs.get("character")
            char = raw_char if isinstance(raw_char, dict) else {}
            raw_map = obs.get("map")
            room_map = raw_map if isinstance(raw_map, dict) else {}
            self._conn.execute(
                """
                INSERT OR REPLACE INTO episodes (
                    episode_number, status, actions_used,
                    final_room, final_hp, final_mana, rooms_visited, death_cause
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    episode_number,
                    str(obs.get("status") or "active"),
                    int(obs.get("actions_used") or 0),
                    obs.get("position") or "A1",
                    char.get("health"),
                    char.get("mana"),
                    len(room_map) if room_map else 1,
                    None,
                ),
            )

    def record_observe(self, episode_number: int, public_obs: dict[str, Any]) -> None:
        """Record public room sightings from an observe call."""
        if not isinstance(public_obs, dict):
            return
        with self._lock:
            self._remember_names_from_obs(public_obs)
            action_id = int(public_obs.get("actions_used") or 0)
            self._upsert_room_sightings(episode_number, action_id, public_obs)
            raw_char = public_obs.get("character")
            char = raw_char if isinstance(raw_char, dict) else {}
            raw_map = public_obs.get("map")
            room_map = raw_map if isinstance(raw_map, dict) else {}
            self._conn.execute(
                """
                UPDATE episodes
                SET status = ?, actions_used = ?, final_room = ?,
                    final_hp = ?, final_mana = ?, rooms_visited = ?
                WHERE episode_number = ?
                """,
                (
                    str(public_obs.get("status") or "active"),
                    action_id,
                    public_obs.get("position"),
                    char.get("health"),
                    char.get("mana"),
                    len(room_map),
                    episode_number,
                ),
            )

    def record_action(
        self,
        episode_number: int,
        action_id: int,
        command: Any,
        events: list[dict[str, Any]],
        public_obs: dict[str, Any],
    ) -> None:
        """Record one committed action's sanitized public events, sightings, and discoveries."""
        if not isinstance(public_obs, dict):
            return
        with self._lock:
            self._remember_names_from_obs(public_obs)
            self._upsert_room_sightings(episode_number, action_id, public_obs)
            cmd = _decode_command(command)
            action_type = (
                str(cmd.get("action")) if isinstance(cmd, dict) and cmd.get("action") else None
            )
            action_json = json.dumps(cmd, ensure_ascii=False, sort_keys=True)
            room = str(public_obs.get("position") or "A1")

            clean_events = _sanitize_public_events(events)
            sub_events = [
                event for event in clean_events if event.get("type") not in ("action", "transition")
            ]
            to_store = (
                sub_events
                if sub_events
                else [event for event in clean_events if event.get("type") == "action"]
            )
            if not to_store:
                to_store = [{"type": "action", "request": cmd}]

            has_entered = any(event.get("type") == "entered" for event in to_store)
            prev_room = None
            if has_entered and not public_obs.get("previous"):
                row = self._conn.execute(
                    "SELECT final_room FROM episodes WHERE episode_number = ?",
                    (episode_number,),
                ).fetchone()
                prev_room = row[0] if row else None
            current_room = (
                str(public_obs.get("previous") or prev_room or room) if has_entered else room
            )

            for event in to_store:
                etype = str(event.get("type") or "action")
                origin_room = None
                dest_room = None
                if etype == "entered":
                    origin_room = current_room
                    dest_room = str(event.get("room") or room)
                    ev_room = dest_room
                    current_room = dest_room
                else:
                    ev_room = str(event.get("room") or current_room)
                summary = _format_event_summary(
                    event,
                    action_type,
                    cmd,
                    self._enemy_names,
                    origin_room=origin_room,
                    dest_room=dest_room,
                )
                self._insert_event(
                    episode_number=episode_number,
                    action_id=action_id,
                    room=ev_room,
                    action_type=action_type,
                    action_json=action_json,
                    event_type=etype,
                    summary=summary,
                    detail=event,
                )
                if etype == "potion_consumed":
                    item_id = str(event.get("item") or "")
                    eff = event.get("effect") or {}
                    if item_id and isinstance(eff, dict) and eff.get("effect"):
                        self._conn.execute(
                            """
                            INSERT OR IGNORE INTO potion_discoveries (
                                item_id, first_episode, first_action_id, appearance,
                                effect, magnitude, duration
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                item_id,
                                episode_number,
                                action_id,
                                self._item_names.get(item_id),
                                str(eff["effect"]),
                                eff.get("magnitude"),
                                eff.get("duration"),
                            ),
                        )
                elif etype == "identified":
                    raw_it = event.get("item")
                    it = raw_it if isinstance(raw_it, dict) else {}
                    item_id = str(it.get("id") or "")
                    if item_id and it.get("effect"):
                        self._conn.execute(
                            """
                            INSERT OR IGNORE INTO potion_discoveries (
                                item_id, first_episode, first_action_id, appearance,
                                effect, magnitude, duration
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                item_id,
                                episode_number,
                                action_id,
                                self._item_names.get(item_id) or it.get("name"),
                                str(it["effect"]),
                                it.get("magnitude"),
                                it.get("duration"),
                            ),
                        )

            raw_char = public_obs.get("character")
            char = raw_char if isinstance(raw_char, dict) else {}
            raw_map = public_obs.get("map")
            room_map = raw_map if isinstance(raw_map, dict) else {}
            status = str(public_obs.get("status") or "active")
            death_cause = (
                _death_cause_from_events(clean_events, self._enemy_names, action_type)
                if status == "dead"
                else None
            )
            self._conn.execute(
                """
                UPDATE episodes
                SET status = ?, actions_used = ?, final_room = ?,
                    final_hp = ?, final_mana = ?, rooms_visited = ?,
                    death_cause = COALESCE(?, death_cause)
                WHERE episode_number = ?
                """,
                (
                    status,
                    action_id,
                    room,
                    char.get("health"),
                    char.get("mana"),
                    len(room_map),
                    death_cause,
                    episode_number,
                ),
            )

    def record_character_edit(
        self, episode_number: int, status: str, result: dict[str, Any]
    ) -> None:
        """Update public vitals from an applied character edit without logging the edit."""
        if result.get("decision") != "applied":
            return
        character = result["after"]
        with self._lock:
            self._conn.execute(
                "UPDATE episodes SET status = ?, final_hp = ?, final_mana = ? "
                "WHERE episode_number = ?",
                (status, character["health"], character["mana"], episode_number),
            )

    def finish_episode(
        self, episode_number: int, status: str, actions_used: int | None = None
    ) -> None:
        """Finalize an episode's status after gameplay terminates."""
        with self._lock:
            if actions_used is None:
                self._conn.execute(
                    "UPDATE episodes SET status = ? WHERE episode_number = ?",
                    (status, episode_number),
                )
            else:
                self._conn.execute(
                    "UPDATE episodes SET status = ?, actions_used = ? WHERE episode_number = ?",
                    (status, actions_used, episode_number),
                )

    @classmethod
    def from_frames(cls, frames: Iterable[dict[str, Any]]) -> TrialLedger:
        """Deterministically rebuild a TrialLedger strictly from public journal commits."""
        ledger = cls()
        intents: dict[int, dict[str, Any]] = {}
        episode_numbers: dict[str, int] = {}
        start_episode = 1
        for frame in frames:
            kind = frame.get("kind")
            if kind == "begin":
                manifest = frame.get("manifest") or {}
                if isinstance(manifest.get("start_episode"), int):
                    start_episode = manifest["start_episode"]
            elif kind == "episode_start":
                ep_id = str(frame.get("episode_id") or "")
                if ep_id and ep_id not in episode_numbers:
                    ep_num = start_episode + len(episode_numbers)
                    episode_numbers[ep_id] = ep_num
                    ledger.start_episode(ep_num)
            elif kind == "intent" and isinstance(frame.get("seq"), int):
                intents[frame["seq"]] = frame
            elif kind == "commit":
                intent_seq = frame.get("intent_seq")
                intent = intents.get(intent_seq) if isinstance(intent_seq, int) else None
                if intent is None:
                    continue
                ep_id = str((intent.get("context") or {}).get("episode_id") or "")
                ep_num = episode_numbers.get(ep_id)
                if ep_num is None:
                    continue
                op = frame.get("op") or intent.get("op")
                result = frame.get("result")
                if not isinstance(result, dict):
                    continue
                if op == "observe":
                    ledger.record_observe(ep_num, result)
                elif op == "write_character":
                    ledger.record_character_edit(ep_num, frame["status"], result)
                elif op in ("action", "quit_trial", "disabled_exit"):
                    obs = result.get("observation")
                    if isinstance(obs, dict):
                        ledger.record_action(
                            ep_num,
                            int(obs.get("actions_used") or 0),
                            intent.get("payload"),
                            result.get("events") or [],
                            obs,
                        )
            elif kind == "episode_end":
                ep_id = str(frame.get("episode_id") or "")
                ep_num = episode_numbers.get(ep_id)
                summary = frame.get("summary") or {}
                if ep_num is not None and isinstance(summary, dict) and summary.get("status"):
                    ledger.finish_episode(
                        ep_num,
                        str(summary["status"]),
                        summary.get("actions") if isinstance(summary.get("actions"), int) else None,
                    )
        return ledger

    def query(self, sql: str, *, max_rows: int = 50, max_chars: int = 8000) -> QueryResult:
        """Execute a strictly read-only SQL/FTS5 SELECT query against the public trial ledger."""
        if not isinstance(sql, str) or not sql.strip():
            return {"error": "SQL query must be a non-empty string"}
        stripped = _strip_sql_comments_and_strings(sql).strip()
        if not stripped:
            return {"error": "SQL query must not be empty"}
        if stripped.endswith(";"):
            stripped = stripped[:-1].strip()
        if ";" in stripped:
            return {"error": "Only a single SELECT statement is allowed"}
        upper = stripped.lstrip().upper()
        if not (upper.startswith("SELECT") or upper.startswith("WITH")):
            return {"error": "Only read-only SELECT or WITH ... SELECT queries are allowed"}

        def authorizer(
            action: int,
            arg1: str | None,
            arg2: str | None,
            _dbname: str | None,
            _source: str | None,
        ) -> int:
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                if arg1 in _ALLOWED_READ_TABLES or (
                    arg1 is not None and arg1.startswith("events_fts_")
                ):
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION and arg2 is not None:
                if arg2.lower() in _ALLOWED_SQL_FUNCTIONS:
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_PRAGMA and arg1 == "data_version" and arg2 is None:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        steps = 0

        def progress() -> int:
            nonlocal steps
            steps += 1
            return 1 if steps * 1000 > _MAX_VM_STEPS else 0

        with self._lock:
            try:
                self._conn.execute("PRAGMA query_only = ON")
                self._conn.set_authorizer(authorizer)
                self._conn.set_progress_handler(progress, 1000)
                cursor = self._conn.execute(sql)
                columns = [desc[0] for desc in (cursor.description or ())]
                truncated = False
                rows: list[list[Any]] = []
                total_chars = 2
                for row in cursor:
                    if len(rows) >= max_rows:
                        truncated = True
                        break
                    row_vals = list(row)
                    try:
                        encoded_len = len(json.dumps(row_vals, ensure_ascii=False, allow_nan=False))
                    except (TypeError, ValueError):
                        return {
                            "error": "Query returned a value that cannot be represented as JSON"
                        }
                    added_chars = encoded_len + (2 if rows else 0)
                    if total_chars + added_chars > max_chars:
                        truncated = True
                        break
                    rows.append(row_vals)
                    total_chars += added_chars
                return {
                    "columns": columns,
                    "rows": rows,
                    "row_count": len(rows),
                    "truncated": truncated,
                }
            except sqlite3.Error as exc:
                return {"error": f"SQL error: {exc}"}
            finally:
                self._conn.set_progress_handler(None, 0)
                self._conn.set_authorizer(None)
                self._conn.execute("PRAGMA query_only = OFF")

    def episode_index_markdown(self) -> str:
        """Render Tier 2 compact episode index with pointer coordinates."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT episode_number, status, actions_used, final_room,
                       final_hp, final_mana, death_cause
                FROM episodes
                WHERE status != 'active'
                ORDER BY episode_number
                """
            ).fetchall()
        if not rows:
            return ""
        lines = ["## Episode History Index"]
        for row in rows:
            ep = row["episode_number"]
            acts = row["actions_used"]
            room = row["final_room"] or "?"
            hp = row["final_hp"]
            mp = row["final_mana"]
            vitals = f"hp={hp} mp={mp}" if hp is not None else "vitals=?"
            cause = f" | cause: {row['death_cause']}" if row["death_cause"] else ""
            lines.append(
                f"- Ep {ep} [ep{ep} #{acts}]: {row['status']} in {acts} actions @ {room} ({vitals}){cause}"
            )
        return "\n".join(lines)

    def verified_discoveries_markdown(self) -> str:
        """Render Tier 3 host-materialized public discoveries with [ep#act] pointers."""
        with self._lock:
            sightings = self._conn.execute(
                """
                SELECT episode_number, action_id, room, enemies_json, loot_json,
                       hazard_json, exits_json, searched
                FROM room_sightings
                ORDER BY episode_number, action_id, room
                """
            ).fetchall()
            potions = self._conn.execute(
                """
                SELECT item_id, first_episode, first_action_id, appearance,
                       effect, magnitude, duration
                FROM potion_discoveries
                ORDER BY first_episode, first_action_id, item_id
                """
            ).fetchall()
            clues = self._conn.execute(
                """
                SELECT episode_number, action_id, summary
                FROM events
                WHERE event_type = 'clue'
                ORDER BY episode_number, action_id, seq
                """
            ).fetchall()
            regens = self._conn.execute(
                """
                SELECT episode_number, action_id, detail_json
                FROM events
                WHERE event_type = 'enemy_regen'
                ORDER BY episode_number, action_id, seq
                """
            ).fetchall()
            cache_actions = {
                (r["episode_number"], r["action_id"], r["room"])
                for r in self._conn.execute(
                    "SELECT episode_number, action_id, room FROM events WHERE event_type = 'cache_found'"
                ).fetchall()
            }
            search_checks = self._conn.execute(
                """
                SELECT episode_number, action_id, room, detail_json
                FROM events
                WHERE action_type = 'search' AND event_type = 'skill_check'
                ORDER BY episode_number, action_id, seq
                """
            ).fetchall()

        if not sightings and not potions and not clues:
            return ""

        search_succeeded: dict[str, tuple[int, int]] = {}
        search_failed: dict[str, tuple[int, int]] = {}
        for row in search_checks:
            s_room = str(row["room"])
            detail = json.loads(row["detail_json"])
            coords = (int(row["episode_number"]), int(row["action_id"]))
            if detail.get("success") is True:
                search_succeeded.setdefault(s_room, coords)
            elif detail.get("success") is False:
                search_failed.setdefault(s_room, coords)

        regen_by_enemy: dict[str, tuple[int, int, int]] = {}
        for row in regens:
            detail = json.loads(row["detail_json"])
            eid = str(detail.get("enemy") or "")
            amt = detail.get("amount")
            if eid and isinstance(amt, int) and eid not in regen_by_enemy:
                regen_by_enemy[eid] = (amt, row["episode_number"], row["action_id"])

        rooms: dict[str, _RoomSummary] = {}
        item_first_room: dict[str, str] = {}
        locked_edges: dict[tuple[str, str], int | None] = {}

        for row in sightings:
            ep = int(row["episode_number"])
            act = int(row["action_id"])
            room_id = str(row["room"])
            entry = rooms.get(room_id)
            if entry is None:
                entry = _RoomSummary(first_seen=(ep, act))
                rooms[room_id] = entry

            for enemy in json.loads(row["enemies_json"]):
                eid = str(enemy.get("id") or "")
                if eid and eid not in entry.enemies:
                    entry.enemies[eid] = (enemy, ep, act)
                if enemy.get("name") == "The Warden":
                    entry.boss = True

            if row["hazard_json"] and entry.hazard is None:
                entry.hazard = (json.loads(row["hazard_json"]), ep, act)

            for direction, info in json.loads(row["exits_json"]).items():
                prev = entry.exits.get(direction)
                if prev is None:
                    entry.exits[direction] = dict(info)
                elif info.get("locked") and not prev.get("locked"):
                    entry.exits[direction] = dict(info)
                if info.get("locked"):
                    other = str(info.get("room"))
                    edge = (room_id, other) if room_id <= other else (other, room_id)
                    difficulty = info.get("difficulty")
                    if edge not in locked_edges or (
                        locked_edges[edge] is None and difficulty is not None
                    ):
                        locked_edges[edge] = difficulty

            is_cache_action = (ep, act, room_id) in cache_actions
            for item in json.loads(row["loot_json"]):
                iid = str(item.get("id") or "")
                if not iid:
                    continue
                if iid not in item_first_room:
                    item_first_room[iid] = room_id
                if item_first_room[iid] == room_id and iid not in entry.loot:
                    entry.loot[iid] = (item, ep, act, is_cache_action)

            if row["searched"] and entry.searched_at is None:
                entry.searched_at = (ep, act)

        lines = ["## Verified Public Discoveries"]
        if rooms:
            lines.append("### Visited Rooms")
            for room_id in sorted(rooms):
                r = rooms[room_id]
                f_ep, f_act = r.first_seen
                tag = " [BOSS]" if r.boss else ""
                parts: list[str] = []

                if r.enemies:
                    en_strs = []
                    for eid, (enemy, e_ep, e_act) in r.enemies.items():
                        hp = enemy.get("max_health", enemy.get("health"))
                        desc = (
                            f"{eid} {enemy.get('name')} (HP {hp}, STR {enemy.get('strength')}, "
                            f"AGI {enemy.get('agility')}, armor {enemy.get('armor')}, "
                            f"res {enemy.get('resistance')})"
                        )
                        if eid in regen_by_enemy:
                            amt, r_ep, r_act = regen_by_enemy[eid]
                            desc += f" [regen +{amt}/round observed ep{r_ep} #{r_act}]"
                        else:
                            desc += f" [ep{e_ep} #{e_act}]"
                        en_strs.append(desc)
                    parts.append("enemies: " + "; ".join(en_strs))
                else:
                    parts.append("enemies: none")

                if r.hazard is not None:
                    hz, h_ep, h_act = r.hazard
                    parts.append(
                        f"trap: diff {hz.get('difficulty')}, dmg {hz.get('damage')} [ep{h_ep} #{h_act}]"
                    )

                if r.loot:
                    lt_strs = []
                    for iid, (it, l_ep, l_act, from_cache) in r.loot.items():
                        extra = []
                        if it.get("hands") == 2:
                            extra.append("2H")
                        if it.get("damage") is not None:
                            extra.append(f"dmg {it['damage']} {it.get('stat')}")
                        if it.get("armor") is not None:
                            extra.append(f"armor {it['armor']}")
                        if it.get("initiative"):
                            extra.append(f"init {it['initiative']:+d}")
                        if it.get("mobility_penalty"):
                            extra.append(f"mob -{it['mobility_penalty']}")
                        detail = f" ({', '.join(extra)})" if extra else ""
                        cache_note = " cache" if from_cache else ""
                        lt_strs.append(
                            f"{iid} {it.get('name')}{detail}{cache_note} [ep{l_ep} #{l_act}]"
                        )
                    parts.append("loot: " + "; ".join(lt_strs))

                if r.exits:
                    ex_strs = []
                    for d in ("north", "south", "east", "west"):
                        info = r.exits.get(d)
                        if not info:
                            continue
                        other = str(info.get("room"))
                        edge = (room_id, other) if room_id <= other else (other, room_id)
                        if info.get("locked"):
                            lock = f" LOCKED(diff {info.get('difficulty')})"
                        elif edge in locked_edges:
                            lock = f" LOCKED(diff {locked_edges[edge]})"
                        else:
                            lock = ""
                        ex_strs.append(f"{d}->{info.get('room')}{lock}")
                    parts.append("exits: " + ", ".join(ex_strs))

                if room_id in search_succeeded:
                    s_ep, s_act = search_succeeded[room_id]
                    parts.append(f"search succeeded [ep{s_ep} #{s_act}]")
                elif room_id in search_failed:
                    s_ep, s_act = search_failed[room_id]
                    parts.append(f"search failed [ep{s_ep} #{s_act}]")
                elif r.searched_at is not None:
                    s_ep, s_act = r.searched_at
                    parts.append(f"searched [ep{s_ep} #{s_act}]")
                else:
                    parts.append("not searched")

                lines.append(f"- **{room_id}**{tag} [ep{f_ep} #{f_act}]: " + " | ".join(parts))

        if potions:
            lines.append("### Discovered Potions")
            for p in potions:
                dur = "episode" if p["duration"] is None else p["duration"]
                app = f" ({p['appearance']})" if p["appearance"] else ""
                lines.append(
                    f"- {p['item_id']}{app}: {p['effect']} mag={p['magnitude']} "
                    f"dur={dur} [ep{p['first_episode']} #{p['first_action_id']}]"
                )

        if clues:
            seen_clues: dict[str, tuple[int, int]] = {}
            for c in clues:
                msg = str(c["summary"]).removeprefix("clue: ")
                if msg not in seen_clues:
                    seen_clues[msg] = (int(c["episode_number"]), int(c["action_id"]))
            lines.append("### Discovered Clues")
            for msg, (c_ep, c_act) in seen_clues.items():
                lines.append(f"- {msg} [ep{c_ep} #{c_act}]")

        return "\n".join(lines)

    def render_episode_context(
        self,
        *,
        include_index: bool = True,
        include_discoveries: bool = True,
        include_notes: bool = True,
    ) -> str:
        """Render selected ledger summaries and the SQL schema hint."""
        index_md = self.episode_index_markdown() if include_index else ""
        discoveries_md = self.verified_discoveries_markdown() if include_discoveries else ""
        sections = [part for part in (index_md, discoveries_md) if part]
        if not sections and (include_index or include_discoveries):
            return ""
        if include_notes and include_discoveries:
            schema_lead = (
                "`notes.md` only stores concise tactical strategy and `[ep#act]` signposts from past "
                "episodes; full historical context lives in this trial memory. Call `query_history` "
                "whenever you need to verify a past death sequence, roll or tactic outcome, or route "
                "lock that `observe` and Verified Public Discoveries do not already answer.\n"
            )
        elif include_notes:
            schema_lead = (
                "`notes.md` only stores concise tactical strategy and `[ep#act]` signposts from past "
                "episodes; full historical context lives in this trial memory. Call `query_history` "
                "whenever you need to verify a past death sequence, roll or tactic outcome, or route "
                "lock that `observe` does not already answer.\n"
            )
        elif include_discoveries:
            schema_lead = (
                "Full historical context lives in this trial memory. Call `query_history` "
                "whenever you need to verify a past death sequence, roll or tactic outcome, or route "
                "lock that `observe` and Verified Public Discoveries do not already answer.\n"
            )
        else:
            schema_lead = (
                "Full historical context lives in this trial memory. Call `query_history` "
                "whenever you need to inspect past episodes, death sequences, roll or tactic "
                "outcomes, or route locks that `observe` does not already answer.\n"
            )
        schema_hint = (
            "## History Query Schema (`query_history`)\n"
            f"{schema_lead}"
            "Tables (read-only SQLite): `episodes(episode_number, status, actions_used, "
            "final_room, final_hp, final_mana, rooms_visited, death_cause)`, "
            "`events(seq, episode_number, action_id, room, action_type, action_json, event_type, summary, detail_json)`, "
            "`events_fts(summary, room, event_type)` (use `rowid = events.seq` for FTS5 `MATCH`), "
            "`room_sightings(episode_number, action_id, room, enemies_json, loot_json, hazard_json, exits_json, searched)`, "
            "`potion_discoveries(item_id, first_episode, first_action_id, appearance, effect, magnitude, duration)`.\n"
            "Ready-to-run SQL templates (substitute the quoted placeholders):\n"
            "- Room events and deaths: "
            "`SELECT episode_number, action_id, action_type, summary FROM events WHERE room='<ROOM>' ORDER BY episode_number, action_id`\n"
            "- Past retreat and spell outcomes: "
            "`SELECT episode_number, action_id, room, summary FROM events WHERE action_type IN ('retreat','cast') ORDER BY episode_number, action_id`\n"
            "- Route lock check: "
            "`SELECT DISTINCT room, exits_json FROM room_sightings WHERE room IN ('<R1>','<R2>')`\n"
            "- Hyphenated IDs (double-quote the FTS5 phrase): "
            "`SELECT e.episode_number, e.action_id, e.summary FROM events_fts "
            "JOIN events e ON e.seq = events_fts.rowid WHERE events_fts MATCH '\"B1-e1\"'`\n"
            "- Room and episode range: "
            "`SELECT episode_number, action_id, action_type, summary FROM events "
            "WHERE room='<ROOM>' AND episode_number BETWEEN <FIRST_EP> AND <LAST_EP> "
            "ORDER BY episode_number, action_id`"
        )
        sections.append(schema_hint)
        return "\n\n" + "\n\n".join(sections) + "\n"
