import unittest

from spendmax import db, link
from spendmax.plaid_gateway import PlaidError
from tests.fakes import ACCOUNTS, FakeGateway


class SaveItemTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")

    def tearDown(self):
        self.conn.close()

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_stores_item_and_accounts(self):
        item = link.save_item(self.conn, FakeGateway(), "public-sandbox-1")
        self.assertEqual(item.institution_name, "First Platypus Bank")
        self.assertEqual(item.account_names, [a.name for a in ACCOUNTS])
        self.assertEqual(self.count("accounts"), 2)
        token = self.conn.execute("SELECT access_token FROM plaid_items").fetchone()[0]
        self.assertEqual(token, "access-sandbox-fake-1")

    def test_relinking_same_item_updates_instead_of_duplicating(self):
        gw = FakeGateway()
        first = link.save_item(self.conn, gw, "public-1")
        second = link.save_item(self.conn, gw, "public-2")
        self.assertEqual(first.id, second.id)
        self.assertEqual(self.count("plaid_items"), 1)
        self.assertEqual(self.count("accounts"), 2)
        token = self.conn.execute("SELECT access_token FROM plaid_items").fetchone()[0]
        self.assertEqual(token, "access-sandbox-fake-2")

    def test_token_kept_even_if_accounts_call_fails(self):
        with self.assertRaises(PlaidError):
            link.save_item(self.conn, FakeGateway(fail_accounts=True), "public-1")
        self.assertEqual(self.count("plaid_items"), 1)
        self.assertEqual(self.count("accounts"), 0)

    def test_failed_exchange_stores_nothing(self):
        with self.assertRaises(PlaidError):
            link.save_item(self.conn, FakeGateway(), "bad")
        self.assertEqual(self.count("plaid_items"), 0)

    def test_list_items_never_exposes_token(self):
        link.save_item(self.conn, FakeGateway(), "public-1")
        link.save_item(self.conn, FakeGateway(item_id="item-2", accounts=[]), "public-2")
        items = link.list_items(self.conn)
        self.assertEqual([len(i.account_names) for i in items], [2, 0])
        self.assertNotIn("access", repr(items))


if __name__ == "__main__":
    unittest.main()
