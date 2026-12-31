"""The 45-day cash forecast. Every bill, balance and paycheck here is made up."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from spendmax import bill_payments, bills, cash, db, forecast, link
from spendmax.errors import UserError
from spendmax.web import create_app
from tests.fakes import FakeGateway
from tests.test_phone import ME, VIA

TODAY = dt.date(2026, 12, 23)  # a Wednesday; 45 days on is Feb 6


class ForecastCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        link.save_item(self.conn, FakeGateway(), "public-1")
        cash.choose(self.conn, [1], None, None)
        self.conn.execute("UPDATE accounts SET balance_cents = 100000, balance_date = '2026-12-22' WHERE id = 1")

    def report(self, today=TODAY):
        return forecast.report(self.conn, today)

    def on(self, date, today=TODAY):
        return next(p["balance_cents"] for p in self.report(today)["points"] if p["date"] == date)

    def income(self, delivery=0, paycheck=0, date=None, every=14):
        forecast.save_income(self.conn, delivery, paycheck, date, every)


class BillPlacementTests(ForecastCase):
    def test_bills_land_on_every_due_date_across_months(self):
        bills.save_bill(self.conn, "Fifth", 1000, 5)
        bills.save_bill(self.conn, "Month end", 2000, 31)
        self.assertEqual([(e["date"], e["name"]) for e in self.report()["events"]],
                         [("2026-12-31", "Month end"), ("2027-01-05", "Fifth"), ("2027-01-31", "Month end"), ("2027-02-05", "Fifth")])

    def test_short_months_use_their_last_day(self):
        self.assertEqual([d.isoformat() for d in forecast.due_dates(31, dt.date(2027, 1, 31), dt.date(2027, 3, 31))],
                         ["2027-01-31", "2027-02-28", "2027-03-31"])

    def test_window_includes_today_and_day_45_only(self):
        for day in (22, 23, 6, 7):  # yesterday, today, day 45, day 46
            bills.save_bill(self.conn, f"d{day}", 100, day)
        got = {(e["name"], e["date"]) for e in self.report()["events"]}
        self.assertEqual(got, {("d22", "2027-01-22"), ("d23", "2026-12-23"), ("d23", "2027-01-23"),
                               ("d6", "2027-01-06"), ("d6", "2027-02-06"), ("d7", "2027-01-07")})
        self.assertEqual(len(self.report()["points"]), 46)

    def test_paid_dates_are_skipped_when_the_bill_list_knows_them(self):
        bill = {"name": "Phone", "due_day": 5, "amount_cents": 1000, "paid_dues": ["2027-01-05"]}
        got = forecast.bill_events([bill], TODAY, dt.date(2027, 2, 6))
        self.assertEqual([e["date"] for e in got], ["2027-02-05"])


class BalanceTests(ForecastCase):
    def test_default_is_bills_only(self):
        bills.save_bill(self.conn, "Rent", 70000, 1)
        r = self.report()
        self.assertEqual((r["income_cents"], r["bills_cents"]), (0, 140000))
        self.assertEqual((self.on("2026-12-31"), self.on("2027-01-01"), self.on("2027-02-01")), (100000, 30000, -40000))

    def test_low_point_is_the_first_lowest_day(self):
        bills.save_bill(self.conn, "Rent", 70000, 1)
        self.assertEqual(self.report()["low"], {"date": "2027-02-01", "balance_cents": -40000})
        self.income(paycheck=70000, date="2027-01-08")
        self.assertEqual(self.report()["low"], {"date": "2027-01-01", "balance_cents": 30000})

    def test_low_point_can_be_below_zero_and_ignores_later_recovery(self):
        bills.save_bill(self.conn, "Rent", 120000, 5)
        self.income(delivery=60000)
        r = self.report()
        self.assertEqual(r["low"], {"date": "2027-01-05", "balance_cents": 40000})  # one Sunday's income has landed
        self.income()
        self.assertEqual(self.report()["low"], {"date": "2027-02-05", "balance_cents": -140000})

    def test_low_point_is_one_of_the_points_drawn(self):
        bills.save_bill(self.conn, "Phone", 4500, 12)
        self.income(delivery=2500)
        r = self.report()
        self.assertIn(r["low"], r["points"])
        self.assertEqual(r["low"]["balance_cents"], min(p["balance_cents"] for p in r["points"]))

    def test_a_paid_bill_no_longer_makes_the_low_point(self):
        bill = bills.save_bill(self.conn, "Phone", 30000, 28)
        bill_payments.mark_paid(self.conn, bill, "2026-12-28", today=TODAY)
        self.assertEqual(self.report()["low"], {"date": "2027-01-28", "balance_cents": 70000})

    def test_no_bills_is_flat_and_low_is_today(self):
        self.assertEqual(self.report()["low"], {"date": "2026-12-23", "balance_cents": 100000})

    def test_income_on_a_bill_day_does_not_hide_the_dip(self):
        bills.save_bill(self.conn, "Rent", 90000, 8)
        self.income(paycheck=90000, date="2027-01-08")
        self.assertEqual((self.on("2027-01-08"), self.on("2027-01-09")), (10000, 100000))
        self.assertEqual(self.report()["low"]["balance_cents"], 10000)

    def test_unknown_cash_gives_no_forecast_not_zero(self):
        self.conn.execute("UPDATE accounts SET balance_cents = NULL")
        r = self.report()
        self.assertEqual((r["points"], r["low"], r["start"]["cents"]), ([], None, None))


class IncomeTests(ForecastCase):
    def dates(self, name):
        return [e["date"] for e in self.report()["events"] if e["name"] == name]

    def test_delivery_lands_on_sundays_from_next_week(self):
        self.income(delivery=5000)
        self.assertEqual(self.dates("Delivery income"), ["2027-01-03", "2027-01-10", "2027-01-17", "2027-01-24", "2027-01-31"])

    def test_paychecks_repeat_and_roll_forward_from_an_old_date(self):
        self.income(paycheck=5000, date="2027-01-08")
        self.assertEqual(self.dates("Paycheck"), ["2027-01-08", "2027-01-22", "2027-02-05"])
        self.income(paycheck=5000, date="2026-11-13")
        self.assertEqual(self.dates("Paycheck"), ["2026-12-25", "2027-01-08", "2027-01-22", "2027-02-05"])
        self.income(paycheck=5000, date="2026-12-23", every=7)
        self.assertEqual(self.dates("Paycheck")[:2], ["2026-12-30", "2027-01-06"])  # today's may already be in cash

    def test_bad_income_is_refused(self):
        for args in ((-1, 0, None, 14), (0, -1, None, 14), (0, 100, None, 14), (0, 100, "soon", 14), (0, 100, "2027-01-08", 0)):
            with self.subTest(args=args), self.assertRaises(UserError):
                forecast.save_income(self.conn, *args)
        self.assertEqual(self.report()["income_cents"], 0)


class ApiTests(unittest.TestCase):
    def test_page_reads_everywhere_and_income_is_mac_only(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(), Path(tmp) / "f.db", phone=ME), base_url="http://127.0.0.1") as c:
            body = {"delivery_weekly": "50", "paycheck": "", "paycheck_date": None}
            for headers in ({}, VIA):
                self.assertEqual(c.get("/forecast", headers=headers).status_code, 200)
                self.assertEqual(c.get("/api/forecast", headers=headers).json()["income"]["delivery_weekly_cents"], 0)
            self.assertEqual(c.put("/api/forecast-income", json=body, headers=VIA).status_code, 403)
            self.assertEqual(c.put("/api/forecast-income", json=body).status_code, 200)
            self.assertEqual(c.get("/api/forecast").json()["income"]["delivery_weekly_cents"], 5000)
            self.assertEqual(c.put("/api/forecast-income", json=body | {"paycheck": "-5"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
