"""How much delivery income to set aside for tax, against what's in the tax vault.

A flat 20% of deposits filed as delivery income, before gas or any deduction. It
is a savings target, not a tax calculation. Tax you record as paid comes off it.

Each tax year stands alone. Last year stays through April 15, when its tax is
due. There's one vault, so its money goes to the older year first and only the
rest counts toward the newer one: no dollar covers two years.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections import defaultdict

from spendmax.cash import week_of
from spendmax.db import get_setting, set_setting
from spendmax.errors import NotFound, UserError

PERCENT = 20
FILING_DEADLINE = (4, 15)


# --- the vault: one bank account you pick ----------------------------------

def vault(conn: sqlite3.Connection) -> dict | None:
    """Kept by Plaid's account id: a row number could be reused by another account."""
    row = conn.execute("SELECT id, name, balance_cents, balance_date FROM accounts WHERE type = 'depository' AND plaid_account_id = ?",
                       (get_setting(conn, "tax_vault_account"),)).fetchone()
    return dict(row) if row else None


def choose_vault(conn: sqlite3.Connection, account_id: int | None) -> None:
    if account_id is None:
        set_setting(conn, "tax_vault_account", None)
        return
    row = conn.execute("SELECT plaid_account_id FROM accounts WHERE id = ? AND type = 'depository'", (account_id,)).fetchone()
    if row is None:
        raise UserError("only linked checking and savings accounts can be used")
    set_setting(conn, "tax_vault_account", row[0])


# --- tax already paid ------------------------------------------------------

def payments(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM tax_payments ORDER BY date DESC, id DESC")]


def add_payment(conn: sqlite3.Connection, tax_year: int, date: str, amount_cents: int, note: str = "",
                today: dt.date | None = None) -> int:
    try:
        paid = dt.date.fromisoformat(date)
    except ValueError:
        raise UserError("the payment date isn't a date") from None
    if paid > (today or dt.date.today()):
        raise UserError("record a payment once it's made, not before")
    if not 2000 <= tax_year <= paid.year:
        raise UserError("the tax year can't be after the payment")
    if amount_cents <= 0:
        raise UserError("the amount must be more than zero")
    return conn.execute("INSERT INTO tax_payments (tax_year, date, amount_cents, note) VALUES (?, ?, ?, ?)",
                        (tax_year, paid.isoformat(), amount_cents, note.strip()[:100])).lastrowid


def delete_payment(conn: sqlite3.Connection, payment_id: int) -> None:
    if not conn.execute("DELETE FROM tax_payments WHERE id = ?", (payment_id,)).rowcount:
        raise NotFound(f"tax payment {payment_id}")


# --- the numbers ---------------------------------------------------------

def set_aside(income_cents: int) -> int:
    """20%, rounded up to the cent. Nothing on a loss."""
    return -(-max(income_cents, 0) * PERCENT // 100)


def _year(conn, year: int, category_id: int, today: dt.date) -> dict:
    """One year of delivery income up to today, in Monday-Sunday weeks, and what
    might be missing from it."""
    start, end = f"{year}-01-01", min(today.isoformat(), f"{year}-12-31")
    rows = conn.execute("SELECT date, account_id, -amount_cents AS cents FROM transactions"
                        " WHERE category_id = ? AND date BETWEEN ? AND ? ORDER BY date", (category_id, start, end)).fetchall()
    weeks = defaultdict(int)
    for r in rows:
        weeks[week_of(dt.date.fromisoformat(r["date"]))[0]] += r["cents"]
    income = sum(r["cents"] for r in rows)
    # Banks whose saved history begins partway through the year.
    late = [d for account_id in {r["account_id"] for r in rows}
            if (d := conn.execute("SELECT MIN(date) FROM transactions WHERE account_id = ?", (account_id,)).fetchone()[0]) > start]
    unfiled = conn.execute("SELECT COUNT(*) FROM transactions t JOIN accounts a ON a.id = t.account_id"
                           " WHERE a.type = 'depository' AND t.category_id IS NULL AND t.amount_cents < 0 AND t.date BETWEEN ? AND ?",
                           (start, end)).fetchone()[0]
    first = rows[0]["date"] if rows else None
    return {"year": year, "income_cents": income, "owed_cents": set_aside(income),
            "coverage": {"first_deposit": first, "history_from": max(late, default=None), "unfiled_deposits": unfiled,
                         "partial": first is None or first > start or bool(late) or unfiled > 0},
            "weeks": [{"start": monday.isoformat(), "income_cents": cents, "owed_cents": set_aside(cents)}
                      for monday, cents in sorted(weeks.items(), reverse=True)]}


def summary(conn: sqlite3.Connection, today: dt.date) -> dict:
    category = conn.execute("SELECT id, name FROM categories WHERE is_delivery = 1 AND is_income = 1").fetchone()
    account = vault(conn)
    paid = defaultdict(int)
    for p in payments(conn):
        paid[p["tax_year"]] += p["amount_cents"]
    years = []
    if category:
        if today <= dt.date(today.year, *FILING_DEADLINE):
            last = _year(conn, today.year - 1, category["id"], today)
            if last["income_cents"] > 0 or paid[last["year"]]:
                years.append(last)
        years.append(_year(conn, today.year, category["id"], today))
    # Oldest first: its tax is due first, so the vault covers it first.
    left = None if account is None or account["balance_cents"] is None else max(account["balance_cents"], 0)
    for y in years:
        y["paid_cents"] = paid[y["year"]]
        needed = max(0, y["owed_cents"] - y["paid_cents"])
        y["vault_cents"] = None if left is None else min(left, needed)
        y["move_cents"] = None if left is None else needed - y["vault_cents"]  # None = can't tell
        left = None if left is None else left - y["vault_cents"]
    return {"percent": PERCENT, "category": category and category["name"], "vault": account, "years": years,
            "payments": payments(conn),
            "move_cents": sum(y["move_cents"] for y in years) if years and left is not None else None}
