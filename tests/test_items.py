import datetime as dt
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from spendmax import db, link, sync
from spendmax.errors import NotFound
from spendmax.plaid_gateway import PlaidError, PlaidGateway
from spendmax.web import create_app
from tests.fakes import FakeGateway


class ItemLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.gw = FakeGateway()
        self.item = link.save_item(self.conn, self.gw, "public-1")

    def tearDown(self):
        self.conn.close()

    def count(self, table):
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_sync_records_success_then_failure(self):
        sync.sync_all(self.conn, self.gw)
        [item] = link.list_items(self.conn)
        self.assertIsNotNone(item.last_synced_at)
        self.assertIsNone(item.last_sync_error)
        first_sync = item.last_synced_at

        self.gw.sync_transactions = lambda *a: (_ for _ in ()).throw(PlaidError("ITEM_LOGIN_REQUIRED"))
        sync.sync_all(self.conn, self.gw)
        [item] = link.list_items(self.conn)
        self.assertEqual(item.last_sync_error, "ITEM_LOGIN_REQUIRED")
        self.assertEqual(item.last_synced_at, first_sync)  # last *successful* sync kept

    def test_sync_updates_the_last_synced_time(self):
        self.assertEqual(link.sync_status(link.list_items(self.conn)), {"last_synced_at": None, "state": "never"})
        self.conn.execute("UPDATE plaid_items SET last_synced_at = '2026-12-01T00:00:00Z'")
        self.assertEqual(link.sync_status(link.list_items(self.conn))["state"], "stale")
        before = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        sync.sync_all(self.conn, self.gw)
        status = link.sync_status(link.list_items(self.conn))
        self.assertGreaterEqual(dt.datetime.fromisoformat(status["last_synced_at"]), before)
        self.assertEqual(status["state"], "ok")

    def test_sync_status_goes_by_the_worst_bank(self):
        now = dt.datetime(2026, 12, 25, 12, tzinfo=dt.timezone.utc)
        item = lambda at, error=None: link.LinkedItem(1, "Bank", [], at, error)
        fresh, edge, old = "2026-12-25T11:00:00Z", "2026-12-24T12:00:00Z", "2026-12-24T11:59:59Z"
        for items, state, at in (([item(fresh)], "ok", fresh), ([item(fresh), item(edge)], "ok", edge),
                                 ([item(fresh), item(old)], "stale", old), ([item(fresh), item(None)], "never", None),
                                 ([item(old), item(fresh, "ITEM_LOGIN_REQUIRED")], "failed", old)):
            with self.subTest(state=state, at=at):
                self.assertEqual(link.sync_status(items, now), {"last_synced_at": at, "state": state})
        self.assertIsNone(link.sync_status([], now))

    def test_update_mode_token_uses_items_access_token(self):
        self.assertEqual(link.update_mode_token(self.conn, self.gw, self.item.id), "link-sandbox-update-fake")
        with self.assertRaises(NotFound):
            link.update_mode_token(self.conn, self.gw, 999)

    def test_remove_revokes_then_deletes_everything(self):
        self.conn.execute("INSERT INTO cards (name, account_id) VALUES ('Card', 2)")
        link.remove_item(self.conn, self.gw, self.item.id)
        self.assertEqual(self.gw.removed, ["access-sandbox-fake-1"])
        self.assertEqual((self.count("plaid_items"), self.count("accounts")), (0, 0))
        self.assertIsNone(self.conn.execute("SELECT account_id FROM cards").fetchone()[0])  # card kept, unlinked

    def test_remove_when_plaid_already_forgot_item(self):
        self.gw.remove_error = "ITEM_NOT_FOUND"
        link.remove_item(self.conn, self.gw, self.item.id)
        self.assertEqual(self.count("plaid_items"), 0)

    def test_remove_keeps_item_on_other_plaid_errors(self):
        self.gw.remove_error = "INTERNAL_SERVER_ERROR"
        with self.assertRaises(PlaidError):
            link.remove_item(self.conn, self.gw, self.item.id)
        self.assertEqual(self.count("plaid_items"), 1)


class GatewayLinkTokenTests(unittest.TestCase):
    def capture(self):
        seen = {}
        client = SimpleNamespace(link=SimpleNamespace(
            create_token=lambda **kw: seen.update(kw) or SimpleNamespace(link_token="t")))
        return PlaidGateway(client), seen

    def test_new_item_requests_transactions(self):
        gw, seen = self.capture()
        gw.create_link_token()
        self.assertEqual(seen["products"], ["transactions"])
        self.assertNotIn("access_token", seen)

    def test_update_mode_omits_products(self):
        gw, seen = self.capture()
        gw.create_link_token(access_token="access-x")
        self.assertEqual(seen["access_token"], "access-x")
        self.assertNotIn("products", seen)


class ItemApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = TestClient(create_app(FakeGateway(), Path(self.tmp.name) / "i.db"), base_url="http://127.0.0.1")
        self.item_id = self.client.post("/api/exchange", json={"public_token": "public-1"}).json()["item"]["id"]

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def test_status_update_token_and_delete(self):
        self.client.post("/api/sync")
        [item] = self.client.get("/api/items").json()["items"]
        self.assertIsNotNone(item["last_synced_at"])
        self.assertNotIn("access", str(item))
        res = self.client.post(f"/api/items/{self.item_id}/link-token")
        self.assertEqual(res.json(), {"link_token": "link-sandbox-update-fake"})
        self.assertEqual(self.client.delete(f"/api/items/{self.item_id}").status_code, 200)
        self.assertEqual(self.client.get("/api/items").json()["items"], [])
        self.assertEqual(self.client.delete(f"/api/items/{self.item_id}").status_code, 404)

    def test_delete_refused_cross_site(self):
        res = self.client.delete(f"/api/items/{self.item_id}", headers={"Origin": "https://evil.example"})
        self.assertEqual(res.status_code, 403)


if __name__ == "__main__":
    unittest.main()
