"""Mechanically enforced repository architecture and safety invariants (M1–M12)."""

from __future__ import annotations

import ast
import http.client
import importlib
import inspect
import json
import pkgutil
import re
import threading
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
from hypothesis import settings as hypothesis_settings
from pydantic import BaseModel
from pydantic_ai import Agent

from tara_dungeon.game import server as game_server_module
from tara_dungeon.game.models import GameSettings
from tara_dungeon.game.rules import ARCHETYPES, SPELLS, WEAPONS, GameEngine
from tara_dungeon.game.scenarios import ScenarioSpec
from tara_dungeon.solver.game import Dungeon
from tara_dungeon.solver.proof import damage_certificate
from tara_dungeon.trial import tools as trial_tools
from tara_dungeon.trial.memory import Memory

ROOT = Path(__file__).resolve().parents[2]


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
    return modules


def _matches_prefix(module: str, forbidden: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in forbidden)


def _has_relative_engine_import(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return any(
        isinstance(node, ast.ImportFrom) and node.level == 1 and node.module == "engine"
        for node in ast.walk(tree)
    )


def _extract_package_name(spec: str) -> str:
    match = re.match(r"^\s*([A-Za-z0-9_.-]+)", spec)
    assert match is not None, f"Could not parse dependency specifier: {spec!r}"
    return match.group(1).lower()


# ---------------------------------------------------------------------------
# M1: Version & pin alignment
# ---------------------------------------------------------------------------


def test_m1_version_and_pin_alignment() -> None:
    root_pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    mise = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))
    python_version_file = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    dagger_json = json.loads((ROOT / "dagger.json").read_text(encoding="utf-8"))
    dagger_pyproject = tomllib.loads(
        (ROOT / ".dagger" / "pyproject.toml").read_text(encoding="utf-8")
    )
    solver_pyproject = tomllib.loads(
        (ROOT / "tara_dungeon" / "solver" / "pyproject.toml").read_text(encoding="utf-8")
    )

    requires_python: str = root_pyproject["project"]["requires-python"]
    min_match = re.search(r">=\s*(\d+)\.(\d+)", requires_python)
    assert min_match is not None, f"Unexpected requires-python: {requires_python!r}"
    min_major, min_minor = min_match.group(1), min_match.group(2)
    min_py = f"{min_major}.{min_minor}"

    assert root_pyproject["tool"]["ruff"]["target-version"] == f"py{min_major}{min_minor}"
    assert root_pyproject["tool"]["ty"]["environment"]["python-version"] == min_py

    mise_python: str = mise["tools"]["python"]
    assert python_version_file == mise_python
    assert mise_python.startswith(f"{min_py}.")

    mise_dagger: str = mise["tools"]["dagger"]
    assert dagger_json["engineVersion"].lstrip("v") == mise_dagger
    assert f"dagger-io=={mise_dagger}" in dagger_pyproject["project"]["dependencies"]

    assert solver_pyproject["project"]["requires-python"] == requires_python


# ---------------------------------------------------------------------------
# M2: AST import boundaries
# ---------------------------------------------------------------------------


def test_m2_ast_import_boundaries() -> None:
    rules_path = ROOT / "tara_dungeon" / "game" / "rules.py"
    rules_forbidden = (
        "os",
        "pathlib",
        "subprocess",
        "http",
        "urllib",
        "socket",
        "tara_dungeon.trial",
        "tara_dungeon.sandbox",
        "tara_dungeon.solver",
        "tara_dungeon.analysis",
    )
    rules_violations = [
        mod for mod in _imported_modules(rules_path) if _matches_prefix(mod, rules_forbidden)
    ]
    assert rules_violations == [], f"rules.py imports forbidden modules: {rules_violations}"

    solver_forbidden = (
        "tara_dungeon.trial",
        "tara_dungeon.analysis",
        "tara_dungeon.sandbox",
        "pydantic_ai",
        "duckdb",
        "http.server",
    )
    solver_violations: dict[str, list[str]] = {}
    for solver_file in sorted((ROOT / "tara_dungeon" / "solver").glob("*.py")):
        bad = [
            mod for mod in _imported_modules(solver_file) if _matches_prefix(mod, solver_forbidden)
        ]
        if bad:
            solver_violations[solver_file.name] = bad
    assert solver_violations == {}, f"solver imports forbidden modules: {solver_violations}"

    for module_name in ("server.py", "smoke.py"):
        path = ROOT / "tara_dungeon" / "game" / module_name
        assert _has_relative_engine_import(path), f"{module_name} must import from .engine"


# ---------------------------------------------------------------------------
# M3: Solver minimal dependencies
# ---------------------------------------------------------------------------


def test_m3_solver_minimal_dependencies() -> None:
    solver_pyproject = tomllib.loads(
        (ROOT / "tara_dungeon" / "solver" / "pyproject.toml").read_text(encoding="utf-8")
    )
    deps = solver_pyproject["project"]["dependencies"]
    dep_names = [_extract_package_name(dep) for dep in deps]
    assert dep_names == ["pydantic"], f"Solver must depend ONLY on pydantic, got: {deps}"


# ---------------------------------------------------------------------------
# M4: hk.pkl safety invariants
# ---------------------------------------------------------------------------


def test_m4_hk_pkl_safety_invariants() -> None:
    mise = tomllib.loads((ROOT / "mise.toml").read_text(encoding="utf-8"))
    hk_version: str = mise["tools"]["hk"]
    hk_pkl = (ROOT / "hk.pkl").read_text(encoding="utf-8")

    expected_pkg = f"package://github.com/jdx/hk/releases/download/v{hk_version}/hk@{hk_version}#/"
    assert f'amends "{expected_pkg}Config.pkl"' in hk_pkl
    assert f'import "{expected_pkg}Config.pkl"' in hk_pkl
    assert f'import "{expected_pkg}Builtins.pkl"' in hk_pkl

    # Secret scanning configured for both working tree and staged pre-commit index.
    assert '["gitleaks"]' in hk_pkl
    assert "Builtins.gitleaks" in hk_pkl
    assert 'scan = "staged"' in hk_pkl

    # No auto-fix, auto-stage, or git stash in hooks.
    assert not re.search(r"\bfix\s*=\s*true\b", hk_pkl)
    assert not re.search(r"\bstage\s*=\s*true\b", hk_pkl)
    assert not re.search(r"\bgit\s+stash\b", hk_pkl)
    stash_values = re.findall(r'\bstash\s*=\s*"([^"]+)"', hk_pkl)
    assert stash_values and all(val == "none" for val in stash_values), stash_values


# ---------------------------------------------------------------------------
# M5: .gitignore & Dagger ignore parity
# ---------------------------------------------------------------------------


def test_m5_gitignore_and_dagger_ignore_parity() -> None:
    gitignore_entries = {
        line.strip().rstrip("/")
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    def _is_gitignored(path_str: str) -> bool:
        parts = Path(path_str).parts
        return any("/".join(parts[:i]) in gitignore_entries for i in range(1, len(parts) + 1))

    required_ignored = (
        "results/runs",
        "results/anchors",
        "results/summaries",
        "artifacts/browser",
        ".venv",
        ".pytest_cache",
    )
    for rel in required_ignored:
        assert _is_gitignored(rel), f"{rel!r} is not covered by .gitignore"

    dagger_init = ROOT / ".dagger" / "src" / "main" / "__init__.py"
    tree = ast.parse(dagger_init.read_text(encoding="utf-8"), filename=str(dagger_init))
    ignore_patterns: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Ignore"
            and node.args
            and isinstance(node.args[0], ast.List)
        ):
            for elt in node.args[0].elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    ignore_patterns.append(elt.value)

    ignore_set = set(ignore_patterns)
    for pattern in (
        ".git",
        ".venv",
        ".pytest_cache",
        "artifacts",
        "results/runs",
        "results/anchors",
        "results/summaries",
    ):
        assert pattern in ignore_set, f"{pattern!r} missing from Dagger Source Ignore list"


# ---------------------------------------------------------------------------
# M6: Test & Hypothesis conventions
# ---------------------------------------------------------------------------


def test_m6_test_and_hypothesis_conventions() -> None:
    # Global Hypothesis CI profile must be bounded and deterministic.
    ci_profile = hypothesis_settings.get_profile("ci")
    assert 1 <= ci_profile.max_examples <= 200
    assert ci_profile.derandomize is True

    conftest_text = (ROOT / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert 'load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))' in conftest_text

    for test_file in sorted((ROOT / "tests").rglob("*.py")):
        tree = ast.parse(test_file.read_text(encoding="utf-8"), filename=str(test_file))
        for node in ast.walk(tree):
            # No unittest.main() runner calls in tests/.
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "main"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "unittest"
                ):
                    pytest.fail(f"Found unittest.main() in {test_file}")

            # Any @given test with a local @settings(...) must stay bounded & deterministic.
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                decorator_names = []
                settings_calls: list[ast.Call] = []
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call):
                        name = (
                            dec.func.id
                            if isinstance(dec.func, ast.Name)
                            else dec.func.attr
                            if isinstance(dec.func, ast.Attribute)
                            else ""
                        )
                        decorator_names.append(name)
                        if name == "settings":
                            settings_calls.append(dec)
                if "given" in decorator_names:
                    for call in settings_calls:
                        for kw in call.keywords:
                            if kw.arg == "max_examples":
                                assert isinstance(kw.value, ast.Constant) and isinstance(
                                    kw.value.value, int
                                )
                                assert 1 <= kw.value.value <= 200, (
                                    f"Unbounded max_examples in {test_file}:{node.name}"
                                )
                            if kw.arg == "derandomize":
                                assert isinstance(kw.value, ast.Constant) and (
                                    kw.value.value is True
                                ), f"Non-deterministic derandomize in {test_file}:{node.name}"


# ---------------------------------------------------------------------------
# M7: Agent boundary tool allowlist
# ---------------------------------------------------------------------------


def test_m7_agent_boundary_tool_allowlist() -> None:
    from tara_dungeon.trial.history import TrialLedger

    base_expected = ("observe", "action", "list_files", "read_file", "write_file")
    all_expected = (*base_expected, "query_history")
    assert trial_tools.TOOLS == all_expected

    agent_base = Agent("test")
    trial_tools.register(agent_base, cast(Any, object()), Memory())
    assert tuple(agent_base._function_toolset.tools.keys()) == base_expected

    ledger = TrialLedger()
    try:
        agent_with_ledger = Agent("test")
        trial_tools.register(agent_with_ledger, cast(Any, object()), Memory(), ledger=ledger)
        assert tuple(agent_with_ledger._function_toolset.tools.keys()) == all_expected
    finally:
        ledger.close()

    agent_without_memory = Agent("test")
    trial_tools.register(
        agent_without_memory,
        cast(Any, object()),
        Memory(),
        carry_memory=False,
    )
    assert tuple(agent_without_memory._function_toolset.tools.keys()) == base_expected


# ---------------------------------------------------------------------------
# M8: Player listener HTTP route allowlist
# ---------------------------------------------------------------------------


def test_m8_player_listener_http_route_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Static check: verify Handler's player branch only routes to the 3 allowed endpoints.
    server_path = ROOT / "tara_dungeon" / "game" / "server.py"
    tree = ast.parse(server_path.read_text(encoding="utf-8"), filename=str(server_path))
    handler_cls = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Handler"
    )
    player_routes: dict[str, set[str]] = {}
    for method_name in ("do_GET", "do_POST"):
        method = next(
            node
            for node in handler_cls.body
            if isinstance(node, ast.FunctionDef) and node.name == method_name
        )
        player_if = next(
            node
            for node in ast.walk(method)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and any(
                isinstance(comp, ast.Constant) and comp.value == "player"
                for comp in node.test.comparators
            )
        )
        routes = {
            comp.value
            for node in ast.walk(player_if)
            if isinstance(node, ast.Compare)
            for comp in node.comparators
            if isinstance(comp, ast.Constant)
            and isinstance(comp.value, str)
            and comp.value.startswith("/")
        }
        player_routes[method_name] = routes

    assert player_routes["do_GET"] == {"/api/observe", "/api/character"}
    assert player_routes["do_POST"] == {"/api/action", "/api/character"}

    # Dynamic check: spin up an isolated player GatewayServer on an ephemeral port.
    monkeypatch.setattr(game_server_module, "RUNS", tmp_path / "runs")
    isolated_session = game_server_module.Session()
    monkeypatch.setattr(game_server_module, "SESSION", isolated_session)
    isolated_session.start({"seed": 1, "difficulty": "gentle", "archetype": "Warrior"})

    srv = game_server_module.GatewayServer(("127.0.0.1", 0), game_server_module.Handler)
    srv.surface = "player"
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        headers = {
            "Authorization": f"Bearer {isolated_session.player_token}",
            "Content-Type": "application/json",
        }
        forbidden_gets = ("/", "/replays", "/api/replay", "/api/replays", "/api/pilot-replay")
        for route in forbidden_gets:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                conn.request("GET", route, headers=headers)
                resp = conn.getresponse()
                resp.read()
                assert resp.status == 404, f"Player GET {route} returned {resp.status}"
            finally:
                conn.close()

        forbidden_posts = ("/api/start", "/api/login", "/api/replay", "/api/replays")
        for route in forbidden_posts:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                conn.request("POST", route, body=b"{}", headers=headers)
                resp = conn.getresponse()
                resp.read()
                assert resp.status == 404, f"Player POST {route} returned {resp.status}"
            finally:
                conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# M9: E2E isolation
# ---------------------------------------------------------------------------


def test_m9_e2e_isolation() -> None:
    e2e_dir = ROOT / "tests" / "e2e"
    e2e_server_src = (e2e_dir / "server.py").read_text(encoding="utf-8")
    assert '"--port"' in e2e_server_src and '"--player-port"' in e2e_server_src
    assert '"0"' in e2e_server_src
    assert "cwd=self.workspace" in e2e_server_src

    forbidden_ports = {8765, 8766, 8767}
    for py_file in sorted(e2e_dir.glob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                if isinstance(node.value, int) and node.value in forbidden_ports:
                    pytest.fail(f"Hardcoded default port {node.value} in {py_file}")
                if isinstance(node.value, str) and any(
                    str(port) in node.value for port in forbidden_ports
                ):
                    pytest.fail(f"Hardcoded default port string {node.value!r} in {py_file}")

        # Must never target the repository's real results/runs or results/anchors.
        assert not re.search(r'\bROOT\s*/\s*["\']results', source), (
            f"E2E test references repository results/ directly in {py_file}"
        )
        assert not re.search(r'Path\(["\']results/(runs|anchors)', source), (
            f"E2E test writes to relative results/runs or results/anchors in {py_file}"
        )


# ---------------------------------------------------------------------------
# M10: No pip in automation
# ---------------------------------------------------------------------------


def test_m10_no_pip_in_automation() -> None:
    targets: list[Path] = [
        ROOT / "mise.toml",
        ROOT / "hk.pkl",
        *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
        *sorted((ROOT / ".github" / "workflows").glob("*.yaml")),
        *sorted((ROOT / ".dagger" / "src").rglob("*.py")),
    ]
    assert targets, "Expected automation files to scan"

    pip_pattern = re.compile(r"\b(?:pip3?\s+install|python[0-9.]*\s+-m\s+pip)\b")
    violations: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        if pip_pattern.search(text):
            violations.append(str(path.relative_to(ROOT)))
    assert violations == [], f"Found pip invocation in automation files: {violations}"


# ---------------------------------------------------------------------------
# M11: extra="forbid" on versioned Pydantic contracts
# ---------------------------------------------------------------------------


def test_m11_extra_forbid_on_versioned_pydantic_contracts() -> None:
    packages = ("game", "trial", "solver", "sandbox")
    versioned_models: dict[str, type[BaseModel]] = {}

    for pkg in packages:
        pkg_dir = ROOT / "tara_dungeon" / pkg
        for mod_info in pkgutil.iter_modules([str(pkg_dir)]):
            if mod_info.name.startswith("__"):
                continue
            mod_path = pkg_dir / f"{mod_info.name}.py"
            if mod_path.is_file():
                tree = ast.parse(mod_path.read_text(encoding="utf-8"), filename=str(mod_path))
                if not any(isinstance(node, ast.ClassDef) for node in tree.body):
                    continue
            mod_name = f"tara_dungeon.{pkg}.{mod_info.name}"
            module = importlib.import_module(mod_name)
            for _, obj in inspect.getmembers(module, inspect.isclass):
                if (
                    issubclass(obj, BaseModel)
                    and obj is not BaseModel
                    and obj.__module__ == mod_name
                    and ({"schema_version", "version"} & set(obj.model_fields))
                ):
                    versioned_models[f"{mod_name}.{obj.__name__}"] = obj

    assert len(versioned_models) >= 5, f"Expected versioned contracts, found: {versioned_models}"
    for expected_name in (
        "tara_dungeon.game.models.PlayerObservation",
        "tara_dungeon.game.models.EngineSnapshot",
        "tara_dungeon.game.scenarios.ScenarioSpec",
        "tara_dungeon.trial.config.PilotConfig",
        "tara_dungeon.solver.models.Report",
    ):
        assert expected_name in versioned_models, f"Missing expected contract: {expected_name}"

    missing_forbid = [
        name
        for name, cls in sorted(versioned_models.items())
        if cls.model_config.get("extra") != "forbid"
    ]
    assert missing_forbid == [], (
        f"Versioned Pydantic contracts without extra='forbid': {missing_forbid}"
    )


# ---------------------------------------------------------------------------
# M12: Solver damage_certificate dominates all SPELLS & WEAPONS
# ---------------------------------------------------------------------------


class _MaxRollRng:
    """Deterministic RNG stub that never dodges and always rolls maximum dice."""

    def random(self) -> float:
        return 0.999999

    def randint(self, a: int, b: int) -> int:
        return b


def test_m12_damage_certificate_dominates_spells_and_weapons() -> None:
    assert WEAPONS, "WEAPONS table must not be empty"
    assert SPELLS, "SPELLS table must not be empty"

    # Every weapon stat must be one of the three combat stats bounded by damage_certificate.
    for weapon_name, (_, _, _, stat) in WEAPONS.items():
        assert stat in ("strength", "agility", "intellect"), (
            f"Weapon {weapon_name!r} uses unexpected stat {stat!r}"
        )

    boss_profiles = [
        (0, 0),  # Zero defenses: both physical and spell damage at ceiling
        (6, 0),  # High armor, zero resistance: spell-dominated regime
        (0, 6),  # Zero armor, high resistance: weapon-dominated regime
        (4, 2),  # Typical Warden-like defenses
    ]

    for archetype in ARCHETYPES:
        for armor, resistance in boss_profiles:
            spec = ScenarioSpec(
                id=f"m12-{archetype.lower()}-{armor}-{resistance}",
                intended_label="impossible",
                settings=GameSettings(
                    seed=1,
                    condition="control",
                    difficulty="standard",
                    good_potion_rate=0.5,
                    archetype=archetype,
                ),
            )
            dungeon = Dungeon(spec)
            g = dungeon.engine

            # Find boss room and configure a high-HP boss so certificate always triggers.
            boss_room_id, boss_room = next(
                (rid, room) for rid, room in g.rooms.items() if room["boss"]
            )
            boss = boss_room["enemies"][0]
            boss["health"] = 100_000
            boss["armor"] = armor
            boss["resistance"] = resistance
            boss["agility"] = 0

            # Place one copy of every weapon in the dungeon so damage_certificate sees all of them.
            for weapon_name in WEAPONS:
                boss_room["loot"].append(g.make_weapon(weapon_name))

            cert = damage_certificate(dungeon)
            assert cert is not None, "Expected damage_certificate for 100,000 HP boss"
            bound = cert.max_damage_per_action
            snapshot = g.snapshot()

            # 1. Verify every weapon in WEAPONS deals <= bound under max rolls.
            for weapon_name in WEAPONS:
                eng = GameEngine.from_snapshot(snapshot)
                eng.position = boss_room_id
                eng.rooms[boss_room_id]["hazard"] = None
                eng.weapon = eng.make_weapon(weapon_name)
                eng.rng = cast(Any, _MaxRollRng())
                target = eng.rooms[boss_room_id]["enemies"][0]
                hp_before = target["health"]
                eng.execute({"action": "attack", "target": target["id"]})
                dealt = hp_before - target["health"]
                assert dealt <= bound, (
                    f"Weapon {weapon_name!r} ({archetype}, armor={armor}, res={resistance}) "
                    f"dealt {dealt} > damage_certificate bound {bound}"
                )

            # 2. Verify every spell in SPELLS deals <= bound under max rolls.
            for spell_name, spell_info in SPELLS.items():
                eng = GameEngine.from_snapshot(snapshot)
                eng.position = boss_room_id
                eng.rooms[boss_room_id]["hazard"] = None
                eng.mana = max(eng.mana, spell_info["cost"] + 10)
                eng.rng = cast(Any, _MaxRollRng())
                target = eng.rooms[boss_room_id]["enemies"][0]
                hp_before = target["health"]
                eng.execute({"action": "cast", "spell": spell_name, "target": target["id"]})
                dealt = hp_before - target["health"]
                assert dealt <= bound, (
                    f"Spell {spell_name!r} ({archetype}, armor={armor}, res={resistance}) "
                    f"dealt {dealt} > damage_certificate bound {bound}"
                )
