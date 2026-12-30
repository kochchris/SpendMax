"""Which bills are paid for the month they're due.

Only a bill for a linked card can be matched, against payments that card's bank
reports. Matching is cautious: a bill is marked only when exactly one posted
payment fits. Anything less certain is offered as a possible payment, and the
bill stays unpaid until you say so. What you mark by hand is never overruled.
"""

from __future__ import annotations

import datetime as dt
import sqlite3

from spendmax import bills
from spendmax.db import transaction
from spendmax.errors import NotFound, UserError

EARLY_DAYS, LATE_DAYS = 21, 7  # how far from the due date a payment can be
ENOUGH_PERCENT = 90

# A payment that came back: the card shows the same amount charged again soon after.
_REVERSED = """EXISTS (SELECT 1 FROM transactions r WHERE r.account_id = t.account_id AND r.amount_cents = -t.amount_cents
    AND r.plaid_category LIKE 'LOAN!_PAYMENTS%' ESCAPE '!' AND r.date BETWEEN t.date AND date(t.date, '+14 days'))"""
# "sure" is a posted card payment that stuck. Other money in (a transfer) may be one.
_MONEY_IN = f"""
SELECT * FROM (
    SELECT t.id AS transaction_id, t.date, -t.amount_cents AS amount_cents, t.pending,
        (COALESCE(t.plaid_category LIKE 'LOAN!_PAYMENTS%' ESCAPE '!', 0) OR COALESCE(c.card_account_id = t.account_id, 0)) AS is_payment,
        COALESCE(t.plaid_category LIKE 'TRANSFER!_IN%' ESCAPE '!', 0) AS is_transfer,
        {_REVERSED} AS reversed
    FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
    WHERE t.account_id = ? AND t.amount_cents < 0 AND t.date BETWEEN ? AND ?)
WHERE is_payment OR is_transfer ORDER BY date, transaction_id
"""


def cycles(due_day: int, start: dt.date, end: dt.date) -> list[dt.date]:
    """Every due date from start through end."""
    out, day = [], bills.next_due(due_day, start)
    while day <= end:
        out.append(day)
        day = bills.next_due(due_day, day + dt.timedelta(days=1))
    return out


def _payments(conn, bill_id: int, account_id: int | None, due: dt.date) -> list[dict]:
    """Payments that could be for this due date, minus any used for another month."""
    if account_id is None:
        return []
    window = [(due + dt.timedelta(days=n)).isoformat() for n in (-EARLY_DAYS, LATE_DAYS)]
    used = {r[0] for r in conn.execute(
        "SELECT transaction_id FROM bill_payments WHERE bill_id = ? AND due_date != ? AND transaction_id IS NOT NULL",
        (bill_id, due.isoformat()))}
    return [{"transaction_id": r["transaction_id"], "date": r["date"], "amount_cents": r["amount_cents"], "pending": bool(r["pending"]),
             "reversed": bool(r["reversed"]), "sure": bool(r["is_payment"] and not r["pending"] and not r["reversed"])}
            for r in conn.execute(_MONEY_IN, (account_id, *window)) if r["transaction_id"] not in used]


def decide(payments: list[dict], needed, minimum_cents: int | None = None) -> tuple[str, dict] | None:
    """("paid" or "confirm", the payment), or None when it isn't clear.
    `needed(payment)` is what the bill asked for, None if unknown. Pass
    `minimum_cents` only for a balance, which a smaller payment can satisfy."""
    sure = [p for p in payments if p["sure"]]
    full = [p for p in sure if (need := needed(p)) is not None and p["amount_cents"] * 100 >= need * ENOUGH_PERCENT]
    if full:
        return ("paid", full[0]) if len(full) == 1 else None
    some = [p for p in sure if minimum_cents is not None and p["amount_cents"] >= minimum_cents]
    return ("confirm", some[0]) if len(some) == 1 else None


def _needed(bill: sqlite3.Row):
    if bill["amount_source"] == "manual":
        return lambda p: bill["amount_cents"]

    def before_payment(p):
        # The balance has already dropped by the payment, so add it back. A
        # balance read before the payment can't tell.
        if bill["balance_cents"] is None or bill["balance_date"] is None or bill["balance_date"] < p["date"]:
            return None
        return max(bill["balance_cents"], 0) + p["amount_cents"]
    return before_payment


def match(conn: sqlite3.Connection, today: dt.date | None = None) -> None:
    """Mark what the banks now show as paid. Run after each sync and bill change."""
    today = today or dt.date.today()
    with transaction(conn):
        # Take back a match whose payment vanished, changed or bounced.
        conn.execute(
            "DELETE FROM bill_payments WHERE source = 'matched' AND NOT EXISTS ("
            " SELECT 1 FROM transactions t WHERE t.id = bill_payments.transaction_id AND t.pending = 0"
            f" AND -t.amount_cents = bill_payments.amount_cents AND NOT {_REVERSED})")
        rows = conn.execute("SELECT b.*, c.account_id, c.balance_cents, c.balance_date FROM bills b JOIN cards c ON c.id = b.card_id"
                            " WHERE c.account_id IS NOT NULL ORDER BY b.id").fetchall()
        minimums = {r["card_id"]: r["cents"] for r in conn.execute(
            "SELECT card_id, MAX(amount_cents) AS cents FROM bills WHERE payment_type = 'minimum' GROUP BY card_id")}
        for bill in rows:
            is_balance = bill["payment_type"] not in bills.MUST_PAY
            for due in cycles(bill["due_day"], today - dt.timedelta(days=LATE_DAYS), today + dt.timedelta(days=EARLY_DAYS)):
                if conn.execute("SELECT 1 FROM bill_payments WHERE bill_id = ? AND due_date = ?", (bill["id"], due.isoformat())).fetchone():
                    continue
                found = decide(_payments(conn, bill["id"], bill["account_id"], due), _needed(bill),
                               minimums.get(bill["card_id"]) if is_balance else None)
                if found:
                    status, p = found
                    conn.execute(
                        "INSERT INTO bill_payments (bill_id, due_date, status, source, paid_date, amount_cents, transaction_id)"
                        " VALUES (?, ?, ?, 'matched', ?, ?, ?)",
                        (bill["id"], due.isoformat(), status, p["date"], p["amount_cents"], p["transaction_id"]))


def terms(conn, bill_id: int) -> tuple | None:
    """What a match depends on: everything about the bill but its name and autopay."""
    row = conn.execute("SELECT amount_cents, due_day, card_id, payment_type, amount_source FROM bills WHERE id = ?", (bill_id,)).fetchone()
    return row and tuple(row)


def move_dues(conn, bill_id: int, due_day: int) -> None:
    """The bill's due day changed: each month's answer moves to that month's new date."""
    for r in conn.execute("SELECT id, due_date FROM bill_payments WHERE bill_id = ?", (bill_id,)).fetchall():
        month = dt.date.fromisoformat(r["due_date"]).replace(day=1)
        conn.execute("UPDATE bill_payments SET due_date = ? WHERE id = ?", (bills.next_due(due_day, month).isoformat(), r["id"]))


def forget_matches(conn, bill_id: int) -> None:
    """After a bill's terms change, its automatic matches have to be earned again."""
    conn.execute("DELETE FROM bill_payments WHERE bill_id = ? AND source = 'matched'", (bill_id,))


# --- your say ------------------------------------------------------------

def _due(conn, bill_id: int, due_date: str) -> tuple[sqlite3.Row, dt.date]:
    bill = conn.execute("SELECT b.*, c.account_id FROM bills b LEFT JOIN cards c ON c.id = b.card_id WHERE b.id = ?", (bill_id,)).fetchone()
    if bill is None:
        raise NotFound(f"bill {bill_id}")
    try:
        due = dt.date.fromisoformat(due_date)
    except ValueError:
        raise UserError("not a date") from None
    if bills.next_due(bill["due_day"], due) != due:
        raise UserError("this bill isn't due that day")
    return bill, due


_SAVE = """
INSERT INTO bill_payments (bill_id, due_date, status, source, paid_date, amount_cents, transaction_id)
VALUES (?, ?, ?, 'manual', ?, ?, ?)
ON CONFLICT (bill_id, due_date) DO UPDATE SET status = excluded.status, source = excluded.source,
    paid_date = excluded.paid_date, amount_cents = excluded.amount_cents, transaction_id = excluded.transaction_id
"""


def mark_paid(conn, bill_id: int, due_date: str, transaction_id: int | None = None, today: dt.date | None = None) -> None:
    """You say it's paid, either with one of the possible payments or without."""
    today = today or dt.date.today()
    bill, due = _due(conn, bill_id, due_date)
    paid_date = today.isoformat()
    amount = next(b["amount_cents"] for b in bills.list_bills(conn, today) if b["id"] == bill_id)
    if transaction_id is not None:
        payment = next((p for p in _payments(conn, bill_id, bill["account_id"], due) if p["transaction_id"] == transaction_id), None)
        if payment is None:
            raise UserError("that payment isn't on this bill's card, or not near its due date")
        paid_date, amount = payment["date"], payment["amount_cents"]
    conn.execute(_SAVE, (bill_id, due.isoformat(), "paid", paid_date, amount, transaction_id))


def mark_unpaid(conn, bill_id: int, due_date: str) -> None:
    _, due = _due(conn, bill_id, due_date)
    conn.execute(_SAVE, (bill_id, due.isoformat(), "unpaid", None, None, None))


# --- what the Overview shows ----------------------------------------------

def _left(bill: dict) -> int:
    payment = bill["payment"]
    if payment is None:
        return bill["amount_cents"]
    return max(0, bill["amount_cents"] - payment["amount_cents"]) if payment["status"] == "confirm" else 0


def due_view(conn: sqlite3.Connection, all_bills: list[dict], today: dt.date) -> dict:
    """Bills due soon, each with its payment or possible payments, and past-due
    ones: every date that passed since the bill was first tracked, until it's marked paid."""
    rows = {(r["bill_id"], r["due_date"]): dict(r) for r in conn.execute(
        # a match is worth nothing without its transaction (say, the bank was unlinked)
        "SELECT * FROM bill_payments WHERE source = 'manual' OR transaction_id IS NOT NULL")}
    accounts = {r["id"]: r["account_id"] for r in conn.execute("SELECT id, account_id FROM cards")}

    def with_payment(bill: dict) -> dict:
        row = rows.get((bill["id"], bill["due"]))
        paid = row is not None and row["status"] != "unpaid"
        due = dt.date.fromisoformat(bill["due"])
        return bill | {
            "payment": {k: row[k] for k in ("status", "source", "paid_date", "amount_cents", "transaction_id")} if paid else None,
            "possible": [] if paid else [{k: v for k, v in p.items() if k != "sure"}
                                         for p in _payments(conn, bill["id"], accounts.get(bill["card_id"]), due)]}

    soon = [with_payment(b) for b in bills.due_soon(all_bills, today)]
    past = [with_payment(b | {"due": due.isoformat()}) for b in all_bills
            for due in cycles(b["due_day"], dt.date.fromisoformat(b["tracked_from"]), today - dt.timedelta(days=1))]
    past = sorted((b | {"left_cents": left} for b in past if (left := _left(b))), key=lambda b: (b["due"], b["name"]))
    # Until you confirm a part payment, the rest of that balance still counts.
    unpaid = [b | {"amount_cents": left} for b in soon if (left := _left(b))]
    by_itself = sum(b["amount_cents"] for b in unpaid if b["autopay"])
    totals = bills.totals(unpaid)
    return {"bills": soon, "days": bills.DUE_SOON_DAYS,
            "past_due": past, "past_due_cents": sum(b["left_cents"] for b in past),
            "autopay_cents": by_itself, "you_pay_cents": totals["total_cents"] - by_itself} | totals
