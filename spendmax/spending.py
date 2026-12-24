"""What came in and went out each month, from categorized transactions.

- income:   everything in income categories
- spending: everything in expense categories, less refunds
Transfers, card payments and uncategorized transactions count as neither.
"""

from __future__ import annotations

import re
import sqlite3

from spendmax.errors import UserError

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
TREND_MONTHS = 6


def validate_month(month: str) -> str:
    if not isinstance(month, str) or not MONTH_RE.match(month):
        raise UserError("month must look like 2026-12")
    return month


def shift_month(month: str, delta: int) -> str:
    y, m = map(int, validate_month(month).split("-"))
    total = y * 12 + (m - 1) + delta
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def cash_flow(conn: sqlite3.Connection, month: str, months: int = TREND_MONTHS) -> list[dict]:
    """Income and net spending for each month up to `month`, oldest first."""
    wanted = [shift_month(month, -n) for n in range(months - 1, -1, -1)]
    found = {r["month"]: r for r in conn.execute(
        "SELECT substr(t.date, 1, 7) AS month,"
        "       SUM(CASE WHEN c.is_income = 1 THEN -t.amount_cents ELSE 0 END) AS income,"
        "       SUM(CASE WHEN c.is_income = 0 THEN t.amount_cents ELSE 0 END) AS spending"
        " FROM transactions t JOIN categories c ON c.id = t.category_id"
        " WHERE c.excluded = 0 AND substr(t.date, 1, 7) BETWEEN ? AND ? GROUP BY 1",
        (wanted[0], wanted[-1]))}
    return [{"month": m, "income": found[m]["income"] if m in found else 0,
             "spending": found[m]["spending"] if m in found else 0} for m in wanted]


def by_category(conn: sqlite3.Connection, month: str) -> list[dict]:
    """Net spending per expense category, this month and last, largest first."""
    last = shift_month(month, -1)
    return [dict(r) for r in conn.execute(
        "SELECT c.name, c.group_name,"
        "       SUM(CASE WHEN substr(t.date, 1, 7) = ? THEN t.amount_cents ELSE 0 END) AS cents,"
        "       SUM(CASE WHEN substr(t.date, 1, 7) = ? THEN t.amount_cents ELSE 0 END) AS last_cents"
        " FROM transactions t JOIN categories c ON c.id = t.category_id"
        " WHERE c.is_income = 0 AND c.excluded = 0 AND substr(t.date, 1, 7) IN (?, ?)"
        " GROUP BY c.id ORDER BY cents DESC, c.name", (month, last, month, last))]


def uncategorized(conn: sqlite3.Connection, month: str) -> dict:
    """How much still needs a category, money in and out separately."""
    return dict(conn.execute(
        "SELECT COUNT(*) AS count,"
        "       COALESCE(SUM(CASE WHEN amount_cents < 0 THEN -amount_cents END), 0) AS in_cents,"
        "       COALESCE(SUM(CASE WHEN amount_cents > 0 THEN amount_cents END), 0) AS out_cents"
        " FROM transactions WHERE category_id IS NULL AND substr(date, 1, 7) = ?", (validate_month(month),)).fetchone())


def month_report(conn: sqlite3.Connection, month: str) -> dict:
    return {"month": validate_month(month), "cash_flow": cash_flow(conn, month),
            "categories": by_category(conn, month), "uncategorized": uncategorized(conn, month)}


def list_transactions(conn, month: str, uncategorized_only: bool = False) -> list[dict]:
    validate_month(month)
    sql = (
        "SELECT t.id, t.date, t.name, t.merchant_name, t.amount_cents, t.pending,"
        " t.plaid_category, t.category_id, t.category_manual, a.name AS account_name"
        " FROM transactions t JOIN accounts a ON a.id = t.account_id"
        " WHERE substr(t.date, 1, 7) = ?"
    )
    if uncategorized_only:
        sql += " AND t.category_id IS NULL"
    rows = conn.execute(sql + " ORDER BY t.date DESC, t.id DESC", (month,)).fetchall()
    return [dict(r) | {"pending": bool(r["pending"]), "category_manual": bool(r["category_manual"])} for r in rows]
