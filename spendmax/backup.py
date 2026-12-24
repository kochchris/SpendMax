"""Snapshot the database: `python -m spendmax.backup [--keep N]`.

Uses SQLite's online backup API, so it's safe while the app is running.
Backups hold your transactions but no Plaid access tokens (those made before
schema v8 do). They're written owner-only (0600) to a backups folder next to
the database. Keep them off shared or synced folders.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sqlite3
from pathlib import Path

from spendmax import db


def backup(source: str | os.PathLike[str], dest_dir: Path | None = None, keep: int = 10,
           now: dt.datetime | None = None) -> Path:
    source = Path(source)
    if not source.exists():
        raise FileNotFoundError(f"no database at {source}")
    dest_dir = dest_dir or source.parent / "backups"
    dest_dir.mkdir(mode=0o700, exist_ok=True)
    stamp = (now or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"{source.stem}-{stamp}.db"

    src = sqlite3.connect(source)
    try:
        # Create the file owner-only before any data is written to it.
        os.close(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()

    snapshots = sorted(dest_dir.glob(f"{source.stem}-*.db"))
    for old in snapshots[:-keep] if keep > 0 else []:
        old.unlink()
    return dest


def main() -> None:
    from spendmax.config import load_config

    parser = argparse.ArgumentParser(description="Back up the SpendMax database.")
    parser.add_argument("--keep", type=int, default=10, help="snapshots to keep per database (default 10)")
    args = parser.parse_args()
    path = backup(db.db_path_for(load_config().plaid_env), keep=args.keep)
    print(f"Backed up to {path}")


if __name__ == "__main__":
    main()
