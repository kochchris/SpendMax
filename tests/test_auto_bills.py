"""Statement bills that follow their card's current balance. All data is fake."""

import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import bills, card_balances, cash, db, link, overview, rewards, sync
from spendmax.errors import UserError
from spendmax.plaid_gateway import AccountInfo, PlaidError
from spendmax.web import create_app
from tests.fakes import FakeGateway

TODAY = dt.date(2026, 12, 25)
ACCOUNTS = [AccountInfo("chk", "Checking", None, "depository", "checking"),
            AccountInfo("cc", "Fake Card", None, "credit", "credit card")]


class AutoBillCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.gw = FakeGateway(accounts=ACCOUNTS)
        link.save_item(self.conn, self.gw, "public-1")
        ids = {r["plaid_account_id"]: r["id"] for r in self.conn.execute("SELECT * FROM accounts")}
        cash.choose(self.conn, [ids["chk"]], None, None)
        self.card = rewards.create_card(self.conn, "Fake Card", account_id=ids["cc"])
        self.gw.cash = {"chk": 200000}

    def save(self, cents=50000, kind="statement", source="current", card="linked", bill_id=None):
        return bills.save_bill(self.conn, "Card bill", cents, 28, self.card if card == "linked" else card, bill_id, kind, source)

    def balance(self, cents, date="2026-12-23"):
        self.gw.balances = {"cc": (cents, 500000)}
        card_balances.refresh(self.conn, self.gw, date)

    def bill(self, today=TODAY):
        [b] = bills.list_bills(self.conn, today)
        return b


class ResolveTests(AutoBillCase):
    def test_current_balance_is_used_and_the_typed_amount_kept(self):
        self.save()
        self.balance(75000)
        b = self.bill()
        self.assertEqual((b["amount_cents"], b["manual_cents"]), (75000, 50000))
        self.assertEqual(b["auto"], {"as_of": "2026-12-23", "problem": None})

    def test_manual_is_the_default_and_always_wins(self):
        self.balance(75000)
        bill = bills.save_bill(self.conn, "Card bill", 50000, 28, self.card, payment_type="statement")
        self.assertEqual((self.bill()["amount_cents"], self.bill()["auto"]), (50000, None))
        self.save(bill_id=bill)
        self.assertEqual(self.bill()["amount_cents"], 75000)
        self.save(cents=60000, source="manual", bill_id=bill)
        self.assertEqual((self.bill()["amount_cents"], self.bill()["auto"]), (60000, None))

    def test_no_usable_balance_falls_back_and_says_why(self):
        self.save()
        self.assertEqual((self.bill()["amount_cents"], self.bill()["auto"]["problem"]), (50000, "missing"))
        for cents in (0, -1500):
            self.balance(cents)
            self.assertEqual((self.bill()["amount_cents"], self.bill()["auto"]["problem"]), (50000, "nothing_owed"))
        self.balance(75000)
        rewards.update_card(self.conn, self.card, account_id=None)
        self.assertEqual((self.bill()["amount_cents"], self.bill()["auto"]["problem"]), (50000, "not_linked"))
        rewards.delete_card(self.conn, self.card)
        self.assertEqual((self.bill()["amount_cents"], self.bill()["auto"]["problem"]), (50000, "not_linked"))

    def test_stale_after_seven_days(self):
        self.save()
        self.balance(75000, "2026-12-18")
        self.assertEqual((self.bill()["amount_cents"], self.bill()["auto"]["problem"]), (75000, None))  # day 7
        late = self.bill(TODAY + dt.timedelta(days=1))
        self.assertEqual((late["amount_cents"], late["auto"]), (50000, {"as_of": "2026-12-18", "problem": "stale"}))

    def test_only_statement_bills_on_linked_cards(self):
        for kind in ("adjusted", "minimum", "fixed"):
            with self.subTest(kind=kind), self.assertRaises(UserError):
                self.save(kind=kind)
        unlinked = rewards.create_card(self.conn, "Unlinked")
        for card in (None, unlinked):
            with self.subTest(card=card), self.assertRaises(UserError):
                self.save(card=card)
        with self.assertRaises(UserError):
            self.save(source="whatever")
        bill = self.save()
        with self.assertRaises(UserError):
            self.save(kind="adjusted", bill_id=bill)
        with self.assertRaises(sqlite3.IntegrityError):  # the database refuses it too
            self.conn.execute("UPDATE bills SET payment_type = 'adjusted'")
        self.save(kind="adjusted", source="manual", bill_id=bill)
        self.assertIsNone(self.bill()["auto"])


class OverviewTests(AutoBillCase):
    def test_totals_use_the_resolved_amount(self):
        cash.refresh(self.conn, self.gw)
        self.save()
        bills.save_bill(self.conn, "Phone", 2500, 27)
        self.balance(75000)
        o = overview.overview(self.conn, "2026-12", TODAY)
        self.assertEqual((o["due"]["total_cents"], o["due"]["balances_cents"], o["due"]["must_pay_cents"]), (77500, 75000, 2500))
        self.assertEqual(o["safe_to_spend_cents"], 197500)  # card balances aren't must-pay
        o = overview.overview(self.conn, "2026-12", TODAY + dt.timedelta(days=2))
        self.assertEqual(o["due"]["total_cents"], 77500)
        self.balance(75000, "2026-12-10")
        o = overview.overview(self.conn, "2026-12", TODAY)
        self.assertEqual((o["due"]["total_cents"], len(o["due"]["bills"])), (52500, 2))


class SyncTests(unittest.TestCase):
    def test_sync_updates_the_bill_and_a_balance_failure_does_not_break_it(self):
        gw = FakeGateway(accounts=ACCOUNTS)
        gw.cash, gw.balances = {"chk": 200000}, {"cc": (75000, None)}
        with tempfile.TemporaryDirectory() as tmp, TestClient(create_app(gw, Path(tmp) / "b.db"), base_url="http://127.0.0.1") as c:
            c.post("/api/exchange", json={"public_token": "p"})
            card = c.post("/api/cards", json={"name": "Fake Card", "account_id": 2}).json()["id"]
            body = {"name": "Card bill", "amount": "500", "due_day": 28, "card_id": card, "payment_type": "statement", "amount_source": "current"}
            self.assertEqual(c.post("/api/bills", json=body).status_code, 200)
            self.assertEqual(c.post("/api/bills", json=body | {"payment_type": "adjusted"}).status_code, 400)
            bill = lambda: c.get("/api/overview/2026-12").json()["bills"][0]
            self.assertEqual(bill()["amount_cents"], 50000)
            self.assertEqual(c.post("/api/sync").json()["balance_errors"], [])
            self.assertEqual(bill()["amount_cents"], 75000)

            for error, code in ((PlaidError("ITEM_LOGIN_REQUIRED"), "ITEM_LOGIN_REQUIRED"), (ValueError("odd data"), "ValueError")):
                with self.subTest(code=code), mock.patch.object(gw, "get_card_balances", side_effect=error), \
                        self.assertLogs("spendmax.card_balances") as logs:
                    res = c.post("/api/sync")
                    self.assertEqual((res.status_code, res.json()["results"][0]["error"]), (200, None))
                    self.assertEqual([e["error"] for e in res.json()["balance_errors"]], [code])
                    self.assertNotIn("odd data", "".join(logs.output))
                    self.assertEqual(c.get("/api/items").json()["sync"]["state"], "ok")
                    self.assertEqual(bill()["amount_cents"], 75000)  # last known, still fresh

    def test_a_bank_that_fails_twice_is_reported_once(self):
        conn = db.init_db(":memory:")
        self.addCleanup(conn.close)
        gw = FakeGateway(accounts=ACCOUNTS)
        link.save_item(conn, gw, "p")
        rewards.create_card(conn, "Fake Card", account_id=2)
        gw.balance_error = "ITEM_LOGIN_REQUIRED"
        with self.assertLogs("spendmax.card_balances"):
            self.assertEqual(len(sync.refresh_balances(conn, gw)), 1)


class MigrationTests(unittest.TestCase):
    def test_existing_bills_stay_manual(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:9]), mock.patch.object(db, "SCHEMA_VERSION", 9):
                conn = db.init_db(path)
            conn.execute("INSERT INTO bills (name, amount_cents, due_day, payment_type) VALUES ('Old', 4200, 5, 'statement')")
            conn.close()
            conn = db.init_db(path)
            [b] = bills.list_bills(conn, TODAY)
            conn.close()
            self.assertEqual((b["amount_cents"], b["amount_source"], b["auto"]), (4200, "manual", None))


if __name__ == "__main__":
    unittest.main()
