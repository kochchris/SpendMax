"""Which bills count as paid. Every bill, card and payment here is made up."""

import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import bill_payments, bills, card_balances, cash, db, link, overview, rewards, sync
from spendmax.errors import NotFound, UserError
from spendmax.plaid_gateway import AccountInfo
from spendmax.web import create_app
from tests.fakes import FakeGateway
from tests.test_phone import ME, VIA

ACCOUNTS = [AccountInfo("chk", "Checking", None, "depository", "checking"),
            AccountInfo("cc", "Fake Card", None, "credit", "credit card")]
TODAY = dt.date(2026, 12, 20)
DUE = "2026-12-28"
PAYMENT = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"


class PaidCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.gw = FakeGateway(accounts=ACCOUNTS)
        link.save_item(self.conn, self.gw, "public-1")
        self.ids = {r["plaid_account_id"]: r["id"] for r in self.conn.execute("SELECT * FROM accounts")}
        cash.choose(self.conn, [self.ids["chk"]], None, None)
        self.conn.execute("UPDATE accounts SET balance_cents = 100000, balance_date = '2026-12-20' WHERE type = 'depository'")
        self.card = rewards.create_card(self.conn, "Fake Card", account_id=self.ids["cc"])

    def bill(self, cents=10000, kind="minimum", card="linked", day=28, name="Card bill", source="manual"):
        return bills.save_bill(self.conn, name, cents, day, self.card if card == "linked" else card, payment_type=kind, amount_source=source)

    def pay(self, date, cents, category=PAYMENT, pending=0, account="cc"):
        n = self.conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM transactions").fetchone()[0]
        return self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category, pending)"
            " VALUES (?, ?, ?, 'PAYMENT', ?, ?, ?)", (self.ids[account], f"t{n}", date, -cents, category, pending)).lastrowid

    def track(self, bill, since):
        self.conn.execute("UPDATE bills SET tracked_from = ? WHERE id = ?", (since, bill))

    def look(self, today=TODAY, match=True):
        if match:
            bill_payments.match(self.conn, today)
        return overview.overview(self.conn, "2026-12", today)

    def status(self, today=TODAY):
        [b] = self.look(today)["due"]["bills"]
        return b["payment"] and (b["payment"]["status"], b["payment"]["amount_cents"])


class MatchTests(PaidCase):
    def test_exact_partial_and_bigger_payments(self):
        self.bill(10000)
        for cents, want in ((10000, ("paid", 10000)), (9000, ("paid", 9000)), (8999, None), (50000, ("paid", 50000))):
            with self.subTest(cents=cents):
                self.conn.execute("DELETE FROM transactions")
                self.pay("2026-12-18", cents)
                self.assertEqual(self.status(), want)

    def test_early_and_late_windows(self):
        self.bill(10000)
        for date, matched in (("2026-12-06", False), ("2026-12-07", True), ("2027-01-04", True), ("2027-01-05", False)):
            with self.subTest(date=date):
                self.conn.execute("DELETE FROM transactions")
                self.pay(date, 10000)
                bill_payments.match(self.conn, dt.date(2027, 1, 4))
                rows = [r["due_date"] for r in self.conn.execute("SELECT due_date FROM bill_payments WHERE transaction_id IS NOT NULL")]
                self.assertEqual(rows, [DUE] if matched else [])

    def test_two_payments_are_offered_but_never_marked(self):
        self.bill(10000)
        self.pay("2026-12-15", 10000)
        self.pay("2026-12-18", 10000)
        due = self.look()["due"]
        self.assertIsNone(due["bills"][0]["payment"])
        self.assertEqual([p["amount_cents"] for p in due["bills"][0]["possible"]], [10000, 10000])
        self.assertEqual(due["must_pay_cents"], 10000)

    def test_a_small_payment_beside_a_full_one_does_not_block_it(self):
        self.bill(10000)
        self.pay("2026-12-15", 500)
        self.pay("2026-12-18", 10000)
        self.assertEqual(self.status(), ("paid", 10000))

    def test_amount_far_off_is_only_possible(self):
        self.bill(10000)
        self.pay("2026-12-18", 2000)
        [b] = self.look()["due"]["bills"]
        self.assertEqual((b["payment"], len(b["possible"])), (None, 1))

    def test_pending_transfers_and_returned_payments_are_only_possible(self):
        self.bill(10000)
        for case, setup in {
            "pending": lambda: self.pay("2026-12-18", 10000, pending=1),
            "transfer": lambda: self.pay("2026-12-18", 10000, "TRANSFER_IN_OTHER_TRANSFER_IN"),
            "returned": lambda: (self.pay("2026-12-15", 10000), self.pay("2026-12-18", -10000)),
        }.items():
            with self.subTest(case=case):
                self.conn.execute("DELETE FROM transactions")
                setup()
                [b] = self.look()["due"]["bills"]
                self.assertEqual((b["payment"], len(b["possible"])), (None, 1))

    def test_refunds_purchases_and_other_accounts_are_ignored(self):
        self.bill(10000)
        self.pay("2026-12-18", 10000, "GENERAL_MERCHANDISE_OTHER")
        self.pay("2026-12-18", -10000, "FOOD_AND_DRINK_COFFEE")
        self.pay("2026-12-18", 10000, account="chk")
        [b] = self.look()["due"]["bills"]
        self.assertEqual((b["payment"], b["possible"]), (None, []))

    def test_a_match_is_taken_back_if_the_payment_bounces_or_vanishes(self):
        self.bill(10000)
        first = self.pay("2026-12-15", 10000)
        self.assertEqual(self.status(), ("paid", 10000))
        self.pay("2026-12-17", -10000)
        self.assertIsNone(self.status())
        self.conn.execute("DELETE FROM transactions WHERE id != ?", (first,))
        self.assertEqual(self.status(), ("paid", 10000))
        self.conn.execute("DELETE FROM transactions")
        self.assertIsNone(self.look(match=False)["due"]["bills"][0]["payment"])  # even before the next match

    def test_statement_paid_in_part_needs_a_known_minimum(self):
        self.bill(80000, "statement", name="Statement")
        self.pay("2026-12-18", 5000)
        self.assertIsNone(self.status())
        self.bill(4000, "minimum", name="Minimum")
        by_name = {b["name"]: b["payment"] and b["payment"]["status"] for b in self.look()["due"]["bills"]}
        self.assertEqual(by_name, {"Statement": "confirm", "Minimum": "paid"})

    def test_the_rest_of_a_part_paid_balance_counts_until_confirmed(self):
        bill = self.bill(80000, "statement", name="Statement")
        self.bill(4000, "minimum", name="Minimum")
        paid = self.pay("2026-12-18", 5000)
        o = self.look()
        self.assertEqual((o["due"]["balances_cents"], o["due"]["you_pay_cents"], o["due"]["must_pay_cents"]), (75000, 75000, 0))
        self.assertEqual([b["paid_dues"] for b in o["bills"] if b["id"] == bill], [[]])
        bill_payments.mark_paid(self.conn, bill, DUE, paid, TODAY)
        self.assertEqual(self.look()["due"]["balances_cents"], 0)

    def test_current_balance_bill_adds_the_payment_back(self):
        self.bill(1000, "statement", source="current")
        self.pay("2026-12-18", 50000)
        def balance(cents, date):
            self.conn.execute("UPDATE cards SET balance_cents = ?, balance_date = ?", (cents, date))
        balance(30000, "2026-12-19")   # $800 owed, $500 paid: not covered, though $500 is over 90% of $300
        self.assertIsNone(self.status())
        balance(0, "2026-12-17")       # read before the payment: can't tell
        self.assertIsNone(self.status())
        balance(0, "2026-12-19")
        self.assertEqual(self.status(), ("paid", 50000))
        balance(90000, "2026-12-20")   # new purchases later don't undo it
        self.assertEqual(self.status(), ("paid", 50000))

    def test_unlinked_card_and_plain_bills_are_manual_only(self):
        self.pay("2026-12-18", 10000)
        for card in (None, rewards.create_card(self.conn, "Unlinked")):
            bill = self.bill(10000, card=card)
            [b] = self.look()["due"]["bills"]
            self.assertEqual((b["payment"], b["possible"]), (None, []))
            bill_payments.mark_paid(self.conn, bill, DUE, today=TODAY)
            self.assertEqual(self.status(), ("paid", 10000))
            bills.delete_bill(self.conn, bill)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM bill_payments").fetchone()[0], 0)


class CycleTests(PaidCase):
    def test_next_month_starts_unpaid_and_a_payment_counts_once(self):
        self.bill(10000)
        self.pay("2026-12-27", 10000)
        self.assertEqual(self.status(), ("paid", 10000))
        later = dt.date(2027, 1, 16)
        [b] = self.look(later)["due"]["bills"]
        self.assertEqual((b["due"], b["payment"], b["possible"]), ("2027-01-28", None, []))
        self.pay("2027-01-15", 10000)
        self.assertEqual(self.status(later), ("paid", 10000))

    def test_february_overlap_never_pays_two_months(self):
        bill = self.bill(10000, day=5)
        self.pay("2027-02-12", 10000)  # 7 days after Feb 5 and 21 before Mar 5
        for today in (dt.date(2027, 2, 12), dt.date(2027, 2, 20), dt.date(2027, 3, 1)):
            bill_payments.match(self.conn, today)
        self.assertEqual([r[0] for r in self.conn.execute("SELECT due_date FROM bill_payments WHERE bill_id = ?", (bill,))], ["2027-02-05"])

    def test_cycles_at_month_ends(self):
        got = bill_payments.cycles(31, dt.date(2027, 1, 31), dt.date(2027, 4, 30))
        self.assertEqual([d.isoformat() for d in got], ["2027-01-31", "2027-02-28", "2027-03-31", "2027-04-30"])

    def test_a_past_due_bill_stays_until_marked(self):
        bill = self.bill(10000, card=None, day=18)
        self.track(bill, "2026-12-01")
        dues = lambda day: [b["due"] for b in self.look(dt.date.fromisoformat(day))["due"]["past_due"]]
        self.assertEqual((dues("2026-12-18"), dues("2026-12-19"), dues("2027-01-10")), ([], ["2026-12-18"], ["2026-12-18"]))
        self.assertEqual(dues("2027-01-19"), ["2026-12-18", "2027-01-18"])
        bill_payments.mark_paid(self.conn, bill, "2026-12-18", today=TODAY)
        self.assertEqual(dues("2027-01-19"), ["2027-01-18"])

    def test_dates_before_a_bill_was_added_are_not_past_due(self):
        bill = self.bill(10000, card=None, day=18)
        self.track(bill, "2026-12-19")
        self.assertEqual(self.look()["due"]["past_due"], [])

    def test_changing_the_due_day_keeps_each_months_answer(self):
        bill = self.bill(10000, card=None, day=31)
        self.track(bill, "2027-01-01")
        for due in ("2027-01-31", "2027-02-28"):
            bill_payments.mark_paid(self.conn, bill, due, today=TODAY)
        bills.save_bill(self.conn, "Card bill", 10000, 5, None, bill)
        bill_payments.move_dues(self.conn, bill, 5)
        self.assertEqual(self.look(dt.date(2027, 2, 20))["due"]["past_due"], [])
        self.assertEqual(bills.list_bills(self.conn, TODAY)[0]["paid_dues"], ["2027-01-05", "2027-02-05"])


class YourSayTests(PaidCase):
    def test_your_no_beats_a_match_and_your_yes_survives(self):
        bill = self.bill(10000)
        paid = self.pay("2026-12-18", 10000)
        self.assertEqual(self.status(), ("paid", 10000))
        bill_payments.mark_unpaid(self.conn, bill, DUE)
        due = self.look()["due"]
        self.assertEqual((due["bills"][0]["payment"], len(due["bills"][0]["possible"]), due["must_pay_cents"]), (None, 1, 10000))
        bill_payments.mark_paid(self.conn, bill, DUE, paid, TODAY)
        self.conn.execute("DELETE FROM transactions")
        self.assertEqual(self.status(), ("paid", 10000))

    def test_only_real_due_dates_and_real_payments(self):
        bill = self.bill(10000)
        elsewhere = self.pay("2026-12-18", 10000, account="chk")
        for args in ((bill, "2026-12-27"), (bill, "soon"), (bill, DUE, elsewhere), (bill, DUE, 999)):
            with self.subTest(args=args), self.assertRaises(UserError):
                bill_payments.mark_paid(self.conn, *args)
        with self.assertRaises(NotFound):
            bill_payments.mark_paid(self.conn, 999, DUE)

    def test_one_answer_per_bill_and_month(self):
        bill = self.bill(10000)
        for _ in range(2):
            bill_payments.mark_paid(self.conn, bill, DUE, today=TODAY)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM bill_payments").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO bill_payments (bill_id, due_date, status, source) VALUES (?, ?, 'unpaid', 'manual')", (bill, DUE))


class EditTests(PaidCase):
    def test_confirming_keeps_the_payment(self):
        self.bill(4000, "minimum", name="Minimum")
        bill = self.bill(80000, "statement", name="Statement")
        paid = self.pay("2026-12-18", 5000)
        self.look()
        bill_payments.mark_paid(self.conn, bill, DUE, paid, TODAY)
        row = self.conn.execute("SELECT status, source, amount_cents, transaction_id FROM bill_payments WHERE bill_id = ?", (bill,)).fetchone()
        self.assertEqual(tuple(row), ("paid", "manual", 5000, paid))

    def test_a_rename_is_not_a_change_of_terms(self):
        bill = self.bill(10000)
        before = bill_payments.terms(self.conn, bill)
        bills.save_bill(self.conn, "Renamed", 10000, 28, self.card, bill, "minimum")
        self.assertEqual(bill_payments.terms(self.conn, bill), before)
        bills.save_bill(self.conn, "Renamed", 20000, 28, self.card, bill, "minimum")
        self.assertNotEqual(bill_payments.terms(self.conn, bill), before)


class SafeToSpendTests(PaidCase):
    def test_paid_bills_leave_must_pay_and_safe_to_spend(self):
        self.bill(10000)
        phone = self.bill(3000, "fixed", card=None, day=22, name="Phone")
        o = self.look()
        self.assertEqual((o["safe_to_spend_cents"], o["due"]["must_pay_cents"]), (87000, 13000))
        self.pay("2026-12-18", 10000)
        o = self.look()
        self.assertEqual((o["safe_to_spend_cents"], o["due"]["must_pay_cents"], len(o["due"]["bills"])), (97000, 3000, 2))
        bill_payments.mark_paid(self.conn, phone, "2026-12-22", today=TODAY)
        self.assertEqual(self.look()["safe_to_spend_cents"], 100000)
        bill_payments.mark_unpaid(self.conn, phone, "2026-12-22")
        self.assertEqual(self.look()["safe_to_spend_cents"], 97000)

    def test_past_due_is_subtracted_whatever_its_type_until_marked(self):
        minimum = self.bill(3000, card=None, day=15, name="Minimum")
        statement = self.bill(20000, "statement", card=None, day=16, name="Statement")
        for bill in (minimum, statement):
            self.track(bill, "2026-12-10")
        o = self.look()
        self.assertEqual((o["due"]["past_due_cents"], o["due"]["must_pay_cents"], o["safe_to_spend_cents"]), (23000, 0, 77000))
        bill_payments.mark_paid(self.conn, statement, "2026-12-16", today=TODAY)
        self.assertEqual(self.look()["safe_to_spend_cents"], 97000)
        bill_payments.mark_paid(self.conn, minimum, "2026-12-15", today=TODAY)
        self.assertEqual(self.look()["safe_to_spend_cents"], 100000)

    def test_past_due_part_payment_leaves_the_rest_until_confirmed(self):
        self.track(self.bill(4000, name="Minimum", day=15), "2026-12-10")
        bill = self.bill(80000, "statement", name="Statement", day=15)
        self.track(bill, "2026-12-10")
        paid = self.pay("2026-12-14", 5000)
        self.assertEqual(self.look()["due"]["past_due_cents"], 75000)
        bill_payments.mark_paid(self.conn, bill, "2026-12-15", paid, TODAY)
        self.assertEqual(self.look()["due"]["past_due_cents"], 0)

    def test_ambiguous_payments_leave_it_alone(self):
        self.bill(10000)
        self.pay("2026-12-15", 10000)
        self.pay("2026-12-18", 12000)
        self.assertEqual(self.look()["safe_to_spend_cents"], 90000)

    def test_autopay_split_counts_unpaid_only(self):
        a, b = self.bill(10000, card=None, name="A"), self.bill(3000, card=None, name="B")
        c = self.bill(500, card=None, name="C")
        for bill in (a, c):
            bills.set_autopay(self.conn, bill, True)
        bill_payments.mark_paid(self.conn, c, DUE, today=TODAY)
        due = self.look()["due"]
        self.assertEqual((due["autopay_cents"], due["you_pay_cents"], due["total_cents"]), (10000, 3000, 13000))
        self.assertEqual({x["name"]: x["paid_dues"] for x in self.look()["bills"]}, {"A": [], "B": [], "C": [DUE]})
        bills.save_bill(self.conn, "A", 11000, 28, bill_id=a)  # editing keeps the flag
        self.assertTrue(next(x for x in self.look()["bills"] if x["name"] == "A")["autopay"])


class WiringTests(PaidCase):
    def test_sync_marks_bills(self):
        today = dt.date.today()
        bill = self.bill(10000, day=min(today.day, 28))
        self.pay(today.isoformat(), 10000)
        with mock.patch.object(card_balances, "refresh", return_value={"errors": []}):
            sync.refresh_balances(self.conn, self.gw)
        self.assertEqual(self.conn.execute("SELECT status FROM bill_payments WHERE bill_id = ?", (bill,)).fetchone()[0], "paid")

    def test_v12_database_keeps_its_bills(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:12]), mock.patch.object(db, "SCHEMA_VERSION", 12):
                conn = db.init_db(path)
            conn.execute("INSERT INTO bills (name, amount_cents, due_day) VALUES ('Old', 4200, 28)")
            conn.close()
            conn = db.init_db(path)
            self.addCleanup(conn.close)
            [b] = bills.list_bills(conn, TODAY)
            self.assertEqual((b["amount_cents"], b["autopay"], b["paid_dues"]), (4200, False, []))
            self.assertIn((dt.date.today() - dt.date.fromisoformat(b["tracked_from"])).days, (7, 8))


class ApiTests(unittest.TestCase):
    def test_phone_marks_paid_but_autopay_is_mac_only(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(), Path(tmp) / "b.db", phone=ME), base_url="http://127.0.0.1") as c:
            today = dt.date.today()
            body = {"name": "Phone bill", "amount": "80", "due_day": today.day, "payment_type": "fixed", "amount_source": "manual"}
            bill = c.post("/api/bills", json=body).json()["id"]
            url = f"/api/bills/{bill}/paid/{today}"
            shown = lambda: c.get(f"/api/overview/{today:%Y-%m}", headers=VIA).json()["due"]["bills"][0]
            self.assertEqual(c.put(url, json={}, headers=VIA).status_code, 200)
            self.assertEqual(shown()["payment"]["source"], "manual")
            self.assertEqual(c.delete(url, headers=VIA).status_code, 200)
            self.assertIsNone(shown()["payment"])
            self.assertEqual(c.put(f"/api/bills/{bill}/autopay", json={"autopay": True}, headers=VIA).status_code, 403)
            self.assertFalse(shown()["autopay"])
            self.assertEqual(c.put(f"/api/bills/{bill}/autopay", json={"autopay": True}).status_code, 200)
            c.put(f"/api/bills/{bill}", json=body | {"amount": "81"}, headers=VIA)  # a phone edit can't clear it
            self.assertTrue(shown()["autopay"])


if __name__ == "__main__":
    unittest.main()
