import sqlite3
import tempfile
import unittest
from pathlib import Path

from spendmax import db


def seed_account(conn) -> int:
    conn.execute(
        "INSERT INTO plaid_items (plaid_item_id, access_token) VALUES ('item-1', 'fake-token')"
    )
    conn.execute(
        "INSERT INTO accounts (item_id, plaid_account_id, name, type)"
        " VALUES (1, 'acct-1', 'Test Checking', 'depository')"
    )
    return 1


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_fresh_db_reaches_latest_version(self):
        self.assertEqual(db.schema_version(self.conn), 0)
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)

    def test_migrate_is_idempotent(self):
        db.migrate(self.conn)
        self.assertEqual(db.migrate(self.conn), db.SCHEMA_VERSION)

    def test_refuses_newer_schema(self):
        self.conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
        with self.assertRaises(RuntimeError):
            db.migrate(self.conn)

    def test_failed_migration_rolls_back(self):
        original = list(db.MIGRATIONS)
        db.MIGRATIONS.append("CREATE TABLE half_done (x INTEGER); NOT VALID SQL;")
        try:
            db.SCHEMA_VERSION = len(db.MIGRATIONS)
            with self.assertRaises(sqlite3.Error):
                db.migrate(self.conn)
            self.assertEqual(db.schema_version(self.conn), len(original))
            tables = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master")}
            self.assertNotIn("half_done", tables)
        finally:
            db.MIGRATIONS[:] = original
            db.SCHEMA_VERSION = len(original)

    def test_file_db_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            db.init_db(path).close()
            conn = db.connect(path)
            self.assertEqual(db.schema_version(conn), db.SCHEMA_VERSION)
            conn.close()


class ConstraintTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.account_id = seed_account(self.conn)

    def tearDown(self):
        self.conn.close()

    def insert_txn(self, **overrides):
        row = {
            "account_id": self.account_id,
            "plaid_transaction_id": "txn-1",
            "date": "2026-12-01",
            "name": "Coffee",
            "amount_cents": 450,
        }
        row.update(overrides)
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        self.conn.execute(f"INSERT INTO transactions ({cols}) VALUES ({marks})", list(row.values()))

    def test_amount_must_be_integer_cents(self):
        with self.assertRaises(sqlite3.Error):
            self.insert_txn(amount_cents=4.5)

    def test_transaction_id_unique(self):
        self.insert_txn()
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_txn()

    def test_bad_date_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_txn(date="12/01/2026")

    def test_foreign_keys_enforced(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert_txn(account_id=999)

    def test_deleting_item_cascades_to_transactions(self):
        self.insert_txn()
        self.conn.execute("DELETE FROM plaid_items")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)

    def test_allocation_month_format_and_non_negative(self):
        self.conn.execute("INSERT INTO categories (name) VALUES ('Groceries')")
        self.conn.execute("INSERT INTO allocations VALUES ('2026-12', 1, 50000)")
        for month, amount in (("2026-1", 100), ("2026-12-01", 100), ("2027-01", -1)):
            with self.subTest(month=month, amount=amount), self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute("INSERT INTO allocations VALUES (?, 1, ?)", (month, amount))

    def test_reward_cap_needs_period(self):
        self.conn.execute("INSERT INTO cards (name) VALUES ('Test Card')")
        self.conn.execute(
            "INSERT INTO reward_rules (card_id, match_category, multiplier_x100, cap_cents, cap_period)"
            " VALUES (1, 'FOOD_AND_DRINK', 400, 2500000, 'year')"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO reward_rules (card_id, multiplier_x100, cap_cents) VALUES (1, 100, 100)"
            )

    def test_transaction_helper_rolls_back(self):
        with self.assertRaises(ValueError):
            with db.transaction(self.conn):
                self.insert_txn()
                raise ValueError("boom")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
