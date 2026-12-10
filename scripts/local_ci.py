"""Select the pinned Docker engine and preserve the host's active DNS route."""

import fcntl
import ipaddress
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LABEL = "dev.tara-dungeon.engine"


def capture(*args: str) -> str:
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE, timeout=30).strip()


def parse_resolved(servers: list, domains: list) -> list[str]:
    catch_all = {
        link.get("ifindex")
        for link in domains
        if any(
            domain["name"] == "." and domain.get("routeOnly")
            for domain in link.get("searchDomains") or []
        )
    }
    if len(catch_all) > 1:
        raise ValueError("Multiple default DNS routes; set TARA_DAGGER_DNS explicitly")
    selected = [link for link in servers if link.get("ifindex") in catch_all] if catch_all else []
    addresses = [
        server["addressString"]
        for link in selected
        for server in link.get("servers") or []
        if server.get("accessible", True) and server.get("family") == 2
    ]
    if catch_all and not addresses:
        raise ValueError("The default DNS route has no accessible IPv4 resolver; refusing fallback")
    return list(dict.fromkeys(addresses))


def dns_servers() -> list[str]:
    explicit = os.environ.get("TARA_DAGGER_DNS")
    if explicit:
        addresses = [str(ipaddress.ip_address(value.strip())) for value in explicit.split(",")]
    else:
        try:
            servers = json.loads(capture("resolvectl", "dns", "--json=short"))
            domains = json.loads(capture("resolvectl", "domain", "--json=short"))
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            servers, domains = [], []
        addresses = parse_resolved(servers, domains)
        if not addresses:
            # Direct uplink resolvers, not the host-only 127.0.0.53 stub.
            path = Path("/run/systemd/resolve/resolv.conf")
            if not path.exists():
                path = Path("/etc/resolv.conf")
            addresses = [
                line.split()[1]
                for line in path.read_text().splitlines()
                if line.startswith("nameserver ")
            ]
    if not addresses or any(
        ipaddress.ip_address(address).is_loopback or ipaddress.ip_address(address).is_unspecified
        for address in addresses
    ):
        raise ValueError(
            "No container-reachable DNS resolver; set TARA_DAGGER_DNS to your active resolver"
        )
    return addresses


def settings() -> tuple[str, str]:
    tools = tomllib.loads((ROOT / "mise.toml").read_text())["tools"]
    version = tools["dagger"]
    if json.loads((ROOT / "dagger.json").read_text())["engineVersion"] != f"v{version}":
        raise ValueError("Dagger CLI and engineVersion pins disagree")
    if not capture("dagger", "version").startswith(f"dagger v{version} "):
        raise ValueError("Wrong Dagger executable; run through mise and install the pinned tools")
    return version, f"tara-dungeon-dagger-v{version}"


def inspect_engine(name: str) -> dict | None:
    result = subprocess.run(
        ["docker", "container", "inspect", name], capture_output=True, text=True
    )
    if result.returncode:
        if "No such" in result.stderr:
            return None
        raise RuntimeError("Cannot inspect Docker engine: " + result.stderr.strip())
    return json.loads(result.stdout)[0]


def local_engine(version: str, name: str, reset: bool = False) -> str:
    capture("docker", "info", "--format", "{{.ServerVersion}}")
    addresses = dns_servers()
    lock = Path(tempfile.gettempdir()) / f"{name}-{os.getuid()}.lock"
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        existing = inspect_engine(name)
        if existing and existing["Config"].get("Labels", {}).get(LABEL) != "true":
            raise ValueError(f"{name} is not a project-owned engine; refusing to change it")
        if reset and existing:
            if existing["State"]["Running"]:
                subprocess.run(["docker", "stop", "--timeout", "30", name], check=True)
            subprocess.run(["docker", "rm", name], check=True)
            existing = None
        if existing and existing["HostConfig"].get("Dns") != addresses:
            raise ValueError(
                "Active DNS route changed. After active jobs finish, run mise run ci:engine-reset; "
                "the named cache volume will be preserved."
            )
        if existing is None:
            command = [
                "docker",
                "run",
                "--detach",
                "--name",
                name,
                "--restart",
                "unless-stopped",
                "--privileged",
                "--label",
                f"{LABEL}=true",
                "--mount",
                f"type=volume,source={name}-cache,target=/var/lib/dagger",
            ]
            for address in addresses:
                command += ["--dns", address]
            command += [
                f"registry.dagger.io/engine:v{version}",
                "--debug",
                "--debugaddr",
                "127.0.0.1:6060",
            ]
            subprocess.run(command, check=True)
        elif not existing["State"]["Running"]:
            subprocess.run(["docker", "start", name], check=True)
    print(f"Local Dagger engine: {name}; DNS: {', '.join(addresses)}", flush=True)
    return f"docker-container://{name}"


def main() -> int:
    allowed = {
        "all",
        "quality",
        "smoke",
        "browser",
        "browser-results",
        "mutation",
        "engine",
        "engine-reset",
    }
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    if action not in allowed:
        print("Usage: local_ci.py " + "|".join(sorted(allowed)), file=sys.stderr)
        return 2
    try:
        version, name = settings()
        hosted = os.environ.get("GITHUB_ACTIONS") == "true"
        if hosted and action in {"engine", "engine-reset"}:
            raise ValueError("Local engine management is not available in GitHub Actions")
        runner = (
            f"image://registry.dagger.io/engine:v{version}"
            if hosted
            else local_engine(version, name, reset=action == "engine-reset")
        )
        if action in {"engine", "engine-reset"}:
            return 0
        environment = dict(os.environ)
        # Dagger treats a present CLOUD_ENGINE variable (even empty) as opt-in.
        for key in ("DAGGER_CLOUD_TOKEN", "DAGGER_CLOUD_ENGINE", "DAGGER_ENGINE"):
            environment.pop(key, None)
        environment.update(
            {
                "_EXPERIMENTAL_DAGGER_RUNNER_HOST": runner,
                "DAGGER_NO_NAG": "1",
            }
        )
        command = ["dagger", "call", action]
        if action == "browser-results":
            command += ["export", "--path", "artifacts/browser"]
        return subprocess.call(command, env=environment)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"Local CI blocked: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr.strip(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
