import unittest

from spendmax import db, link, sync
from spendmax.plaid_gateway import PlaidError, SyncPage, TransactionInfo
from tests.fakes import ACCOUNTS, FakeGateway


def txn(tid, amount_cents=450, pending=False, pending_id=None, account="acct-chk", **kw):
    return TransactionInfo(
        plaid_transaction_id=tid, plaid_account_id=account, date=kw.get("date", "2026-12-01"),
        name=kw.get("name", "Coffee"), merchant_name=None, amount_cents=amount_cents,
        pending=pending, plaid_category="FOOD_AND_DRINK_COFFEE", pending_transaction_id=pending_id,
    )


def page(added=(), modified=(), removed=(), cursor="c1", has_more=False, status="HISTORICAL_UPDATE_COMPLETE"):
    return SyncPage(list(added), list(modified), list(removed), list(ACCOUNTS), cursor, has_more, status)


class ScriptedGateway(FakeGateway):
    """Returns queued pages/errors in order and records the cursors it was given."""

    def __init__(self, script):
        super().__init__()
        self.script = list(script)
        self.cursors = []

    def sync_transactions(self, access_token, cursor):
        self.cursors.append(cursor)
        nxt = self.script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        link.save_item(self.conn, FakeGateway(), "public-1")

    def tearDown(self):
        self.conn.close()

    def run_sync(self, *script):
        gw = ScriptedGateway(script)
        return sync.sync_all(self.conn, gw), gw

    def rows(self):
        return self.conn.execute(
            "SELECT plaid_transaction_id, amount_cents, pending, category_id FROM transactions ORDER BY 1"
        ).fetchall()

    def cursor(self):
        return self.conn.execute("SELECT sync_cursor FROM plaid_items").fetchone()[0]

    def test_first_sync_pages_through_and_stores_cursor(self):
        results, gw = self.run_sync(
            page(added=[txn("t1")], cursor="c1", has_more=True),
            page(added=[txn("t2", account="acct-cc")], cursor="c2"),
        )
        self.assertEqual(gw.cursors, [None, "c1"])
        self.assertEqual(results[0].added, 2)
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(self.cursor(), "c2")

    def test_next_sync_resumes_from_cursor(self):
        self.run_sync(page(added=[txn("t1")], cursor="c1"))
        _, gw = self.run_sync(page(cursor="c2"))
        self.assertEqual(gw.cursors, ["c1"])

    def test_modified_updates_but_keeps_user_category(self):
        self.run_sync(page(added=[txn("t1", 450)]))
        self.conn.execute("INSERT INTO categories (name) VALUES ('Coffee')")
        self.conn.execute("UPDATE transactions SET category_id = 1, category_manual = 1")
        self.run_sync(page(modified=[txn("t1", 500)], cursor="c2"))
        self.assertEqual(tuple(self.rows()[0]), ("t1", 500, 0, 1))

    def test_removed_deleted(self):
        self.run_sync(page(added=[txn("t1"), txn("t2")]))
        self.run_sync(page(removed=["t1"], cursor="c2"))
        self.assertEqual([r[0] for r in self.rows()], ["t2"])

    def test_posted_inherits_category_from_pending(self):
        self.run_sync(page(added=[txn("p1", pending=True)]))
        self.conn.execute("INSERT INTO categories (name) VALUES ('Coffee')")
        self.conn.execute("UPDATE transactions SET category_id = 1, category_manual = 1")
        self.run_sync(page(added=[txn("t1", pending_id="p1")], removed=["p1"], cursor="c2"))
        self.assertEqual(tuple(self.rows()[0]), ("t1", 450, 0, 1))

    def test_mutation_during_pagination_restarts_from_original_cursor(self):
        mutation = PlaidError(sync.MUTATION_DURING_PAGINATION)
        results, gw = self.run_sync(
            page(added=[txn("t1")], cursor="c1", has_more=True),
            mutation,
            page(added=[txn("t1")], cursor="c1", has_more=True),
            page(added=[txn("t2")], cursor="c2"),
        )
        self.assertEqual(gw.cursors, [None, "c1", None, "c1"])
        self.assertEqual(results[0].added, 2)  # not double-counted
        self.assertEqual(self.cursor(), "c2")

    def test_failure_keeps_old_cursor_and_data(self):
        self.run_sync(page(added=[txn("t1")], cursor="c1"))
        results, _ = self.run_sync(
            page(added=[txn("t2")], cursor="c2", has_more=True),
            PlaidError("ITEM_LOGIN_REQUIRED"),
        )
        self.assertEqual(results[0].error, "ITEM_LOGIN_REQUIRED")
        self.assertEqual(self.cursor(), "c1")
        self.assertEqual([r[0] for r in self.rows()], ["t1"])

    def test_unknown_account_rolls_back_whole_item(self):
        results, _ = self.run_sync(page(added=[txn("t1"), txn("t2", account="acct-unknown")]))
        self.assertEqual(results[0].error, "IntegrityError")
        self.assertEqual(self.rows(), [])
        self.assertIsNone(self.cursor())

    def test_resync_is_idempotent(self):
        self.run_sync(page(added=[txn("t1")]))
        self.conn.execute("UPDATE plaid_items SET sync_cursor = NULL")
        self.run_sync(page(added=[txn("t1")]))
        self.assertEqual(len(self.rows()), 1)


if __name__ == "__main__":
    unittest.main()
