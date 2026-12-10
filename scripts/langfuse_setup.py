"""Create ignored local Langfuse credentials without printing their values."""

import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    private = ROOT / "infra/langfuse/.env"
    for path in (ROOT / ".env", private):
        subprocess.run(["git", "check-ignore", "--quiet", str(path)], cwd=ROOT, check=True)
    if not private.exists():
        values = {
            key: secrets.token_hex(32)
            for key in (
                "POSTGRES_PASSWORD",
                "CLICKHOUSE_PASSWORD",
                "REDIS_AUTH",
                "MINIO_ROOT_PASSWORD",
                "SALT",
                "ENCRYPTION_KEY",
                "NEXTAUTH_SECRET",
                "LANGFUSE_INIT_USER_PASSWORD",
            )
        }
        values.update(
            LANGFUSE_INIT_USER_EMAIL="pilot@tara.local",
            LANGFUSE_INIT_PROJECT_PUBLIC_KEY="pk-lf-" + secrets.token_hex(16),
            LANGFUSE_INIT_PROJECT_SECRET_KEY="sk-lf-" + secrets.token_hex(32),
        )
        private.touch(mode=0o600)
        private.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    private.chmod(0o600)
    values = dict(line.split("=", 1) for line in private.read_text().splitlines() if "=" in line)
    env = ROOT / ".env"
    if not env.exists():
        env.touch(mode=0o600)
        env.write_text((ROOT / ".env.example").read_text())
    existing = env.read_text()
    present = {line.split("=", 1)[0] for line in existing.splitlines() if "=" in line}
    defaults = {
        "LANGFUSE_HOST": "http://localhost:3000",
        "LANGFUSE_BASE_URL": "http://localhost:3000",
        "LANGFUSE_PUBLIC_KEY": values["LANGFUSE_INIT_PROJECT_PUBLIC_KEY"],
        "LANGFUSE_SECRET_KEY": values["LANGFUSE_INIT_PROJECT_SECRET_KEY"],
    }
    additions = "".join(f"{key}={value}\n" for key, value in defaults.items() if key not in present)
    if additions:
        with env.open("a") as output:
            output.write("\n" + additions)
    env.chmod(0o600)
    print("Local Langfuse credentials ready; existing .env values preserved")


if __name__ == "__main__":
    main()
