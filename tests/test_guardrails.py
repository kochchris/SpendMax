"""Keeping the card lookup and rewards report from recommending a card that costs
more than it earns. Every card and amount here is made up."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import db, rewards
from spendmax.web import create_app
from tests.fakes import FakeGateway
from tests.test_card_details import DAY, CardCase
from tests.test_phone import ME, VIA


class CreditTests(CardCase):
    def test_a_purchase_over_the_available_credit_ranks_last(self):
        self.card("Nearly full", 500, 1, balance_cents=95000, credit_limit_cents=100000)
        self.card("Room", 100, 2, balance_cents=0, credit_limit_cents=100000)
        self.assertEqual(self.names(amount=5000), ["Nearly full", "Room"])  # exactly what's left still fits
        ranking = self.rank(amount=5001)
        self.assertEqual([(r["card_name"], r["avoid"], r["available_cents"]) for r in ranking],
                         [("Room", [], 100000), ("Nearly full", ["credit"], 5000)])

    def test_unknown_limit_or_balance_is_not_a_no(self):
        self.card("No limit", 500, 1, balance_cents=95000)
        self.card("No balance", 400, 2, credit_limit_cents=100)
        self.card("Plain", 100, 3, balance_cents=0, credit_limit_cents=1000000)
        self.assertEqual([(r["card_name"], r["avoid"], r["available_cents"]) for r in self.rank()],
                         [("No limit", [], None), ("No balance", [], None), ("Plain", [], 1000000)])

    def test_overpaid_adds_room_and_over_limit_has_none(self):
        self.card("Overpaid", 100, 1, balance_cents=-500, credit_limit_cents=10000)
        self.card("Over", 500, 2, balance_cents=11000, credit_limit_cents=10000)
        self.assertEqual({r["card_name"]: r["avoid"] for r in self.rank(amount=10500)}, {"Overpaid": [], "Over": ["credit"]})


class PromoTests(CardCase):
    def test_flagged_promo_is_not_recommended_while_it_runs(self):
        self.card("Transfer promo", 500, 1, promo_end_date=DAY, promo_excludes_purchases=1)
        self.card("Purchase promo", 300, 2, promo_end_date=DAY)
        self.card("Plain", 100, 3)
        self.assertEqual(self.names(), ["Purchase promo", "Plain", "Transfer promo"])
        self.assertEqual(self.rank()[-1]["avoid"], ["promo"])
        self.assertEqual(self.names(date="2026-12-11")[0], "Transfer promo")  # the offer is over

    def test_worst_reason_goes_last(self):
        self.card("Promo", 100, promo_excludes_purchases=1)
        self.card("Interest", 500, interest_override=1)
        self.card("Full", 500, balance_cents=100, credit_limit_cents=100, interest_override=1)
        self.card("Plain", 100)
        self.assertEqual([(r["card_name"], r["avoid"]) for r in self.rank()],
                         [("Plain", []), ("Promo", ["promo"]), ("Interest", ["interest"]), ("Full", ["credit", "interest"])])


class ReportTests(CardCase):
    def buy(self, cents, account_id, date="2026-12-05"):
        self.conn.execute("INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
                          " VALUES (?, ?, ?, 'shop', ?, 'GENERAL_MERCHANDISE_OTHER')", (account_id, f"b{account_id}{date}", date, cents))

    def report(self, month="2026-12"):
        return rewards.rewards_report(self.conn, month)

    def test_optimal_leaves_out_interest_cards_and_shows_both(self):
        self.card("Costly", 500, 1, balance_cents=90000, interest_override=1)
        self.card("Used", 100, 2)
        self.card("Better", 200, 3)
        self.buy(10000, 2)
        r = self.report()
        self.assertEqual((r["earned_cents"], r["optimal_cents"], r["missed_cents"]), (100, 200, 100))
        self.assertEqual((r["optimal_any_cents"], r["missed_any_cents"]), (500, 400))
        self.assertEqual([m["best_card"] for m in r["top_missed"]], ["Better"])
        self.assertEqual([a["card_name"] for a in r["avoided"]], ["Costly"])

    def test_flagged_promo_is_left_out_too(self):
        self.card("Promo", 500, 1, promo_end_date="2099-01-01", promo_excludes_purchases=1)
        self.card("Used", 100, 2)
        self.buy(10000, 2)
        r = self.report()
        self.assertEqual((r["missed_cents"], r["missed_any_cents"], r["top_missed"]), (0, 400, []))

    def test_a_past_month_uses_that_month(self):
        self.card("Was costly", 500, 1, balance_cents=90000)
        self.card("Used", 100, 2)
        self.interest(1, "2026-03-20")
        for date in ("2026-03-05", "2026-11-05"):
            self.buy(10000, 2, date)
        self.assertEqual((self.report("2026-03")["missed_cents"], self.report("2026-11")["missed_cents"]), (0, 400))

    def test_with_nothing_to_avoid_both_figures_agree(self):
        self.card("Used", 100, 2)
        self.card("Better", 200, 3)
        self.buy(10000, 2)
        r = self.report()
        self.assertEqual((r["optimal_cents"], r["missed_cents"], r["avoided"]), (r["optimal_any_cents"], r["missed_any_cents"], []))


class FlagTests(unittest.TestCase):
    def test_flag_is_set_on_the_mac_only(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(), Path(tmp) / "g.db", phone=ME), base_url="http://127.0.0.1") as c:
            url = f"/api/cards/{c.post('/api/cards', json={'name': 'Fake'}).json()['id']}"
            flag = lambda: c.get("/api/cards", headers=VIA).json()["cards"][0]["promo_excludes_purchases"]
            self.assertEqual(c.patch(url, json={"promo_excludes_purchases": True}, headers=VIA).status_code, 403)
            self.assertEqual(flag(), 0)
            self.assertEqual(c.patch(url, json={"promo_excludes_purchases": True}).status_code, 200)
            c.patch(url, json={"apr": "19.99"})  # another edit leaves it alone
            self.assertEqual(flag(), 1)
            c.patch(url, json={"promo_excludes_purchases": False})
            self.assertEqual(flag(), 0)

    def test_older_database_starts_unflagged(self):
        # The flag's own migration, wherever it lands in the list.
        n = next(i for i, sql in enumerate(db.MIGRATIONS) if "promo_excludes_purchases" in sql)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:n]), mock.patch.object(db, "SCHEMA_VERSION", n):
                conn = db.init_db(path)
            conn.execute("INSERT INTO cards (name, promo_end_date, balance_cents) VALUES ('Old', '2099-01-01', 500)")
            conn.close()
            conn = db.init_db(path)
            self.addCleanup(conn.close)
            [card] = rewards.list_cards(conn)
            self.assertEqual((card["promo_excludes_purchases"], card["balance_cents"]), (0, 500))


if __name__ == "__main__":
    unittest.main()
