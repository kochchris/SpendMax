import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from spendmax import categories, db, link, rewards
from spendmax.errors import UserError
from spendmax.rewards import Card, Rule, Usage, earn, period_key
from spendmax.web import create_app
from tests.fakes import FakeGateway

GROCERY = "FOOD_AND_DRINK_GROCERIES"


class EngineTests(unittest.TestCase):
    """Pure reward math."""

    card = Card(1, "Gold", cents_per_point_x100=100)

    def test_bonus_category_and_base_rate(self):
        rules = [Rule(1, 1, "FOOD_AND_DRINK", 400), Rule(2, 1, None, 150)]
        self.assertEqual(earn(self.card, rules, GROCERY, "2026-12-01", 10000, Usage()).value_cents, 400)
        self.assertEqual(earn(self.card, rules, "TRAVEL_FLIGHTS", "2026-12-01", 10000, Usage()).value_cents, 150)

    def test_no_rules_means_1x(self):
        self.assertEqual(earn(self.card, [], GROCERY, "2026-12-01", 10000, Usage()).value_cents, 100)

    def test_cap_overflows_to_next_best_and_resets_next_period(self):
        rules = [Rule(1, 1, "FOOD_AND_DRINK_GROCERIES", 600, cap_cents=50000, cap_period="quarter"),
                 Rule(2, 1, None, 100)]
        usage = Usage()
        first = earn(self.card, rules, GROCERY, "2026-11-01", 40000, usage)   # all at 6x
        second = earn(self.card, rules, GROCERY, "2026-12-01", 20000, usage)  # 10000 at 6x, 10000 at 1x
        self.assertEqual(first.value_cents, 2400)
        self.assertEqual(second.value_cents, 600 + 100)
        fresh = earn(self.card, rules, GROCERY, "2027-01-02", 20000, usage)   # new quarter
        self.assertEqual(fresh.value_cents, 1200)

    def test_record_false_leaves_usage_untouched(self):
        rules = [Rule(1, 1, None, 500, cap_cents=100, cap_period="month")]
        usage = Usage()
        earn(self.card, rules, None, "2026-12-01", 100, usage, record=False)
        self.assertEqual(sum(usage.spent.values()), 0)

    def test_rotating_category_dates(self):
        rules = [Rule(1, 1, "GENERAL_MERCHANDISE", 500, start_date="2026-10-01", end_date="2026-12-31")]
        self.assertEqual(earn(self.card, rules, "GENERAL_MERCHANDISE_ONLINE", "2026-12-31", 10000, Usage()).value_cents, 500)
        self.assertEqual(earn(self.card, rules, "GENERAL_MERCHANDISE_ONLINE", "2027-01-01", 10000, Usage()).value_cents, 100)

    def test_point_value_and_refunds(self):
        card = Card(1, "Transferable", cents_per_point_x100=150)
        self.assertEqual(earn(card, [Rule(1, 1, None, 300)], None, "2026-12-01", 10000, Usage()).value_cents, 450)
        self.assertEqual(earn(card, [], None, "2026-12-01", -5000, Usage()).value_e6, 0)

    def test_period_keys(self):
        self.assertEqual(period_key("month", "2026-12-31"), "2026-12")
        self.assertEqual(period_key("quarter", "2026-04-01"), "2026-Q2")
        self.assertEqual(period_key("year", "2026-04-01"), "2026")


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        link.save_item(self.conn, FakeGateway(), "public-1")
        categories.seed_defaults(self.conn)
        acct = {r["plaid_account_id"]: r["id"] for r in self.conn.execute("SELECT * FROM accounts")}
        self.chk, self.cc = acct["acct-chk"], acct["acct-cc"]
        self.flat = rewards.create_card(self.conn, "Flat 2%", account_id=self.cc)
        rewards.add_rule(self.conn, self.flat, None, 200)
        self.grocer = rewards.create_card(self.conn, "Grocer")
        rewards.add_rule(self.conn, self.grocer, "FOOD_AND_DRINK_GROCERIES", 600, 50000, "year")

    def tearDown(self):
        self.conn.close()

    def add(self, tid, cents, cat, account, date="2026-12-05"):
        self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
            " VALUES (?, ?, ?, ?, ?, ?)", (account, tid, date, tid, cents, cat))
        categories.apply_rules(self.conn)

    def test_report_earned_vs_optimal(self):
        self.add("groceries", 30000, GROCERY, self.cc)       # earned 2% = 600, best 6% = 1800
        self.add("debit-gas", 10000, "TRANSPORTATION_GAS", self.chk)  # earned 0, best 2% = 200
        self.add("cc-payment", 50000, "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", self.chk)  # excluded
        self.add("refund", -2000, GROCERY, self.cc)          # refunds don't earn
        r = rewards.rewards_report(self.conn, "2026-12")
        self.assertEqual((r["spend_cents"], r["earned_cents"], r["optimal_cents"], r["missed_cents"]),
                         (40000, 600, 2000, 1400))
        self.assertEqual([m["name"] for m in r["top_missed"]], ["groceries", "debit-gas"])
        self.assertEqual(r["top_missed"][0]["best_card"], "Grocer")
        self.assertFalse(r["top_missed"][1]["paid_with_card"])

    def test_loan_payments_never_earn_even_if_budgeted_as_expense(self):
        self.add("loan", 207850, "LOAN_PAYMENTS_OTHER_PAYMENT", self.cc)  # budget: Loan Payments (expense)
        self.add("no-category", 1000, None, self.cc)                       # unknown category still earns
        r = rewards.rewards_report(self.conn, "2026-12")
        self.assertEqual((r["spend_cents"], r["earned_cents"]), (1000, 20))

    def test_yearly_cap_replayed_from_january(self):
        self.add("march", 50000, GROCERY, self.cc, date="2026-03-01")  # optimal plan uses the whole cap
        self.add("dec", 10000, GROCERY, self.cc)
        r = rewards.rewards_report(self.conn, "2026-12")
        self.assertEqual(r["optimal_cents"], 200)  # cap gone: flat 2% is best
        self.assertEqual(r["missed_cents"], 0)

    def test_best_cards_respects_used_cap(self):
        ranking = rewards.best_cards(self.conn, GROCERY, 10000, "2026-12-10")
        self.assertEqual([r["card_name"] for r in ranking], ["Grocer", "Flat 2%"])
        self.assertEqual(ranking[0]["return_bps"], 600)

        rewards.update_card(self.conn, self.grocer, account_id=self.chk)
        self.add("big", 50000, GROCERY, self.chk, date="2026-06-01")
        ranking = rewards.best_cards(self.conn, GROCERY, 10000, "2026-12-10")
        self.assertEqual(ranking[0]["card_name"], "Flat 2%")

    def test_rule_validation(self):
        bad = [dict(match_category="FOOD AND", multiplier_x100=100),
               dict(match_category=None, multiplier_x100=100, cap_cents=100),
               dict(match_category=None, multiplier_x100=100, cap_cents=100, cap_period="week"),
               dict(match_category=None, multiplier_x100=100, start_date="2026-12-31", end_date="2026-01-01"),
               dict(match_category=None, multiplier_x100=100, start_date="tomorrow")]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs), self.assertRaises(UserError):
                rewards.add_rule(self.conn, self.flat, **kwargs)
        with self.assertRaises(UserError):
            rewards.create_card(self.conn, "Flat 2%")


class RewardsApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.client = TestClient(create_app(FakeGateway(), Path(self.tmp.name) / "r.db"), base_url="http://127.0.0.1")
        self.client.post("/api/exchange", json={"public_token": "public-1"})

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def test_card_crud_and_best_card(self):
        res = self.client.post("/api/cards", json={"name": "Gold", "annual_fee": "250", "cents_per_point": "1.25"})
        self.assertEqual(res.status_code, 200, res.text)
        cid = res.json()["id"]
        self.assertEqual(self.client.post(f"/api/cards/{cid}/rules", json={"match_category": "food_and_drink", "multiplier": "4"}).status_code, 200)
        self.assertEqual(self.client.post(f"/api/cards/{cid}/rules", json={"multiplier": "1", "cap": "100"}).status_code, 400)
        [card] = self.client.get("/api/cards").json()["cards"]
        self.assertEqual((card["annual_fee_cents"], card["cents_per_point_x100"]), (25000, 125))
        self.assertEqual(card["rules"][0]["match_category"], "FOOD_AND_DRINK")

        [best] = self.client.get("/api/best-card?category=FOOD_AND_DRINK_COFFEE&amount=10").json()["ranking"]
        self.assertEqual((best["value_cents"], best["return_bps"]), (50, 500))  # 4x at 1.25¢
        self.assertEqual(self.client.get("/api/rewards/2026-12").json()["has_cards"], True)
        self.assertEqual(self.client.delete(f"/api/cards/{cid}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/cards/{cid}").status_code, 404)

    def test_pages(self):
        for path in ("/cards", "/rewards"):
            self.assertEqual(self.client.get(path).status_code, 200)


if __name__ == "__main__":
    unittest.main()
