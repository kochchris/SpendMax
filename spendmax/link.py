"""Turn a Plaid Link public_token into a stored Item with its accounts."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Protocol

from spendmax.db import transaction
from spendmax.plaid_gateway import AccountInfo


class Gateway(Protocol):
    def exchange_public_token(self, public_token: str) -> tuple[str, str]: ...
    def get_accounts(self, access_token: str) -> tuple[str | None, list[AccountInfo]]: ...


@dataclass(frozen=True)
class LinkedItem:
    """What the UI may see about an Item: never the access token."""

    id: int
    institution_name: str | None
    account_names: list[str]


def save_item(conn: sqlite3.Connection, gateway: Gateway, public_token: str) -> LinkedItem:
    access_token, plaid_item_id = gateway.exchange_public_token(public_token)

    # Store the token before any further network call, so a later failure
    # can't orphan an Item that exists at Plaid but not here.
    with transaction(conn):
        item_id = conn.execute(
            "INSERT INTO plaid_items (plaid_item_id, access_token) VALUES (?, ?)"
            " ON CONFLICT(plaid_item_id) DO UPDATE SET access_token = excluded.access_token"
            " RETURNING id",
            (plaid_item_id, access_token),
        ).fetchone()[0]

    institution_name, accounts = gateway.get_accounts(access_token)
    with transaction(conn):
        conn.execute(
            "UPDATE plaid_items SET institution_name = ? WHERE id = ?",
            (institution_name, item_id),
        )
        upsert_accounts(conn, item_id, accounts)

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
        "SELECT i.id, i.institution_name, a.name AS account_name"
        " FROM plaid_items i LEFT JOIN accounts a ON a.item_id = i.id"
        " ORDER BY i.id, a.name"
    ).fetchall()
    items: dict[int, LinkedItem] = {}
    for r in rows:
        item = items.setdefault(r["id"], LinkedItem(r["id"], r["institution_name"], []))
        if r["account_name"] is not None:
            item.account_names.append(r["account_name"])
    return list(items.values())
