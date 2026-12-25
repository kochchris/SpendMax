"""Merchant rules: decide each transaction's category, preview it, apply it.

Order of precedence for a transaction:
1. a category you picked by hand (never touched)
2. merchant rules: matched on the name first, then on the bank's category;
   the longest pattern wins, then the more specific direction/account
3. refunds follow the original purchase (unless a money-in rule matched)
4. card payments and transfers, confirmed by finding their other half in
   another linked account; anything unconfirmed is left for review
5. the plain bank-category rules in categories.py
Transactions inside investment and loan accounts aren't everyday cash or card
spending, so they're set aside as transfers. Moving cash into one of those
accounts is left for review: that money has left your everyday cash.

Money transferred in (Venmo, Apple Cash, another bank) is never filed as income
on the bank's word alone: that takes your own pick or a merchant name rule.

"Review" means uncategorized: SpendMax asks instead of guessing.

Rules marked lookup_only are for the card lookup (merchants.py) and never
decide anything here.

New rules are drafts. Nothing here affects your data until apply(), and
preview() runs exactly the same code inside a transaction it rolls back.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import sqlite3
from collections import Counter, defaultdict

from spendmax import spending
from spendmax.categories import KINDS, create_category
from spendmax.db import get_setting, set_setting, transaction
from spendmax.errors import NotFound, UserError

ENABLED = "merchant_rules_enabled"
MATCH_ON = ("name", "bank")
DIRECTIONS = ("any", "in", "out")
SCOPES = ("any", "cash", "card")
SCOPE_TYPES = {"cash": "depository", "card": "credit"}  # Plaid account types
ACTIONS = ("category", "review", "payment")

CARD_PAYMENT = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
TRANSFERS = ("TRANSFER_IN", "TRANSFER_OUT")
NOT_REFUNDS = ("INCOME", "LOAN_PAYMENTS", *TRANSFERS)
# Everyday purchases: these need a merchant we recognize.
PURCHASES = ("ENTERTAINMENT", "FOOD_AND_DRINK", "GENERAL_MERCHANDISE", "GENERAL_SERVICES", "HOME_IMPROVEMENT",
             "MEDICAL", "PERSONAL_CARE", "TRANSPORTATION", "TRAVEL")
PAIR_DAYS = 5
REFUND_DAYS = 120


def normalize(text: str | None) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", (text or "").upper()).strip()


# --- rule storage --------------------------------------------------------

def is_enabled(conn) -> bool:
    return get_setting(conn, ENABLED) == "1"


def list_rules(conn) -> list[dict]:
    return [dict(r) | {"active": bool(r["active"]), "lookup_only": bool(r["lookup_only"])} for r in conn.execute(
        "SELECT r.*, c.name AS category_name FROM merchant_rules r LEFT JOIN categories c ON c.id = r.category_id"
        " ORDER BY r.active, r.match_on DESC, r.pattern, r.direction, r.scope")]


def _one_of(value: str, allowed: tuple[str, ...], label: str) -> str:
    if value not in allowed:
        raise UserError(f"{label} must be one of {', '.join(allowed)}")
    return value


def add_draft(conn, pattern: str, *, match_on: str = "name", direction: str = "any", scope: str = "any",
              action: str = "category", category_id: int | None = None) -> int:
    """Save a draft rule, replacing a draft with the same match."""
    _one_of(match_on, MATCH_ON, "match")
    _one_of(direction, DIRECTIONS, "direction")
    _one_of(scope, SCOPES, "account")
    _one_of(action, ACTIONS, "action")
    clean = normalize(pattern)
    if match_on == "bank":
        clean = clean.replace(" ", "_")
    if not 2 <= len(clean) <= 80:
        raise UserError("the text to match must be 2–80 letters or digits")
    if (action == "category") != (category_id is not None):
        raise UserError("choose a category, or send matches to review")
    if category_id is not None and not conn.execute("SELECT 1 FROM categories WHERE id = ?", (category_id,)).fetchone():
        raise NotFound(f"category {category_id}")
    return conn.execute(
        "INSERT INTO merchant_rules (match_on, pattern, direction, scope, action, category_id) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (match_on, pattern, direction, scope, active) DO UPDATE SET"
        "   action = excluded.action, category_id = excluded.category_id RETURNING id",
        (match_on, clean, direction, scope, action, category_id)).fetchone()[0]


def delete_rule(conn, rule_id: int) -> None:
    with transaction(conn):
        row = conn.execute("DELETE FROM merchant_rules WHERE id = ? RETURNING active, lookup_only", (rule_id,)).fetchall()
        if not row:
            raise NotFound(f"rule {rule_id}")
        if row[0]["active"] and not row[0]["lookup_only"] and is_enabled(conn):
            categorize(conn)


# --- importing a rules file ----------------------------------------------

COLUMNS = ("match", "pattern", "direction", "account", "action", "category", "kind", "group", "replaces")


def import_csv(conn, text: str) -> dict:
    """Create missing categories and draft rules from CSV; all rows or none.

    A row with a category but no pattern only creates the category. `replaces`
    renames an existing category, which keeps its history.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames or not {"pattern", "category"} <= set(reader.fieldnames):
        raise UserError("the file needs a header row with at least: pattern, category")
    if unknown := set(reader.fieldnames) - set(COLUMNS):
        raise UserError(f"unknown column: {', '.join(sorted(map(str, unknown)))}")
    created, renamed, rules, errors = [], [], 0, []
    with transaction(conn):
        for row in reader:
            cell = {k: (row.get(k) or "").strip() for k in COLUMNS}
            if not any(cell.values()):
                continue
            try:
                category_id = None
                if cell["category"]:
                    category_id = _category_for(conn, cell, created, renamed)
                if cell["pattern"]:
                    action = cell["action"].lower() or "category"
                    add_draft(conn, cell["pattern"], match_on=cell["match"].lower() or "name",
                              direction=cell["direction"].lower() or "any", scope=cell["account"].lower() or "any",
                              action=action, category_id=category_id)
                    rules += 1
            except (UserError, NotFound) as err:
                errors.append(f"line {reader.line_num}: {err}")
        if errors:
            raise UserError("Nothing imported. " + "; ".join(errors[:5]) + ("; …" if len(errors) > 5 else ""))
    return {"rules": rules, "created": created, "renamed": renamed}


def _category_for(conn, cell: dict, created: list, renamed: list) -> int:
    def find(name):
        return conn.execute("SELECT id FROM categories WHERE name = ? COLLATE NOCASE", (name,)).fetchone()

    if row := find(cell["category"]):
        return row[0]
    if cell["replaces"] and (row := find(cell["replaces"])):
        conn.execute("UPDATE categories SET name = ? WHERE id = ?", (cell["category"][:60], row[0]))
        renamed.append(f"{cell['replaces']} → {cell['category']}")
        return row[0]
    kind = _one_of(cell["kind"].lower() or "expense", KINDS, "kind")
    created.append(cell["category"])
    return create_category(conn, cell["category"], cell["group"] or None, kind)


# --- the decision engine -------------------------------------------------

def _matches(rule, t, words: str) -> bool:
    if rule["direction"] == "in" and t["amount_cents"] >= 0 or rule["direction"] == "out" and t["amount_cents"] <= 0:
        return False
    if rule["scope"] != "any" and SCOPE_TYPES[rule["scope"]] != t["type"]:
        return False
    if rule["match_on"] == "bank":
        return (t["plaid_category"] or "").startswith(rule["pattern"])
    # Must start a word; very short patterns must be a whole word.
    end = " " if len(rule["pattern"]) <= 3 else ""
    return f" {rule['pattern']}{end}" in f" {words} "


def _rank(rule) -> tuple:
    return (rule["match_on"] == "name", len(rule["pattern"]),
            (rule["direction"] != "any") + (rule["scope"] != "any"), -rule["id"])


def _days(a: str, b: str) -> int:
    return (dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days


class _Engine:
    def __init__(self, conn):
        self.categories = {r["id"]: r for r in conn.execute("SELECT * FROM categories")}
        self.buckets = {r["card_account_id"]: r["id"] for r in self.categories.values() if r["card_account_id"]}
        self.rules = sorted(conn.execute("SELECT * FROM merchant_rules WHERE active = 1 AND lookup_only = 0"), key=_rank, reverse=True)
        self.bank_rules = sorted(conn.execute("SELECT * FROM category_rules"),
                                 key=lambda r: len(r["plaid_category"]), reverse=True)
        self.txns = conn.execute(
            "SELECT t.*, a.type FROM transactions t JOIN accounts a ON a.id = t.account_id ORDER BY t.date, t.id").fetchall()
        self.result: dict[int, tuple[int | None, str]] = {}
        self.pool: list = []               # transfer-like, waiting for their other half
        self.card_payments: list = []      # the card's side of a payment
        self.purchases = defaultdict(list)  # merchant -> earlier purchases, for refunds

    def run(self) -> dict[int, tuple[int | None, str]]:
        for t in self.txns:
            if t["category_manual"]:
                category_id = t["category_id"]
                if t["type"] == "credit" and category_id and self.categories[category_id]["is_payment"]:
                    self.card_payments.append(t)
            else:
                outcome = self.decide(t)
                if outcome is None:
                    continue
                category_id, reason = outcome
                if category_id is not None and self.categories[category_id]["archived"]:
                    category_id, reason = None, "its category is archived"
                self.result[t["id"]] = (category_id, reason)
            c = self.categories.get(category_id)
            if c and t["amount_cents"] > 0 and not (c["is_income"] or c["excluded"]):
                self.purchases[self.merchant(t)].append((t, category_id))
        self.pair()
        return self.result

    @staticmethod
    def merchant(t) -> str:
        return normalize(t["merchant_name"] or t["name"])

    def decide(self, t):
        """(category or None for review, reason); None = wait for pairing."""
        if t["type"] not in SCOPE_TYPES.values():
            return self.transfer_category(), "inside an investment or loan account"
        bank = t["plaid_category"] or ""
        is_card = t["type"] == "credit"
        words = normalize(f"{t['name']} {t['merchant_name'] or ''}")
        rule = next((r for r in self.rules if _matches(r, t, words)), None)

        plain = rule is None or (rule["action"] == "category" and rule["direction"] != "in"
                                 and not self.categories[rule["category_id"]]["excluded"])
        if t["amount_cents"] < 0 and plain and not bank.startswith(NOT_REFUNDS):
            if (original := self.refund_of(t)) is not None:
                return original, "refund of an earlier purchase"

        by_name = rule is not None and rule["match_on"] == "name"
        if t["merchant_name"] is None and bank.startswith(PURCHASES) and not by_name:
            return None, "unrecognized merchant"
        if rule is not None:
            label = f"rule: {rule['pattern']}"
            if rule["action"] == "review":
                return None, label
            if rule["action"] == "payment":
                return self.payment(t, label)
            target = self.categories[rule["category_id"]]
            if not by_name and target["is_income"] and bank.startswith("TRANSFER_IN"):
                return None, "transfer in: income only if you say so"
            if is_card and target["is_payment"]:
                return self.payment(t, label)
            return rule["category_id"], label
        if bank.startswith(CARD_PAYMENT):
            return self.payment(t, "card payment")
        if bank.startswith(TRANSFERS):
            self.pool.append(t)
            return None
        category_id = self.by_bank_category(bank)
        return category_id, "bank's category" if category_id else "no matching rule"

    def payment(self, t, reason):
        if t["type"] == "credit":
            self.card_payments.append(t)
            return self.buckets.get(t["account_id"]), reason
        self.pool.append(t)
        return None

    def by_bank_category(self, bank: str) -> int | None:
        return next((r["category_id"] for r in self.bank_rules if bank.startswith(r["plaid_category"])), None)

    def refund_of(self, t) -> int | None:
        """The original purchase's category, if there's no doubt which it is."""
        size = -t["amount_cents"]
        earlier = [(p, c) for p, c in self.purchases[self.merchant(t)]
                   if p["account_id"] == t["account_id"] and p["amount_cents"] >= size
                   and _days(t["date"], p["date"]) <= REFUND_DAYS]
        exact = {c for p, c in earlier if p["amount_cents"] == size}
        found = exact or {c for _, c in earlier}
        return found.pop() if len(found) == 1 else None

    def pair(self) -> None:
        """Match each cash outflow to an equal inflow elsewhere, closest dates first."""
        outs = [t for t in self.pool if t["amount_cents"] > 0 and t["type"] != "credit"]
        inflows = defaultdict(list)
        for t in {t["id"]: t for t in self.pool + self.card_payments}.values():
            if t["amount_cents"] < 0:
                inflows[-t["amount_cents"]].append(t)
        options = sorted(((abs(_days(o["date"], i["date"])), o["id"], i["id"], o, i)
                          for o in outs for i in inflows[o["amount_cents"]] if o["account_id"] != i["account_id"]),
                         key=lambda x: x[:3])
        used: set[int] = set()
        for days, out_id, in_id, out, inflow in options:
            if days > PAIR_DAYS or out_id in used or in_id in used:
                continue
            used |= {out_id, in_id}
            if inflow["type"] == "credit":
                target, reason = self.buckets.get(inflow["account_id"]), "card payment, both sides found"
            else:
                target, reason = self.transfer_category(), "transfer between your accounts"
            self.result[out_id] = (target, reason)
            if in_id not in self.result and not inflow["category_manual"]:
                self.result[in_id] = (target, reason)
        for t in self.pool:
            self.result.setdefault(t["id"], (None, "transfer or payment with no matching side in a linked bank account or card"))

    def transfer_category(self) -> int | None:
        named = self.by_bank_category("TRANSFER_OUT")
        plain = [c["id"] for c in self.categories.values() if c["excluded"] and not c["is_payment"] and not c["archived"]]
        return named if named in plain else plain[0] if plain else None


def categorize(conn: sqlite3.Connection) -> dict[int, str]:
    """Recompute every category you didn't pick by hand; returns the reasons.
    The caller owns the transaction."""
    result = _Engine(conn).run()
    conn.executemany("UPDATE transactions SET category_id = ? WHERE id = ? AND category_manual = 0 AND category_id IS NOT ?",
                     [(c, tid, c) for tid, (c, _) in result.items()])
    return {tid: reason for tid, (_, reason) in result.items()}


# --- preview and apply ---------------------------------------------------

def _activate_and_run(conn) -> dict[int, str]:
    # A draft replaces the active rule with the same match, but keeps what the card lookup knows.
    conn.execute("UPDATE merchant_rules SET reward_category = (SELECT a.reward_category FROM merchant_rules a WHERE a.active = 1"
                 " AND a.match_on = merchant_rules.match_on AND a.pattern = merchant_rules.pattern"
                 " AND a.direction = merchant_rules.direction AND a.scope = merchant_rules.scope)"
                 " WHERE active = 0 AND reward_category IS NULL")
    conn.execute("DELETE FROM merchant_rules WHERE active = 1 AND EXISTS (SELECT 1 FROM merchant_rules d WHERE d.active = 0"
                 " AND d.match_on = merchant_rules.match_on AND d.pattern = merchant_rules.pattern"
                 " AND d.direction = merchant_rules.direction AND d.scope = merchant_rules.scope)")
    conn.execute("UPDATE merchant_rules SET active = 1 WHERE active = 0")
    set_setting(conn, ENABLED, "1")
    return categorize(conn)


def apply(conn) -> dict:
    with transaction(conn):
        before = _filed(conn)
        _activate_and_run(conn)
        after = _filed(conn)
        return {"changed": sum(before[k] != after[k] for k in after)}


def _filed(conn) -> dict[int, int | None]:
    return {r[0]: r[1] for r in conn.execute("SELECT id, category_id FROM transactions")}


def preview(conn, month: str) -> dict:
    """What apply() would do, computed for real and then rolled back."""
    spending.validate_month(month)
    conn.execute("BEGIN")
    try:
        before, [before_flow] = _filed(conn), spending.cash_flow(conn, month, 1)
        reasons = _activate_and_run(conn)
        after, [after_flow] = _filed(conn), spending.cash_flow(conn, month, 1)
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM categories")}
        rows = spending.list_transactions(conn, month)
    finally:
        conn.execute("ROLLBACK")

    def line(t):
        return {k: t[k] for k in ("id", "date", "name", "merchant_name", "amount_cents", "account_name")} | {
            "from": names.get(before[t["id"]]), "to": names.get(after[t["id"]]), "reason": reasons.get(t["id"], "")}

    changes = [line(t) for t in rows if before[t["id"]] != after[t["id"]]]
    totals = Counter(c["to"] for c in changes)
    return {
        "month": month,
        "changes": changes,
        "by_category": [{"name": n, "count": c} for n, c in sorted(totals.items(), key=lambda x: (-x[1], x[0] or ""))],
        "review": [line(t) for t in rows if after[t["id"]] is None],
        "other_months": sum(before[k] != after[k] for k in after) - len(changes),
        "kept_manual": sum(t["category_manual"] for t in rows),
        "income": {"before": before_flow["income"], "after": after_flow["income"]},
    }
