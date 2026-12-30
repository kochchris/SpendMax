"""Credit-card reward optimizer.

Units: multiplier_x100 (3x = 300), cents_per_point_x100 (1.25¢ = 125).
A purchase of S cents at multiplier M on a card worth V is worth
S * M * V / 1_000_000 cents; we keep that numerator ("value_e6") as an exact
integer and only round when reporting.

Rule choice for a purchase: among the card's rules that are active on the
date and whose match_category is a prefix of the Plaid category (NULL =
everything), spend goes to the highest multiplier first; once a rule's cap
is used up for its period (calendar month/quarter/year) the rest overflows
to the next best. A card with no uncapped catch-all earns 1x on the rest.

Only purchases earn (amount > 0); refunds are ignored. Spending in income
or excluded categories never counts, and neither do Plaid categories
that are never card purchases (NON_PURCHASE_PREFIXES), however you file them.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from spendmax.card_balances import available_credit, interest_status, last_interest_dates, promo_may_exclude_purchases
from spendmax.categories import known_plaid_categories
from spendmax.errors import NotFound, UserError

DEFAULT_MULTIPLIER_X100 = 100
PERIODS = ("month", "quarter", "year")
NON_PURCHASE_PREFIXES = ("INCOME", "TRANSFER_IN", "TRANSFER_OUT", "LOAN_PAYMENTS", "BANK_FEES")


@dataclass(frozen=True)
class Rule:
    id: int
    card_id: int
    match_category: str | None
    multiplier_x100: int
    cap_cents: int | None = None
    cap_period: str | None = None
    start_date: str | None = None
    end_date: str | None = None

    def applies(self, plaid_category: str | None, date: str) -> bool:
        if self.start_date and date < self.start_date:
            return False
        if self.end_date and date > self.end_date:
            return False
        if self.match_category is None:
            return True
        return plaid_category is not None and plaid_category.startswith(self.match_category)


@dataclass(frozen=True)
class Card:
    id: int
    name: str
    cents_per_point_x100: int = 100
    account_id: int | None = None
    annual_fee_cents: int = 0


def period_key(period: str, date: str) -> str:
    year, month = date[:4], int(date[5:7])
    if period == "month":
        return date[:7]
    if period == "quarter":
        return f"{year}-Q{(month - 1) // 3 + 1}"
    return year


@dataclass
class Usage:
    """Spend already counted against capped rules: (rule_id, period) -> cents."""
    spent: dict[tuple[int, str], int] = field(default_factory=lambda: defaultdict(int))


@dataclass(frozen=True)
class Earning:
    value_e6: int           # exact value numerator (cents * 1e6)
    points_e4: int          # points * 1e4 (cents * multiplier_x100)
    best_multiplier_x100: int
    parts: tuple[tuple[int, int], ...] = ()  # (cents spent, multiplier_x100), for showing the math

    @property
    def value_cents(self) -> int:
        return round(self.value_e6 / 1_000_000)


def earn(card: Card, rules: list[Rule], plaid_category: str | None, date: str,
         amount_cents: int, usage: Usage, *, record: bool = True) -> Earning:
    """What `card` earns on one purchase; updates `usage` unless record=False."""
    if amount_cents <= 0:
        return Earning(0, 0, 0)
    candidates = sorted(
        (r for r in rules if r.card_id == card.id and r.applies(plaid_category, date)),
        key=lambda r: r.multiplier_x100, reverse=True,
    )
    remaining, points_e4, best, parts = amount_cents, 0, 0, []
    for r in candidates:
        if remaining == 0:
            break
        if r.cap_cents is None:
            take = remaining
        else:
            key = (r.id, period_key(r.cap_period, date))
            take = min(remaining, max(r.cap_cents - usage.spent[key], 0))
            if record and take:
                usage.spent[key] += take
        if take:
            points_e4 += take * r.multiplier_x100
            parts.append((take, r.multiplier_x100))
            best = max(best, r.multiplier_x100)
            remaining -= take
    if remaining:
        points_e4 += remaining * DEFAULT_MULTIPLIER_X100
        parts.append((remaining, DEFAULT_MULTIPLIER_X100))
        best = max(best, DEFAULT_MULTIPLIER_X100)
    return Earning(points_e4 * card.cents_per_point_x100, points_e4, best, tuple(parts))


# --- purchases from the database -----------------------------------------

@dataclass(frozen=True)
class Purchase:
    id: int
    date: str
    name: str
    amount_cents: int
    plaid_category: str | None
    account_id: int
    account_name: str


def load_cards(conn) -> tuple[list[Card], list[Rule]]:
    cards = [Card(r["id"], r["name"], r["cents_per_point_x100"], r["account_id"], r["annual_fee_cents"])
             for r in conn.execute("SELECT * FROM cards ORDER BY name")]
    rules = [Rule(r["id"], r["card_id"], r["match_category"], r["multiplier_x100"], r["cap_cents"],
                  r["cap_period"], r["start_date"], r["end_date"])
             for r in conn.execute("SELECT * FROM reward_rules ORDER BY card_id, id")]
    return cards, rules


# One "starts with ?" test per prefix; NULL categories never match.
_NON_PURCHASE_SQL = " OR ".join(["COALESCE(instr(t.plaid_category, ?) = 1, 0)"] * len(NON_PURCHASE_PREFIXES))


def load_purchases(conn, start_date: str, end_date: str) -> list[Purchase]:
    rows = conn.execute(
        "SELECT t.id, t.date, COALESCE(t.merchant_name, t.name) AS name, t.amount_cents,"
        "       t.plaid_category, t.account_id, a.name AS account_name"
        " FROM transactions t JOIN accounts a ON a.id = t.account_id"
        " LEFT JOIN categories c ON c.id = t.category_id"
        " WHERE t.amount_cents > 0 AND t.date BETWEEN ? AND ?"
        "   AND COALESCE(c.is_income, 0) = 0 AND COALESCE(c.excluded, 0) = 0"
        f"  AND NOT ({_NON_PURCHASE_SQL})"
        " ORDER BY t.date, t.id",
        (start_date, end_date, *NON_PURCHASE_PREFIXES),
    ).fetchall()
    return [Purchase(**dict(r)) for r in rows]


# --- best card for a purchase --------------------------------------------

def card_usage_to_date(cards, rules, purchases: list[Purchase]) -> Usage:
    """Cap usage from actual purchases on each card's linked account."""
    usage = Usage()
    by_account = {c.account_id: c for c in cards if c.account_id is not None}
    for p in purchases:
        if (card := by_account.get(p.account_id)) is not None:
            earn(card, rules, p.plaid_category, p.date, p.amount_cents, usage)
    return usage


def best_cards(conn, plaid_category: str | None, amount_cents: int = 10000,
               date: str | None = None) -> list[dict]:
    """Every card ranked by what it would earn on this purchase today. Cards you
    shouldn't use for it go below the rest: first those whose 0% offer may not
    cover purchases, then those charging interest (new purchases cost more than
    they earn), then those without enough credit left. `avoid` says which apply."""
    if amount_cents <= 0:
        raise UserError("amount must be positive")
    date = _clean_date(date) if date else dt.date.today().isoformat()
    cards, rules = load_cards(conn)
    usage = card_usage_to_date(cards, rules, load_purchases(conn, f"{date[:4]}-01-01", date))
    details = {r["id"]: r for r in conn.execute("SELECT * FROM cards")}
    interest = last_interest_dates(conn, date)
    ranked = []
    for card in cards:
        accruing, why = interest_status(details[card.id], interest.get(card.account_id), date)
        e = earn(card, rules, plaid_category, date, amount_cents, usage, record=False)
        available = available_credit(details[card.id])
        avoid = [reason for reason, applies in (
            ("credit", available is not None and amount_cents > available),
            ("interest", accruing is True),
            ("promo", promo_may_exclude_purchases(details[card.id], date))) if applies]
        ranked.append({
            "card_id": card.id, "card_name": card.name, "value_cents": e.value_cents,
            "value_e6": e.value_e6, "multiplier_x100": e.best_multiplier_x100,
            # effective return in basis points of the purchase
            "return_bps": round(e.value_e6 / amount_cents / 100),
            "cents_per_point_x100": card.cents_per_point_x100,
            "math": [{"amount_cents": cents, "multiplier_x100": m} for cents, m in e.parts],
            "accruing_interest": accruing, "interest_reason": why,
            "to_confirm": details[card.id]["to_confirm"],
            "available_cents": available, "avoid": avoid,
        })
    order = {"credit": 3, "interest": 2, "promo": 1}
    return sorted(ranked, key=lambda r: (order[r["avoid"][0]] if r["avoid"] else 0, -r["value_e6"]))


# --- monthly report: earned vs. best possible -----------------------------

def _avoided(conn, cards: list[Card], date: str) -> dict[int, str]:
    """Cards the report shouldn't hold up as the better choice: card id -> why."""
    interest = last_interest_dates(conn, date)
    out = {}
    for r in conn.execute("SELECT * FROM cards"):
        accruing, why = interest_status(r, interest.get(r["account_id"]), date)
        if accruing:
            out[r["id"]] = f"charging interest ({why})"
        elif promo_may_exclude_purchases(r, date):
            out[r["id"]] = "0% offer may not cover purchases"
    return out


def _best(cards: list[Card], rules: list[Rule], p: "Purchase", usage: Usage) -> tuple[Card | None, Earning]:
    """The card that would have earned most on this purchase, counting it toward caps."""
    best_card, best = None, Earning(0, 0, 0)
    for c in cards:
        e = earn(c, rules, p.plaid_category, p.date, p.amount_cents, usage, record=False)
        if e.value_e6 > best.value_e6:
            best_card, best = c, e
    if best_card is not None:
        earn(best_card, rules, p.plaid_category, p.date, p.amount_cents, usage)
    return best_card, best


def rewards_report(conn, month: str) -> dict:
    """Earned vs. optimal for one month. Caps are replayed from Jan 1 so
    quarterly and yearly limits are honoured; only `month` is reported.

    Optimal leaves out cards that were charging interest (as of the month's end,
    or today), since interest costs more than rewards earn. The `_any` figures
    count every card, for comparison only."""
    from spendmax.spending import shift_month, validate_month

    validate_month(month)
    cards, rules = load_cards(conn)
    by_account = {c.account_id: c for c in cards if c.account_id is not None}
    month_end = (dt.date.fromisoformat(shift_month(month, 1) + "-01") - dt.timedelta(days=1)).isoformat()
    purchases = load_purchases(conn, f"{month[:4]}-01-01", month_end)

    avoided = _avoided(conn, cards, min(month_end, dt.date.today().isoformat()))
    usable = [c for c in cards if c.id not in avoided]

    actual_usage, best_usage, any_usage = Usage(), Usage(), Usage()
    per_card = {c.id: {"card_id": c.id, "card_name": c.name, "spend_cents": 0, "earned_e6": 0} for c in cards}
    earned_e6 = optimal_e6 = optimal_any_e6 = spend = 0
    lines = []
    for p in purchases:
        used = by_account.get(p.account_id)
        actual = earn(used, rules, p.plaid_category, p.date, p.amount_cents, actual_usage) if used else Earning(0, 0, 0)

        best_card, best = _best(usable, rules, p, best_usage)
        _, best_any = _best(cards, rules, p, any_usage)

        if p.date[:7] != month:
            continue
        spend += p.amount_cents
        earned_e6 += actual.value_e6
        optimal_e6 += max(best.value_e6, actual.value_e6)
        optimal_any_e6 += max(best_any.value_e6, actual.value_e6)
        if used:
            per_card[used.id]["spend_cents"] += p.amount_cents
            per_card[used.id]["earned_e6"] += actual.value_e6
        missed = max(best.value_e6 - actual.value_e6, 0)
        lines.append({
            "transaction_id": p.id, "date": p.date, "name": p.name, "amount_cents": p.amount_cents,
            "plaid_category": p.plaid_category, "paid_with": used.name if used else p.account_name,
            "paid_with_card": used is not None,
            "earned_cents": actual.value_cents,
            "best_card": best_card.name if best_card and missed else None,
            "best_cents": best.value_cents, "missed_e6": missed,
        })

    to_cents = lambda e6: round(e6 / 1_000_000)
    missed_lines = sorted((l for l in lines if l["missed_e6"] > 0), key=lambda l: l["missed_e6"], reverse=True)
    for l in lines:
        l["missed_cents"] = to_cents(l.pop("missed_e6"))
    return {
        "month": month,
        "spend_cents": spend,
        "earned_cents": to_cents(earned_e6),
        "optimal_cents": to_cents(optimal_e6),
        "missed_cents": to_cents(optimal_e6 - earned_e6),
        "optimal_any_cents": to_cents(optimal_any_e6),
        "missed_any_cents": to_cents(optimal_any_e6 - earned_e6),
        "avoided": [{"card_name": c.name, "reason": avoided[c.id]} for c in cards if c.id in avoided],
        "cards": [c | {"earned_cents": to_cents(c.pop("earned_e6"))} for c in per_card.values()],
        "top_missed": missed_lines[:15],
        "has_cards": bool(cards),
    }


# --- card & rule management ----------------------------------------------

def list_cards(conn) -> list[dict]:
    cards = [dict(r) for r in conn.execute(
        "SELECT c.*, a.name AS account_name FROM cards c LEFT JOIN accounts a ON a.id = c.account_id ORDER BY c.name")]
    rules = defaultdict(list)
    for r in conn.execute("SELECT * FROM reward_rules ORDER BY multiplier_x100 DESC, id"):
        rules[r["card_id"]].append(dict(r))
    today = dt.date.today().isoformat()
    interest = last_interest_dates(conn, today)
    for c in cards:
        c["accruing_interest"], c["interest_reason"] = interest_status(c, interest.get(c["account_id"]), today)
    return [c | {"rules": rules[c["id"]]} for c in cards]


def category_options(conn, date: str | None = None) -> dict[str, list[str]]:
    """Categories to pick from in the card lookup. bonus: the ones your cards'
    rules name today. other: the rest that a purchase or saved merchant can have."""
    date = date or dt.date.today().isoformat()
    _, rules = load_cards(conn)
    bonus = {r.match_category for r in rules if r.match_category and r.applies(r.match_category, date)}
    merchant_codes = {r[0] for r in conn.execute(
        "SELECT reward_category FROM merchant_rules WHERE active = 1 AND reward_category IS NOT NULL")}
    other = {c for c in merchant_codes | {r.match_category for r in rules if r.match_category} | set(known_plaid_categories(conn))
             if not c.startswith(NON_PURCHASE_PREFIXES)}
    return {"bonus": sorted(bonus), "other": sorted(other - bonus)}


def _check_account(conn, account_id: int | None) -> None:
    if account_id is None:
        return
    account = conn.execute("SELECT type FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if account is None:
        raise NotFound(f"account {account_id}")
    if account["type"] == "loan":  # it's already counted as a loan in total debt
        raise UserError("a loan can't be linked to a card")


def _clean_date(text: str) -> str:
    """Normalize to YYYY-MM-DD, since dates are compared as text."""
    try:
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        raise UserError(f"not a date: {text!r}") from None


def _clean_card(conn, fields: dict) -> dict:
    """Validate whichever card fields are present; returns them cleaned."""
    fields = dict(fields)
    if "name" in fields:
        fields["name"] = (fields["name"] or "").strip()
        if not 1 <= len(fields["name"]) <= 60:
            raise UserError("card name must be 1–60 characters")
    if "issuer" in fields:
        fields["issuer"] = (fields["issuer"] or "").strip() or None
    if fields.get("annual_fee_cents", 0) < 0 or fields.get("cents_per_point_x100", 1) <= 0:
        raise UserError("annual fee can't be negative and point value must be positive")
    if not 0 <= (fields.get("apr_x100") or 0) <= 10000:
        raise UserError("APR must be between 0 and 100%")
    if (fields.get("credit_limit_cents") or 0) < 0:
        raise UserError("credit limit can't be negative")
    if fields.get("promo_end_date"):
        fields["promo_end_date"] = _clean_date(fields["promo_end_date"])
    _check_account(conn, fields.get("account_id"))
    return fields


def create_card(conn, name: str, issuer: str | None = None, account_id: int | None = None,
                annual_fee_cents: int = 0, cents_per_point_x100: int = 100) -> int:
    card = _clean_card(conn, {
        "name": name, "issuer": issuer, "account_id": account_id,
        "annual_fee_cents": annual_fee_cents, "cents_per_point_x100": cents_per_point_x100})
    try:
        return conn.execute(
            "INSERT INTO cards (name, issuer, account_id, annual_fee_cents, cents_per_point_x100)"
            " VALUES (:name, :issuer, :account_id, :annual_fee_cents, :cents_per_point_x100)", card,
        ).lastrowid
    except sqlite3.IntegrityError as err:
        raise UserError("a card with that name, or one linked to that account, already exists") from err


def update_card(conn, card_id: int, **fields) -> None:
    allowed = {"name", "issuer", "account_id", "annual_fee_cents", "cents_per_point_x100", "apr_x100",
               "credit_limit_cents", "promo_end_date", "balance_cents", "balance_date", "interest_override", "to_confirm", "promo_excludes_purchases"}
    fields = _clean_card(conn, {k: v for k, v in fields.items() if k in allowed})
    if not fields:
        return
    try:
        cur = conn.execute(
            f"UPDATE cards SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*fields.values(), card_id))
    except sqlite3.IntegrityError as err:
        raise UserError("a card with that name, or one linked to that account, already exists") from err
    if cur.rowcount == 0:
        raise NotFound(f"card {card_id}")


def delete_card(conn, card_id: int) -> None:
    if conn.execute("DELETE FROM cards WHERE id = ?", (card_id,)).rowcount == 0:
        raise NotFound(f"card {card_id}")


def add_rule(conn, card_id: int, match_category: str | None, multiplier_x100: int,
             cap_cents: int | None = None, cap_period: str | None = None,
             start_date: str | None = None, end_date: str | None = None) -> int:
    if not conn.execute("SELECT 1 FROM cards WHERE id = ?", (card_id,)).fetchone():
        raise NotFound(f"card {card_id}")
    match = (match_category or "").strip().upper() or None
    if match is not None and not match.replace("_", "").isalnum():
        raise UserError("category must look like FOOD_AND_DRINK, or be empty for 'everything else'")
    if multiplier_x100 < 0:
        raise UserError("multiplier can't be negative")
    if (cap_cents is None) != (cap_period is None):
        raise UserError("a cap needs both an amount and a period")
    if cap_period is not None and cap_period not in PERIODS:
        raise UserError(f"cap period must be one of {', '.join(PERIODS)}")
    if cap_cents is not None and cap_cents <= 0:
        raise UserError("cap must be positive")
    start_date = _clean_date(start_date) if start_date is not None else None
    end_date = _clean_date(end_date) if end_date is not None else None
    if start_date and end_date and end_date < start_date:
        raise UserError("end date is before start date")
    return conn.execute(
        "INSERT INTO reward_rules (card_id, match_category, multiplier_x100, cap_cents, cap_period, start_date, end_date)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (card_id, match, multiplier_x100, cap_cents, cap_period, start_date, end_date),
    ).lastrowid


def delete_rule(conn, rule_id: int) -> None:
    if conn.execute("DELETE FROM reward_rules WHERE id = ?", (rule_id,)).rowcount == 0:
        raise NotFound(f"reward rule {rule_id}")


def card_accounts(conn) -> list[dict]:
    """Accounts a card can be linked to (credit accounts first, never loans)."""
    return [dict(r) for r in conn.execute(
        "SELECT a.id, a.name, a.type, i.institution_name FROM accounts a JOIN plaid_items i ON i.id = a.item_id"
        " WHERE a.type != 'loan' ORDER BY a.type != 'credit', i.institution_name, a.name")]
