"""Balance history: one snapshot per account (loans included) and per card per day.

Written after each successful balance refresh, and when you type a balance for
a card that isn't linked. A second reading on the same day replaces the first.
History starts the day schema v11 was applied: nothing earlier was kept. Loan
balances weren't stored before then, so a loan starts with the first sync after it.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections import defaultdict

_RECORD_ACCOUNT = """
INSERT INTO balance_snapshots (date, kind, account_id, balance_cents)
SELECT ?, 'account', id, balance_cents FROM accounts WHERE id = ? AND balance_cents IS NOT NULL
ON CONFLICT (date, account_id) DO UPDATE SET balance_cents = excluded.balance_cents
"""
_RECORD_CARD = """
INSERT INTO balance_snapshots (date, kind, card_id, balance_cents, credit_limit_cents)
SELECT ?, 'card', id, balance_cents, credit_limit_cents FROM cards WHERE id = ? AND balance_cents IS NOT NULL
ON CONFLICT (date, card_id) DO UPDATE SET
    balance_cents = excluded.balance_cents, credit_limit_cents = excluded.credit_limit_cents
"""


def record_account(conn: sqlite3.Connection, account_id: int, date: str) -> None:
    """Save the account's current balance as that day's snapshot."""
    conn.execute(_RECORD_ACCOUNT, (date, account_id))


def record_card(conn: sqlite3.Connection, card_id: int, date: str) -> None:
    """Save the card's current balance and limit as that day's snapshot."""
    conn.execute(_RECORD_CARD, (date, card_id))


def trend(total: list[dict]) -> dict | None:
    """How total debt moved, for the Overview's trend line. It starts at the first day
    that counts the same cards and loans as today: a loan whose first reading came in
    halfway would otherwise look like new debt. None without a reading."""
    if not total:
        return None
    counted = (total[-1]["cards"], total[-1]["loans"])
    points = [{"date": p["date"], "balance_cents": p["balance_cents"]} for p in total if (p["cards"], p["loans"]) == counted]
    return {"points": points, "since": points[0]["date"], "balance_cents": points[-1]["balance_cents"],
            "change_cents": points[-1]["balance_cents"] - points[0]["balance_cents"]}


def report(conn: sqlite3.Connection, days: int, today: dt.date | None = None) -> dict:
    """What you owe over the last `days` days: each card, each loan and the total.

    `cards` and `loans` hold only real readings. `total` has a point for each day
    with a reading, and uses the last known balance of anything that has none that
    day: a bank that failed to refresh must not look like a payoff. A card you've
    overpaid counts as zero, since its credit doesn't reduce what others are owed.
    In `total`, a side with no reading yet is None, and balance_cents adds the two.
    Bank accounts are in the table too, but they aren't debt and never show here.
    """
    today = today or dt.date.today()
    start = (today - dt.timedelta(days=days - 1)).isoformat()
    # One entry per card or loan, so nothing can be added in twice.
    debts = {("card", r["id"]): {"card_id": r["id"], "name": r["name"], "points": []}
             for r in conn.execute("SELECT id, name FROM cards ORDER BY name")}
    debts |= {("loan", r["id"]): {"account_id": r["id"], "name": r["name"], "points": []}
              for r in conn.execute("SELECT id, name FROM accounts WHERE type = 'loan' ORDER BY name, id")}
    by_date = defaultdict(list)
    for r in conn.execute(
            "SELECT s.date, CASE s.kind WHEN 'card' THEN 'card' ELSE 'loan' END AS side,"
            " COALESCE(s.card_id, s.account_id) AS id, s.balance_cents, s.credit_limit_cents"
            " FROM balance_snapshots s LEFT JOIN accounts a ON a.id = s.account_id"
            " WHERE (s.kind = 'card' OR a.type = 'loan') AND s.date <= ? ORDER BY s.date, s.id", (today.isoformat(),)):
        by_date[r["date"]].append(r)

    total, latest = [], {}
    for date, rows in by_date.items():
        latest |= {(r["side"], r["id"]): max(r["balance_cents"], 0) for r in rows}
        if date < start:
            continue
        for r in rows:
            point = {"date": date, "balance_cents": r["balance_cents"]}
            if r["side"] == "card":
                point["credit_limit_cents"] = r["credit_limit_cents"]
            debts[r["side"], r["id"]]["points"].append(point)
        sides = {side: [cents for (s, _), cents in latest.items() if s == side] for side in ("card", "loan")}
        total.append({"date": date, "balance_cents": sum(latest.values()),
                      "cards_cents": sum(sides["card"]) if sides["card"] else None,
                      "loans_cents": sum(sides["loan"]) if sides["loan"] else None,
                      "cards": len(sides["card"]), "loans": len(sides["loan"])})

    def with_points(side):
        return [d for (s, _), d in debts.items() if s == side and d["points"]]

    def missing(side):
        return [d["name"] for key, d in debts.items() if key[0] == side and key not in latest]

    return {
        "starts": min(by_date, default=None),
        "days": days,
        "cards": with_points("card"),
        "loans": with_points("loan"),
        "total": total,
        "trend": trend(total),
        "not_counted": {"cards": missing("card"), "loans": missing("loan")},
    }
