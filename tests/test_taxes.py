"""Tax set-aside. Every deposit and balance here is made up."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from spendmax import cash, categories, db, link, overview, taxes
from spendmax.errors import UserError
from spendmax.plaid_gateway import AccountInfo
from spendmax.web import create_app
from tests.fakes import FakeGateway
from tests.test_phone import ME, VIA

ACCOUNTS = [AccountInfo("chk", "Checking", None, "depository", "checking"), AccountInfo("vault", "Fake Vault", None, "depository", "savings"),
            AccountInfo("cc", "Card", None, "credit", "credit card")]
TODAY = dt.date(2026, 12, 23)


class TaxCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        link.save_item(self.conn, FakeGateway(accounts=ACCOUNTS), "public-1")
        self.ids = {r["plaid_account_id"]: r["id"] for r in self.conn.execute("SELECT * FROM accounts")}
        self.delivery = categories.create_category(self.conn, "Delivery", kind="income")
        cash.choose(self.conn, [self.ids["chk"]], None, self.delivery)
        taxes.choose_vault(self.conn, self.ids["vault"])
        self.vault(0)

    def vault(self, cents):
        self.conn.execute("UPDATE accounts SET balance_cents = ?, balance_date = '2026-12-22' WHERE plaid_account_id = 'vault'", (cents,))

    def deposit(self, date, cents, category="delivery", account="chk"):
        n = self.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        self.conn.execute("INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, category_id) VALUES (?, ?, ?, 'x', ?, ?)",
                          (self.ids[account], f"t{n}", date, -cents, self.delivery if category == "delivery" else category))

    def summary(self, today=TODAY):
        return taxes.summary(self.conn, today)


class MathTests(TaxCase):
    def test_set_aside_rounds_up_and_ignores_losses(self):
        self.assertEqual([taxes.set_aside(c) for c in (10000, 1, 5, 6, 0, -500)], [2000, 1, 1, 2, 0, 0])

    def test_year_to_date_counts_delivery_this_year_only(self):
        other = categories.create_category(self.conn, "Paycheck", kind="income")
        self.deposit("2025-12-31", 99900)
        self.deposit("2026-01-01", 10000)
        self.deposit("2026-12-23", 5000)
        self.deposit("2026-12-24", 77700)   # after today
        self.deposit("2026-06-01", 88800, other)
        self.deposit("2026-06-02", -1000)   # taken back
        [y] = self.summary()["years"]
        self.assertEqual((y["income_cents"], y["owed_cents"]), (14000, 2800))

    def test_weeks_run_monday_to_sunday_newest_first(self):
        for date in ("2026-12-13", "2026-12-14", "2026-12-20", "2026-12-21"):  # Sun, Mon, Sun, Mon
            self.deposit(date, 10000)
        self.assertEqual([(w["start"], w["income_cents"], w["owed_cents"]) for w in self.summary()["years"][0]["weeks"]],
                         [("2026-12-21", 10000, 2000), ("2026-12-14", 20000, 4000), ("2026-12-07", 10000, 2000)])

    def test_move_amount_against_the_vault_never_negative(self):
        self.deposit("2026-12-01", 100000)
        for saved, move in ((0, 20000), (15000, 5000), (20000, 0), (90000, 0)):
            self.vault(saved)
            self.assertEqual(self.summary()["move_cents"], move, saved)

    def test_unknown_is_not_zero(self):
        self.deposit("2026-12-01", 100000)
        self.vault(None)
        self.assertIsNone(self.summary()["move_cents"])
        taxes.choose_vault(self.conn, None)
        self.assertEqual((self.summary()["vault"], self.summary()["move_cents"], self.summary()["owed_cents"]), (None, None, 20000))
        cash.choose(self.conn, [], None, None)
        self.assertEqual((self.summary()["category"], self.summary()["owed_cents"]), (None, None))

    def test_last_year_counts_until_april_15(self):
        self.deposit("2026-11-01", 100000)
        self.deposit("2027-01-05", 10000)
        self.assertEqual(self.summary(dt.date(2027, 1, 1))["move_cents"], 20000)
        spring = self.summary(dt.date(2027, 4, 15))
        self.assertEqual(([y["year"] for y in spring["years"]], spring["move_cents"]), ([2027, 2026], 22000))
        after = self.summary(dt.date(2027, 4, 16))
        self.assertEqual(([y["year"] for y in after["years"]], after["move_cents"]), ([2027], 2000))


class CoverageTests(TaxCase):
    def coverage(self):
        return self.summary()["years"][0]["coverage"]

    def test_late_history_is_partial_and_dated(self):
        self.deposit("2026-12-05", 10000)
        self.assertEqual(self.coverage(), {"first_deposit": "2026-12-05", "history_from": "2026-12-05", "unfiled_deposits": 0, "partial": True})

    def test_unfiled_deposits_make_it_partial(self):
        self.deposit("2025-12-30", 1, None)
        self.deposit("2026-01-01", 10000)
        self.assertEqual(self.coverage(), {"first_deposit": "2026-01-01", "history_from": None, "unfiled_deposits": 0, "partial": False})
        self.deposit("2026-05-01", 5000, None)
        self.deposit("2026-05-01", 5000, None, account="cc")  # a card refund isn't a deposit
        self.deposit("2026-05-01", -5000, None)               # nor is money going out
        self.assertEqual((self.coverage()["unfiled_deposits"], self.coverage()["partial"]), (1, True))

    def test_no_deposits_yet_is_partial(self):
        self.assertEqual((self.coverage()["first_deposit"], self.coverage()["partial"]), (None, True))


class VaultTests(TaxCase):
    def test_only_bank_accounts_and_never_a_reused_row(self):
        for bad in (self.ids["cc"], 999):
            with self.assertRaises(UserError):
                taxes.choose_vault(self.conn, bad)
        self.assertEqual(taxes.vault(self.conn)["name"], "Fake Vault")
        self.conn.execute("UPDATE accounts SET plaid_account_id = 'another' WHERE plaid_account_id = 'vault'")
        self.assertIsNone(taxes.vault(self.conn))

    def test_overview_includes_it_and_the_vault_is_not_cash(self):
        self.vault(500000)
        o = overview.overview(self.conn, "2026-12", TODAY)
        self.assertEqual(o["taxes"]["vault"]["name"], "Fake Vault")
        self.assertEqual(o["cash"]["accounts"], ["Checking"])


class ApiTests(unittest.TestCase):
    def test_picker_saves_on_the_mac_and_older_requests_leave_it_alone(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(accounts=ACCOUNTS), Path(tmp) / "t.db", phone=ME), base_url="http://127.0.0.1") as c:
            c.post("/api/exchange", json={"public_token": "p"})
            body = {"cash_account_ids": [1], "buffer_account_id": None, "delivery_category_id": None}
            vault = lambda: (c.get("/api/overview/2026-12", headers=VIA).json()["taxes"]["vault"] or {}).get("id")
            self.assertEqual(c.put("/api/overview-choices", json=body | {"tax_vault_account_id": 2}, headers=VIA).status_code, 403)
            self.assertIsNone(vault())
            self.assertEqual(c.put("/api/overview-choices", json=body | {"tax_vault_account_id": 2}).status_code, 200)
            c.put("/api/overview-choices", json=body)
            self.assertEqual(vault(), 2)
            self.assertEqual(c.put("/api/overview-choices", json=body | {"tax_vault_account_id": 3}).status_code, 400)
            c.put("/api/overview-choices", json=body | {"tax_vault_account_id": None})
            self.assertIsNone(vault())


if __name__ == "__main__":
    unittest.main()
