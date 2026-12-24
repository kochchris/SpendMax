import unittest

from spendmax import categories, db, link
from spendmax.errors import NotFound, UserError
from tests.fakes import FakeGateway


class CategoryTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        link.save_item(self.conn, FakeGateway(), "public-1")

    def tearDown(self):
        self.conn.close()

    def add_txn(self, tid, plaid_category):
        self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
            " VALUES (1, ?, '2026-12-01', 'x', 100, ?)", (tid, plaid_category))
        return self.conn.execute("SELECT id FROM transactions WHERE plaid_transaction_id = ?", (tid,)).fetchone()[0]

    def category_of(self, txn_id):
        return self.conn.execute("SELECT category_id, category_manual FROM transactions WHERE id = ?", (txn_id,)).fetchone()

    def test_create_list_update(self):
        cid = categories.create_category(self.conn, "  Coffee ", "Fun")
        categories.update_category(self.conn, cid, kind="excluded", archived=True)
        [c] = [c for c in categories.list_categories(self.conn) if c["kind"] != "payment"]
        self.assertEqual((c["name"], c["group_name"], c["kind"], c["archived"]), ("Coffee", "Fun", "excluded", True))

    def test_validation(self):
        categories.create_category(self.conn, "Coffee")
        with self.assertRaises(UserError):
            categories.create_category(self.conn, "Coffee")
        with self.assertRaises(UserError):
            categories.create_category(self.conn, "  ")
        with self.assertRaises(UserError):
            categories.create_category(self.conn, "X", kind="savings")
        with self.assertRaises(NotFound):
            categories.update_category(self.conn, 999, name="Y")

    def test_longest_prefix_rule_wins(self):
        food = categories.create_category(self.conn, "Food")
        coffee = categories.create_category(self.conn, "Coffee")
        t1 = self.add_txn("t1", "FOOD_AND_DRINK_COFFEE")
        t2 = self.add_txn("t2", "FOOD_AND_DRINK_FAST_FOOD")
        categories.set_rule(self.conn, "food_and_drink", food)  # normalized to upper case
        categories.set_rule(self.conn, "FOOD_AND_DRINK_COFFEE", coffee)
        self.assertEqual(self.category_of(t1)[0], coffee)
        self.assertEqual(self.category_of(t2)[0], food)
        categories.delete_rule(self.conn, "FOOD_AND_DRINK_COFFEE")
        self.assertEqual(self.category_of(t1)[0], food)

    def test_manual_category_survives_rules_and_can_be_released(self):
        food = categories.create_category(self.conn, "Food")
        fun = categories.create_category(self.conn, "Fun")
        t1 = self.add_txn("t1", "FOOD_AND_DRINK_COFFEE")
        categories.set_transaction_category(self.conn, t1, fun)
        categories.set_rule(self.conn, "FOOD_AND_DRINK", food)
        self.assertEqual(tuple(self.category_of(t1)), (fun, 1))
        categories.set_transaction_category(self.conn, t1, None)
        self.assertEqual(tuple(self.category_of(t1)), (food, 0))

    def test_bank_rule_cannot_call_a_transfer_in_income(self):
        income = categories.create_category(self.conn, "Pay", kind="income")
        t1, t2 = self.add_txn("t1", "TRANSFER_IN_TRANSFER_IN_FROM_APPS"), self.add_txn("t2", "INCOME_WAGES")
        categories.set_rule(self.conn, "TRANSFER_IN", income)
        categories.set_rule(self.conn, "INCOME", income)
        self.assertEqual((self.category_of(t1)[0], self.category_of(t2)[0]), (None, income))

    def test_bad_rule_key_rejected(self):
        cid = categories.create_category(self.conn, "Food")
        for bad in ("", "FOOD AND DRINK", "FOOD;DROP"):
            with self.subTest(bad=bad), self.assertRaises(UserError):
                categories.set_rule(self.conn, bad, cid)
        with self.assertRaises(NotFound):
            categories.set_rule(self.conn, "FOOD", 999)

    def test_seed_defaults_once(self):
        t1 = self.add_txn("t1", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        categories.seed_defaults(self.conn)
        names = {c["id"]: c["name"] for c in categories.list_categories(self.conn)}
        self.assertEqual(names[self.category_of(t1)[0]], "Transfers")
        with self.assertRaises(UserError):
            categories.seed_defaults(self.conn)

    def test_deleting_category_frees_transactions(self):
        cid = categories.create_category(self.conn, "Food")
        t1 = self.add_txn("t1", "FOOD")
        categories.set_rule(self.conn, "FOOD", cid)
        self.conn.execute("DELETE FROM categories WHERE id = ?", (cid,))
        self.assertIsNone(self.category_of(t1)[0])
        self.assertEqual(categories.list_rules(self.conn), [])


if __name__ == "__main__":
    unittest.main()
