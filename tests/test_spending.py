import unittest

from spendmax import categories, db, link, spending
from spendmax.errors import UserError
from tests.fakes import FakeGateway


class MonthTests(unittest.TestCase):
    def test_shift_month(self):
        self.assertEqual(spending.shift_month("2026-12", 1), "2027-01")
        self.assertEqual(spending.shift_month("2026-01", -1), "2025-12")
        with self.assertRaises(UserError):
            spending.shift_month("2026-13", 1)


class SpendingTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        link.save_item(self.conn, FakeGateway(), "public-1")
        categories.seed_defaults(self.conn)

    def add(self, tid, cents, plaid_category, date="2026-12-05", account="acct-chk"):
        self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
            " VALUES ((SELECT id FROM accounts WHERE plaid_account_id = ?), ?, ?, 'x', ?, ?)",
            (account, tid, date, cents, plaid_category))
        categories.apply_rules(self.conn)

    def test_cash_flow_covers_six_months_and_skips_transfers(self):
        self.add("pay", -300000, "INCOME_WAGES", "2026-10-01")
        self.add("food", 5000, "FOOD_AND_DRINK_GROCERIES")
        self.add("refund", -1000, "FOOD_AND_DRINK_GROCERIES")
        self.add("transfer", 90000, "TRANSFER_OUT_SAVINGS")
        self.add("card payment", 12450, "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        self.add("too-old", 7000, "TRAVEL_FLIGHTS", "2026-06-30")
        self.add("unfiled", 800, None)
        flow = spending.cash_flow(self.conn, "2026-12")
        self.assertEqual([f["month"] for f in flow],
                         ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"])
        self.assertEqual(flow[3], {"month": "2026-10", "income": 300000, "spending": 0})
        self.assertEqual(flow[5], {"month": "2026-12", "income": 0, "spending": 4000})

    def test_uncategorized_money_in_is_never_income(self):
        self.add("venmo", -100000, None)
        self.add("mystery", 700, None)
        r = spending.month_report(self.conn, "2026-12")
        self.assertEqual(r["cash_flow"][-1]["income"], 0)
        self.assertEqual(r["uncategorized"], {"count": 2, "in_cents": 100000, "out_cents": 700})

    def test_categories_compare_this_month_with_last(self):
        self.add("a", 5000, "FOOD_AND_DRINK_GROCERIES", account="acct-cc")
        self.add("b", 9000, "TRAVEL_FLIGHTS")
        self.add("c", 4000, "FOOD_AND_DRINK_GROCERIES", "2026-11-30")
        self.add("d", 300, "MEDICAL", "2026-11-01")
        self.add("e", 999, "MEDICAL", "2026-10-31")
        rows = [(r["name"], r["cents"], r["last_cents"]) for r in spending.by_category(self.conn, "2026-12")]
        self.assertEqual(rows, [("Travel", 9000, 0), ("Groceries", 5000, 4000), ("Medical", 0, 300)])


if __name__ == "__main__":
    unittest.main()
