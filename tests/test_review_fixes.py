"""Regressions found in the pre-go-live review."""

import contextlib
import io
import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from spendmax import categories, config, db, link, rewards, spending, sync, web
from spendmax.errors import UserError
from spendmax.plaid_gateway import PlaidError, PlaidGateway
from tests.fakes import FakeGateway, without_proxy


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "x.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_connection_can_move_between_threads(self):
        # FastAPI may open, use and close one request's connection on different threads.
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        with ThreadPoolExecutor(1) as pool:
            self.assertEqual(pool.submit(lambda: conn.execute("SELECT 1").fetchone()[0]).result(), 1)

    def test_parallel_requests_all_succeed(self):
        paths = ["/api/spending/2026-12", "/api/categories", "/api/items"] * 30
        with TestClient(web.create_app(FakeGateway(), self.path), base_url="http://127.0.0.1",
                        raise_server_exceptions=False) as client:
            with ThreadPoolExecutor(3) as pool:
                codes = set(pool.map(lambda p: client.get(p).status_code, paths))
        self.assertEqual(codes, {200})

    def test_database_is_never_readable_by_others(self):
        modes = []
        real_connect = db.connect

        def spy(path=None):
            modes.append(stat.S_IMODE(os.stat(path).st_mode))
            return real_connect(path)

        with mock.patch.object(db, "connect", spy):
            db.init_db(self.path).close()
        self.assertEqual(modes, [0o600])


class GatewayTests(unittest.TestCase):
    def test_new_links_request_two_years_of_history(self):
        seen = {}
        gw = PlaidGateway(SimpleNamespace(link=SimpleNamespace(
            create_token=lambda **kw: seen.update(kw) or SimpleNamespace(link_token="t"))))
        gw.create_link_token()
        self.assertEqual(seen["transactions"], {"days_requested": 730})
        seen.clear()
        gw.create_link_token(access_token="access-x")
        self.assertNotIn("transactions", seen)

    def test_network_failure_becomes_plaid_error(self):
        def down(**_):
            raise httpx.ConnectError("down")

        with self.assertRaises(PlaidError) as ctx:
            PlaidGateway(SimpleNamespace(item=SimpleNamespace(remove=down))).remove_item("access-x")
        self.assertEqual(ctx.exception.code, "NETWORK_ERROR")


class SyncIsolationTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)

    def test_one_failing_item_does_not_stop_the_next(self):
        link.save_item(self.conn, FakeGateway(), "public-1")
        link.save_item(self.conn, FakeGateway(item_id="item-2", accounts=[]), "public-2")
        for error, recorded in ((PlaidError("NETWORK_ERROR"), "NETWORK_ERROR"),
                                (ValueError("private detail 1.005"), "ValueError")):
            with self.subTest(recorded=recorded):
                gw = FakeGateway(accounts=[])
                good_page = gw.sync_transactions("x", None)
                gw.sync_transactions = mock.Mock(side_effect=[error, good_page])
                sync.sync_all(self.conn, gw)
                self.assertEqual([i.last_sync_error for i in link.list_items(self.conn)], [recorded, None])

    def test_sync_fills_in_missing_institution_name(self):
        with self.assertRaises(PlaidError):
            link.save_item(self.conn, FakeGateway(fail_accounts=True), "public-1")
        sync.sync_all(self.conn, FakeGateway(fail_accounts=True))  # still failing: sync itself is fine
        [item] = link.list_items(self.conn)
        self.assertEqual((item.institution_name, item.last_sync_error), (None, None))
        sync.sync_all(self.conn, FakeGateway())
        self.assertEqual(link.list_items(self.conn)[0].institution_name, "First Platypus Bank")


class ArchivedCategoryTests(unittest.TestCase):
    def test_archiving_surfaces_spending_and_restoring_refiles_it(self):
        conn = db.init_db(":memory:")
        self.addCleanup(conn.close)
        link.save_item(conn, FakeGateway(), "public-1")
        categories.seed_defaults(conn)
        groceries = next(c["id"] for c in categories.list_categories(conn) if c["name"] == "Groceries")
        for tid in ("ruled", "pinned"):
            conn.execute(
                "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
                " VALUES (1, ?, '2026-12-01', 'x', 5000, 'FOOD_AND_DRINK_GROCERIES')", (tid,))
        categories.apply_rules(conn)
        categories.set_transaction_category(conn, 2, groceries)

        def filed():
            return [r[0] for r in conn.execute("SELECT category_id FROM transactions ORDER BY id")]

        categories.update_category(conn, groceries, archived=True)
        # Uncategorized, not silently moved to the broader FOOD_AND_DRINK rule (Dining Out).
        self.assertEqual(filed(), [None, groceries])
        self.assertEqual(spending.uncategorized(conn, "2026-12")["out_cents"], 5000)
        categories.update_category(conn, groceries, archived=False)
        self.assertEqual(filed(), [groceries, groceries])


class CardValidationTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.card = rewards.create_card(self.conn, "Gold")
        rewards.add_rule(self.conn, self.card, None, 500, 100, "month")

    def test_bad_date_rejected(self):
        for bad in ("junk", "2026-13-01"):
            with self.subTest(bad=bad), self.assertRaises(UserError):
                rewards.best_cards(self.conn, None, 100, bad)

    def test_compact_date_is_normalized(self):
        # date.fromisoformat also accepts 20261210, which would break text comparisons.
        self.assertEqual(rewards.best_cards(self.conn, None, 100, "20261210"),
                         rewards.best_cards(self.conn, None, 100, "2026-12-10"))

    def test_update_validates_like_create(self):
        for bad in ({"name": " "}, {"name": "x" * 61}, {"annual_fee_cents": -1}, {"cents_per_point_x100": 0}):
            with self.subTest(bad=bad), self.assertRaises(UserError):
                rewards.update_card(self.conn, self.card, **bad)
        rewards.update_card(self.conn, self.card, name=" Platinum ")
        self.assertEqual(rewards.list_cards(self.conn)[0]["name"], "Platinum")


class LauncherTests(unittest.TestCase):
    def run_main(self, *argv, **load):
        cfg = config.Config("fake-id", "fake-secret")
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"SPENDMAX_DB": str(Path(tmp) / "x.db")}), \
                mock.patch("spendmax.config.load_config", **(load or {"return_value": cfg})), \
                mock.patch("spendmax.config.env_file_warning", return_value=None), \
                mock.patch.object(threading, "Timer") as timer, \
                mock.patch("uvicorn.run") as run, contextlib.redirect_stdout(io.StringIO()):
            try:
                web.main(list(argv))
            finally:
                self.timer, self.run_server = timer, run

    @without_proxy()
    def test_browser_flag_and_port(self):
        self.run_main("--port=8123")
        self.assertEqual(self.timer.call_args.kwargs["args"], ["http://127.0.0.1:8123/"])
        self.assertEqual(self.run_server.call_args.kwargs["port"], 8123)
        self.run_main("--no-browser")
        self.timer.assert_not_called()

    def test_config_error_is_one_line_and_opens_nothing(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_main(side_effect=config.ConfigError("Missing required settings"))
        self.assertIn("Missing required settings", str(ctx.exception))
        self.timer.assert_not_called()

    def test_env_file_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            self.assertIsNone(config.env_file_warning(env))
            env.touch()
            env.chmod(0o644)
            self.assertIn("chmod 600", config.env_file_warning(env))
            env.chmod(0o600)
            self.assertIsNone(config.env_file_warning(env))


if __name__ == "__main__":
    unittest.main()
