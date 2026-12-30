"""Pull transactions from Plaid into SQLite with /transactions/sync.

    python -m spendmax.sync

Per Item: fetch every page, then apply all of them plus the new cursor in
one database transaction. A crash mid-sync leaves the old cursor in place,
so the next run simply repeats the work (upserts are idempotent).
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from typing import Protocol

from spendmax import bill_payments, card_balances, cash, db, tokens
from spendmax.categories import apply_rules, ensure_payment_buckets
from spendmax.db import transaction
from spendmax.link import upsert_accounts
from spendmax.plaid_gateway import AccountInfo, PlaidError, SyncPage, TransactionInfo

MUTATION_DURING_PAGINATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
MAX_RESTARTS = 3

log = logging.getLogger("spendmax.sync")


class Gateway(Protocol):
    def sync_transactions(self, access_token: str, cursor: str | None) -> SyncPage: ...
    def get_accounts(self, access_token: str) -> tuple[str | None, list[AccountInfo]]: ...


@dataclass
class SyncResult:
    institution_name: str | None
    added: int = 0
    modified: int = 0
    removed: int = 0
    update_status: str = ""
    error: str | None = None


@dataclass
class _Collected:
    added: list[TransactionInfo] = field(default_factory=list)
    modified: list[TransactionInfo] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    accounts: dict[str, AccountInfo] = field(default_factory=dict)
    cursor: str | None = None
    update_status: str = ""


def fetch_updates(gateway: Gateway, access_token: str, cursor: str | None) -> _Collected:
    """All pages since `cursor`, restarting if Plaid's data shifts mid-way."""
    for attempt in range(MAX_RESTARTS + 1):
        out = _Collected(cursor=cursor)
        try:
            while True:
                page = gateway.sync_transactions(access_token, out.cursor)
                out.added += page.added
                out.modified += page.modified
                out.removed += page.removed
                out.accounts.update({a.plaid_account_id: a for a in page.accounts})
                out.cursor = page.next_cursor
                out.update_status = page.update_status
                if not page.has_more:
                    return out
        except PlaidError as err:
            if err.code != MUTATION_DURING_PAGINATION or attempt == MAX_RESTARTS:
                raise
    raise AssertionError("unreachable")


UPSERT_TXN = """
INSERT INTO transactions (
    account_id, plaid_transaction_id, date, name, merchant_name,
    amount_cents, pending, plaid_category, category_id, category_manual)
VALUES (
    (SELECT id FROM accounts WHERE plaid_account_id = :plaid_account_id),
    :plaid_transaction_id, :date, :name, :merchant_name,
    :amount_cents, :pending, :plaid_category,
    -- a posted transaction inherits the category you gave its pending version
    (SELECT category_id FROM transactions WHERE plaid_transaction_id = :pending_transaction_id),
    COALESCE((SELECT category_manual FROM transactions
              WHERE plaid_transaction_id = :pending_transaction_id), 0))
ON CONFLICT (plaid_transaction_id) DO UPDATE SET
    account_id = excluded.account_id, date = excluded.date, name = excluded.name,
    merchant_name = excluded.merchant_name, amount_cents = excluded.amount_cents,
    pending = excluded.pending, plaid_category = excluded.plaid_category
    -- category_id/category_manual untouched: your categorization wins
"""


def apply_updates(conn: sqlite3.Connection, item_id: int, data: _Collected) -> None:
    with transaction(conn):
        upsert_accounts(conn, item_id, list(data.accounts.values()))
        # Adds before removes, so a posted txn can still read its pending one.
        for t in data.added + data.modified:
            conn.execute(UPSERT_TXN, {**t.__dict__, "pending": int(t.pending)})
        conn.executemany(
            "DELETE FROM transactions WHERE plaid_transaction_id = ?",
            [(tid,) for tid in data.removed],
        )
        conn.execute("UPDATE plaid_items SET sync_cursor = ? WHERE id = ?", (data.cursor, item_id))


def _fill_in_name(conn: sqlite3.Connection, gateway: Gateway, item: sqlite3.Row) -> str | None:
    """The institution name, fetched now if linking couldn't get it. Best effort."""
    name = item["institution_name"]
    if name is None:
        try:
            name, _ = gateway.get_accounts(tokens.get(conn, item["plaid_item_id"]))
        except PlaidError as err:
            log.warning("%s", err)
            return None
        conn.execute("UPDATE plaid_items SET institution_name = ? WHERE id = ?", (name, item["id"]))
    return name


def sync_item(conn: sqlite3.Connection, gateway: Gateway, item: sqlite3.Row) -> SyncResult:
    data = fetch_updates(gateway, tokens.get(conn, item["plaid_item_id"]), item["sync_cursor"])
    apply_updates(conn, item["id"], data)
    return SyncResult(
        institution_name=_fill_in_name(conn, gateway, item),
        added=len(data.added),
        modified=len(data.modified),
        removed=len(data.removed),
        update_status=data.update_status,
    )


def sync_all(conn: sqlite3.Connection, gateway: Gateway) -> list[SyncResult]:
    """Sync every Item; one failing Item doesn't stop the others."""
    results = []
    items = conn.execute(
        "SELECT id, institution_name, plaid_item_id, sync_cursor FROM plaid_items ORDER BY id"
    ).fetchall()
    for item in items:
        try:
            results.append(sync_item(conn, gateway, item))
            error = None
        except Exception as err:
            # Anything one bank sends must not block the others. Keep only the
            # error's code or type: its message could quote bank data.
            error = err.code if isinstance(err, PlaidError) else type(err).__name__
            log.warning("sync failed for item %s: %s", item["id"], error)
            results.append(SyncResult(item["institution_name"], error=error))
        conn.execute(
            "UPDATE plaid_items SET last_sync_error = ?,"
            " last_synced_at = CASE WHEN ? IS NULL THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now') ELSE last_synced_at END"
            " WHERE id = ?",
            (error, error, item["id"]),
        )
    with transaction(conn):
        ensure_payment_buckets(conn)
        apply_rules(conn)
    return results


def refresh_balances(conn: sqlite3.Connection, gateway) -> list[dict]:
    """Save bank and card balances after a sync; returns the banks that failed,
    once each. Uses Plaid's free cached data. Then checks which bills are paid."""
    errors = cash.refresh(conn, gateway) + card_balances.refresh(conn, gateway)["errors"]
    bill_payments.match(conn)
    return [e for n, e in enumerate(errors) if e not in errors[:n]]


def main() -> None:
    from spendmax.config import load_config
    from spendmax.plaid_gateway import PlaidGateway

    cfg = load_config()
    gateway = PlaidGateway.from_config(cfg)
    conn = db.open_for(cfg.plaid_env)
    try:
        results = sync_all(conn, gateway)
        balance_errors = refresh_balances(conn, gateway)
    finally:
        conn.close()
    if not results:
        print("No linked institutions. Run `python -m spendmax.sandbox_link` first.")
    for r in results:
        name = r.institution_name or "Unknown institution"
        if r.error:
            hint = " (reconnect it on the Accounts page)" if r.error == "ITEM_LOGIN_REQUIRED" else ""
            print(f"{name}: FAILED ({r.error}){hint}")
            continue
        print(f"{name}: +{r.added} added, ~{r.modified} modified, -{r.removed} removed [{r.update_status}]")
        if r.update_status == "NOT_READY":
            print("  Plaid is still pulling history; run sync again in a minute.")
    for e in balance_errors:
        print(f"{e['institution_name'] or 'Unknown institution'}: balances not updated ({e['error']})")


if __name__ == "__main__":
    main()
