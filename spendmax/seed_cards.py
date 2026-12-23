"""Add cards and their earning rules from a JSON file.

    python -m spendmax.seed_cards cards.json            # rehearse on an in-memory copy
    python -m spendmax.seed_cards cards.json --apply    # back up, then add them for real

The file is a list of cards. Keep it outside the project folder: it's personal.
    {"name": "...", "issuer": "...", "account_id": 1, "annual_fee": "0", "cents_per_point": "1",
     "apr": "27.49", "promo_end_date": "2027-01-31", "to_confirm": "what still needs checking",
     "interest": "yes",   (is it charging you interest? "yes" or "no"; leave out to work it out from the data)
     "rules": [{"category": "TRANSPORTATION_GAS", "rate": "3", "cap": "6000", "period": "year"}, {"rate": "1"}]}
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from spendmax import db, rewards
from spendmax.errors import NotFound, UserError
from spendmax.money import to_cents

CARD_KEYS = {"name", "issuer", "account_id", "annual_fee", "cents_per_point", "apr", "promo_end_date",
             "interest", "to_confirm", "rules"}
INTEREST = {None: None, "yes": 1, "no": 0}
RULE_KEYS = {"category", "rate", "cap", "period", "start_date", "end_date"}


def seed(conn: sqlite3.Connection, cards: list[dict]) -> list[int]:
    """Create every card with its rules, or none of them."""
    ids = []
    with db.transaction(conn):
        for spec in cards:
            _check_keys(spec, CARD_KEYS)
            account_id = spec.get("account_id")
            if account_id is not None and not conn.execute(
                    "SELECT 1 FROM accounts WHERE id = ? AND type = 'credit'", (account_id,)).fetchone():
                raise UserError(f"{spec['name']}: account {account_id} is not a linked credit card")
            card_id = rewards.create_card(conn, spec["name"], spec.get("issuer"), account_id,
                                          to_cents(spec.get("annual_fee", "0")), to_cents(spec.get("cents_per_point", "1")))
            if spec.get("interest") not in INTEREST:
                raise UserError(f"{spec['name']}: interest must be yes or no")
            rewards.update_card(conn, card_id, promo_end_date=spec.get("promo_end_date"), to_confirm=spec.get("to_confirm"),
                                apr_x100=to_cents(spec["apr"]) if spec.get("apr") else None,
                                interest_override=INTEREST[spec.get("interest")])
            for r in spec.get("rules", []):
                _check_keys(r, RULE_KEYS)
                rewards.add_rule(conn, card_id, r.get("category"), to_cents(r["rate"]),
                                 to_cents(r["cap"]) if r.get("cap") else None, r.get("period"),
                                 r.get("start_date"), r.get("end_date"))
            ids.append(card_id)
    return ids


def _check_keys(spec: dict, allowed: set[str]) -> None:
    if unknown := set(spec) - allowed:
        raise UserError(f"unknown field: {', '.join(sorted(unknown))}")


def copy_in_memory(path: str) -> sqlite3.Connection:
    """An upgraded copy to rehearse on; the original is opened read-only."""
    source = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    conn = db.connect(":memory:")
    try:
        source.backup(conn)
    finally:
        source.close()
    db.migrate(conn)
    return conn


def describe(card: dict) -> str:
    dollars = lambda cents: f"${cents / 100:,.2f}"
    lines = [f"{card['name']} [{card['account_name'] or 'not linked'}]"
             f"  fee {dollars(card['annual_fee_cents'])}, {card['cents_per_point_x100'] / 100:g}¢/point"
             + (f", {card['apr_x100'] / 100:g}% APR" if card["apr_x100"] is not None else "")
             + (f", 0% until {card['promo_end_date']}" if card["promo_end_date"] else "")]
    for r in card["rules"]:
        cap = f" up to {dollars(r['cap_cents'])}/{r['cap_period']}" if r["cap_cents"] else ""
        lines.append(f"    {r['multiplier_x100'] / 100:g}x {r['match_category'] or 'everything else'}{cap}")
    lines.append(f"    {'RANKED LAST' if card['accruing_interest'] else 'ranked normally'}: {card['interest_reason']}")
    if card["to_confirm"]:
        lines.append(f"    CONFIRM: {card['to_confirm']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    from spendmax.backup import backup
    from spendmax.config import ConfigError, load_config

    parser = argparse.ArgumentParser(prog="python -m spendmax.seed_cards", description="Add cards from a JSON file.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--apply", action="store_true", help="back up, then change the real database")
    args = parser.parse_args(argv)
    try:
        cards = json.loads(args.file.read_text())
        env = load_config().plaid_env
        path = db.db_path_for(env)
        if args.apply:
            seed(rehearsal := copy_in_memory(path), cards)  # fail here, before touching anything
            rehearsal.close()
            print(f"Backed up to {backup(path)}")
        conn = db.open_for(env) if args.apply else copy_in_memory(path)
        try:
            seed(conn, cards)
            print("\n".join(describe(c) for c in rewards.list_cards(conn)))
        finally:
            conn.close()
    except (ConfigError, NotFound, UserError, ValueError, KeyError, OSError) as err:
        sys.exit(f"Nothing added: {err}")
    print("\nAdded." if args.apply else "\nRehearsal only: nothing was changed. Add --apply to do it for real.")


if __name__ == "__main__":
    main()
