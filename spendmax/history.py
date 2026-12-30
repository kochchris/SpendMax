"""Balance history: one snapshot per account and per card per day.

Written after each successful balance refresh, and when you type a balance for
a card that isn't linked. A second reading on the same day replaces the first.
History starts the day schema v11 was applied: nothing earlier was kept.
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


def report(conn: sqlite3.Connection, days: int, today: dt.date | None = None) -> dict:
    """Card balances over the last `days` days, per card and in total.

    `cards` holds only real readings. `total` has a point for each day with a
    reading, and uses the last known balance of any card that has none that day:
    a bank that failed to refresh must not look like a payoff. A card you've
    overpaid counts as zero, since its credit doesn't reduce what others are owed.
    """
    today = today or dt.date.today()
    start = (today - dt.timedelta(days=days - 1)).isoformat()
    cards = {r["id"]: {"card_id": r["id"], "name": r["name"], "points": []}
             for r in conn.execute("SELECT id, name FROM cards ORDER BY name")}
    by_date = defaultdict(list)
    for r in conn.execute("SELECT date, card_id, balance_cents, credit_limit_cents FROM balance_snapshots"
                          " WHERE kind = 'card' AND date <= ? ORDER BY date, card_id", (today.isoformat(),)):
        by_date[r["date"]].append(r)

    total, latest = [], {}
    for date, rows in by_date.items():
        latest |= {r["card_id"]: r["balance_cents"] for r in rows}
        if date < start:
            continue
        for r in rows:
            cards[r["card_id"]]["points"].append(
                {"date": date, "balance_cents": r["balance_cents"], "credit_limit_cents": r["credit_limit_cents"]})
        total.append({"date": date, "balance_cents": sum(max(b, 0) for b in latest.values()), "cards": len(latest)})
    return {
        "starts": min(by_date, default=None),
        "days": days,
        "cards": [c for c in cards.values() if c["points"]],
        "total": total,
        "not_counted": [c["name"] for card_id, c in cards.items() if card_id not in latest],
    }
