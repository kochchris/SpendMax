import unittest

from spendmax import budget, categories, db, link
from spendmax.errors import UserError
from tests.fakes import FakeGateway

CATS = [{"id": 1, "name": "Groceries", "group_name": "Everyday"},
        {"id": 2, "name": "Dining", "group_name": "Everyday"}]


class ComputeMonthTests(unittest.TestCase):
    """Pure math, no database."""

    def compute(self, month="2026-12", start=None, funds=0, assigned=None, activity=None, income=None, cats=CATS):
        return budget.compute_month(month, start, funds, cats, assigned or {}, activity or {}, income or {})

    def test_zero_based_ready_to_assign(self):
        b = self.compute(income={"2026-12": 300000}, assigned={("2026-12", 1): 50000, ("2026-12", 2): 250000})
        self.assertEqual(b.ready_to_assign, 0)
        self.assertEqual(b.assigned, 300000)

    def test_available_rolls_forward_including_overspending(self):
        b = self.compute(
            assigned={("2026-11", 1): 40000, ("2026-12", 1): 40000, ("2026-11", 2): 10000},
            activity={("2026-11", 1): -30000, ("2026-12", 1): -45000, ("2026-11", 2): -15000},
        )
        lines = {l.id: l for l in b.lines}
        self.assertEqual(lines[1].available, 5000)    # 400 - 300 + 400 - 450
        self.assertEqual(lines[1].assigned, 40000)    # this month only
        self.assertEqual(lines[1].activity, -45000)
        self.assertEqual(lines[2].available, -5000)   # November overspend carries

    def test_future_months_ignored(self):
        b = self.compute(month="2026-11", income={"2026-12": 100000}, assigned={("2026-12", 1): 5000})
        self.assertEqual(b.ready_to_assign, 0)

    def test_start_month_and_starting_funds(self):
        b = self.compute(start="2026-12", funds=100000, income={"2026-11": 999999, "2026-12": 50000},
                         activity={("2026-11", 1): -999999}, assigned={("2026-12", 1): 20000})
        self.assertEqual(b.ready_to_assign, 130000)
        self.assertEqual(b.lines[0].available, 20000)
        before = self.compute(month="2026-11", start="2026-12", funds=100000)
        self.assertEqual(before.ready_to_assign, 0)

    def test_archived_category_keeps_its_money_but_hides(self):
        cats = CATS + [{"id": 3, "name": "Old", "group_name": None, "archived": 1}]
        b = self.compute(income={"2026-12": 1000}, assigned={("2026-12", 3): 1000}, cats=cats)
        self.assertEqual(b.ready_to_assign, 0)
        self.assertNotIn(3, [l.id for l in b.lines])

    def test_shift_month(self):
        self.assertEqual(budget.shift_month("2026-12", 1), "2027-01")
        self.assertEqual(budget.shift_month("2026-01", -1), "2025-12")
        with self.assertRaises(UserError):
            budget.shift_month("2026-13", 1)


class MonthBudgetDbTests(unittest.TestCase):
    """End to end over SQLite with default categories and rules."""

    def setUp(self):
        self.conn = db.init_db(":memory:")
        link.save_item(self.conn, FakeGateway(), "public-1")
        categories.seed_defaults(self.conn)
        self.cat = {c["name"]: c["id"] for c in categories.list_categories(self.conn)}

    def tearDown(self):
        self.conn.close()

    def add_txn(self, tid, amount_cents, plaid_category, date="2026-12-05", account="acct-chk"):
        self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
            " VALUES ((SELECT id FROM accounts WHERE plaid_account_id = ?), ?, ?, 'x', ?, ?)",
            (account, tid, date, amount_cents, plaid_category))

    def test_full_month(self):
        self.add_txn("pay", -500000, "INCOME_WAGES")
        self.add_txn("food", 12000, "FOOD_AND_DRINK_GROCERIES", account="acct-cc")
        self.add_txn("cafe", 450, "FOOD_AND_DRINK_COFFEE", account="acct-cc")
        self.add_txn("ccpay", 12450, "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")  # excluded
        self.add_txn("odd", 999, None)  # uncategorized
        categories.apply_rules(self.conn)
        budget.set_allocation(self.conn, "2026-12", self.cat["Groceries"], 40000)

        b = budget.month_budget(self.conn, "2026-12")
        lines = {l.name: l for l in b.lines}
        self.assertEqual(b.income, 500000)
        self.assertEqual(b.ready_to_assign, 460000)
        self.assertEqual(lines["Groceries"].available, 28000)
        self.assertEqual(lines["Dining Out"].activity, -450)
        self.assertNotIn("Transfers", lines)
        self.assertEqual((b.uncategorized_count, b.uncategorized_cents), (1, 999))

    def test_allocation_validation(self):
        with self.assertRaises(UserError):
            budget.set_allocation(self.conn, "2026-12", self.cat["Income"], 100)
        with self.assertRaises(UserError):
            budget.set_allocation(self.conn, "2026-12", self.cat["Groceries"], -1)
        budget.set_allocation(self.conn, "2026-12", self.cat["Groceries"], 100)
        budget.set_allocation(self.conn, "2026-12", self.cat["Groceries"], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM allocations").fetchone()[0], 0)

    def test_start_settings_roundtrip(self):
        budget.set_start(self.conn, "2026-12", 123456)
        self.assertEqual(budget.get_start(self.conn), ("2026-12", 123456))
        budget.set_start(self.conn, None, 0)
        self.assertEqual(budget.get_start(self.conn), (None, 0))


if __name__ == "__main__":
    unittest.main()
