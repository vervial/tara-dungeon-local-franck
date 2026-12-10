"""Journal durability, integrity anchor, and fail-closed verification."""

import json
import os

import pytest

from tara_dungeon.sandbox import store as store_module
from tara_dungeon.sandbox.store import (
    PAYLOAD_LIMIT,
    AnchorLedger,
    RunStore,
    StoreError,
    canonical,
    sha256,
    verify,
)


@pytest.fixture
def ledger(tmp_path):
    return AnchorLedger(tmp_path / "anchors")


def open_store(tmp_path, ledger, run_id="run-1"):
    return RunStore(tmp_path / "runs" / run_id, run_id, ledger, {"purpose": "test"})


def committed(store, n=3):
    for i in range(n):
        store.operation("noop", {"i": i}, {"i": i}, lambda: ({"ok": True}, {}))


def test_sealed_bundle_verifies_and_manifest_records_final_hash(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store)
    store.seal("complete", {"n": 3})
    result = verify(store.directory, ledger)
    assert result.status == "sealed"
    assert result.problems == []
    manifest = json.loads((store.directory / "manifest.json").read_bytes())
    assert manifest["status"] == "complete"
    assert manifest["final_sha256"] == result.tail_sha256 == ledger.read("run-1")["sha256"]
    assert manifest["journal_sha256"] == sha256(store.journal.read_bytes())
    with pytest.raises(StoreError, match="sealed"):
        store.append("late")


def test_frames_are_canonical_and_chained(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store, 2)
    previous = "0" * 64
    for index, line in enumerate(store.journal.read_bytes().splitlines()):
        frame = json.loads(line)
        assert canonical(frame) == line
        assert frame["seq"] == index and frame["prev_sha256"] == previous
        previous = sha256(line)
    kinds = [json.loads(line)["kind"] for line in store.journal.read_bytes().splitlines()]
    assert kinds == ["begin", "intent", "commit", "intent", "commit"]


def test_fsync_failure_stops_the_store(tmp_path, ledger, monkeypatch):
    store = open_store(tmp_path, ledger)
    real = os.fsync
    monkeypatch.setattr(
        store_module.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(StoreError, match="disk full"):
        store.append("intent")
    monkeypatch.setattr(store_module.os, "fsync", real)
    with pytest.raises(StoreError, match="stopped"):
        store.append("intent")


def test_crash_between_journal_and_anchor_is_incomplete(tmp_path, ledger, monkeypatch):
    store = open_store(tmp_path, ledger)
    committed(store, 1)
    monkeypatch.setattr(ledger, "update", lambda *a: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(StoreError):
        store.operation("noop", {}, {}, lambda: ({}, {}))
    result = verify(store.directory, ledger)
    assert result.status == "incomplete"
    assert any("not anchored" in p for p in result.problems)
    assert any("Intent without result" in p for p in result.problems)


def test_execution_failure_records_abort_and_reraises(tmp_path, ledger):
    store = open_store(tmp_path, ledger)

    def boom():
        raise RuntimeError("engine bug")

    with pytest.raises(RuntimeError, match="engine bug"):
        store.operation("noop", {}, {}, boom)
    assert json.loads(store.journal.read_bytes().splitlines()[-1])["kind"] == "abort"
    assert verify(store.directory, ledger).status == "complete_unsealed"


def test_truncated_final_line_is_incomplete_and_bytes_are_retained(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store, 1)
    store.close()
    with store.journal.open("ab") as output:
        output.write(b'{"schema":"tara.op')
    before = store.journal.read_bytes()
    result = verify(store.directory, ledger)
    assert result.status == "incomplete"
    assert "Truncated final line" in result.problems[0]
    assert store.journal.read_bytes() == before


def test_intent_without_commit_is_incomplete(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    store.append("intent", op="action")
    assert verify(store.directory, ledger).status == "incomplete"


def rewrite(path, index, change):
    lines = path.read_bytes().splitlines()
    frame = json.loads(lines[index])
    change(frame)
    lines[index] = canonical(frame)
    path.write_bytes(b"\n".join(lines) + b"\n")


def test_modified_frame_is_corrupt_at_exact_sequence(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store, 3)
    store.close()
    rewrite(store.journal, 2, lambda f: f["result"].update(ok=False))
    result = verify(store.directory, ledger)
    assert result.status == "corrupt"
    assert result.problems == ["Broken chain at seq 3"]


def test_rewritten_chain_is_detected_by_anchor(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store, 2)
    store.close()
    lines = [json.loads(line) for line in store.journal.read_bytes().splitlines()]
    lines[2]["result"] = {"ok": False}
    previous, out = "0" * 64, []
    for frame in lines:
        frame["prev_sha256"] = previous
        raw = canonical(frame)
        previous = sha256(raw)
        out.append(raw)
    store.journal.write_bytes(b"\n".join(out) + b"\n")
    result = verify(store.directory, ledger)
    assert result.status == "corrupt"
    assert "Anchor hash mismatch" in result.problems[0]


def test_removed_suffix_is_detected_by_anchor(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store, 2)
    store.close()
    lines = store.journal.read_bytes().splitlines()
    store.journal.write_bytes(b"\n".join(lines[:-2]) + b"\n")
    result = verify(store.directory, ledger)
    assert result.status == "corrupt"
    assert "anchor records seq" in result.problems[0]


def test_missing_anchor_is_corrupt(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    ledger.path("run-1").unlink()
    assert verify(store.directory, ledger).problems == ["Missing host anchor"]


def test_noncanonical_reencoding_is_corrupt(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    store.close()
    frame = json.loads(store.journal.read_bytes())
    store.journal.write_bytes(json.dumps(frame).encode() + b"\n")
    assert verify(store.directory, ledger).status == "corrupt"


def test_oversized_and_unencodable_payloads_are_digested(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    store.operation("action", {}, "x" * (PAYLOAD_LIMIT + 1), lambda: ({}, {}))
    store.operation("action", {}, {1, 2}, lambda: ({}, {}))
    intents = [
        json.loads(line)
        for line in store.journal.read_bytes().splitlines()
        if json.loads(line)["kind"] == "intent"
    ]
    assert intents[0]["payload"]["truncated"] is True
    assert intents[1]["payload"]["unencodable"] is True


def test_existing_bundle_is_never_reused(tmp_path, ledger):
    open_store(tmp_path, ledger).close()
    with pytest.raises(FileExistsError):
        open_store(tmp_path, ledger)


def test_concurrent_appends_preserve_hash_chain_and_anchor(tmp_path, ledger):
    from concurrent.futures import ThreadPoolExecutor

    store = open_store(tmp_path, ledger)

    def write_batch(worker: int) -> None:
        for step in range(15):
            store.append("note", worker=worker, step=step)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(write_batch, worker) for worker in range(4)]
        for future in futures:
            future.result()

    store.seal("complete", {"notes": 60})
    result = verify(store.directory, ledger)
    assert result.status == "sealed"
    assert result.problems == []
    assert result.last_seq == 61


def test_unfinalized_or_mismatched_manifest_after_seal_is_detected(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store, 1)
    store.seal("complete", {"n": 1})
    manifest_path = store.directory / "manifest.json"
    original = json.loads(manifest_path.read_bytes())

    manifest_path.write_bytes(canonical({**original, "status": "open"}))
    incomplete = verify(store.directory, ledger)
    assert incomplete.status == "incomplete"
    assert any("Manifest was not finalized" in problem for problem in incomplete.problems)

    manifest_path.write_bytes(canonical({**original, "final_seq": original["final_seq"] - 1}))
    corrupt = verify(store.directory, ledger)
    assert corrupt.status == "corrupt"
    assert any("manifest does not match" in problem.lower() for problem in corrupt.problems)


def test_verify_rejects_deleted_status_tampered_manifest_and_bad_anchors(tmp_path, ledger):
    store = open_store(tmp_path, ledger)
    committed(store, 1)
    store.seal("complete", {"n": 1})
    manifest_path = store.directory / "manifest.json"
    original_manifest = json.loads(manifest_path.read_bytes())

    manifest_path.write_bytes(canonical({**original_manifest, "status": "win"}))
    assert verify(store.directory, ledger).status == "corrupt"

    manifest_path.write_bytes(canonical({**original_manifest, "run_id": "other"}))
    assert verify(store.directory, ledger).status == "corrupt"

    manifest_path.unlink()
    assert verify(store.directory, ledger).status == "corrupt"

    manifest_path.write_bytes(canonical(original_manifest))
    anchor_path = ledger.path("run-1")
    original_anchor = json.loads(anchor_path.read_bytes())
    anchor_path.write_bytes(canonical({**original_anchor, "run_id": "other"}))
    assert verify(store.directory, ledger).status == "corrupt"

    anchor_path.write_text("{not-json")
    assert verify(store.directory, ledger).status == "corrupt"


def test_seal_waits_for_in_flight_operation_before_closing(tmp_path, ledger):
    import threading

    store = open_store(tmp_path, ledger)
    entered = threading.Event()
    release = threading.Event()
    sealed_done = threading.Event()

    def slow_op():
        entered.set()
        assert release.wait(timeout=2.0)
        return {"ok": True}, {}

    op_thread = threading.Thread(target=lambda: store.operation("note", {}, {"x": 1}, slow_op))
    op_thread.start()
    assert entered.wait(timeout=2.0)

    seal_thread = threading.Thread(
        target=lambda: (store.seal("complete", {"ok": True}), sealed_done.set())
    )
    seal_thread.start()
    assert not sealed_done.wait(timeout=0.05)

    release.set()
    op_thread.join(timeout=2.0)
    seal_thread.join(timeout=2.0)
    assert sealed_done.is_set()
    assert verify(store.directory, ledger).status == "sealed"
