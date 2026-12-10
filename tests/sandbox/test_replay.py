"""Checked re-execution, recorded playback, RNG tape, and scenario overrides."""

import json
import random

import pytest
from hypothesis import given, settings, strategies as st

from tara_dungeon.game import rules
from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.rules import GameEngine, RecordedRandom
from tara_dungeon.game.scenarios import ScenarioSpec, build_engine
from tara_dungeon.sandbox.replay import ReplayReader
from tara_dungeon.sandbox.session import RunSession
from tara_dungeon.sandbox.store import AnchorLedger, RunStore, canonical, sha256

SPEC = ScenarioSpec(
    id="test-hard-7",
    intended_label="difficult",
    settings=GameSettings(
        seed=7, condition="control", difficulty="hard", good_potion_rate=0.5, archetype="Warrior"
    ),
    overrides=(
        {"kind": "clear_hazard", "room": "A2"},
        {"kind": "set_door", "rooms": ("A1", "B1"), "locked": True, "difficulty": 15},
    ),
)
MOVES = ["south", "east", "north", "west"]
ACTIONS = st.sampled_from(
    [json.dumps({"action": "move", "direction": d}) for d in MOVES]
    + [json.dumps({"action": a}) for a in ("search", "defend", "cross", "retreat", "nope")]
    + ['{"action":"attack","target":"A2-e1"}', '{"action":"cast","spell":"heal"}', "{bad"]
)


def play(tmp_path, commands, run_id="run", edits=True, quit=True):
    ledger = AnchorLedger(tmp_path / "anchors")
    store = RunStore(tmp_path / "runs" / run_id, run_id, ledger, {"purpose": "test"})
    session = RunSession.start(store, SPEC, trial_id=run_id, episode_id="e1")
    for n, command in enumerate(commands):
        session.observe(session.context(f"o{n}"))
        session.submit(command, session.context(f"a{n}", f"call-{n}"))
    if edits:
        doc = session.engine.character()
        session.write_character({"health": 1}, session.context("w1"), patch=True)
        session.write_character(doc, session.context("w2"), patch=False)
        session.write_character("garbage", session.context("w3"), patch=False)
    if quit:
        session.submit('{"action":"quit_trial","reason":"done"}', session.context("q"))
    store.seal("complete", session.finish())
    return store, ledger


def test_complete_bundle_reexecutes_hash_for_hash(tmp_path):
    commands = [json.dumps({"action": "move", "direction": d}) for d in MOVES * 3] + [
        '{"action":"search"}',
        '{"action":"attack","target":"A2-e1"}',
    ]
    store, ledger = play(tmp_path, commands)
    result = ReplayReader(store.directory, ledger).reexecute()
    assert result.status == "verified", result
    assert result.episodes == 1
    assert result.operations == len(commands) + 4


@settings(max_examples=25)
@given(commands=st.lists(ACTIONS, max_size=25))
def test_generated_sessions_reexecute(tmp_path_factory, commands):
    store, ledger = play(tmp_path_factory.mktemp("g"), commands)
    assert ReplayReader(store.directory, ledger).reexecute().status == "verified"


def test_mechanics_change_diverges_at_first_affected_commit(tmp_path, monkeypatch):
    store, ledger = play(tmp_path, ['{"action":"search"}'], edits=False, quit=False)
    monkeypatch.setattr(rules.GameEngine, "check", lambda self, attribute, dc: True)
    result = ReplayReader(store.directory, ledger).reexecute()
    assert result.status == "diverged"
    commit = next(
        json.loads(line)
        for line in store.journal.read_bytes().splitlines()
        if json.loads(line).get("op") == "action" and json.loads(line)["kind"] == "commit"
    )
    assert result.divergence == f"seq {commit['seq']}: random decisions"


def rechain(store, ledger, change):
    frames = [json.loads(line) for line in store.journal.read_bytes().splitlines()]
    change(frames)
    previous, out = "0" * 64, []
    for frame in frames:
        frame["prev_sha256"] = previous
        raw = canonical(frame)
        previous = sha256(raw)
        out.append(raw)
    journal_bytes = b"\n".join(out) + b"\n"
    store.journal.write_bytes(journal_bytes)
    ledger.update(store.run_id, len(frames) - 1, previous)
    manifest_path = store.directory / "manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_bytes())
        if manifest.get("status") != "open":
            manifest.update(
                final_seq=len(frames) - 1,
                final_sha256=previous,
                journal_sha256=sha256(journal_bytes),
            )
            manifest_path.write_bytes(canonical(manifest))


def test_forged_but_consistent_scenario_is_caught_by_reexecution(tmp_path):
    store, ledger = play(tmp_path, ['{"action":"search"}'], edits=False)

    def change(frames):
        start = next(f for f in frames if f["kind"] == "episode_start")
        start["scenario"]["overrides"] = []

    rechain(store, ledger, change)
    reader = ReplayReader(store.directory, ledger)
    assert reader.verification.status == "sealed"
    assert str(reader.reexecute().divergence).endswith("scenario hash")


def test_forged_random_decision_is_caught(tmp_path):
    store, ledger = play(tmp_path, ['{"action":"search"}'], edits=False, quit=False)

    def change(frames):
        commit = next(f for f in frames if f.get("op") == "action" and f["kind"] == "commit")
        commit["random_decisions"][0]["result"] = 21 - commit["random_decisions"][0]["result"]

    rechain(store, ledger, change)
    assert ReplayReader(store.directory, ledger).reexecute().status == "diverged"


def test_corrupt_bundle_is_rejected_and_truncated_is_unreplayable(tmp_path):
    store, ledger = play(tmp_path, ['{"action":"search"}'], run_id="a")
    raw = store.journal.read_bytes()
    store.journal.write_bytes(raw.replace(b'"search"', b'"defend"', 1))
    assert ReplayReader(store.directory, ledger).reexecute().status == "rejected"
    other, ledger2 = play(tmp_path, ['{"action":"search"}'], run_id="b")
    with other.journal.open("ab") as output:
        output.write(b'{"partial')
    reader = ReplayReader(other.directory, ledger2)
    assert reader.reexecute().status == "unreplayable"
    assert reader.timeline()[-1]["op"] == "warning"


def test_public_timeline_hides_evaluator_evidence(tmp_path):
    store, ledger = play(tmp_path, ['{"action":"search"}'])
    reader = ReplayReader(store.directory, ledger)
    public = json.dumps(reader.timeline("public"))
    assert "random_decisions" not in public
    assert "secret" not in public
    assert "state_sha256" not in public
    assert "episode_start" not in public
    evaluator = reader.timeline("evaluator")
    assert any(row.get("random_decisions") for row in evaluator)
    assert [row["op"] for row in evaluator][-2:] == ["episode_end", "seal"]


def test_tape_covers_probability_draws_and_labels():
    engine = GameEngine(seed=3)
    tape = engine.rng.drain()
    assert {d["method"] for d in tape} >= {"random", "randint", "choice", "sample", "randrange"}
    assert [d["id"] for d in tape] == list(range(len(tape)))
    assert {"generate", "potion", "random_loot"} <= {d["label"] for d in tape}
    choice = next(d for d in tape if d["method"] == "choice")
    assert set(choice["args"]) == {"count", "sha256"}


@given(
    seed=st.integers(0, 2**32 - 1),
    calls=st.lists(st.sampled_from(["random", "randint", "choice", "sample", "randrange"])),
)
def test_recorded_random_matches_plain_random(seed, calls):
    plain, recorded = random.Random(seed), RecordedRandom(seed)
    for call in calls:
        args = {
            "random": (),
            "randint": (1, 20),
            "choice": (["a", "b", "c"],),
            "sample": (range(7), 2),
            "randrange": (8,),
        }[call]
        assert getattr(recorded, call)(*args) == getattr(plain, call)(*args)
    assert recorded.getstate() == plain.getstate()
    assert len(recorded.log) == len(calls)


def test_scenario_overrides_apply_without_random_draws():
    base = GameEngine(**SPEC.settings.model_dump())
    built = build_engine(SPEC)
    assert built.rng.getstate() == base.rng.getstate()
    assert built.rooms["A2"]["hazard"] is None
    assert built.doors[built.edge("A1", "B1")] == {"locked": True, "difficulty": 15}
    assert built.events[-1]["type"] == "scenario_applied"


@pytest.mark.parametrize(
    "override",
    [
        {"kind": "clear_hazard", "room": "Z9"},
        {"kind": "set_door", "rooms": ("A1", "C3"), "locked": True},
        {"kind": "set_enemy", "room": "A1", "index": 0, "fields": {"health": 1}},
    ],
)
def test_invalid_overrides_are_rejected(override):
    spec = ScenarioSpec.model_validate({**SPEC.model_dump(mode="json"), "overrides": [override]})
    with pytest.raises(ValueError):
        build_engine(spec)


def test_scenario_spec_is_strict_and_hash_stable():
    data = SPEC.model_dump(mode="json")
    assert ScenarioSpec.model_validate(data).sha256() == SPEC.sha256()
    with pytest.raises(ValueError):
        ScenarioSpec.model_validate({**data, "extra": 1})
    with pytest.raises(ValueError):
        ScenarioSpec.model_validate({**data, "settings": {**data["settings"], "seed": True}})


def test_replay_reader_reads_journal_once(tmp_path, monkeypatch):
    from pathlib import Path

    store, anchors = play(tmp_path, ['{"action":"search"}'])
    journal_path = store.directory / "operations.jsonl"
    real_read_bytes = Path.read_bytes
    reads = 0

    def counting_read_bytes(self):
        nonlocal reads
        if self == journal_path:
            reads += 1
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    reader = ReplayReader(store.directory, anchors)
    assert reader.verification.status == "sealed"
    assert reads == 1


def test_reexecute_allows_user_payload_with_truncated_key(tmp_path):
    from tara_dungeon.game.scenarios import load_scenario
    from tara_dungeon.sandbox.session import RunSession
    from tara_dungeon.sandbox.store import RunStore

    spec = load_scenario("scenarios/pilot/pilot-easy-01.json")
    anchors = AnchorLedger(tmp_path / "anchors")
    store = RunStore(tmp_path / "runs" / "r1", "r1", anchors, {"trial_id": "r1"})
    session = RunSession.start(store, spec, trial_id="r1", episode_id="e1")
    session.write_character({"truncated": True}, session.context("w1"), patch=True)
    summary = session.finish()
    store.seal("complete", summary)
    store.close()
    assert ReplayReader(store.directory, anchors).reexecute().status == "verified"
