import datetime as dt
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import backup, db, link
from spendmax.config import Config
from spendmax.plaid_gateway import PlaidGateway
from spendmax.web import create_app
from tests.fakes import FakeGateway, without_proxy

PRODUCTION = Config(plaid_client_id="fake-id", plaid_secret="fake-secret", plaid_env="production")


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


class EnvironmentLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "x.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_db_binds_to_first_environment(self):
        conn = db.init_db(self.path)
        db.bind_environment(conn, "production")
        db.bind_environment(conn, "production")  # idempotent
        with self.assertRaises(db.EnvironmentMismatch):
            db.bind_environment(conn, "sandbox")
        conn.close()

    def test_existing_items_without_marker_are_sandbox(self):
        conn = db.init_db(self.path)
        link.save_item(conn, FakeGateway(), "public-1")
        with self.assertRaises(db.EnvironmentMismatch) as ctx:
            db.bind_environment(conn, "production")
        self.assertIn("spendmax-live.db", str(ctx.exception))
        db.bind_environment(conn, "sandbox")
        conn.close()

    def test_default_paths_per_environment(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SPENDMAX_DB", None)
            self.assertEqual(Path(db.db_path_for("sandbox")).name, "spendmax.db")
            self.assertEqual(Path(db.db_path_for("production")).name, "spendmax-live.db")
        with mock.patch.dict(os.environ, {"SPENDMAX_DB": str(self.path)}):
            self.assertEqual(db.db_path_for("production"), str(self.path))

    def test_open_for_creates_owner_only_file(self):
        with mock.patch.dict(os.environ, {"SPENDMAX_DB": str(self.path)}):
            db.open_for("production").close()
        self.assertEqual(mode(self.path), 0o600)

    def test_app_refuses_mismatched_database(self):
        conn = db.init_db(self.path)
        link.save_item(conn, FakeGateway(), "public-1")
        conn.close()
        with self.assertRaises(db.EnvironmentMismatch):
            create_app(FakeGateway(), self.path, "production")

    def test_status_endpoint_reports_environment(self):
        client = TestClient(create_app(FakeGateway(), self.path, "production"), base_url="http://127.0.0.1")
        self.assertEqual(client.get("/api/status").json(), {"plaid_env": "production", "phone": False})
        client.close()


class ProductionGatewayTests(unittest.TestCase):
    @without_proxy()
    def test_production_targets_production_host(self):
        gw = PlaidGateway.from_config(PRODUCTION)
        self.assertEqual(gw._client._client_wrapper.get_base_url(), "https://production.plaid.com")


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "spendmax.db"
        conn = db.init_db(self.src)
        link.save_item(conn, FakeGateway(), "public-1")
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_is_complete_and_owner_only(self):
        out = backup.backup(self.src, self.dir / "backups", now=dt.datetime(2026, 12, 21, 9, 30))
        self.assertEqual(out.name, "spendmax-20261221-093000.db")
        self.assertEqual((mode(out), mode(out.parent)), (0o600, 0o700))
        copy = sqlite3.connect(out)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 2)
        copy.close()

    def test_keeps_only_newest_snapshots(self):
        for minute in range(4):
            backup.backup(self.src, self.dir / "backups", keep=2, now=dt.datetime(2026, 12, 21, 9, minute))
        names = sorted(p.name for p in (self.dir / "backups").iterdir())
        self.assertEqual(names, ["spendmax-20261221-090200.db", "spendmax-20261221-090300.db"])

    def test_missing_database(self):
        with self.assertRaises(FileNotFoundError):
            backup.backup(self.dir / "nope.db", self.dir / "backups")


if __name__ == "__main__":
    unittest.main()
