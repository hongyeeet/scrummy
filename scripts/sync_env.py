"""Sync shared secrets from Google Cloud Secret Manager into a local git-ignored .env file.

Usage:
    python scripts/sync_env.py
    python scripts/sync_env.py --project justbuildlah26sin-6567

Prerequisites for teammates:
    1. Install gcloud CLI and run: gcloud auth login
    2. Project owner grants you `roles/secretmanager.secretAccessor` on the GCP project.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_PROJECT = "justbuildlah26sin-6567"
SHARED_SECRETS = ("GEMINI_API_KEY", "MCP_TOKEN")


def fetch_secret(project_id: str, secret_name: str) -> str:
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    if not gcloud:
        raise RuntimeError("gcloud CLI not found in PATH. Install Google Cloud SDK first.")
    result = subprocess.run(
        [
            gcloud,
            "secrets",
            "versions",
            "access",
            "latest",
            f"--secret={secret_name}",
            f"--project={project_id}",
            "--quiet",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"Failed to read secret '{secret_name}' from project '{project_id}': {err}")
    return result.stdout.strip()


def upsert_env_lines(template_lines: list[str], values: dict[str, str]) -> str:
    out: list[str] = []
    seen: set[str] = set()
    for line in template_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            out.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, val in values.items():
        if key not in seen:
            out.append(f"{key}={val}")
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Pull shared GCP Secret Manager secrets into local .env")
    parser.add_argument("--project", default=DEFAULT_PROJECT, help=f"GCP Project ID (default: {DEFAULT_PROJECT})")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    env_example = repo_root / ".env.example"
    env_file = repo_root / ".env"

    if env_file.exists():
        base_lines = env_file.read_text(encoding="utf-8").splitlines()
    elif env_example.exists():
        base_lines = env_example.read_text(encoding="utf-8").splitlines()
    else:
        base_lines = []

    fetched: dict[str, str] = {}
    for name in SHARED_SECRETS:
        print(f"Fetching {name} from Secret Manager ({args.project})...")
        fetched[name] = fetch_secret(args.project, name)

    env_file.write_text(upsert_env_lines(base_lines, fetched), encoding="utf-8")
    print(f"Updated {env_file} with {len(fetched)} shared secret(s). (.env is git-ignored; values not printed.)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
