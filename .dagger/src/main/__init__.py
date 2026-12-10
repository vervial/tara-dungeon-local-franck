"""Run the repository's mise tasks in a shared container environment."""

import asyncio
import tomllib
from typing import Annotated

import dagger
from dagger import DefaultPath, Ignore, dag, function, object_type


Source = Annotated[
    dagger.Directory,
    DefaultPath("/"),
    Ignore(
        [
            ".git",
            ".venv",
            "**/.venv",
            "**/__pycache__",
            "**/*.pyc",
            ".ruff_cache",
            ".pytest_cache",
            ".hypothesis",
            ".env",
            ".env.*",
            "**/.env",
            "**/.env.*",
            "infra/firecracker/.cache",
            "mutants",
            "artifacts",
            # Evaluator-only evidence never enters CI containers.
            "results/runs",
            "results/anchors",
            "results/summaries",
            "dungeon_crawler/runs",
            ".dagger/sdk",
            ".codex",
            ".agents",
            ".aws",
            ".ssh",
        ]
    ),
]

# Debian/glibc supports the Python builds installed by mise. The mise image is Alpine.
PYTHON_IMAGE = (
    "python:3.13.18-slim@sha256:48d884813cf44e927cf64c5529dd630dd3b18338c6dc727991eef9b71e934a20"
)
MISE_URL = "https://github.com/jdx/mise/releases/download/v2026.11.8/mise-v2026.11.8-linux-x64"
MISE_SHA256 = "32b6abe844efa43d37d7ac4ed21d2ec41e9479d66feb19b0db8d2c548cd6e36d"


@object_type
class TaraCi:
    async def _environment(self, source: dagger.Directory) -> dagger.Container:
        tools = tomllib.loads(await source.file("mise.toml").contents())["tools"]
        container = (
            dag.container()
            .from_(PYTHON_IMAGE)
            .with_entrypoint([])
            .with_file("/usr/local/bin/mise", dag.http(MISE_URL), permissions=0o755)
            .with_new_file("/tmp/mise.sha256", f"{MISE_SHA256}  /usr/local/bin/mise\n")
            .with_exec(["sha256sum", "--check", "/tmp/mise.sha256"])
            .with_exec(
                [
                    "sh",
                    "-c",
                    "apt-get update && apt-get install -y --no-install-recommends git "
                    "&& rm -rf /var/lib/apt/lists/*",
                ]
            )
            .with_workdir("/src")
            .with_env_variable("MISE_TRUSTED_CONFIG_PATHS", "/src/mise.toml")
            .with_env_variable("UV_CACHE_DIR", "/root/.cache/uv")
            .with_mounted_cache("/root/.cache/uv", dag.cache_volume("tara-uv"))
            .with_exec(
                [
                    "mise",
                    "install",
                    *[
                        f"{name}@{tools[name]}"
                        for name in (
                            "python",
                            "uv",
                            "hk",
                            "gitleaks",
                            "jactionlint",
                            "taplo",
                            "shellcheck",
                        )
                    ],
                ]
            )
        )
        for name in ("mise.toml", "pyproject.toml", "uv.lock", ".python-version"):
            container = container.with_file(f"/src/{name}", source.file(name))
        return (
            container.with_exec(["mise", "run", "ci:setup"])
            # Copy the whole filtered source so new top-level inputs cannot silently go missing.
            .with_directory("/src", source)
            # hk needs Git for file selection. This index describes the input snapshot;
            # it never mounts the host's Git metadata or credentials.
            .with_exec(["git", "init", "--quiet"])
            .with_exec(["git", "add", "."])
        )

    @function
    async def quality(self, source: Source) -> str:
        """Check lock, lint, formatting, types, and real server/client tests."""
        return await (await self._environment(source)).with_exec(["mise", "run", "check"]).stdout()

    @function
    async def smoke(self, source: Source) -> str:
        """Run 60 gentle seeds; outcomes are diagnostics, not model results."""
        return await (
            (await self._environment(source))
            .with_exec(["mise", "run", "smoke", "--", "--count", "60", "--difficulty", "gentle"])
            .stdout()
        )

    async def _browser_run(self, source: dagger.Directory) -> dagger.Container:
        return (
            (await self._environment(source))
            .with_exec(
                [
                    "sh",
                    "-c",
                    "apt-get update && apt-get install -y --no-install-recommends libatomic1 "
                    "&& rm -rf /var/lib/apt/lists/*",
                ]
            )
            .with_mounted_cache("/root/.cache/ms-playwright", dag.cache_volume("tara-chromium"))
            .with_exec(
                [
                    "mise",
                    "exec",
                    "--",
                    "uv",
                    "run",
                    "--locked",
                    "playwright",
                    "install",
                    "--with-deps",
                    "chromium",
                ]
            )
            # Keep artifacts available even if pytest fails. browser() checks this status.
            .with_exec(
                [
                    "sh",
                    "-c",
                    "mkdir -p artifacts/browser; mise run test-browser; code=$?; "
                    "printf '%s\\n' \"$code\" > artifacts/browser/exit-code; exit 0",
                ]
            )
        )

    @function
    async def browser_results(self, source: Source) -> dagger.Directory:
        """Export viewer traces/screenshots, reusing the cached browser run."""
        return (await self._browser_run(source)).directory("/src/artifacts/browser")

    @function
    async def browser(self, source: Source) -> str:
        """Check the real Chromium viewer journeys; fail on pytest errors."""
        result = await self._browser_run(source)
        output = await result.stdout()
        code = (await result.file("/src/artifacts/browser/exit-code").contents()).strip()
        if code != "0":
            raise RuntimeError(f"Browser tests failed (exit {code}):\n{output}")
        return output

    @function
    async def mutation(self, source: Source) -> str:
        """Run the manual outcome-classification mutation pilot."""
        return await (
            (await self._environment(source)).with_exec(["mise", "run", "test:mutation"]).stdout()
        )

    @function
    async def all(self, source: Source) -> str:
        """Run quality, gentle smoke, and browser checks concurrently."""
        quality, smoke, browser = await asyncio.gather(
            self.quality(source), self.smoke(source), self.browser(source)
        )
        return f"Quality checks:\n{quality}\nGentle smoke:\n{smoke}\nBrowser:\n{browser}"
