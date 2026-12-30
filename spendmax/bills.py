"""Monthly bills and card minimums you list by hand, and which are due soon.

A statement bill can instead use its card's current balance, as saved by the
last sync. When there's no usable balance it falls back to the amount you typed
and says why, so a bill never drops to $0 or disappears by itself.
"""

from __future__ import annotations

import calendar
import datetime as dt
import sqlite3

from spendmax.errors import NotFound, UserError

DUE_SOON_DAYS = 14
PAYMENT_TYPES = ("minimum", "statement", "adjusted", "fixed")
MUST_PAY = ("minimum", "fixed")  # the rest are balances paid to avoid interest
AMOUNT_SOURCES = ("manual", "current")
STALE_DAYS = 7  # a bank balance older than this isn't trusted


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


def _check_source(conn, amount_source: str, payment_type: str, card_id: int | None) -> None:
    if amount_source not in AMOUNT_SOURCES:
        raise UserError(f"amount source must be one of {', '.join(AMOUNT_SOURCES)}")
    if amount_source == "manual":
        return
    if payment_type != "statement":
        raise UserError("only a statement balance can use the card's current balance")
    if not conn.execute("SELECT 1 FROM cards WHERE id = ? AND account_id IS NOT NULL", (card_id,)).fetchone():
        raise UserError("pick a card that's linked to a bank to use its current balance")


def save_bill(conn, name: str, amount_cents: int, due_day: int, card_id: int | None = None,
              bill_id: int | None = None, payment_type: str = "fixed", amount_source: str = "manual") -> int:
    """Add a bill, or replace the one with `bill_id`. `amount_cents` is always the
    amount you typed, even when the current balance is used instead."""
    name = _check(name, amount_cents, due_day, payment_type)
    if card_id is not None and not conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone():
        raise NotFound(f"card {card_id}")
    _check_source(conn, amount_source, payment_type, card_id)
    values = (name, amount_cents, due_day, card_id, payment_type, amount_source)
    if bill_id is None:
        return conn.execute("INSERT INTO bills (name, amount_cents, due_day, card_id, payment_type, amount_source, tracked_from)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?)", (*values, dt.date.today().isoformat())).lastrowid
    if not conn.execute("UPDATE bills SET name = ?, amount_cents = ?, due_day = ?, card_id = ?, payment_type = ?,"
                        " amount_source = ?"
                        " WHERE id = ?", (*values, bill_id)).rowcount:
        raise NotFound(f"bill {bill_id}")
    return bill_id


def set_autopay(conn, bill_id: int, autopay: bool) -> None:
    if not conn.execute("UPDATE bills SET autopay = ? WHERE id = ?", (int(autopay), bill_id)).rowcount:
        raise NotFound(f"bill {bill_id}")


def delete_bill(conn, bill_id: int) -> None:
    if not conn.execute("DELETE FROM bills WHERE id = ?", (bill_id,)).rowcount:
        raise NotFound(f"bill {bill_id}")


def balance_problem(linked: bool, balance_cents: int | None, balance_date: str | None, today: dt.date) -> str | None:
    """Why a card's saved balance can't be used as a bill amount, or None if it can."""
    if not linked:
        return "not_linked"
    if balance_cents is None or balance_date is None:
        return "missing"
    if (today - dt.date.fromisoformat(balance_date)).days > STALE_DAYS:
        return "stale"
    if balance_cents <= 0:
        return "nothing_owed"
    return None


def _resolve(row: sqlite3.Row, today: dt.date) -> dict:
    """The bill with amount_cents as the amount to use, and manual_cents as typed."""
    bill = dict(row)
    account_id, balance, date = (bill.pop(k) for k in ("account_id", "balance_cents", "balance_date"))
    bill |= {"manual_cents": bill["amount_cents"], "auto": None, "autopay": bool(bill["autopay"])}
    if bill["amount_source"] == "current":
        problem = balance_problem(account_id is not None, balance, date, today)
        bill["auto"] = {"as_of": date, "problem": problem}
        if problem is None:
            bill["amount_cents"] = balance
    return bill


def list_bills(conn: sqlite3.Connection, today: dt.date | None = None) -> list[dict]:
    """Every bill, with the amount to use already worked out and the due dates
    already paid (not ones waiting for you to confirm the amount)."""
    today = today or dt.date.today()
    paid: dict[int, list[str]] = {}
    for r in conn.execute("SELECT bill_id, due_date FROM bill_payments WHERE status = 'paid'"
                          " AND (source = 'manual' OR transaction_id IS NOT NULL) ORDER BY due_date"):
        paid.setdefault(r["bill_id"], []).append(r["due_date"])
    return [_resolve(r, today) | {"paid_dues": paid.get(r["id"], [])} for r in conn.execute(
        "SELECT b.*, c.name AS card_name, c.account_id, c.balance_cents, c.balance_date"
        " FROM bills b LEFT JOIN cards c ON c.id = b.card_id ORDER BY b.due_day, b.name")]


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
