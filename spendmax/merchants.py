"""Which category does a merchant code as? "Wawa" -> TRANSPORTATION_GAS.

Used only to fill in the category for "Which card should I use?". The answers
live in merchant_rules, in two columns the filing engine (rules.py) ignores:
- reward_category: the Plaid category to rank cards by
- lookup_only: 1 for a rule that exists only for this, and never files anything
A rule that files transactions can carry a reward_category too, because
spending categories are often too broad for cards ("Eating out" says nothing
about restaurant vs. fast food rates).
"""

from __future__ import annotations

import re
import sqlite3

from spendmax.categories import PLAID_PRIMARY_CATEGORIES
from spendmax.db import transaction
from spendmax.errors import UserError
from spendmax.rules import normalize


def clean(name: str) -> str:
    """Like rules.normalize, but McDonald's -> MCDONALDS and Disney+ -> DISNEY PLUS."""
    return normalize(re.sub(r"['’]", "", name or "").replace("+", " plus "))


def _squash(text: str) -> str:
    return text.replace(" ", "")


def _rules(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Active name rules that can apply to a card purchase, best match first."""
    return conn.execute(
        "SELECT * FROM merchant_rules WHERE active = 1 AND match_on = 'name' AND direction != 'in' AND scope != 'cash'"
        " ORDER BY length(pattern) DESC, reward_category IS NULL, id").fetchall()


def same_merchant(conn, name: str) -> list[sqlite3.Row]:
    """Rules whose pattern is exactly this merchant, however it's spaced."""
    wanted = _squash(clean(name))
    return [r for r in _rules(conn) if _squash(r["pattern"]) == wanted]


def _from_spending_category(conn, category_id: int | None) -> str | None:
    """The one detailed Plaid category filed under this spending category, if
    there is exactly one. A broad one (FOOD_AND_DRINK) is no use to a card."""
    codes = {r[0] for r in conn.execute(
        "SELECT plaid_category FROM category_rules WHERE category_id = ?1"
        " UNION SELECT pattern FROM merchant_rules WHERE match_on = 'bank' AND active = 1 AND lookup_only = 0 AND category_id = ?1",
        (category_id,))}
    return codes.pop() if len(codes) == 1 and not codes & set(PLAID_PRIMARY_CATEGORIES) else None


def lookup(conn, name: str) -> dict | None:
    """What the typed merchant codes as, or None to ask. Longest pattern wins."""
    from spendmax.seed_merchants import note_for

    typed = clean(name)
    if not typed:
        return None
    for r in _rules(conn):
        if f" {r['pattern']} " in f" {typed} " or _squash(r["pattern"]) == _squash(typed):
            code = r["reward_category"] or _from_spending_category(conn, r["category_id"])
            return {"pattern": r["pattern"], "reward_category": code, "note": note_for(r["pattern"], code)} if code else None
    return None


def suggestions(conn) -> list[str]:
    """Merchants with a saved card category, to autocomplete the lookup."""
    from spendmax.seed_merchants import display_name

    return sorted({display_name(r["pattern"]) for r in _rules(conn) if r["reward_category"]}, key=str.lower)


def check_category(code: str) -> str:
    code = (code or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_]{1,80}", code) or not any(
            code == p or code.startswith(p + "_") for p in PLAID_PRIMARY_CATEGORIES):
        raise UserError("pick a category from the list first")
    return code


def save(conn, name: str, code: str) -> None:
    """Remember what a merchant codes as. Rules that already file it keep filing
    it the same way; otherwise this adds a lookup-only rule. Never re-files."""
    code, pattern = check_category(code), clean(name)
    if not 2 <= len(pattern) <= 80:
        raise UserError("the merchant must be 2–80 letters or digits")
    with transaction(conn):
        put(conn, pattern, code)


def put(conn, pattern: str, code: str) -> None:
    """save() without the checks; the caller owns the transaction."""
    if existing := same_merchant(conn, pattern):
        conn.executemany("UPDATE merchant_rules SET reward_category = ? WHERE id = ?", [(code, r["id"]) for r in existing])
    else:
        # action 'review' because it files nothing; lookup_only keeps it out of the engine.
        conn.execute("INSERT INTO merchant_rules (match_on, pattern, direction, scope, action, active, reward_category, lookup_only)"
                     " VALUES ('name', ?, 'any', 'any', 'review', 1, ?, 1)", (pattern, code))
