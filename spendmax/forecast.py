"""Cash over the next 45 days if every listed bill is paid on its due date.

An estimate, not a promise. It starts from today's cash and leaves out ordinary
spending. Income is $0 unless you enter some, so by default it shows bills only.
Income counts from the day after it arrives, so it never hides a tight day.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections import defaultdict

from spendmax import bills, cash
from spendmax.db import get_setting, set_setting, transaction
from spendmax.errors import UserError

DAYS = 45
PAYCHECK_EVERY = (7, 14)


# --- income you expect ---------------------------------------------------

def income(conn: sqlite3.Connection) -> dict:
    """What you entered: all zero until you do."""
    return {"delivery_weekly_cents": int(get_setting(conn, "forecast_delivery_weekly_cents") or 0),
            "paycheck_cents": int(get_setting(conn, "forecast_paycheck_cents") or 0),
            "paycheck_date": get_setting(conn, "forecast_paycheck_date"),
            "paycheck_every_days": int(get_setting(conn, "forecast_paycheck_every_days") or 14)}


def save_income(conn, delivery_weekly_cents: int, paycheck_cents: int, paycheck_date: str | None, paycheck_every_days: int) -> None:
    if delivery_weekly_cents < 0 or paycheck_cents < 0:
        raise UserError("expected income can't be negative")
    if paycheck_every_days not in PAYCHECK_EVERY:
        raise UserError("a paycheck comes every 7 or 14 days")
    if paycheck_date:
        try:
            paycheck_date = dt.date.fromisoformat(paycheck_date).isoformat()
        except ValueError:
            raise UserError("the next payday isn't a date") from None
    elif paycheck_cents:
        raise UserError("enter the next payday too")
    with transaction(conn):
        set_setting(conn, "forecast_delivery_weekly_cents", str(delivery_weekly_cents))
        set_setting(conn, "forecast_paycheck_cents", str(paycheck_cents))
        set_setting(conn, "forecast_paycheck_date", paycheck_date or None)
        set_setting(conn, "forecast_paycheck_every_days", str(paycheck_every_days))


# --- what lands on which day ----------------------------------------------

def due_dates(due_day: int, start: dt.date, end: dt.date) -> list[dt.date]:
    out, day = [], bills.next_due(due_day, start)
    while day <= end:
        out.append(day)
        day = bills.next_due(due_day, day + dt.timedelta(days=1))
    return out


def bill_events(all_bills: list[dict], today: dt.date, end: dt.date) -> list[dict]:
    """Each bill on every due date, except dates already paid. (Whether a bill is
    paid comes from the bill list, when it knows.)"""
    return [{"date": due.isoformat(), "name": b["name"], "amount_cents": -b["amount_cents"]}
            for b in all_bills for due in due_dates(b["due_day"], today, end)
            if due.isoformat() not in b.get("paid_dues", ())]


def income_events(plan: dict, today: dt.date, end: dt.date) -> list[dict]:
    """Delivery lands on Sundays, from next week on: part of this week's may already
    be in your cash. Paychecks repeat from the payday you entered."""
    out = []
    if plan["delivery_weekly_cents"]:
        day = cash.week_of(today)[1] + dt.timedelta(days=7)
        while day <= end:
            out.append({"date": day.isoformat(), "name": "Delivery income", "amount_cents": plan["delivery_weekly_cents"]})
            day += dt.timedelta(days=7)
    if plan["paycheck_cents"] and plan["paycheck_date"]:
        day, step = dt.date.fromisoformat(plan["paycheck_date"]), dt.timedelta(days=plan["paycheck_every_days"])
        while day <= end:
            if day > today:  # today's may already be in your cash
                out.append({"date": day.isoformat(), "name": "Paycheck", "amount_cents": plan["paycheck_cents"]})
            day += step
    return out


def project(start_cents: int, events: list[dict], today: dt.date, days: int = DAYS) -> list[dict]:
    """The balance on each day: after that day's bills, before that day's income."""
    out_by_day, in_by_day = defaultdict(int), defaultdict(int)
    for e in events:
        (out_by_day if e["amount_cents"] < 0 else in_by_day)[e["date"]] += e["amount_cents"]
    points, balance = [], start_cents
    for n in range(days + 1):
        day = (today + dt.timedelta(days=n)).isoformat()
        balance += out_by_day[day]
        points.append({"date": day, "balance_cents": balance})
        balance += in_by_day[day]
    return points


def report(conn: sqlite3.Connection, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    end = today + dt.timedelta(days=DAYS)
    now, plan = cash.summary(conn, today)["cash"], income(conn)
    all_bills = bills.list_bills(conn, today)
    events = sorted(bill_events(all_bills, today, end) + income_events(plan, today, end),
                    key=lambda e: (e["date"], e["amount_cents"] > 0, e["name"]))
    points = [] if now["cents"] is None else project(now["cents"], events, today)
    return {
        "days": DAYS, "today": today.isoformat(), "end": end.isoformat(),
        "start": now, "points": points,
        "low": min(points, key=lambda p: p["balance_cents"], default=None),  # the first, if it's tied
        "events": events,
        "bills_cents": -sum(e["amount_cents"] for e in events if e["amount_cents"] < 0),
        "income_cents": sum(e["amount_cents"] for e in events if e["amount_cents"] > 0),
        "income": plan, "has_bills": bool(all_bills),
        "knows_paid": all("paid_dues" in b for b in all_bills),
    }
