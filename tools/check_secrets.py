"""Pre-commit check: refuse staged files that hold secrets or private data.

Looks at what is staged, not at the working copy. Blocks
- files that should never be committed (.env, databases, backups, private/)
- anything shaped like a Plaid token, a filled-in Plaid key or a private key
- the exact secrets and access tokens this machine's SpendMax uses
Prints where the problem is, never the secret itself. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from spendmax.config import ConfigError, data_dir, parse_env_file  # noqa: E402

PRIVATE_PATHS = re.compile(
    r"(^|/)\.env($|\.)|\.(db|sqlite3?)(-(journal|wal|shm))?$|-tokens\.(json|lock)$|(^|/)(backups|private)/|categorization-rules\.md$", re.I)
ALLOWED_PATHS = {".env.example"}
UUID = rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
PATTERNS = {
    "a Plaid token": re.compile(rb"\b(access|public|link)-(sandbox|development|production)-" + UUID, re.I),
    "a Plaid key": re.compile(rb"(PLAID_(SECRET|CLIENT_ID)|client_id|secret)[\"']?\s*[=:]\s*[\"']?[0-9a-f]{24,}", re.I),
    "a private key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def real_secrets() -> set[bytes]:
    """This machine's own keys and access tokens. Problems are reported, not ignored."""
    home, found = data_dir(), set()
    env = parse_env_file(home / ".env")
    found |= {env[k] for k in ("PLAID_SECRET", "PLAID_CLIENT_ID") if env.get(k)}
    stores = set(home.glob("*-tokens.json"))
    paths = set(home.glob("*.db"))
    if os.environ.get("SPENDMAX_DB"):
        path = Path(os.environ["SPENDMAX_DB"])
        paths.add(path)
        stores.add(path.with_name(f"{path.stem}-tokens.json"))
    for store in stores:
        if store.is_file():
            found |= set(json.loads(store.read_text()).values())
    for path in paths:
        if not path.is_file():
            continue
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            # Databases from before schema v8 still hold their tokens.
            if conn.execute("SELECT 1 FROM pragma_table_info('plaid_items') WHERE name = 'access_token'").fetchone():
                found |= {r[0] for r in conn.execute("SELECT access_token FROM plaid_items")}
        finally:
            conn.close()
    return {s.encode() for s in found if len(s) >= 8}


def problems(files: dict[str, bytes], secrets: set[bytes]) -> list[str]:
    out = []
    for path, content in files.items():
        if PRIVATE_PATHS.search(path) and path not in ALLOWED_PATHS:
            out.append(f"{path}: private file, never commit it")
            continue
        for number, line in enumerate(content.splitlines(), start=1):
            kinds = [name for name, pattern in PATTERNS.items() if pattern.search(line)]
            if any(s in line for s in secrets):
                kinds.append("one of your real SpendMax secrets")
            out += [f"{path}:{number}: contains {kind}" for kind in kinds]
    return out


def staged_files() -> dict[str, bytes]:
    names = git("diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=ACMT").decode().split("\0")
    return {n: git("show", f":{n}") for n in names if n}


def main() -> int:
    try:
        found = problems(staged_files(), real_secrets())
    except (ConfigError, sqlite3.Error, OSError, ValueError, subprocess.CalledProcessError) as err:
        print(f"Commit blocked: the secret check couldn't run ({type(err).__name__}).", file=sys.stderr)
        return 1
    if not found:
        return 0
    print("Commit blocked: possible secrets or private data.", file=sys.stderr)
    for line in found:
        print(f"  {line}", file=sys.stderr)
    print("Unstage a file with: git restore --staged <file>", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
