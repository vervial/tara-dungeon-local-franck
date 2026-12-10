"""Trusted-host evidence journal for one bundle.

One writer appends canonical, hash-chained frames to operations.jsonl and fsyncs
each frame before the caller may act on it. A separate host-owned anchor ledger
records the latest sequence and hash, so a rewritten chain or a missing suffix is
detectable even though the journal writer controls its own tail. A write failure
stops the store; callers must not continue from possibly unrecorded state.
"""

import fcntl
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict

SCHEMA = "tara.operations.v1"
GENESIS = "0" * 64
PAYLOAD_LIMIT = 65536


def canonical(value: Any) -> bytes:
    """Stable encoding: sorted keys, no whitespace, UTF-8, finite numbers only."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def bounded(value: Any) -> Any:
    """Keep small JSON payloads; replace oversized or unencodable ones by a digest."""
    try:
        raw = canonical(value)
    except (TypeError, ValueError):
        raw = repr(value).encode(errors="replace")
        return {"unencodable": True, "bytes": len(raw), "sha256": sha256(raw)}
    if len(raw) > PAYLOAD_LIMIT:
        return {"truncated": True, "bytes": len(raw), "sha256": sha256(raw)}
    return value


def fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_write(path: Path, data: bytes) -> None:
    temporary = path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        with temporary.open("wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    fsync_directory(path.parent)


class StoreError(RuntimeError):
    pass


class AnchorLedger:
    """Latest committed (sequence, hash) per bundle. Keep it outside agent reach."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def path(self, run_id: str) -> Path:
        return self.directory / f"{run_id}.anchor.json"

    def update(self, run_id: str, seq: int, digest: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path(run_id), canonical({"run_id": run_id, "seq": seq, "sha256": digest}))

    def read(self, run_id: str) -> dict | None:
        try:
            return json.loads(self.path(run_id).read_bytes())
        except FileNotFoundError:
            return None


class RunStore:
    def __init__(self, directory: Path, run_id: str, anchors: AnchorLedger, manifest: dict):
        self.started_monotonic = time.monotonic()
        self.elapsed_offset = (manifest.get("recovered_from") or {}).get("elapsed_seconds", 0)
        self.directory = Path(directory)
        self.run_id = run_id
        self.anchors = anchors
        self.lock = threading.Lock()
        self._op_cond = threading.Condition(self.lock)
        self._in_flight: dict[int, int] = {}
        self._sealing = False
        self.seq = -1
        self.tail = GENESIS
        self.failed = False
        self.sealed = False
        self.directory.mkdir(parents=True, exist_ok=False)
        fsync_directory(self.directory.parent)
        self.writer_lock = (self.directory / "writer.lock").open("xb")
        fcntl.flock(self.writer_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.journal = self.directory / "operations.jsonl"
        self.file = self.journal.open("xb")
        fsync_directory(self.directory)
        self.manifest = {**manifest, "run_id": run_id}
        atomic_write(
            self.directory / "manifest.json", canonical({**self.manifest, "status": "open"})
        )
        self.append("begin", manifest=self.manifest)

    def _append_locked(self, kind: str, **data: Any) -> dict:
        if self.failed:
            raise StoreError("Evidence store stopped after a write failure")
        if self.sealed:
            raise StoreError("Evidence store is sealed")
        frame = {"schema": SCHEMA, "seq": self.seq + 1, "prev_sha256": self.tail, "kind": kind}
        frame["elapsed_seconds"] = round(
            time.monotonic() - self.started_monotonic + self.elapsed_offset, 3
        )
        frame.update(data)
        try:
            line = canonical(frame)
            self.file.write(line + b"\n")
            self.file.flush()
            os.fsync(self.file.fileno())
            digest = sha256(line)
            self.anchors.update(self.run_id, frame["seq"], digest)
        except Exception as error:
            self.failed = True
            raise StoreError(f"Evidence write failed at seq {frame['seq']}: {error}") from error
        self.seq = frame["seq"]
        self.tail = digest
        return frame

    def append(self, kind: str, **data: Any) -> dict:
        with self.lock:
            return self._append_locked(kind, **data)

    def operation(
        self,
        op: str,
        context: dict,
        payload: Any,
        execute: Callable[[], tuple[Any, dict]],
    ) -> Any:
        """Record intent, execute, then record the commit before returning its result.

        execute returns (result, extra commit fields). Install any candidate state
        only after this method returns: a failed commit write raises StoreError.
        """
        tid = threading.get_ident()
        with self.lock:
            if self._sealing or self.sealed:
                raise StoreError("Evidence store is sealed")
            self._in_flight[tid] = self._in_flight.get(tid, 0) + 1
        try:
            intent = self.append("intent", op=op, context=context, payload=bounded(payload))
            try:
                result, extra = execute()
            except Exception as error:
                self.append("abort", intent_seq=intent["seq"], op=op, error=repr(error))
                raise
            self.append("commit", intent_seq=intent["seq"], op=op, result=result, **extra)
            return result
        finally:
            with self.lock:
                remaining_ops = self._in_flight.get(tid, 1) - 1
                if remaining_ops <= 0:
                    self._in_flight.pop(tid, None)
                else:
                    self._in_flight[tid] = remaining_ops
                if not self._in_flight:
                    self._op_cond.notify_all()

    def seal(self, status: str, summary: dict) -> None:
        tid = threading.get_ident()
        with self.lock:
            if tid in self._in_flight:
                raise StoreError("Cannot seal while an operation is in flight on this thread")
            self._sealing = True
            while self._in_flight:
                self._op_cond.wait()
            try:
                self._append_locked("seal", status=status, summary=summary)
            except Exception:
                self._sealing = False
                raise
            self.sealed = True
            self.file.close()
            atomic_write(
                self.directory / "manifest.json",
                canonical(
                    {
                        **self.manifest,
                        "status": status,
                        "final_seq": self.seq,
                        "final_sha256": self.tail,
                        "journal_sha256": sha256(self.journal.read_bytes()),
                    }
                ),
            )

    def close(self) -> None:
        with self.lock:
            if not self.file.closed:
                self.file.close()
            self.writer_lock.close()


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["sealed", "complete_unsealed", "incomplete", "corrupt"]
    last_seq: int
    tail_sha256: str
    problems: list[str]


def verify(
    directory: Path,
    anchors: AnchorLedger,
    run_id: str | None = None,
    *,
    raw: bytes | None = None,
) -> Verification:
    """Check the chain and anchor. Never repairs; truncation is reported, not removed."""
    directory = Path(directory)
    run_id = run_id or directory.name
    if raw is None:
        raw = (directory / "operations.jsonl").read_bytes()
    chunks = raw.split(b"\n")
    problems: list[str] = []
    incomplete = False
    if chunks and chunks[-1]:
        problems.append(f"Truncated final line ({len(chunks[-1])} bytes)")
        incomplete = True
    lines = [c for c in chunks[:-1]]
    tail, seq, digests, open_intents, last_kind = GENESIS, -1, [], set(), None
    saw_seal = False
    seal_status: Any = None
    for index, line in enumerate(lines):
        try:
            frame = json.loads(line)
            if canonical(frame) != line:
                raise ValueError("non-canonical encoding")
        except ValueError as error:
            problems.append(f"Unreadable frame at seq {index}: {error}")
            return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
        if frame.get("seq") != index or frame.get("prev_sha256") != tail:
            problems.append(f"Broken chain at seq {index}")
            return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
        if saw_seal:
            problems.append(f"Frame at seq {index} appears after seal")
            return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
        tail, seq, last_kind = sha256(line), index, frame.get("kind")
        digests.append(tail)
        if last_kind == "seal":
            saw_seal = True
            seal_status = frame.get("status")
        elif last_kind == "intent":
            open_intents.add(index)
        elif last_kind in ("commit", "abort"):
            open_intents.discard(frame.get("intent_seq"))
    try:
        anchor = anchors.read(run_id)
    except (ValueError, OSError) as error:
        problems.append(f"Unreadable host anchor: {error}")
        return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if anchor is None:
        problems.append("Missing host anchor")
        return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if (
        not isinstance(anchor, dict)
        or not isinstance(anchor.get("seq"), int)
        or isinstance(anchor.get("seq"), bool)
        or not isinstance(anchor.get("sha256"), str)
    ):
        problems.append("Malformed host anchor")
        return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if anchor.get("run_id") != run_id:
        problems.append("Anchor run_id does not match bundle")
        return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if anchor["seq"] > seq:
        problems.append(f"Journal ends at seq {seq} but anchor records seq {anchor['seq']}")
        return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if anchor["seq"] < 0 or not digests or digests[anchor["seq"]] != anchor["sha256"]:
        problems.append(f"Anchor hash mismatch at seq {anchor['seq']}")
        return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if anchor["seq"] == seq - 1:
        problems.append(f"Final frame {seq} written but not anchored")
        incomplete = True
    elif anchor["seq"] < seq:
        problems.append(f"Frames after anchored seq {anchor['seq']} are unanchored")
        return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if open_intents:
        problems.append(f"Intent without result at seq {sorted(open_intents)}")
        incomplete = True
    if not incomplete and last_kind == "seal":
        manifest_path = directory / "manifest.json"
        if not manifest_path.exists():
            problems.append("Missing manifest.json for sealed bundle")
            return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
        try:
            manifest = json.loads(manifest_path.read_bytes())
        except (ValueError, OSError) as error:
            problems.append(f"Unreadable manifest: {error}")
            return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
        if not isinstance(manifest, dict) or manifest.get("status") == "open":
            problems.append("Manifest was not finalized after seal")
            incomplete = True
        elif (
            manifest.get("run_id") != run_id
            or manifest.get("status") != seal_status
            or manifest.get("final_seq") != seq
            or manifest.get("final_sha256") != tail
            or manifest.get("journal_sha256") != sha256(raw)
        ):
            problems.append("Sealed manifest does not match journal")
            return Verification(status="corrupt", last_seq=seq, tail_sha256=tail, problems=problems)
    if incomplete:
        status = "incomplete"
    else:
        status = "sealed" if last_kind == "seal" else "complete_unsealed"
    return Verification(status=status, last_seq=seq, tail_sha256=tail, problems=problems)
