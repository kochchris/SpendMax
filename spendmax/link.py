"""Turn a Plaid Link public_token into a stored Item with its accounts."""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from typing import Protocol

from spendmax import tokens
from spendmax.categories import ensure_payment_buckets
from spendmax.db import transaction
from spendmax.errors import NotFound
from spendmax.plaid_gateway import AccountInfo, PlaidError

# Plaid says the Item is already gone: safe to forget it locally.
GONE_CODES = ("ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN")
STALE_AFTER = dt.timedelta(hours=24)


class Gateway(Protocol):
    def exchange_public_token(self, public_token: str) -> tuple[str, str]: ...
    def get_accounts(self, access_token: str) -> tuple[str | None, list[AccountInfo]]: ...


@dataclass(frozen=True)
class LinkedItem:
    """What the UI may see about an Item: never the access token."""

    id: int
    institution_name: str | None
    account_names: list[str]
    last_synced_at: str | None = None
    last_sync_error: str | None = None


def save_item(conn: sqlite3.Connection, gateway: Gateway, public_token: str) -> LinkedItem:
    access_token, plaid_item_id = gateway.exchange_public_token(public_token)

    # Store the token before any further network call, so a later failure
    # can't orphan an Item that exists at Plaid but not here.
    tokens.put(conn, plaid_item_id, access_token)
    with transaction(conn):
        item_id = conn.execute(
            "INSERT INTO plaid_items (plaid_item_id) VALUES (?)"
            " ON CONFLICT(plaid_item_id) DO UPDATE SET plaid_item_id = excluded.plaid_item_id"
            " RETURNING id",
            (plaid_item_id,),
        ).fetchone()[0]

    institution_name, accounts = gateway.get_accounts(access_token)
    with transaction(conn):
        conn.execute(
            "UPDATE plaid_items SET institution_name = ? WHERE id = ?",
            (institution_name, item_id),
        )
        upsert_accounts(conn, item_id, accounts)
        ensure_payment_buckets(conn)

    return LinkedItem(item_id, institution_name, [a.name for a in accounts])


def upsert_accounts(conn: sqlite3.Connection, item_id: int, accounts: list[AccountInfo]) -> None:
    """Insert or refresh accounts; caller owns the transaction."""
    for a in accounts:
        conn.execute(
            "INSERT INTO accounts (item_id, plaid_account_id, name, official_name, type, subtype)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(plaid_account_id) DO UPDATE SET"
            "   item_id = excluded.item_id, name = excluded.name,"
            "   official_name = excluded.official_name,"
            "   type = excluded.type, subtype = excluded.subtype",
            (item_id, a.plaid_account_id, a.name, a.official_name, a.type, a.subtype),
        )


def list_items(conn: sqlite3.Connection) -> list[LinkedItem]:
    rows = conn.execute(
        "SELECT i.id, i.institution_name, i.last_synced_at, i.last_sync_error, a.name AS account_name"
        " FROM plaid_items i LEFT JOIN accounts a ON a.item_id = i.id"
        " ORDER BY i.id, a.name"
    ).fetchall()
    items: dict[int, LinkedItem] = {}
    for r in rows:
        item = items.setdefault(r["id"], LinkedItem(
            r["id"], r["institution_name"], [], r["last_synced_at"], r["last_sync_error"]))
        if r["account_name"] is not None:
            item.account_names.append(r["account_name"])
    return list(items.values())


def sync_status(items: list[LinkedItem], now: dt.datetime | None = None) -> dict | None:
    """How fresh the data is, going by the bank that has waited longest.
    None with no banks linked. state: failed, never, stale or ok."""
    if not items:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    times = [i.last_synced_at for i in items]
    oldest = None if None in times else min(times)
    if any(i.last_sync_error for i in items):
        state = "failed"
    elif oldest is None:
        state = "never"
    else:
        state = "stale" if now - dt.datetime.fromisoformat(oldest) > STALE_AFTER else "ok"
    return {"last_synced_at": oldest, "state": state}


def _plaid_item_id(conn: sqlite3.Connection, item_id: int) -> str:
    row = conn.execute("SELECT plaid_item_id FROM plaid_items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise NotFound(f"item {item_id}")
    return row[0]


def update_mode_token(conn: sqlite3.Connection, gateway, item_id: int) -> str:
    """Link token to re-authenticate an Item (e.g. after ITEM_LOGIN_REQUIRED)."""
    return gateway.create_link_token(access_token=tokens.get(conn, _plaid_item_id(conn, item_id)))


def remove_item(conn: sqlite3.Connection, gateway, item_id: int) -> None:
    """Revoke at Plaid, then delete the Item and its accounts and transactions."""
    plaid_item_id = _plaid_item_id(conn, item_id)
    try:
        gateway.remove_item(tokens.get(conn, plaid_item_id))
    except PlaidError as err:
        if err.code not in GONE_CODES:
            raise
    with transaction(conn):
        conn.execute("DELETE FROM plaid_items WHERE id = ?", (item_id,))
    tokens.delete(conn, plaid_item_id)
