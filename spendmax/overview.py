"""Everything the Overview page shows for one month, in one read."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict

from spendmax import budget, rewards

TREND_MONTHS = 6
RECENT_TRANSACTIONS = 6


def cash_flow(conn: sqlite3.Connection, month: str, months: int = TREND_MONTHS) -> list[dict]:
    """Income and net spending for each month up to `month`, oldest first.

    Counts all history, even from before the budget start. Transfers and
    uncategorized transactions are left out; refunds reduce spending.
    """
    wanted = [budget.shift_month(month, -n) for n in range(months - 1, -1, -1)]
    found = {r["month"]: r for r in conn.execute(
        "SELECT substr(t.date, 1, 7) AS month,"
        "       SUM(CASE WHEN c.is_income = 1 THEN -t.amount_cents ELSE 0 END) AS income,"
        "       SUM(CASE WHEN c.is_income = 0 THEN t.amount_cents ELSE 0 END) AS spending"
        " FROM transactions t JOIN categories c ON c.id = t.category_id"
        " WHERE c.excluded = 0 AND substr(t.date, 1, 7) BETWEEN ? AND ? GROUP BY 1",
        (wanted[0], wanted[-1]))}
    return [{"month": m, "income": found[m]["income"] if m in found else 0,
             "spending": found[m]["spending"] if m in found else 0} for m in wanted]


def spending_by_category(conn: sqlite3.Connection, month: str) -> list[dict]:
    """Net spending per expense category, largest first; net refunds are left out."""
    return [dict(r) for r in conn.execute(
        "SELECT c.name, SUM(t.amount_cents) AS cents"
        " FROM transactions t JOIN categories c ON c.id = t.category_id"
        " WHERE c.is_income = 0 AND c.excluded = 0 AND substr(t.date, 1, 7) = ?"
        " GROUP BY c.id HAVING SUM(t.amount_cents) > 0 ORDER BY cents DESC, c.name", (month,))]


def overview(conn: sqlite3.Connection, month: str) -> dict:
    budget.validate_month(month)
    summary = asdict(budget.month_budget(conn, month))
    lines, payments = summary.pop("lines"), summary.pop("payments")
    report = rewards.rewards_report(conn, month)
    return {
        "month": month,
        "budget": summary | {"overspent": [l["name"] for l in lines if l["available"] < 0],
                              "short_cards": [p["name"] for p in payments if p["available"] < 0]},
        "cash_flow": cash_flow(conn, month),
        "categories": spending_by_category(conn, month),
        "rewards": {k: report[k] for k in ("has_cards", "earned_cents", "optimal_cents", "missed_cents")},
        "recent": budget.list_transactions(conn, month)[:RECENT_TRANSACTIONS],
    }
