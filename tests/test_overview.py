import datetime as dt
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from fastapi.testclient import TestClient

from spendmax import bills, cash, categories, db, link, overview, rewards
from spendmax.errors import NotFound, UserError
from spendmax.plaid_gateway import AccountInfo, PlaidGateway
from spendmax.web import create_app
from tests.fakes import FakeGateway

ACCOUNTS = [AccountInfo("chk", "Checking", None, "depository", "checking"),
            AccountInfo("sav", "Savings", None, "depository", "savings"),
            AccountInfo("vault", "Taxes", None, "depository", "cash management"),
            AccountInfo("cc", "Card", None, "credit", "credit card")]
WED = dt.date(2026, 12, 23)


class OverviewCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.gw = FakeGateway(accounts=ACCOUNTS)
        link.save_item(self.conn, self.gw, "public-1")
        self.delivery = categories.create_category(self.conn, "Delivery", kind="income")
        self.id = {r["plaid_account_id"]: r["id"] for r in self.conn.execute("SELECT * FROM accounts")}
        self.gw.cash = {"chk": 12000, "sav": 41000, "vault": 900000}

    def choose(self):
        cash.choose(self.conn, [self.id["chk"], self.id["sav"]], self.id["sav"], self.delivery)

    def summary(self, today=WED):
        return cash.summary(self.conn, today)


class BalanceTests(OverviewCase):
    def test_only_chosen_accounts_count(self):
        self.choose()
        self.assertEqual(cash.refresh(self.conn, self.gw, "2026-12-23"), [])
        s = self.summary()
        self.assertEqual(s["cash"], {"cents": 53000, "as_of": "2026-12-23", "accounts": ["Checking", "Savings"]})
        self.assertEqual((s["buffer"]["cents"], s["buffer"]["target_cents"]), (41000, 50000))

    def test_missing_balance_or_no_choice_shows_nothing_not_a_partial_total(self):
        self.assertIsNone(self.summary()["cash"]["cents"])
        self.choose()
        self.gw.cash = {"chk": 12000, "sav": None}
        cash.refresh(self.conn, self.gw)
        self.assertIsNone(self.summary()["cash"]["cents"])

    def test_failed_bank_keeps_the_old_balance_and_date(self):
        self.choose()
        cash.refresh(self.conn, self.gw, "2026-12-20")
        self.gw.balance_error = "ITEM_LOGIN_REQUIRED"
        [error] = cash.refresh(self.conn, self.gw, "2026-12-23")
        self.assertEqual(error["error"], "ITEM_LOGIN_REQUIRED")
        self.assertEqual((self.summary()["cash"]["cents"], self.summary()["cash"]["as_of"]), (53000, "2026-12-20"))

    def test_balances_survive_the_next_transaction_sync(self):
        self.choose()
        cash.refresh(self.conn, self.gw)
        link.upsert_accounts(self.conn, 1, ACCOUNTS)
        self.assertEqual(self.summary()["cash"]["cents"], 53000)

    def test_cards_and_expense_categories_cannot_be_chosen(self):
        food = categories.create_category(self.conn, "Food")
        for args in (([self.id["cc"]], None, None), ([], self.id["cc"], None), ([], None, food)):
            with self.subTest(args=args), self.assertRaises(UserError):
                cash.choose(self.conn, *args)

    def test_gateway_reads_bank_accounts_and_loans_only(self):
        accounts = [NS(account_id="a", type="depository", balances=NS(current=12.34)),
                    NS(account_id="b", type="credit", balances=NS(current=99.0)),
                    NS(account_id="l", type="loan", balances=NS(current=500.0)),
                    NS(account_id="i", type="investment", balances=NS(current=7.0))]
        gateway = PlaidGateway(NS(accounts=NS(get=lambda access_token: NS(accounts=accounts))))
        self.assertEqual(gateway.get_account_balances("fake"), {"a": 1234, "l": 50000})


class DeliveryTests(OverviewCase):
    def add(self, date, cents, category_id):
        n = self.conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, category_id, category_manual)"
            " VALUES (?, ?, ?, 'x', ?, ?, 1)", (self.id["chk"], f"t{n}", date, cents, category_id))

    def test_week_runs_monday_to_sunday(self):
        self.choose()
        other = categories.create_category(self.conn, "Paycheck", kind="income")
        for date in ("2026-12-20", "2026-12-21", "2026-12-27", "2026-12-28"):  # Sun, Mon, Sun, Mon
            self.add(date, -10000, self.delivery)
        self.add("2026-12-22", -50000, other)
        self.add("2026-12-22", -70000, None)
        for today in (dt.date(2026, 12, 21), WED, dt.date(2026, 12, 27)):
            self.assertEqual(self.summary(today)["delivery"]["cents"], 20000, today)
        d = self.summary()["delivery"]
        self.assertEqual((d["start"], d["end"], d["days_left"]), ("2026-12-21", "2026-12-27", 5))
        self.assertEqual(cash.week_of(dt.date(2027, 1, 1)), (dt.date(2026, 12, 28), dt.date(2027, 1, 3)))

    def test_no_category_chosen_is_unknown_not_zero(self):
        self.assertIsNone(self.summary()["delivery"]["cents"])

    def test_target_defaults_and_can_be_changed(self):
        self.assertEqual(self.summary()["delivery"]["target_cents"], 100000)
        cash.set_target(self.conn, "delivery_target_cents", 80000)
        self.assertEqual(self.summary()["delivery"]["target_cents"], 80000)
        for key, cents in (("delivery_target_cents", 0), ("plaid_env", 5)):
            with self.subTest(key=key), self.assertRaises(UserError):
                cash.set_target(self.conn, key, cents)


class ProgressTests(OverviewCase):
    def test_percent_of_target(self):
        for cents, target, percent in ((0, 50000, 0), (21000, 50000, 42), (49999, 50000, 99), (50000, 50000, 100),
                                       (75000, 50000, 150), (-100, 50000, 0), (None, 50000, None)):
            with self.subTest(cents=cents):
                self.assertEqual(cash._progress(cents, target), {"target_cents": target, "percent": percent})

    def test_overview_percentages_follow_the_target(self):
        self.choose()
        cash.refresh(self.conn, self.gw)
        self.assertEqual((self.summary()["buffer"]["percent"], self.summary()["delivery"]["percent"]), (82, 0))
        cash.set_target(self.conn, "buffer_target_cents", 82000)
        self.assertEqual(self.summary()["buffer"]["percent"], 50)


class BillTests(OverviewCase):
    def test_next_due_across_month_ends(self):
        for day, today, due in ((23, "2026-12-23", "2026-12-23"), (22, "2026-12-23", "2027-01-22"),
                                (31, "2027-02-10", "2027-02-28"), (31, "2028-02-10", "2028-02-29"),
                                (30, "2027-02-28", "2027-02-28"), (31, "2026-11-30", "2026-11-30"), (1, "2026-11-30", "2026-12-01")):
            with self.subTest(day=day, today=today):
                self.assertEqual(bills.next_due(day, dt.date.fromisoformat(today)).isoformat(), due)

    def test_due_soon_is_fourteen_days_inclusive(self):
        card = rewards.create_card(self.conn, "Gold")
        bills.save_bill(self.conn, "Gold minimum", 4000, 6, card)      # Jan 6, day 14
        bills.save_bill(self.conn, "Too late", 999, 7)                 # Jan 7, day 15
        bills.save_bill(self.conn, "Yesterday", 999, 22)
        bills.save_bill(self.conn, "Phone", 8000, 23)
        o = overview.overview(self.conn, "2026-12", WED)
        self.assertEqual([(b["name"], b["due"], b["card_name"]) for b in o["due"]["bills"]],
                         [("Phone", "2026-12-23", None), ("Gold minimum", "2027-01-06", "Gold")])
        self.assertEqual((o["due"]["total_cents"], len(o["bills"])), (12000, 4))

    def test_due_total_splits_must_pay_from_balances(self):
        for n, (kind, cents) in enumerate((("minimum", 100), ("fixed", 20), ("statement", 3000), ("adjusted", 400))):
            bills.save_bill(self.conn, kind, cents, 24 + n, payment_type=kind)
        bills.save_bill(self.conn, "not due yet", 99999, 20, payment_type="minimum")
        due = overview.overview(self.conn, "2026-12", WED)["due"]
        self.assertEqual((due["total_cents"], due["must_pay_cents"], due["balances_cents"]), (3520, 120, 3400))
        self.assertEqual([b["payment_type"] for b in due["bills"]], ["minimum", "fixed", "statement", "adjusted"])
        with self.assertRaises(UserError):
            bills.save_bill(self.conn, "x", 1, 1, payment_type="whatever")

    def test_safe_to_spend_is_cash_minus_must_pay(self):
        self.choose()
        cash.refresh(self.conn, self.gw, "2026-12-23")  # 530.00
        safe = lambda: overview.overview(self.conn, "2026-12", WED)["safe_to_spend_cents"]
        self.assertEqual(safe(), 53000)
        bills.save_bill(self.conn, "Phone", 8000, 24)
        bills.save_bill(self.conn, "Card minimum", 4000, 6, payment_type="minimum")   # day 14, counts
        bills.save_bill(self.conn, "Next month", 99900, 7)                            # day 15, doesn't
        bills.save_bill(self.conn, "Statement", 99900, 24, payment_type="statement")  # avoids interest, not must-pay
        self.assertEqual(safe(), 41000)
        bills.save_bill(self.conn, "Rent", 90000, 1)
        self.assertEqual(safe(), -49000)

    def test_safe_to_spend_is_unknown_without_a_balance(self):
        bills.save_bill(self.conn, "Phone", 8000, 24)
        self.assertIsNone(overview.overview(self.conn, "2026-12", WED)["safe_to_spend_cents"])

    def test_edit_validate_and_delete(self):
        bill = bills.save_bill(self.conn, "Phone", 8000, 23)
        bills.save_bill(self.conn, "Phone", 8500, 24, None, bill)
        self.assertEqual([(b["amount_cents"], b["due_day"]) for b in bills.list_bills(self.conn)], [(8500, 24)])
        for bad in ((" ", 1, 1), ("x", 0, 1), ("x", 1, 0), ("x", 1, 32)):
            with self.subTest(bad=bad), self.assertRaises(UserError):
                bills.save_bill(self.conn, *bad)
        with self.assertRaises(NotFound):
            bills.save_bill(self.conn, "x", 1, 1, 999)
        bills.delete_bill(self.conn, bill)
        with self.assertRaises(NotFound):
            bills.delete_bill(self.conn, bill)


class OverviewApiTests(unittest.TestCase):
    def test_pages_and_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            gw = FakeGateway()
            gw.cash = {"acct-chk": 45000}
            with TestClient(create_app(gw, Path(tmp) / "o.db"), base_url="http://127.0.0.1") as c:
                for path in ("/", "/spending", "/static/charts.js"):
                    self.assertEqual(c.get(path).status_code, 200, path)
                c.post("/api/exchange", json={"public_token": "p"})
                pay = c.post("/api/categories", json={"name": "Delivery", "kind": "income"}).json()["id"]
                self.assertEqual(c.post("/api/sync").json()["balance_errors"], [])
                body = {"cash_account_ids": [1], "buffer_account_id": 1, "delivery_category_id": pay}
                self.assertEqual(c.put("/api/overview-choices", json=body).status_code, 200)
                self.assertEqual(c.put("/api/targets/delivery_target_cents", json={"amount": "$1,250"}).status_code, 200)
                self.assertEqual(c.put("/api/targets/delivery_target_cents", json={"amount": ""}).status_code, 400)
                bill = c.post("/api/bills", json={"name": "Phone", "amount": "80", "due_day": 1, "payment_type": "fixed", "amount_source": "manual"}).json()["id"]
                self.assertEqual(c.put(f"/api/bills/{bill}", json={"name": "Phone", "amount": "81", "due_day": 1, "payment_type": "minimum", "amount_source": "manual"}).status_code, 200)
                # Leaving the type or source out is refused, so an edit can never reset it by accident.
                self.assertEqual(c.put(f"/api/bills/{bill}", json={"name": "Phone", "amount": "81", "due_day": 1}).status_code, 422)
                self.assertEqual(c.put(f"/api/bills/{bill}", json={"name": "Phone", "amount": "81", "due_day": 1, "payment_type": "fixed"}).status_code, 422)
                o = c.get("/api/overview/2026-12").json()
                self.assertEqual((o["cash"]["cents"], o["buffer"]["cents"], o["delivery"]["target_cents"], o["bills"][0]["payment_type"]),
                                 (45000, 45000, 125000, "minimum"))
                self.assertEqual(c.delete(f"/api/bills/{bill}").status_code, 200)
                self.assertEqual(c.get("/api/overview/nope").status_code, 400)
                self.assertEqual(c.put("/api/targets/buffer_target_cents", json={"amount": "1"},
                                       headers={"Origin": "https://evil.example"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
