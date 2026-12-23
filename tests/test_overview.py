import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from spendmax import budget, categories, db, link, overview
from spendmax.errors import UserError
from spendmax.web import create_app
from tests.fakes import FakeGateway


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        link.save_item(self.conn, FakeGateway(), "public-1")
        categories.seed_defaults(self.conn)

    def add(self, tid, cents, plaid_category, date="2026-12-05"):
        self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
            " VALUES (1, ?, ?, ?, ?, ?)", (tid, date, tid, cents, plaid_category))
        categories.apply_rules(self.conn)

    def test_cash_flow_covers_six_months_and_skips_transfers(self):
        self.add("pay", -300000, "INCOME_WAGES", "2026-10-01")
        self.add("food", 5000, "FOOD_AND_DRINK_GROCERIES")
        self.add("refund", -1000, "FOOD_AND_DRINK_GROCERIES")
        self.add("transfer", 90000, "TRANSFER_OUT_SAVINGS")
        self.add("too-old", 7000, "TRAVEL_FLIGHTS", "2026-06-30")
        self.add("unfiled", 800, None)
        budget.set_start(self.conn, "2026-12", 0)  # history still shows
        flow = overview.cash_flow(self.conn, "2026-12")
        self.assertEqual([f["month"] for f in flow],
                         ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"])
        self.assertEqual(flow[3], {"month": "2026-10", "income": 300000, "spending": 0})
        self.assertEqual(flow[5], {"month": "2026-12", "income": 0, "spending": 4000})

    def test_categories_sorted_without_net_refunds(self):
        self.add("a", 5000, "FOOD_AND_DRINK_GROCERIES")
        self.add("b", 9000, "TRAVEL_FLIGHTS")
        self.add("c", -100, "MEDICAL")
        self.assertEqual(overview.spending_by_category(self.conn, "2026-12"),
                         [{"name": "Travel", "cents": 9000}, {"name": "Groceries", "cents": 5000}])

    def test_overview_summary(self):
        for n in range(8):
            self.add(f"t{n}", 100, "FOOD_AND_DRINK_GROCERIES")
        o = overview.overview(self.conn, "2026-12")
        self.assertEqual(o["budget"]["overspent"], ["Groceries"])
        self.assertEqual(len(o["recent"]), overview.RECENT_TRANSACTIONS)
        self.assertFalse(o["rewards"]["has_cards"])
        with self.assertRaises(UserError):
            overview.overview(self.conn, "2026-13")


class OverviewApiTests(unittest.TestCase):
    def test_pages_and_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            with TestClient(create_app(FakeGateway(), Path(tmp) / "o.db"), base_url="http://127.0.0.1") as client:
                for path in ("/", "/budget", "/static/charts.js"):
                    self.assertEqual(client.get(path).status_code, 200, path)
                self.assertEqual(len(client.get("/api/overview/2026-12").json()["cash_flow"]), 6)
                self.assertEqual(client.get("/api/overview/nope").status_code, 400)


if __name__ == "__main__":
    unittest.main()
