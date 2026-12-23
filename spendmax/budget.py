"""Zero-based budget math.

For a month M (only months on or after the budget start count):
- income(M)            = inflows in income categories during M
- activity(M, c)       = -(sum of amounts) in category c during M
                         (spending is negative, refunds positive)
- available(M, c)      = sum over months <= M of assigned + activity
                         (both surpluses and overspending roll forward)
- ready_to_assign(M)   = starting cash + cash income through M
                         - everything assigned through M
- Each card has a payment bucket holding the cash set aside to pay it:
  a purchase on the card moves money there from its category, a refund moves
  it back, a payment draws it down. You can also assign to it directly, to
  pay off older debt. For a card that isn't linked, only payments leaving
  your bank are visible, so assigning is the only way to fund it.
- Cash means checking and savings (Plaid's 'depository' accounts).
- Ready to assign is cash only: rewards credited to a card don't add to it.
So cash on hand = ready to assign + every category + every bucket (once
everything is categorized and both sides of transfers have posted).
The zero-based goal: ready_to_assign is exactly 0.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from spendmax.db import get_setting, set_setting, transaction
from spendmax.errors import NotFound, UserError

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def validate_month(month: str) -> str:
    if not isinstance(month, str) or not MONTH_RE.match(month):
        raise UserError("month must look like 2026-12")
    return month


def shift_month(month: str, delta: int) -> str:
    y, m = map(int, validate_month(month).split("-"))
    total = y * 12 + (m - 1) + delta
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


# --- settings ------------------------------------------------------------

def get_start(conn) -> tuple[str | None, int]:
    funds = get_setting(conn, "starting_funds_cents")
    return get_setting(conn, "budget_start_month"), int(funds) if funds else 0


def set_start(conn, start_month: str | None, starting_funds_cents: int) -> None:
    if start_month is not None:
        validate_month(start_month)
    if starting_funds_cents < 0:
        raise UserError("starting funds can't be negative")
    with transaction(conn):
        set_setting(conn, "budget_start_month", start_month)
        set_setting(conn, "starting_funds_cents", str(starting_funds_cents))


# --- allocations ---------------------------------------------------------

def set_allocation(conn, month: str, category_id: int, amount_cents: int) -> None:
    validate_month(month)
    if amount_cents < 0:
        raise UserError("assigned amount can't be negative")
    row = conn.execute("SELECT is_income, excluded, is_payment FROM categories WHERE id = ?", (category_id,)).fetchone()
    if row is None:
        raise NotFound(f"category {category_id}")
    if row["is_income"] or (row["excluded"] and not row["is_payment"]):
        raise UserError("money can only be assigned to expense categories and card payments")
    if amount_cents == 0:
        conn.execute("DELETE FROM allocations WHERE month = ? AND category_id = ?", (month, category_id))
    else:
        conn.execute(
            "INSERT INTO allocations (month, category_id, amount_cents) VALUES (?, ?, ?)"
            " ON CONFLICT(month, category_id) DO UPDATE SET amount_cents = excluded.amount_cents",
            (month, category_id, amount_cents),
        )


# --- the month view ------------------------------------------------------

@dataclass
class CategoryLine:
    id: int
    name: str
    group_name: str | None
    assigned: int
    activity: int
    available: int


@dataclass
class MonthBudget:
    month: str
    start_month: str | None
    income: int
    assigned: int
    ready_to_assign: int
    lines: list[CategoryLine] = field(default_factory=list)
    payments: list[CategoryLine] = field(default_factory=list)
    uncategorized_count: int = 0
    uncategorized_cents: int = 0


def compute_month(
    month: str,
    start_month: str | None,
    starting_funds: int,
    categories: list[dict],
    assigned: dict[tuple[str, int], int],
    activity: dict[tuple[str, int], int],
    income: dict[str, int],
) -> MonthBudget:
    """Pure budget math over pre-aggregated data (see module docstring).

    `categories` are all expense categories and payment buckets; archived ones still count
    toward totals (their money doesn't vanish) but get no line.
    """

    def counts(m: str) -> bool:
        return m <= month and (start_month is None or m >= start_month)

    expense_ids = {c["id"] for c in categories}
    available: dict[int, int] = defaultdict(int)
    for (m, cid), cents in list(assigned.items()) + list(activity.items()):
        if counts(m) and cid in expense_ids:
            available[cid] += cents

    total_income = sum(c for m, c in income.items() if counts(m))
    total_assigned = sum(c for (m, cid), c in assigned.items() if counts(m) and cid in expense_ids)
    funds = starting_funds if start_month is None or month >= start_month else 0

    shown = [
        (c.get("is_payment"), CategoryLine(
            id=c["id"], name=c["name"], group_name=c["group_name"],
            assigned=assigned.get((month, c["id"]), 0),
            activity=activity.get((month, c["id"]), 0),
            available=available[c["id"]],
        ))
        for c in categories
        if not c.get("archived")
    ]
    return MonthBudget(
        month=month,
        start_month=start_month,
        income=income.get(month, 0) if counts(month) else 0,
        assigned=sum(l.assigned for _, l in shown),
        ready_to_assign=funds + total_income - total_assigned,
        lines=[l for is_payment, l in shown if not is_payment],
        payments=[l for is_payment, l in shown if is_payment],
    )


def _payment_activity(conn, month: str) -> dict[tuple[str, int], int]:
    """Each payment bucket's monthly change: (month, bucket) -> cents."""
    linked = conn.execute(
        # The card's own side: purchases (+), refunds and payments received (-).
        "SELECT substr(t.date, 1, 7), b.id, SUM(t.amount_cents)"
        " FROM transactions t JOIN categories b ON b.card_account_id = t.account_id"
        " JOIN categories c ON c.id = t.category_id"
        " WHERE c.is_income = 0 AND (c.excluded = 0 OR c.is_payment = 1) AND substr(t.date, 1, 7) <= ?"
        " GROUP BY 1, 2", (month,)).fetchall()
    unlinked = conn.execute(
        # No card side to see: use the payments leaving your bank.
        "SELECT substr(t.date, 1, 7), c.id, -SUM(t.amount_cents)"
        " FROM transactions t JOIN categories c ON c.id = t.category_id JOIN accounts a ON a.id = t.account_id"
        " WHERE c.is_payment = 1 AND c.card_account_id IS NULL AND a.type = 'depository' AND substr(t.date, 1, 7) <= ?"
        " GROUP BY 1, 2", (month,)).fetchall()
    return {(r[0], r[1]): r[2] for r in linked + unlinked}


def month_budget(conn: sqlite3.Connection, month: str) -> MonthBudget:
    validate_month(month)
    start, funds = get_start(conn)
    categories = [dict(r) for r in conn.execute(
        "SELECT id, name, group_name, archived, is_payment FROM categories"
        " WHERE is_income = 0 AND (excluded = 0 OR is_payment = 1)"
        " ORDER BY COALESCE(group_name, '~'), name"
    )]
    assigned = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT month, category_id, amount_cents FROM allocations WHERE month <= ?", (month,)
    )}
    activity = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT substr(t.date, 1, 7), t.category_id, -SUM(t.amount_cents)"
        " FROM transactions t JOIN categories c ON c.id = t.category_id"
        " WHERE c.is_income = 0 AND c.excluded = 0 AND substr(t.date, 1, 7) <= ?"
        " GROUP BY 1, 2", (month,)
    )}
    activity |= _payment_activity(conn, month)
    income = {r[0]: r[1] for r in conn.execute(
        "SELECT substr(t.date, 1, 7), -SUM(t.amount_cents)"
        " FROM transactions t JOIN categories c ON c.id = t.category_id JOIN accounts a ON a.id = t.account_id"
        " WHERE c.is_income = 1 AND a.type = 'depository' AND substr(t.date, 1, 7) <= ? GROUP BY 1", (month,)
    )}
    result = compute_month(month, start, funds, categories, assigned, activity, income)
    if start is None or month >= start:
        n, cents = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM transactions"
            " WHERE category_id IS NULL AND substr(date, 1, 7) = ?", (month,)
        ).fetchone()
        result.uncategorized_count, result.uncategorized_cents = n, cents
    return result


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
