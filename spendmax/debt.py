"""What you owe, what it costs, and how far each card is from the lines that matter.

Everything the Debt page shows, worked out from saved data: no Plaid calls, and
reading it changes nothing. A missing balance, limit or APR stays unknown. It is
never guessed, and whatever is missing from a total is named.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3

from spendmax import cash
from spendmax.db import get_setting, set_setting, transaction
from spendmax.errors import NotFound, UserError

THRESHOLDS = (89, 50, 30)  # utilization lines, in percent
STALE_AFTER_DAYS = 14
DEFAULT_DECISION_DATE = "2027-02-01"
DEFAULT_QUEUE = "buffer\nhighest APR"
UNDER = re.compile(r"under\s+(\d{1,2})\s*%\s*:\s*(.+)", re.IGNORECASE)


# --- the math ------------------------------------------------------------

def utilization_x10(balance: int | None, limit: int | None) -> int | None:
    """Tenths of a percent, rounded down, so 88.9% always means under 89%.
    None without a balance or a limit above zero."""
    if balance is None or not limit:
        return None
    return max(balance, 0) * 1000 // limit


def to_get_under(balance: int | None, limit: int | None, percent: int) -> int | None:
    """Cents to pay to be under (not at) `percent` of the limit. 0 if already there."""
    if balance is None or not limit:
        return None
    return max(0, balance - (limit * percent - 1) // 100)


def monthly_interest(balance: int | None, apr_x100: int | None) -> int | None:
    """Balance x APR / 12, to the nearest cent. None if either is unknown."""
    if balance is None or (balance > 0 and apr_x100 is None):
        return None
    return (max(balance, 0) * (apr_x100 or 0) + 60_000) // 120_000


# --- cards and loans -----------------------------------------------------

def _debt(row, today: dt.date) -> dict:
    """One card or loan. During a 0% promo the rate is 0, whatever the APR after it."""
    balance, limit, promo_end = row["balance_cents"], row["credit_limit_cents"], row["promo_end_date"]
    promo = bool(promo_end) and promo_end >= today.isoformat()
    rate = 0 if promo else row["apr_x100"]
    as_of = row["balance_date"]
    return {
        "id": row["id"], "kind": row["kind"], "name": row["name"], "manual": not row["linked"],
        "balance_cents": balance, "as_of": as_of,
        "stale": as_of is not None and (today - dt.date.fromisoformat(as_of)).days > STALE_AFTER_DAYS,
        "limit_cents": limit, "utilization_x10": utilization_x10(balance, limit),
        "to_get_under": [{"percent": p, "cents": to_get_under(balance, limit, p)} for p in THRESHOLDS],
        "apr_x100": row["apr_x100"], "rate_x100": rate, "promo_end_date": promo_end if promo else None,
        "interest_cents": monthly_interest(balance, rate),
    }


def _load(conn: sqlite3.Connection, today: dt.date) -> list[dict]:
    """Highest current rate first, then unknown rates, then unknown balances."""
    rows = conn.execute(
        "SELECT 'card' AS kind, id, name, account_id IS NOT NULL AS linked, balance_cents, balance_date,"
        " credit_limit_cents, apr_x100, promo_end_date FROM cards"
        " UNION ALL SELECT 'loan', id, name, 1, balance_cents, balance_date, NULL, apr_x100, NULL"
        " FROM accounts WHERE type = 'loan'")
    return sorted((_debt(r, today) for r in rows), key=lambda d: (
        d["balance_cents"] is None, d["rate_x100"] is None, -(d["rate_x100"] or 0), -(d["balance_cents"] or 0), d["name"]))


def _total(debts: list[dict]) -> dict:
    """What's owed, counting each card and loan once. Overpaid cards count as zero."""
    known = [d for d in debts if d["balance_cents"] is not None]
    side = lambda kind: sum(max(d["balance_cents"], 0) for d in known if d["kind"] == kind)
    return {"cents": side("card") + side("loan") if known else None, "cards_cents": side("card"), "loans_cents": side("loan"),
            "missing": [d["name"] for d in debts if d["balance_cents"] is None]}


def _overall_utilization(debts: list[dict]) -> dict:
    """All card balances against all card limits. A card at $0 still adds its limit,
    as it does for lenders. A card missing either number is left out and named."""
    cards = [d for d in debts if d["kind"] == "card"]
    known = [d for d in cards if d["utilization_x10"] is not None]
    owed, limit = sum(max(d["balance_cents"], 0) for d in known), sum(d["limit_cents"] for d in known)
    return {"x10": utilization_x10(owed, limit), "owed_cents": owed, "limit_cents": limit,
            "missing": [d["name"] for d in cards if d["utilization_x10"] is None]}


def _promos(debts: list[dict], today: dt.date) -> list[dict]:
    """0% offers still running on cards that owe something (or might), soonest first."""
    return sorted(({"card_id": d["id"], "name": d["name"], "date": d["promo_end_date"], "balance_cents": d["balance_cents"],
                    "apr_after_x100": d["apr_x100"], "days_left": (dt.date.fromisoformat(d["promo_end_date"]) - today).days}
                   for d in debts if d["promo_end_date"] and (d["balance_cents"] is None or d["balance_cents"] > 0)),
                  key=lambda p: (p["date"], p["name"]))


# --- a loan's APR: no bank reports it, so you type it ---------------------

def loans(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, name, apr_x100 FROM accounts WHERE type = 'loan' ORDER BY name, id")]


def set_loan_apr(conn: sqlite3.Connection, account_id: int, apr_x100: int | None) -> None:
    """None clears it back to unknown."""
    if apr_x100 is not None and not 0 <= apr_x100 <= 10000:
        raise UserError("APR must be between 0 and 100%")
    if not conn.execute("UPDATE accounts SET apr_x100 = ? WHERE id = ? AND type = 'loan'", (apr_x100, account_id)).rowcount:
        raise NotFound(f"loan {account_id}")


# --- the plan: a decision date and a payoff order --------------------------

def plan(conn: sqlite3.Connection) -> dict:
    return {"decision_date": get_setting(conn, "refinance_decision_date") or DEFAULT_DECISION_DATE,
            "payoff_queue": get_setting(conn, "payoff_queue") or DEFAULT_QUEUE}


def _steps(text: str) -> list[dict]:
    """One step per line: "buffer", "under 89%: Card A, Card B", "highest APR", or a card to pay off."""
    steps = []
    for line in filter(None, (raw.strip() for raw in text.splitlines())):
        if line.lower() in ("buffer", "highest apr"):
            steps.append({"kind": line.lower(), "names": [], "percent": None})
        elif match := UNDER.fullmatch(line):
            steps.append({"kind": "under", "percent": int(match[1]),
                          "names": [n.strip() for n in match[2].split(",") if n.strip()]})
        else:
            steps.append({"kind": "pay off", "names": [line], "percent": None})
    return steps


def save_plan(conn: sqlite3.Connection, decision_date: str, payoff_queue: str) -> None:
    try:
        decision_date = dt.date.fromisoformat(decision_date.strip()).isoformat()
    except ValueError:
        raise UserError("the decision date isn't a date") from None
    steps = _steps(payoff_queue)
    if not steps:
        raise UserError("the payoff order needs at least one step")
    cards = {r[0].casefold() for r in conn.execute("SELECT name FROM cards")}
    if unknown := [n for s in steps for n in s["names"] if n.casefold() not in cards]:
        raise UserError(f"no card named {', '.join(unknown)}")
    if any(s["kind"] == "under" and not (s["percent"] and s["names"]) for s in steps):
        raise UserError('write it like "under 89%: Card A, Card B"')
    with transaction(conn):
        set_setting(conn, "refinance_decision_date", decision_date)
        set_setting(conn, "payoff_queue", payoff_queue.strip())


def _queue(text: str, debts: list[dict], buffer: dict) -> list[dict]:
    """Your steps in your order, with what each still needs. cents None = unknown."""
    cards = {d["name"].casefold(): d for d in debts if d["kind"] == "card"}
    steps = _steps(text)
    paid_first = {n.casefold() for s in steps if s["kind"] == "pay off" for n in s["names"]}
    out = []
    for step in steps:
        parts, note = [], None
        if step["kind"] == "buffer":
            label = "Fill the buffer"
            cents = None if buffer["cents"] is None else max(0, buffer["target_cents"] - buffer["cents"])
            parts = [{"name": "Buffer", "cents": cents}]
        elif step["kind"] == "highest apr":
            label = "Then the highest-APR card"
            owing = [d for d in debts if d["kind"] == "card" and (d["balance_cents"] or 0) > 0 and d["name"].casefold() not in paid_first]
            rated = [d for d in owing if d["rate_x100"]]
            unknown = sum(d["rate_x100"] is None for d in owing)
            if rated:
                top = max(rated, key=lambda d: (d["rate_x100"], d["balance_cents"]))
                parts = [{"name": top["name"], "cents": top["balance_cents"]}]
            if unknown:
                note = f"{unknown} card{'s' if unknown > 1 else ''} with a balance {'have' if unknown > 1 else 'has'} no APR entered, so this could change"
            if not rated and not unknown:
                note = "no card is charging interest"
        else:
            under = step["kind"] == "under"
            label = f"Get under {step['percent']}%" if under else "Pay off"
            for name in step["names"]:
                d = cards.get(name.casefold())
                if d is None:
                    parts.append({"name": f"{name} (no such card)", "cents": None})
                elif under:
                    parts.append({"name": d["name"], "cents": to_get_under(d["balance_cents"], d["limit_cents"], step["percent"])})
                else:
                    parts.append({"name": d["name"], "cents": None if d["balance_cents"] is None else max(0, d["balance_cents"])})
        amounts = [p["cents"] for p in parts]
        out.append({"label": label, "parts": parts, "note": note, "done": bool(amounts) and all(c == 0 for c in amounts),
                    "cents": None if not amounts or None in amounts else sum(amounts)})
    return out


def report(conn: sqlite3.Connection, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    debts, settings, buffer = _load(conn, today), plan(conn), cash.summary(conn, today)["buffer"]
    owing = [d for d in debts if d["balance_cents"] is None or d["balance_cents"] > 0]
    unknown_apr = [d["name"] for d in owing if d["balance_cents"] and d["rate_x100"] is None]
    return {
        "today": today.isoformat(),
        "total": _total(debts),
        "utilization": _overall_utilization(debts),
        "interest": {"cents": sum(d["interest_cents"] or 0 for d in owing), "unknown": unknown_apr},
        "debts": owing,
        "paid_off": sorted(d["name"] for d in debts if d["balance_cents"] is not None and d["balance_cents"] <= 0),
        "promos": _promos(debts, today),
        "buffer": buffer,
        "decision": {"date": settings["decision_date"],
                     "days_left": (dt.date.fromisoformat(settings["decision_date"]) - today).days},
        "queue": _queue(settings["payoff_queue"], debts, buffer),
    }
