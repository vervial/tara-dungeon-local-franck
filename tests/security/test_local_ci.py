"""DNS selection must preserve the active VPN route and fail closed."""

import subprocess
import sys

import pytest

from scripts import local_ci


def server(index, address):
    return {
        "ifindex": index,
        "servers": [{"addressString": address, "family": 2, "accessible": True}],
    }


def default_route(index):
    return {"ifindex": index, "searchDomains": [{"name": ".", "routeOnly": True}]}


def test_dns_selection_uses_only_default_vpn_route():
    assert local_ci.parse_resolved(
        [server(2, "192.0.2.53"), server(8, "10.255.255.1")], [default_route(8)]
    ) == ["10.255.255.1"]


def test_unavailable_vpn_dns_does_not_fall_back_to_other_interfaces():
    with pytest.raises(ValueError, match="refusing fallback"):
        local_ci.parse_resolved([server(2, "192.0.2.53")], [default_route(8)])


def test_multiple_default_dns_routes_need_explicit_selection():
    with pytest.raises(ValueError, match="Multiple"):
        local_ci.parse_resolved([], [default_route(2), default_route(8)])


@pytest.mark.parametrize("address", ["127.0.0.53", "0.0.0.0", "not-an-address"])
def test_invalid_explicit_dns_is_rejected(monkeypatch, address):
    monkeypatch.setenv("TARA_DAGGER_DNS", address)
    with pytest.raises(ValueError):
        local_ci.dns_servers()


def test_dns_change_does_not_restart_active_engine_automatically(monkeypatch):
    monkeypatch.setattr(local_ci, "capture", lambda *args: "29.9.2")
    monkeypatch.setattr(local_ci, "dns_servers", lambda: ["10.255.255.1"])
    monkeypatch.setattr(
        local_ci,
        "inspect_engine",
        lambda name: {
            "Config": {"Labels": {local_ci.LABEL: "true"}},
            "HostConfig": {"Dns": ["192.0.2.53"]},
            "State": {"Running": True},
        },
    )
    with pytest.raises(ValueError, match="Active DNS route changed"):
        local_ci.local_engine("0.21.12", "tara-test")


def test_docker_failure_never_runs_dagger(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["local_ci.py", "all"])
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(local_ci, "settings", lambda: ("0.21.12", "tara-test"))

    def unavailable(*args, **kwargs):
        raise RuntimeError("Docker unavailable")

    monkeypatch.setattr(local_ci, "local_engine", unavailable)
    monkeypatch.setattr(
        subprocess, "call", lambda *args, **kwargs: pytest.fail("Dagger must not run")
    )
    assert local_ci.main() == 1


def test_cloud_configuration_is_removed_before_dagger_runs(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["local_ci.py", "all"])
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("DAGGER_CLOUD_TOKEN", "test-placeholder")
    monkeypatch.setenv("DAGGER_CLOUD_ENGINE", "")
    monkeypatch.setenv("DAGGER_ENGINE", "cloud://test")
    monkeypatch.setattr(local_ci, "settings", lambda: ("0.21.12", "tara-test"))
    monkeypatch.setattr(local_ci, "local_engine", lambda *args, **kwargs: "docker-container://test")
    captured = {}

    def invoke(command, *, env):
        captured.update(env)
        assert command == ["dagger", "call", "all"]
        return 0

    monkeypatch.setattr(subprocess, "call", invoke)
    assert local_ci.main() == 0
    assert captured["_EXPERIMENTAL_DAGGER_RUNNER_HOST"] == "docker-container://test"
    assert not {"DAGGER_CLOUD_TOKEN", "DAGGER_CLOUD_ENGINE", "DAGGER_ENGINE"} & captured.keys()
