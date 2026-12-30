"""Card balances, and whether a card is really costing you interest.

Balances and limits come from Plaid's cached account data (free, usually a day
or two old). Refreshed after every sync, and from the Cards page.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3

from spendmax import history, tokens
from spendmax.db import transaction
from spendmax.plaid_gateway import PlaidError

log = logging.getLogger("spendmax.card_balances")

INTEREST_DAYS = 45  # a monthly statement plus some slack


def refresh(conn: sqlite3.Connection, gateway, today: str | None = None) -> dict:
    """Update linked cards. One failing bank doesn't stop the others."""
    today = today or dt.date.today().isoformat()
    updated, errors = 0, []
    items = conn.execute(
        "SELECT DISTINCT i.id, i.institution_name, i.plaid_item_id FROM plaid_items i"
        " JOIN accounts a ON a.item_id = i.id JOIN cards c ON c.account_id = a.id ORDER BY i.id").fetchall()
    for item in items:
        try:
            balances = gateway.get_card_balances(tokens.get(conn, item["plaid_item_id"]))
        except Exception as err:
            # Whatever one bank sends, the others and the sync carry on. Keep only
            # the code or type: the message could quote bank data.
            code = err.code if isinstance(err, PlaidError) else type(err).__name__
            log.warning("card balances failed for item %s: %s", item["id"], code)
            errors.append({"institution_name": item["institution_name"], "error": code})
            continue
        with transaction(conn):
            for plaid_id, (balance, limit) in balances.items():
                if balance is None and limit is None:
                    continue
                # Keep what we have (perhaps typed by hand) where the bank sends nothing.
                card = conn.execute(
                    "UPDATE cards SET balance_cents = COALESCE(?, balance_cents),"
                    " balance_date = CASE WHEN ? IS NULL THEN balance_date ELSE ? END,"
                    " credit_limit_cents = COALESCE(?, credit_limit_cents)"
                    " WHERE account_id = (SELECT id FROM accounts WHERE plaid_account_id = ? AND item_id = ?)"
                    " RETURNING id",
                    (balance, balance, today, limit, plaid_id, item["id"])).fetchone()
                if card is None:
                    continue
                updated += 1
                if balance is not None:  # an old balance isn't a reading for today
                    history.record_card(conn, card["id"], today)
    return {"updated": updated, "errors": errors}


def last_interest_dates(conn: sqlite3.Connection, date: str) -> dict[int, str]:
    """account id -> latest interest charge in the INTEREST_DAYS up to `date`."""
    since = (dt.date.fromisoformat(date) - dt.timedelta(days=INTEREST_DAYS)).isoformat()
    return {r[0]: r[1] for r in conn.execute(
        "SELECT account_id, MAX(date) FROM transactions WHERE plaid_category = 'BANK_FEES_INTEREST_CHARGE'"
        " AND amount_cents > 0 AND date BETWEEN ? AND ? GROUP BY account_id", (since, date))}


def available_credit(card) -> int | None:
    """Limit minus balance. None unless both are known."""
    if card["credit_limit_cents"] is None or card["balance_cents"] is None:
        return None
    return card["credit_limit_cents"] - card["balance_cents"]


def promo_may_exclude_purchases(card, date: str) -> bool:
    """You flagged this card's 0% offer as maybe not covering purchases, and it's still running."""
    return bool(card["promo_excludes_purchases"]) and (card["promo_end_date"] is None or date <= card["promo_end_date"])


def interest_status(card, last_interest: str | None, date: str) -> tuple[bool | None, str]:
    """(accruing interest? None = can't tell, why). `card` is a row of `cards`."""
    if card["interest_override"] is not None:
        return bool(card["interest_override"]), "set by you"
    if card["promo_end_date"] and date <= card["promo_end_date"]:
        return False, f"0% promo until {card['promo_end_date']}"
    if card["balance_cents"] is not None and card["balance_cents"] <= 0:
        return False, "paid in full"
    if last_interest:
        return True, f"interest charged {last_interest}"
    if card["account_id"] is None:
        return None, "not linked: can't tell if it's charging interest"
    return False, f"no interest charged in the last {INTEREST_DAYS} days"
