"""Cash on hand, the buffer, and this week's delivery income.

You choose which accounts count as cash, which single account is the buffer,
and which income category is delivery. Balances come from Plaid's cached
account data: free, but the bank may have last reported it a day or two ago.
"""

from __future__ import annotations

import datetime as dt
import sqlite3

from spendmax import history, tokens
from spendmax.db import get_setting, set_setting, transaction
from spendmax.errors import UserError
from spendmax.plaid_gateway import PlaidError

# setting key -> default, in cents
TARGETS = {"delivery_target_cents": 100000, "buffer_target_cents": 50000}


# --- balances ------------------------------------------------------------

def refresh(conn: sqlite3.Connection, gateway, today: str | None = None) -> list[dict]:
    """Save the balance of every bank account and loan; returns the banks that failed.
    A loan's balance is debt: it feeds the history, never the cash or buffer totals."""
    today = today or dt.date.today().isoformat()
    errors = []
    items = conn.execute(
        "SELECT DISTINCT i.id, i.institution_name, i.plaid_item_id FROM plaid_items i"
        " JOIN accounts a ON a.item_id = i.id WHERE a.type IN ('depository', 'loan') ORDER BY i.id").fetchall()
    for item in items:
        try:
            balances = gateway.get_account_balances(tokens.get(conn, item["plaid_item_id"]))
        except PlaidError as err:
            errors.append({"institution_name": item["institution_name"], "error": err.code})
            continue
        with transaction(conn):
            for plaid_id, cents in balances.items():
                if cents is None:
                    continue
                account = conn.execute(
                    "UPDATE accounts SET balance_cents = ?, balance_date = ? WHERE plaid_account_id = ? AND item_id = ?"
                    " RETURNING id", (cents, today, plaid_id, item["id"])).fetchone()
                if account is not None:
                    history.record_account(conn, account["id"], today)
    return errors


# --- settings ------------------------------------------------------------

def get_targets(conn) -> dict[str, int]:
    return {key: int(get_setting(conn, key) or default) for key, default in TARGETS.items()}


def set_target(conn, key: str, cents: int) -> None:
    if key not in TARGETS:
        raise UserError(f"target must be one of {', '.join(TARGETS)}")
    if cents <= 0:
        raise UserError("a target must be more than zero")
    set_setting(conn, key, str(cents))


def choices(conn) -> dict:
    """The accounts and categories to pick from, with what's picked now."""
    return {
        "accounts": [dict(r) | {"counts_as_cash": bool(r["counts_as_cash"]), "is_buffer": bool(r["is_buffer"])}
                     for r in conn.execute(
                         "SELECT a.id, a.name, i.institution_name, a.counts_as_cash, a.is_buffer FROM accounts a"
                         " JOIN plaid_items i ON i.id = a.item_id WHERE a.type = 'depository' ORDER BY i.id, a.id")],
        "income_categories": [dict(r) | {"is_delivery": bool(r["is_delivery"])} for r in conn.execute(
            "SELECT id, name, is_delivery FROM categories WHERE is_income = 1 AND archived = 0 ORDER BY name")],
    }


def choose(conn, cash_account_ids: list[int], buffer_account_id: int | None, delivery_category_id: int | None) -> None:
    options = choices(conn)
    accounts = {a["id"] for a in options["accounts"]}
    if not set(cash_account_ids) | ({buffer_account_id} - {None}) <= accounts:
        raise UserError("only linked checking and savings accounts can be used")
    if delivery_category_id is not None and delivery_category_id not in {c["id"] for c in options["income_categories"]}:
        raise UserError("delivery must be an income category")
    with transaction(conn):
        conn.execute("UPDATE accounts SET counts_as_cash = 0, is_buffer = 0")
        conn.executemany("UPDATE accounts SET counts_as_cash = 1 WHERE id = ?", [(i,) for i in cash_account_ids])
        conn.execute("UPDATE accounts SET is_buffer = 1 WHERE id = ?", (buffer_account_id,))
        conn.execute("UPDATE categories SET is_delivery = (id IS ?)", (delivery_category_id,))


# --- the numbers ---------------------------------------------------------

def _total(rows) -> dict:
    """Sum of balances. None if there's nothing chosen or a balance is missing:
    a partial total would look like the real one."""
    known = bool(rows) and all(r["balance_cents"] is not None for r in rows)
    return {"cents": sum(r["balance_cents"] for r in rows) if known else None,
            "as_of": min(r["balance_date"] for r in rows) if known else None,
            "accounts": [r["name"] for r in rows]}


def _progress(cents: int | None, target_cents: int) -> dict:
    """The target and how much of it is reached, in whole percent. Rounds down,
    so 100 always means met; can pass 100."""
    return {"target_cents": target_cents,
            "percent": None if cents is None else max(cents, 0) * 100 // target_cents}


def week_of(day: dt.date) -> tuple[dt.date, dt.date]:
    """The Monday and Sunday around `day`."""
    monday = day - dt.timedelta(days=day.weekday())
    return monday, monday + dt.timedelta(days=6)


def summary(conn: sqlite3.Connection, today: dt.date) -> dict:
    def accounts(flag):
        return conn.execute(f"SELECT name, balance_cents, balance_date FROM accounts"
                            f" WHERE {flag} = 1 AND type = 'depository' ORDER BY id").fetchall()

    targets = get_targets(conn)
    monday, sunday = week_of(today)
    category = conn.execute("SELECT id FROM categories WHERE is_delivery = 1 AND is_income = 1").fetchone()
    earned = category and conn.execute(
        "SELECT COALESCE(-SUM(amount_cents), 0) FROM transactions WHERE category_id = ? AND date BETWEEN ? AND ?",
        (category["id"], monday.isoformat(), sunday.isoformat())).fetchone()[0]
    buffer = _total(accounts("is_buffer"))
    return {
        "cash": _total(accounts("counts_as_cash")),
        "buffer": buffer | _progress(buffer["cents"], targets["buffer_target_cents"]),
        "delivery": {"cents": earned, **_progress(earned, targets["delivery_target_cents"]),
                     "start": monday.isoformat(), "end": sunday.isoformat(), "days_left": (sunday - today).days + 1},
    }
