"""Replace banks' Plaid access tokens, e.g. after a possible leak.

    python -m spendmax.rotate_tokens             # list linked banks, change nothing
    python -m spendmax.rotate_tokens --only 3    # replace one bank's token
    python -m spendmax.rotate_tokens --all       # replace every token

Plaid kills the old token the moment it issues the new one, so saving
is tried before the call and the new token is saved right after.
Tokens are never printed. Close the app first: a sync could hold a dead token.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys

from spendmax import db, tokens
from spendmax.errors import NotFound
from spendmax.plaid_gateway import PlaidError


def rotate(conn: sqlite3.Connection, gateway, item_id: int) -> None:
    conn.execute("BEGIN IMMEDIATE")  # one rotation at a time
    try:
        row = conn.execute("SELECT plaid_item_id FROM plaid_items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise NotFound(f"bank {item_id}")
        old_token = tokens.get(conn, row[0])
        tokens.put(conn, row[0], old_token)  # fails here, before Plaid is asked, if we couldn't save
        tokens.put(conn, row[0], gateway.rotate_access_token(old_token))
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def main(argv: list[str] | None = None) -> None:
    from spendmax.config import ConfigError, load_config
    from spendmax.plaid_gateway import PlaidGateway

    parser = argparse.ArgumentParser(prog="python -m spendmax.rotate_tokens", description="Replace Plaid access tokens.")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--only", type=int, metavar="N", help="replace the token of bank N")
    which.add_argument("--all", action="store_true", help="replace every bank's token")
    args = parser.parse_args(argv)
    try:
        cfg = load_config()
    except ConfigError as err:
        sys.exit(str(err))
    conn = db.open_for(cfg.plaid_env)
    failed = 0
    try:
        banks = conn.execute("SELECT id, institution_name FROM plaid_items ORDER BY id").fetchall()
        if args.only is not None and args.only not in [b["id"] for b in banks]:
            sys.exit(f"No bank number {args.only}. Run without options to list them.")
        for b in banks:
            label = f"{b['id']}: {b['institution_name'] or 'Unknown institution'}"
            if not args.all and args.only != b["id"]:
                if args.only is None:
                    print(label)
                continue
            try:
                rotate(conn, PlaidGateway.from_config(cfg), b["id"])
                print(f"{label}: token replaced")
            except PlaidError as err:
                failed += 1
                print(f"{label}: FAILED ({err.code})")
    finally:
        conn.close()
    if args.only is None and not args.all:
        print("Nothing changed. Use --only N or --all to replace tokens.")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
