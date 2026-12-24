"""Monthly bills and card minimums you list by hand, and which are due soon."""

from __future__ import annotations

import calendar
import datetime as dt
import sqlite3

from spendmax.errors import NotFound, UserError

DUE_SOON_DAYS = 14
PAYMENT_TYPES = ("minimum", "statement", "adjusted", "fixed")
MUST_PAY = ("minimum", "fixed")  # the rest are balances paid to avoid interest


def _check(name: str, amount_cents: int, due_day: int, payment_type: str) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 60:
        raise UserError("bill name must be 1–60 characters")
    if amount_cents <= 0:
        raise UserError("the amount must be more than zero")
    if not 1 <= due_day <= 31:
        raise UserError("the due day must be 1–31")
    if payment_type not in PAYMENT_TYPES:
        raise UserError(f"payment type must be one of {', '.join(PAYMENT_TYPES)}")
    return name


def save_bill(conn, name: str, amount_cents: int, due_day: int, card_id: int | None = None,
              bill_id: int | None = None, payment_type: str = "fixed") -> int:
    """Add a bill, or replace the one with `bill_id`."""
    name = _check(name, amount_cents, due_day, payment_type)
    if card_id is not None and not conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone():
        raise NotFound(f"card {card_id}")
    values = (name, amount_cents, due_day, card_id, payment_type)
    if bill_id is None:
        return conn.execute("INSERT INTO bills (name, amount_cents, due_day, card_id, payment_type)"
                            " VALUES (?, ?, ?, ?, ?)", values).lastrowid
    if not conn.execute("UPDATE bills SET name = ?, amount_cents = ?, due_day = ?, card_id = ?, payment_type = ?"
                        " WHERE id = ?", (*values, bill_id)).rowcount:
        raise NotFound(f"bill {bill_id}")
    return bill_id


def delete_bill(conn, bill_id: int) -> None:
    if not conn.execute("DELETE FROM bills WHERE id = ?", (bill_id,)).rowcount:
        raise NotFound(f"bill {bill_id}")


def list_bills(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT b.*, c.name AS card_name FROM bills b LEFT JOIN cards c ON c.id = b.card_id ORDER BY b.due_day, b.name")]


def next_due(due_day: int, today: dt.date) -> dt.date:
    """The next due date, today included. Day 31 means the last day of a shorter month."""
    def in_month(year: int, month: int) -> dt.date:
        return dt.date(year, month, min(due_day, calendar.monthrange(year, month)[1]))

    due = in_month(today.year, today.month)
    if due >= today:
        return due
    return in_month(today.year + today.month // 12, today.month % 12 + 1)


def due_soon(bills: list[dict], today: dt.date, days: int = DUE_SOON_DAYS) -> list[dict]:
    """Bills due from today through `days` days from now, soonest first."""
    dated = [b | {"due": next_due(b["due_day"], today).isoformat()} for b in bills]
    limit = (today + dt.timedelta(days=days)).isoformat()
    return sorted((b for b in dated if b["due"] <= limit), key=lambda b: (b["due"], b["name"]))


def totals(bills: list[dict]) -> dict[str, int]:
    """Everything, split into what must be paid and balances paid to avoid interest."""
    must = sum(b["amount_cents"] for b in bills if b["payment_type"] in MUST_PAY)
    total = sum(b["amount_cents"] for b in bills)
    return {"total_cents": total, "must_pay_cents": must, "balances_cents": total - must}
