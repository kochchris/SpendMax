"""Plaid access tokens, kept in a file beside the database instead of in it.

So copies and backups of the database hold no tokens. The file is owner-only
(0600) and named after its database: spendmax-live.db -> spendmax-live-tokens.json.
It maps Plaid's Item id to that Item's token. In-memory databases keep theirs
in memory. This guards copied files, not against programs running as you.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sqlite3
import tempfile
from pathlib import Path

from spendmax.plaid_gateway import PlaidError


class Connection(sqlite3.Connection):
    """What db.connect() returns: has a place for an in-memory database's tokens."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.memory_tokens: dict[str, str] = {}


def path_for(db_path: str | os.PathLike[str]) -> Path:
    db_path = Path(db_path)
    return db_path.with_name(f"{db_path.stem}-tokens.json")


def _file(conn) -> Path | None:
    name = conn.execute("PRAGMA database_list").fetchone()[2]
    return path_for(name) if name else None


def _read(path: Path) -> dict[str, str]:
    return json.loads(path.read_text()) if path.exists() else {}


@contextlib.contextmanager
def _changing(conn):
    """The tokens, to change in place; saved on exit. One writer at a time, and
    a crash leaves either the old file or the new one, never half of one."""
    path = _file(conn)
    if path is None:
        yield conn.memory_tokens
        return
    lock = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        found = _read(path)
        yield found
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-")  # created 0600
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(found, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, path)
        except BaseException:
            os.unlink(temp)
            raise
    finally:
        os.close(lock)


def get(conn, plaid_item_id: str) -> str:
    path = _file(conn)
    token = (conn.memory_tokens if path is None else _read(path)).get(plaid_item_id)
    if token is None:
        raise PlaidError("TOKEN_MISSING")  # shown like any other bank problem
    return token


def put(conn, plaid_item_id: str, token: str) -> None:
    with _changing(conn) as found:
        found[plaid_item_id] = token


def delete(conn, plaid_item_id: str) -> None:
    with _changing(conn) as found:
        found.pop(plaid_item_id, None)


def move_out_of_database(conn) -> None:
    """For the migration that drops the old column. Never replaces a token already
    in the file: that one is newer than whatever an old database holds."""
    old = conn.execute("SELECT plaid_item_id, access_token FROM plaid_items").fetchall()
    if old:
        with _changing(conn) as found:
            for r in old:
                found.setdefault(r[0], r[1])
