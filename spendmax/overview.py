"""Everything the Overview page shows, in one read.

Cash, buffer, delivery income and bills are always as of today; `month` only
picks which month's spending to show.
"""

from __future__ import annotations

import datetime as dt
import sqlite3

from spendmax import bill_payments, bills, cash, debt, spending, taxes


def safe_to_spend(cash_cents: int | None, must_pay_cents: int, past_due_cents: int = 0) -> int | None:
    """Cash left after the bills that must still be paid and every past-due one,
    whatever its type. None if the cash isn't known."""
    return None if cash_cents is None else cash_cents - must_pay_cents - past_due_cents


def overview(conn: sqlite3.Connection, month: str, today: dt.date | None = None) -> dict:
    spending.validate_month(month)
    today = today or dt.date.today()
    all_bills = bills.list_bills(conn, today)
    now, due = cash.summary(conn, today), bill_payments.due_view(conn, all_bills, today)
    return now | {
        "safe_to_spend_cents": safe_to_spend(now["cash"]["cents"], due["must_pay_cents"], due["past_due_cents"]),
        "month": month,
        "today": today.isoformat(),
        "due": due,
        "bills": all_bills,
        "categories": [c for c in spending.by_category(conn, month) if c["cents"] > 0],
        "uncategorized": spending.uncategorized(conn, month),
        "choices": cash.choices(conn),
        "debt_plan": debt.plan(conn),
        "loans": debt.loans(conn),
        "taxes": taxes.summary(conn, today),
    }
