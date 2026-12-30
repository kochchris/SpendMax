"""The Debt page's math. Every card, loan and amount here is made up."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import cash, db, debt, history, link, rewards
from spendmax.errors import NotFound, UserError
from spendmax.plaid_gateway import AccountInfo
from spendmax.web import STATIC_DIR, create_app
from tests.fakes import ACCOUNTS, FakeGateway
from tests.test_phone import ME, VIA

TODAY = dt.date(2026, 12, 20)


class MathTests(unittest.TestCase):
    def test_utilization(self):
        for balance, limit, want in ((8900, 10000, 890), (8899, 10000, 889), (0, 10000, 0), (-500, 10000, 0),
                                     (12000, 10000, 1200), (5000, 0, None), (5000, None, None), (None, 10000, None)):
            with self.subTest(balance=balance, limit=limit):
                self.assertEqual(debt.utilization_x10(balance, limit), want)

    def test_paying_the_amount_gets_under_and_a_cent_less_does_not(self):
        for limit in (10000, 33333, 120050):
            for percent in debt.THRESHOLDS:
                with self.subTest(limit=limit, percent=percent):
                    pay = debt.to_get_under(limit, limit, percent)
                    self.assertLess((limit - pay) * 100, percent * limit)
                    self.assertGreaterEqual((limit - pay + 1) * 100, percent * limit)

    def test_threshold_edges(self):
        self.assertEqual(debt.to_get_under(8900, 10000, 89), 1)  # exactly at the line isn't under it
        self.assertEqual(debt.to_get_under(8899, 10000, 89), 0)
        self.assertEqual(debt.to_get_under(-100, 10000, 30), 0)
        for balance, limit in ((5000, 0), (5000, None), (None, 10000)):
            self.assertIsNone(debt.to_get_under(balance, limit, 30))

    def test_interest(self):
        self.assertEqual(debt.monthly_interest(120000, 2400), 2400)  # $1,200 at 24% is $24 a month
        self.assertEqual(debt.monthly_interest(1000, 2999), 25)      # 24.99 cents, to the nearest
        self.assertEqual(debt.monthly_interest(120000, 0), 0)
        self.assertEqual(debt.monthly_interest(-500, None), 0)
        self.assertIsNone(debt.monthly_interest(120000, None))
        self.assertIsNone(debt.monthly_interest(None, 2400))


class DebtCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        link.save_item(self.conn, FakeGateway(accounts=[*ACCOUNTS, AccountInfo("acct-loan", "Fake Loan", None, "loan", "consumer")]), "p")
        self.ids = {r["type"]: r["id"] for r in self.conn.execute("SELECT id, type FROM accounts")}

    def card(self, name, balance=None, limit=None, as_of="2026-12-19", account_id=None, **fields):
        card_id = rewards.create_card(self.conn, name, account_id=account_id)
        rewards.update_card(self.conn, card_id, balance_cents=balance, credit_limit_cents=limit,
                            balance_date=as_of if balance is not None else None, **fields)
        return card_id

    def loan(self, cents):
        self.conn.execute("UPDATE accounts SET balance_cents = ?, balance_date = '2026-12-19' WHERE type = 'loan'", (cents,))

    def report(self):
        return debt.report(self.conn, TODAY)

    def row(self, name):
        return next(d for d in self.report()["debts"] if d["name"] == name)


class ReportTests(DebtCase):
    def test_total_counts_cards_and_loan_once_and_skips_zero_cards(self):
        self.card("A", 30000, 100000, account_id=self.ids["credit"])
        self.card("Zero", 0, 100000)
        self.card("Overpaid", -2000, 100000)
        self.card("Unknown")
        self.loan(700000)
        self.conn.execute("UPDATE accounts SET balance_cents = 999 WHERE type = 'depository'")
        r = self.report()
        self.assertEqual(r["total"], {"cents": 730000, "cards_cents": 30000, "loans_cents": 700000, "missing": ["Unknown"]})
        self.assertEqual([d["name"] for d in r["debts"]], ["Fake Loan", "A", "Unknown"])
        self.assertEqual(r["paid_off"], ["Overpaid", "Zero"])
        self.assertEqual((r["utilization"]["x10"], r["utilization"]["missing"]), (100, ["Unknown"]))  # $300 of $3,000

    def test_total_matches_the_history_chart(self):
        for name, cents in (("A", 30000), ("Zero", 0), ("Overpaid", -2000)):
            history.record_card(self.conn, self.card(name, cents), "2026-12-19")
        self.loan(700000)
        history.record_account(self.conn, self.ids["loan"], "2026-12-19")
        self.assertEqual(history.report(self.conn, 90, TODAY)["total"][-1]["balance_cents"], self.report()["total"]["cents"])

    def test_nothing_known_is_not_zero(self):
        self.card("Unknown")
        r = self.report()
        self.assertEqual((r["total"]["cents"], r["utilization"]["x10"]), (None, None))
        self.assertEqual(r["total"]["missing"], ["Fake Loan", "Unknown"])

    def test_zero_or_missing_limit_is_left_out_of_utilization_but_still_owed(self):
        self.card("A", 5000, 10000)
        self.card("No limit", 7000)
        self.card("Zero limit", 8000, 0)
        r = self.report()
        self.assertEqual((r["utilization"]["x10"], sorted(r["utilization"]["missing"])), (500, ["No limit", "Zero limit"]))
        self.assertEqual(r["total"]["cards_cents"], 20000)
        self.assertEqual([t["cents"] for t in self.row("Zero limit")["to_get_under"]], [None] * 3)

    def test_sorted_by_rate_with_promo_as_zero_and_unknown_after(self):
        self.card("Low", 100, apr_x100=1500)
        self.card("Unknown APR", 100)
        self.card("Promo", 100, apr_x100=2999, promo_end_date="2026-12-20")  # its last day still counts
        self.card("High", 100, apr_x100=2799)
        self.card("Promo over", 100, apr_x100=2899, promo_end_date="2026-12-19")
        self.assertEqual([d["name"] for d in self.report()["debts"]], ["Promo over", "High", "Low", "Promo", "Unknown APR", "Fake Loan"])
        self.assertEqual((self.row("Promo")["interest_cents"], self.row("Unknown APR")["interest_cents"]), (0, None))

    def test_unknown_apr_is_named_not_guessed(self):
        self.card("Known", 120000, apr_x100=2400)
        self.card("Mystery", 500000)
        self.card("Mystery at zero", 0)
        self.loan(700000)
        self.assertEqual(self.report()["interest"], {"cents": 2400, "unknown": ["Fake Loan", "Mystery"]})

    def test_promos_soonest_first_without_ended_or_paid_ones(self):
        self.card("Later", 100, promo_end_date="2027-05-26")
        self.card("Soon", 200, promo_end_date="2027-01-19", apr_x100=2499)
        self.card("Ended", 100, promo_end_date="2026-12-19")
        self.card("Paid", 0, promo_end_date="2027-01-01")
        self.card("Balance unknown", promo_end_date="2027-02-01")
        self.assertEqual([(p["name"], p["days_left"], p["apr_after_x100"]) for p in self.report()["promos"]],
                         [("Soon", 30, 2499), ("Balance unknown", 43, None), ("Later", 157, None)])

    def test_manual_and_stale(self):
        self.card("Linked", 100, account_id=self.ids["credit"])
        self.card("Edge", 100, as_of="2026-12-06")
        self.card("Old", 100, as_of="2026-12-05")
        self.card("Never")
        got = {d["name"]: (d["manual"], d["as_of"], d["stale"]) for d in self.report()["debts"]}
        self.assertEqual(got["Linked"], (False, "2026-12-19", False))
        self.assertEqual(got["Edge"], (True, "2026-12-06", False))   # 14 days
        self.assertEqual(got["Old"], (True, "2026-12-05", True))     # 15 days
        self.assertEqual(got["Never"], (True, None, False))


class LoanAprTests(DebtCase):
    def setUp(self):
        super().setUp()
        self.loan(1200000)
        self.card("Card", 120000, apr_x100=2400)

    def test_typed_apr_is_used_in_the_estimate_and_the_sort(self):
        self.assertEqual(self.report()["interest"], {"cents": 2400, "unknown": ["Fake Loan"]})
        debt.set_loan_apr(self.conn, self.ids["loan"], 1000)
        r = self.report()
        self.assertEqual(r["interest"], {"cents": 12400, "unknown": []})  # $12,000 at 10% is $100 a month
        self.assertEqual([(d["name"], d["rate_x100"]) for d in r["debts"]], [("Card", 2400), ("Fake Loan", 1000)])
        self.assertEqual(r["total"]["cents"], 1320000)
        debt.set_loan_apr(self.conn, self.ids["loan"], None)
        self.assertEqual(self.report()["interest"]["unknown"], ["Fake Loan"])

    def test_apr_survives_a_sync(self):
        debt.set_loan_apr(self.conn, self.ids["loan"], 1000)
        link.upsert_accounts(self.conn, 1, [AccountInfo("acct-loan", "Renamed Loan", None, "loan", "consumer")])
        self.assertEqual(self.row("Renamed Loan")["apr_x100"], 1000)

    def test_only_loans_and_sensible_rates(self):
        for apr in (-1, 10001):
            with self.assertRaises(UserError):
                debt.set_loan_apr(self.conn, self.ids["loan"], apr)
        for account_id in (self.ids["depository"], 999):
            with self.assertRaises(NotFound):
                debt.set_loan_apr(self.conn, account_id, 1000)

    def test_highest_apr_step_is_about_cards(self):
        debt.set_loan_apr(self.conn, self.ids["loan"], 9900)
        self.assertEqual(self.report()["queue"][-1]["parts"][0]["name"], "Card")

    def test_v11_database_upgrades_with_the_apr_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:11]), mock.patch.object(db, "SCHEMA_VERSION", 11):
                conn = db.init_db(path)
                link.save_item(conn, FakeGateway(accounts=[AccountInfo("l", "Old Loan", None, "loan", "consumer")]), "p")
                conn.execute("UPDATE accounts SET balance_cents = 5000")
                history.record_account(conn, 1, "2026-12-19")
                conn.close()
            conn = db.init_db(path)
            self.addCleanup(conn.close)
            self.assertEqual(debt.loans(conn), [{"id": 1, "name": "Old Loan", "apr_x100": None}])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM balance_snapshots").fetchone()[0], 1)


class PlanTests(DebtCase):
    QUEUE = "buffer\nunder 89%: Fake A, Fake B\nFake C\nhighest APR"

    def test_countdown_has_a_default_and_can_be_changed(self):
        self.assertEqual(self.report()["decision"], {"date": "2027-02-01", "days_left": 43})
        debt.save_plan(self.conn, "2026-12-10", "buffer")
        self.assertEqual(self.report()["decision"], {"date": "2026-12-10", "days_left": -10})

    def test_queue_keeps_your_order_and_says_what_is_left(self):
        cash.choose(self.conn, [], self.ids["depository"], None)
        self.conn.execute("UPDATE accounts SET balance_cents = 20000, balance_date = '2026-12-19' WHERE type = 'depository'")
        self.card("Fake A", 9500, 10000, apr_x100=2000)
        self.card("Fake B", 100, 10000, apr_x100=2500)
        self.card("Fake C", 40000, 50000, apr_x100=2999)
        self.card("No APR", 5000)
        debt.save_plan(self.conn, "2027-02-01", self.QUEUE)
        q = self.report()["queue"]
        self.assertEqual([(s["label"], s["cents"], s["done"]) for s in q],
                         [("Fill the buffer", 30000, False), ("Get under 89%", 601, False), ("Pay off", 40000, False), ("Then the highest-APR card", 100, False)])
        self.assertEqual(q[1]["parts"], [{"name": "Fake A", "cents": 601}, {"name": "Fake B", "cents": 0}])
        self.assertEqual(q[3]["parts"][0]["name"], "Fake B")  # Fake C is already paid off by then
        self.assertIn("1 card with a balance has no APR", q[3]["note"])

    def test_finished_and_unknown_steps(self):
        self.card("Fake A", 100, 10000)
        self.card("Fake B", 100)  # no limit: can't tell
        self.card("Fake C", 0)
        debt.save_plan(self.conn, "2027-02-01", self.QUEUE)
        self.assertEqual([(s["cents"], s["done"]) for s in self.report()["queue"]], [(None, False), (None, False), (0, True), (None, False)])
        self.conn.execute("DELETE FROM cards WHERE name = 'Fake C'")
        self.assertIn("no such card", self.report()["queue"][2]["parts"][0]["name"])

    def test_bad_plans_are_refused(self):
        self.card("Fake A")
        for date, text in (("soon", "buffer"), ("2027-02-01", " \n"), ("2027-02-01", "Fake Z"), ("2027-02-01", "under 89%: Fake Z"),
                           ("2027-02-01", "under 0%: Fake A"), ("2027-02-01", "under 89%: ,")):
            with self.subTest(text=text), self.assertRaises(UserError):
                debt.save_plan(self.conn, date, text)
        self.assertEqual(debt.plan(self.conn)["payoff_queue"], debt.DEFAULT_QUEUE)


class NoPlaid:
    def __getattr__(self, name):
        raise AssertionError(f"the Debt page called Plaid: {name}")


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "d.db"
        self.client = TestClient(create_app(NoPlaid(), self.path, phone=ME), base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        card = self.client.post("/api/cards", json={"name": "Fake Manual"}).json()["id"]
        self.client.patch(f"/api/cards/{card}", json={"balance": "50.00", "credit_limit": "100.00"})

    def dump(self):
        conn = db.connect(self.path)
        try:
            return list(conn.iterdump())
        finally:
            conn.close()

    def test_reading_changes_nothing_and_never_calls_plaid(self):
        before = self.dump()
        for headers in ({}, VIA):
            self.assertEqual(self.client.get("/debt", headers=headers).status_code, 200)
            self.assertEqual(self.client.get("/api/debt", headers=headers).json()["total"]["cents"], 5000)
            self.assertEqual(self.client.get("/api/history", headers=headers).status_code, 200)
        self.assertEqual(self.dump(), before)

    def test_page_scripts_never_send_a_change(self):
        for name in ("pages/debt.js", "history.js"):
            text = (STATIC_DIR / name).read_text()
            self.assertNotIn("method", text)
            self.assertNotIn("syncNow", text)

    def test_plan_is_saved_on_the_mac_only(self):
        body = {"decision_date": "2027-03-01", "payoff_queue": "under 30%: fake manual"}
        self.assertEqual(self.client.put("/api/debt-plan", json=body, headers=VIA).status_code, 403)
        self.assertEqual(self.client.put("/api/debt-plan", json=body).status_code, 200)
        self.assertEqual(self.client.get("/api/overview/2026-12").json()["debt_plan"], body)
        self.assertEqual(self.client.get("/api/debt").json()["queue"][0]["parts"], [{"name": "Fake Manual", "cents": 2001}])

    def test_loan_apr_is_typed_on_the_mac_only(self):
        conn = db.connect(self.path)
        link.save_item(conn, FakeGateway(accounts=[AccountInfo("l", "Fake Loan", None, "loan", "consumer")]), "p")
        conn.close()
        url = "/api/loans/1/apr"
        shown = lambda: self.client.get("/api/overview/2026-12").json()["loans"][0]["apr_x100"]
        self.assertEqual(self.client.put(url, json={"apr": "9.99"}, headers=VIA).status_code, 403)
        self.assertIsNone(shown())
        self.assertEqual(self.client.put(url, json={"apr": "9.99"}).status_code, 200)
        self.assertEqual(shown(), 999)
        for bad in ("150", "-1", "abc"):
            self.assertEqual(self.client.put(url, json={"apr": bad}).status_code, 400, bad)
        self.client.put(url, json={"apr": ""})
        self.assertIsNone(shown())


if __name__ == "__main__":
    unittest.main()
