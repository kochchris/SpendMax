"""Budget categories, Plaid-category rules, and transaction categorization.

A category's kind is one of:
- expense:  budgeted; money is assigned to it
- income:   inflows here fund "ready to assign"
- excluded: ignored by the budget (transfers, credit-card payments)

Transactions get a category either from a rule (category_manual = 0,
recomputed whenever rules or data change) or from you (category_manual = 1,
never touched by rules or sync).
"""

from __future__ import annotations

import sqlite3

from spendmax.db import transaction
from spendmax.errors import NotFound, UserError

KINDS = ("expense", "income", "excluded")

_KIND_SQL = "CASE WHEN is_income = 1 THEN 'income' WHEN excluded = 1 THEN 'excluded' ELSE 'expense' END"


def _flags(kind: str) -> tuple[int, int]:
    if kind not in KINDS:
        raise UserError(f"kind must be one of {', '.join(KINDS)}")
    return int(kind == "income"), int(kind == "excluded")


def _clean_name(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise UserError("category name must be 1–60 characters")
    return name


def list_categories(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        f"SELECT id, name, group_name, {_KIND_SQL} AS kind, archived FROM categories"
        " ORDER BY archived, COALESCE(group_name, '~'), name"
    ).fetchall()
    return [dict(r) | {"archived": bool(r["archived"])} for r in rows]


def create_category(conn, name: str, group_name: str | None = None, kind: str = "expense") -> int:
    is_income, excluded = _flags(kind)
    try:
        return conn.execute(
            "INSERT INTO categories (name, group_name, is_income, excluded) VALUES (?, ?, ?, ?)",
            (_clean_name(name), (group_name or "").strip() or None, is_income, excluded),
        ).lastrowid
    except sqlite3.IntegrityError:
        raise UserError(f"a category named {name.strip()!r} already exists") from None


def update_category(conn, category_id: int, *, name=None, group_name=None, kind=None, archived=None) -> None:
    sets, args = [], []
    if name is not None:
        sets.append("name = ?"); args.append(_clean_name(name))
    if group_name is not None:
        sets.append("group_name = ?"); args.append(group_name.strip() or None)
    if kind is not None:
        is_income, excluded = _flags(kind)
        sets += ["is_income = ?", "excluded = ?"]; args += [is_income, excluded]
    if archived is not None:
        sets.append("archived = ?"); args.append(int(bool(archived)))
    if not sets:
        return
    with transaction(conn):
        try:
            cur = conn.execute(f"UPDATE categories SET {', '.join(sets)} WHERE id = ?", (*args, category_id))
        except sqlite3.IntegrityError:
            raise UserError(f"a category named {name.strip()!r} already exists") from None
        if cur.rowcount == 0:
            raise NotFound(f"category {category_id}")
        if archived is not None:
            apply_rules(conn)


def _require_category(conn, category_id: int) -> None:
    if not conn.execute("SELECT 1 FROM categories WHERE id = ?", (category_id,)).fetchone():
        raise NotFound(f"category {category_id}")


# --- rules ---------------------------------------------------------------

def list_rules(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT r.plaid_category, r.category_id, c.name AS category_name"
        " FROM category_rules r JOIN categories c ON c.id = r.category_id ORDER BY r.plaid_category"
    ).fetchall()
    return [dict(r) for r in rows]


def set_rule(conn, plaid_category: str, category_id: int) -> None:
    key = (plaid_category or "").strip().upper()
    if not key or not key.replace("_", "").isalnum():
        raise UserError("Plaid category must look like FOOD_AND_DRINK or FOOD_AND_DRINK_COFFEE")
    _require_category(conn, category_id)
    with transaction(conn):
        conn.execute(
            "INSERT INTO category_rules (plaid_category, category_id) VALUES (?, ?)"
            " ON CONFLICT(plaid_category) DO UPDATE SET category_id = excluded.category_id",
            (key, category_id),
        )
        apply_rules(conn)


def delete_rule(conn, plaid_category: str) -> None:
    with transaction(conn):
        conn.execute("DELETE FROM category_rules WHERE plaid_category = ?", (plaid_category,))
        apply_rules(conn)


def apply_rules(conn) -> None:
    """Recompute every rule-assigned category (longest matching prefix wins).

    If the winning rule points at an archived category, the transaction is left
    uncategorized so it shows up in the budget's notice instead of vanishing.
    """
    conn.execute(
        """
        UPDATE transactions SET category_id = (
            SELECT CASE WHEN c.archived = 0 THEN r.category_id END
            FROM category_rules r JOIN categories c ON c.id = r.category_id
            WHERE transactions.plaid_category IS NOT NULL
              AND substr(transactions.plaid_category, 1, length(r.plaid_category)) = r.plaid_category
            ORDER BY length(r.plaid_category) DESC
            LIMIT 1)
        WHERE category_manual = 0
        """
    )


# Plaid's fixed top-level personal_finance_category values.
PLAID_PRIMARY_CATEGORIES = (
    "BANK_FEES", "ENTERTAINMENT", "FOOD_AND_DRINK", "GENERAL_MERCHANDISE", "GENERAL_SERVICES",
    "GOVERNMENT_AND_NON_PROFIT", "HOME_IMPROVEMENT", "INCOME", "LOAN_PAYMENTS", "MEDICAL",
    "PERSONAL_CARE", "RENT_AND_UTILITIES", "TRANSFER_IN", "TRANSFER_OUT", "TRANSPORTATION", "TRAVEL",
)


def known_plaid_categories(conn) -> list[str]:
    """Plaid's top-level categories plus every detailed one seen in your data."""
    seen = {r[0] for r in conn.execute(
        "SELECT DISTINCT plaid_category FROM transactions WHERE plaid_category IS NOT NULL")}
    return sorted(seen | set(PLAID_PRIMARY_CATEGORIES))


# --- categorizing transactions ------------------------------------------

def set_transaction_category(conn, transaction_id: int, category_id: int | None) -> None:
    """Pin a category by hand, or pass None to hand it back to the rules."""
    if category_id is not None:
        _require_category(conn, category_id)
    with transaction(conn):
        cur = conn.execute(
            "UPDATE transactions SET category_id = ?, category_manual = ? WHERE id = ?",
            (category_id, int(category_id is not None), transaction_id),
        )
        if cur.rowcount == 0:
            raise NotFound(f"transaction {transaction_id}")
        if category_id is None:
            apply_rules(conn)


# --- defaults ------------------------------------------------------------

DEFAULT_CATEGORIES = [
    # (name, group, kind)
    ("Income", None, "income"),
    ("Transfers", None, "excluded"),
    ("Rent & Utilities", "Bills", "expense"),
    ("Loan Payments", "Bills", "expense"),
    ("Groceries", "Everyday", "expense"),
    ("Dining Out", "Everyday", "expense"),
    ("Transportation", "Everyday", "expense"),
    ("Shopping", "Everyday", "expense"),
    ("Personal Care", "Everyday", "expense"),
    ("Medical", "Everyday", "expense"),
    ("Services", "Everyday", "expense"),
    ("Home", "Everyday", "expense"),
    ("Entertainment", "Fun", "expense"),
    ("Travel", "Fun", "expense"),
    ("Fees", "Other", "expense"),
    ("Taxes & Giving", "Other", "expense"),
]

# Plaid personal_finance_category prefixes -> default category names.
DEFAULT_RULES = {
    "INCOME": "Income",
    "TRANSFER_IN": "Transfers",
    "TRANSFER_OUT": "Transfers",
    "LOAN_PAYMENTS": "Loan Payments",
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "Transfers",
    "RENT_AND_UTILITIES": "Rent & Utilities",
    "FOOD_AND_DRINK": "Dining Out",
    "FOOD_AND_DRINK_GROCERIES": "Groceries",
    "TRANSPORTATION": "Transportation",
    "GENERAL_MERCHANDISE": "Shopping",
    "PERSONAL_CARE": "Personal Care",
    "MEDICAL": "Medical",
    "GENERAL_SERVICES": "Services",
    "HOME_IMPROVEMENT": "Home",
    "ENTERTAINMENT": "Entertainment",
    "TRAVEL": "Travel",
    "BANK_FEES": "Fees",
    "GOVERNMENT_AND_NON_PROFIT": "Taxes & Giving",
}


def seed_defaults(conn) -> None:
    """Create a starter set of categories and rules on an empty budget."""
    if conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]:
        raise UserError("categories already exist; defaults are only for an empty budget")
    with transaction(conn):
        ids = {name: create_category(conn, name, group, kind) for name, group, kind in DEFAULT_CATEGORIES}
        conn.executemany(
            "INSERT INTO category_rules (plaid_category, category_id) VALUES (?, ?)",
            [(prefix, ids[name]) for prefix, name in DEFAULT_RULES.items()],
        )
        apply_rules(conn)
