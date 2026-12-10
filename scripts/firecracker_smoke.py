"""Prepare or run the development Firecracker/Pydantic AI smoke test."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import sys
import uuid
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "infra/firecracker/.cache"
IMAGE = "tara-harness-guest:dev"
VERSION = "1.18.0"
KERNEL_SHA = "c7f899cbd24b856bca2a6db1736a48f90b4fe1f75cd3f53e775f36d8e8b00a40"


def command(*args, **kwargs):
    return subprocess.run(args, check=True, cwd=ROOT, **kwargs)


def download(url: str, target: Path):
    if not target.exists():
        with urlopen(url, timeout=120) as response, target.open("wb") as output:
            shutil.copyfileobj(response, output)


def prepare():
    CACHE.mkdir(parents=True, exist_ok=True)
    archive = CACHE / "firecracker.tgz"
    release = f"https://github.com/firecracker-microvm/firecracker/releases/download/v{VERSION}/firecracker-v{VERSION}-x86_64.tgz"
    download(release, archive)
    checksum = CACHE / "firecracker.sha256.txt"
    download(release + ".sha256.txt", checksum)
    expected = checksum.read_text().split()[0]
    if hashlib.file_digest(archive.open("rb"), "sha256").hexdigest() != expected:
        raise ValueError("Firecracker release checksum mismatch")
    command("tar", "-xzf", str(archive), "-C", str(CACHE))
    shutil.copy2(
        CACHE / f"release-v{VERSION}-x86_64/firecracker-v{VERSION}-x86_64", CACHE / "firecracker"
    )
    kernel = CACHE / "vmlinux.bin"
    download(
        "https://s3.amazonaws.com/spec.ccfc.min/firecracker-ci/20261118-6d7cfa9c6b53-0/x86_64/vmlinux-6.1.188",
        kernel,
    )
    if hashlib.file_digest(kernel.open("rb"), "sha256").hexdigest() != KERNEL_SHA:
        raise ValueError("Guest kernel checksum mismatch")
    guest_env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(CACHE / "build-venv")}
    command(
        "uv",
        "sync",
        "--locked",
        "--no-dev",
        "--python",
        sys.executable,
        "--cache-dir",
        str(CACHE / "uv"),
        env=guest_env,
    )
    command(
        "docker",
        "build",
        "--network",
        "none",
        "--build-context",
        f"uv-cache={CACHE / 'uv'}",
        "-f",
        "infra/firecracker/Dockerfile",
        "-t",
        IMAGE,
        ".",
    )
    container = command("docker", "create", IMAGE, capture_output=True, text=True).stdout.strip()
    try:
        with tempfile.TemporaryDirectory(dir=CACHE) as temp:
            root = Path(temp) / "root"
            root.mkdir()
            tar = Path(temp) / "guest.tar"
            command("docker", "export", "-o", str(tar), container)
            command(
                "tar", "--no-same-owner", "--no-same-permissions", "-xf", str(tar), "-C", str(root)
            )
            disk = CACHE / "rootfs.ext4"
            with disk.open("wb") as output:
                output.truncate(2 * 1024**3)
            command("mkfs.ext4", "-q", "-F", "-m", "0", "-d", str(root), str(disk))
    finally:
        command("docker", "rm", container, stdout=subprocess.DEVNULL)
    print("Prepared Firecracker binary, checked kernel, and guest rootfs")


def run(model: str, trace: bool):
    for name in ("firecracker", "vmlinux.bin", "rootfs.ext4"):
        if not (CACHE / name).exists():
            raise SystemExit("Run mise run vm:setup first")
    names = ("OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "OPENROUTER_PROVIDER")
    env = {key: os.environ[key] for key in names if key in os.environ} if model != "fake" else {}
    if trace:
        local = dict(
            line.split("=", 1)
            for line in (ROOT / "infra/langfuse/.env").read_text().splitlines()
            if "=" in line
        )
        env.update(
            LANGFUSE_HOST="http://localhost:3000",
            LANGFUSE_PUBLIC_KEY=local["LANGFUSE_INIT_PROJECT_PUBLIC_KEY"],
            LANGFUSE_SECRET_KEY=local["LANGFUSE_INIT_PROJECT_SECRET_KEY"],
        )
    env["PYDANTIC_AI_NO_BANNER"] = "1"
    with tempfile.TemporaryDirectory(prefix="vm-run-", dir=CACHE) as temp:
        work = Path(temp)
        container_name = "tara-vm-smoke-" + uuid.uuid4().hex[:12]
        command(
            "cp",
            "--reflink=auto",
            "--sparse=always",
            str(CACHE / "rootfs.ext4"),
            str(work / "rootfs.ext4"),
        )
        try:
            command(
                "docker",
                "run",
                "--rm",
                "--name",
                container_name,
                "-i",
                "--device",
                "/dev/kvm:/dev/kvm",
                "--network",
                "host",
                "--dns",
                os.environ.get("VM_DNS", "1.1.1.1"),
                "--mount",
                f"type=bind,src={CACHE},dst=/assets,readonly",
                "--mount",
                f"type=bind,src={work},dst=/work",
                "--entrypoint",
                "/usr/local/bin/python",
                IMAGE,
                "/opt/tara/infra/firecracker/host.py",
                input=json.dumps({"model": model, "trace": trace, "env": env}),
                text=True,
                timeout=240,
            )
        finally:
            subprocess.run(
                ["docker", "rm", "-f", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            output = (
                ROOT
                / "results/runs"
                / (
                    "vm-smoke-"
                    + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                    + "-"
                    + container_name.rsplit("-", 1)[1]
                )
            )
            output.mkdir(parents=True, exist_ok=True)
            for name in ("result.json", "boot.log", "vm.json"):
                if (work / name).exists():
                    shutil.copyfile(work / name, output / name)
            print(f"VM evidence: {output}")
        if trace:
            from langfuse_verify import verify

            print(json.dumps(verify(output / "result.json")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "run"))
    parser.add_argument("--model", default="fake")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare()
    else:
        model = os.environ.get("OPENROUTER_MODEL", "") if args.live else args.model
        if not model:
            raise SystemExit("Set OPENROUTER_MODEL in .env")
        run(model, args.trace)


if __name__ == "__main__":
    main()
