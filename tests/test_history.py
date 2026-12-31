"""Balance snapshots. Every bank, card and amount here is made up."""

import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import cash, db, history, link, rewards, sync, tokens
from spendmax.errors import UserError
from spendmax.plaid_gateway import AccountInfo, PlaidError
from spendmax.web import create_app
from tests.fakes import ACCOUNTS, FakeGateway
from tests.test_phone import ME, VIA

DAY1, DAY2, DAY3 = "2026-12-01", "2026-12-02", "2026-12-03"
TODAY = dt.date(2026, 12, 3)


def snapshots(conn):
    return [tuple(r) for r in conn.execute(
        "SELECT date, kind, account_id, card_id, balance_cents, credit_limit_cents FROM balance_snapshots ORDER BY date, kind, id")]


class TrendTests(unittest.TestCase):
    """The Overview's debt line, from the same totals the history charts use."""

    def total(self, *rows):
        return [{"date": d, "balance_cents": c, "cards": cards, "loans": loans} for d, c, cards, loans in rows]

    def test_change_is_last_minus_first(self):
        t = history.trend(self.total((DAY1, 9000, 1, 1), (DAY2, 9500, 1, 1), (DAY3, 8200, 1, 1)))
        self.assertEqual((t["since"], t["balance_cents"], t["change_cents"]), (DAY1, 8200, -800))
        self.assertEqual([p["balance_cents"] for p in t["points"]], [9000, 9500, 8200])

    def test_debt_going_up_is_positive(self):
        self.assertEqual(history.trend(self.total((DAY1, 100, 1, 0), (DAY2, 350, 1, 0)))["change_cents"], 250)

    def test_a_loan_first_read_later_is_not_new_debt(self):
        t = history.trend(self.total((DAY1, 9000, 2, 0), (DAY2, 709000, 2, 1), (DAY3, 708000, 2, 1)))
        self.assertEqual((t["since"], t["change_cents"], len(t["points"])), (DAY2, -1000, 2))

    def test_one_reading_is_no_change_and_none_is_none(self):
        self.assertEqual(history.trend(self.total((DAY1, 500, 1, 0)))["change_cents"], 0)
        self.assertIsNone(history.trend([]))

    def test_report_carries_the_trend(self):
        conn = db.init_db(":memory:")
        self.addCleanup(conn.close)
        self.assertIsNone(history.report(conn, 90, TODAY)["trend"])
        card = rewards.create_card(conn, "Fake Card")
        for day, cents in ((DAY1, 40000), (DAY3, 25000)):
            conn.execute("UPDATE cards SET balance_cents = ? WHERE id = ?", (cents, card))
            history.record_card(conn, card, day)
        self.assertEqual(history.report(conn, 90, TODAY)["trend"]["change_cents"], -15000)


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.gw = FakeGateway(accounts=ACCOUNTS)
        link.save_item(self.conn, self.gw, "public-1")
        self.card = rewards.create_card(self.conn, "Fake Card", account_id=2)

    def refresh(self, day, cash=None, card=None):
        self.gw.cash = {} if cash is None else {"acct-chk": cash}
        self.gw.balances = {} if card is None else {"acct-cc": card}
        with mock.patch("spendmax.cash.dt") as a, mock.patch("spendmax.card_balances.dt") as b:
            a.date.today.return_value = b.date.today.return_value = dt.date.fromisoformat(day)
            return sync.refresh_balances(self.conn, self.gw)

    def test_new_database_has_no_history(self):
        self.assertEqual(snapshots(self.conn), [])
        self.assertIsNone(history.report(self.conn, 90, TODAY)["starts"])

    def test_same_day_replaces_and_a_new_day_adds(self):
        self.refresh(DAY1, 1000, (5000, 20000))
        self.refresh(DAY1, 1100, (5500, 30000))
        self.assertEqual(snapshots(self.conn), [(DAY1, "account", 1, None, 1100, None), (DAY1, "card", None, self.card, 5500, 30000)])
        self.refresh(DAY2, 1200, (6000, 30000))
        self.assertEqual(len(snapshots(self.conn)), 4)

    def test_failed_bank_writes_nothing_while_the_other_does(self):
        self.gw.item_id, self.gw.accounts = "item-2", [AccountInfo("acct-cc2", "Other", None, "credit", "credit card")]
        link.save_item(self.conn, self.gw, "public-2")
        good = rewards.create_card(self.conn, "Other Card", account_id=3)
        self.conn.execute("UPDATE cards SET balance_cents = 777")  # an old balance must not be saved as today's
        bad_token = tokens.get(self.conn, "item-1")

        def balances(token):
            if token == bad_token:
                raise PlaidError("ITEM_LOGIN_REQUIRED")
            return {"acct-cc2": (4200, 9000)}
        self.gw.get_card_balances = balances
        self.gw.get_account_balances = mock.Mock(side_effect=PlaidError("ITEM_LOGIN_REQUIRED"))
        with self.assertLogs("spendmax.card_balances"):
            self.assertEqual(len(sync.refresh_balances(self.conn, self.gw)), 1)
        self.assertEqual([s[1:] for s in snapshots(self.conn)], [("card", None, good, 4200, 9000)])

    def test_missing_balance_is_not_a_reading(self):
        self.conn.execute("UPDATE cards SET balance_cents = 777")
        self.refresh(DAY1, None, (None, 20000))
        self.assertEqual(snapshots(self.conn), [])

    def test_deleting_a_card_deletes_its_history_and_unlinking_keeps_it(self):
        self.refresh(DAY1, 1000, (5000, 20000))
        link.remove_item(self.conn, self.gw, 1)
        self.assertEqual([s[1] for s in snapshots(self.conn)], ["card"])
        rewards.delete_card(self.conn, self.card)
        self.assertEqual(snapshots(self.conn), [])

    def test_a_snapshot_is_for_an_account_or_a_card_never_both(self):
        for kind, account, card in (("account", None, None), ("card", 1, None), ("card", 1, self.card), ("other", 1, None)):
            with self.subTest(kind=kind), self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute("INSERT INTO balance_snapshots (date, kind, account_id, card_id, balance_cents)"
                                  " VALUES (?, ?, ?, ?, 1)", (DAY1, kind, account, card))


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.a, self.b, self.c = (rewards.create_card(self.conn, n) for n in ("A", "B", "C"))

    def save(self, card_id, date, cents):
        self.conn.execute("UPDATE cards SET balance_cents = ? WHERE id = ?", (cents, card_id))
        history.record_card(self.conn, card_id, date)

    def totals(self, days=90):
        return [(p["date"], p["balance_cents"], p["cards"]) for p in history.report(self.conn, days, TODAY)["total"]]

    def test_a_card_with_no_reading_that_day_keeps_its_last_balance(self):
        self.save(self.a, DAY1, 10000)
        self.save(self.b, DAY1, 5000)
        self.save(self.a, DAY2, 9000)
        self.save(self.b, DAY3, 4000)
        self.assertEqual(self.totals(), [(DAY1, 15000, 2), (DAY2, 14000, 2), (DAY3, 13000, 2)])
        report = history.report(self.conn, 90, TODAY)
        self.assertEqual([[p["date"] for p in c["points"]] for c in report["cards"]], [[DAY1, DAY2], [DAY1, DAY3]])
        self.assertEqual((report["starts"], report["not_counted"]), (DAY1, {"cards": ["C"], "loans": []}))

    def test_window_drops_old_points_but_not_what_they_say_is_owed(self):
        self.save(self.a, DAY1, 10000)
        self.save(self.b, DAY3, 5000)
        self.assertEqual(self.totals(days=1), [(DAY3, 15000, 2)])
        self.assertEqual(history.report(self.conn, 1, TODAY)["starts"], DAY1)

    def test_credit_on_one_card_does_not_pay_another(self):
        self.save(self.a, DAY1, 10000)
        self.save(self.b, DAY1, -2500)
        self.assertEqual(self.totals(), [(DAY1, 10000, 2)])

    def test_cash_never_counts_as_debt(self):
        link.save_item(self.conn, FakeGateway(), "public-1")
        self.conn.execute("UPDATE accounts SET balance_cents = 99999 WHERE id = 1")
        history.record_account(self.conn, 1, DAY1)
        self.assertEqual(self.totals(), [])


class LoanTests(unittest.TestCase):
    """One bank with checking, a card and a loan, like a real one."""

    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.gw = FakeGateway(accounts=[*ACCOUNTS, AccountInfo("acct-loan", "Fake Loan", None, "loan", "consumer")])
        link.save_item(self.conn, self.gw, "public-1")
        self.ids = {r["type"]: r["id"] for r in self.conn.execute("SELECT id, type FROM accounts")}
        rewards.create_card(self.conn, "Fake Card", account_id=self.ids["credit"])
        self.gw.cash = {"acct-chk": 100000, "acct-loan": 700000}
        self.gw.balances = {"acct-cc": (30000, 90000)}

    def report(self):
        return history.report(self.conn, 90)

    def test_total_is_cards_plus_loan_exactly_once(self):
        for _ in range(3):  # syncing again the same day adds nothing
            sync.refresh_balances(self.conn, self.gw)
        [point] = self.report()["total"]
        self.assertEqual((point["cards_cents"], point["loans_cents"], point["balance_cents"]), (30000, 700000, 730000))
        self.assertEqual((point["cards"], point["loans"]), (1, 1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM balance_snapshots WHERE account_id = ?", (self.ids["loan"],)).fetchone()[0], 1)

    def test_loan_is_never_cash(self):
        sync.refresh_balances(self.conn, self.gw)
        self.assertEqual([a["id"] for a in cash.choices(self.conn)["accounts"]], [self.ids["depository"]])
        for args in (([self.ids["loan"]], None, None), ([], self.ids["loan"], None)):
            with self.assertRaises(UserError):
                cash.choose(self.conn, *args)
        # Even if a flag were set some other way, the loan stays out.
        self.conn.execute("UPDATE accounts SET counts_as_cash = 1, is_buffer = (type = 'loan')")
        now = cash.summary(self.conn, dt.date.today())
        self.assertEqual((now["cash"]["cents"], now["buffer"]["cents"]), (100000, None))

    def test_loan_cannot_also_be_a_card(self):
        self.assertNotIn(self.ids["loan"], [a["id"] for a in rewards.card_accounts(self.conn)])
        with self.assertRaises(UserError):
            rewards.create_card(self.conn, "Loan as card", account_id=self.ids["loan"])
        with self.assertRaises(UserError):
            rewards.update_card(self.conn, 1, account_id=self.ids["loan"])

    def test_failed_bank_writes_no_loan_snapshot(self):
        self.gw.balance_error = "ITEM_LOGIN_REQUIRED"
        with self.assertLogs("spendmax.card_balances"):
            sync.refresh_balances(self.conn, self.gw)
        self.assertEqual(snapshots(self.conn), [])
        self.assertEqual(self.report()["not_counted"], {"cards": ["Fake Card"], "loans": ["Fake Loan"]})

    def test_loan_with_no_reading_yet_is_unknown_not_zero(self):
        self.gw.cash = {"acct-loan": None}
        sync.refresh_balances(self.conn, self.gw)
        [point] = self.report()["total"]
        self.assertEqual((point["loans_cents"], point["balance_cents"]), (None, 30000))
        self.assertEqual(self.report()["not_counted"]["loans"], ["Fake Loan"])

    def test_loan_bank_is_asked_no_more_often(self):
        with mock.patch.object(self.gw, "get_account_balances", wraps=self.gw.get_account_balances) as asked:
            cash.refresh(self.conn, self.gw)
        self.assertEqual(asked.call_count, 1)


class MigrationTests(unittest.TestCase):
    def test_v10_database_starts_history_today_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:10]), mock.patch.object(db, "SCHEMA_VERSION", 10):
                conn = db.init_db(path)
                link.save_item(conn, FakeGateway(), "public-1")
            conn.execute("UPDATE accounts SET balance_cents = 1500, balance_date = '2026-11-30' WHERE id = 1")
            conn.execute("INSERT INTO cards (id, name, balance_cents, credit_limit_cents, balance_date)"
                         " VALUES (1, 'Fake Card', 6000, 10000, '2026-11-30'), (2, 'Fake Unknown', NULL, NULL, NULL)")
            before = dt.date.today().isoformat()
            conn.close()
            for _ in range(2):  # opening it again adds nothing
                conn = db.init_db(path)
                self.assertEqual(db.schema_version(conn), db.SCHEMA_VERSION)
                rows = snapshots(conn)
                cards = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
                conn.close()
            self.assertIn(rows[0][0], (before, dt.date.today().isoformat()))
            self.assertEqual([r[1:] for r in rows], [("account", 1, None, 1500, None), ("card", None, 1, 6000, 10000)])
            self.assertEqual(cards, 2)


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = TestClient(create_app(FakeGateway(), Path(tmp.name) / "h.db", phone=ME), base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        self.card = self.client.post("/api/cards", json={"name": "Fake Manual"}).json()["id"]

    def test_typed_balance_is_saved_for_today(self):
        url = f"/api/cards/{self.card}"
        self.client.patch(url, json={"balance": "12.34"})
        self.client.patch(url, json={"balance": "20.00"})
        self.client.patch(url, json={"apr": "19.99"})
        self.client.patch(url, json={"balance": ""})  # clearing it isn't a reading
        [card] = self.client.get("/api/history").json()["cards"]
        self.assertEqual([p["balance_cents"] for p in card["points"]], [2000])

    def test_days_are_checked(self):
        self.assertEqual(self.client.get("/api/history").json()["days"], 90)
        for bad in ("0", "-5", "99999", "x"):
            self.assertEqual(self.client.get(f"/api/history?days={bad}").status_code, 422, bad)

    def test_phone_reads_history_but_cannot_write_it(self):
        self.client.patch(f"/api/cards/{self.card}", json={"balance": "12.34"})
        seen = self.client.get("/api/history?days=90", headers=VIA)
        self.assertEqual((seen.status_code, seen.json()["total"][0]["balance_cents"]), (200, 1234))
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            self.assertEqual(self.client.request(method, "/api/history", headers=VIA, json={}).status_code, 403, method)
        for method, path in (("PATCH", f"/api/cards/{self.card}"), ("POST", "/api/cards/refresh-balances")):
            self.assertEqual(self.client.request(method, path, headers=VIA, json={"balance": "1"}).status_code, 403, path)
        self.assertEqual(self.client.get("/api/history").json()["total"], seen.json()["total"])


if __name__ == "__main__":
    unittest.main()
