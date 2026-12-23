import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import card_balances, db, link, rewards, seed_cards
from spendmax.errors import UserError
from spendmax.plaid_gateway import AccountInfo, PlaidGateway
from spendmax.web import create_app
from tests.fakes import FakeGateway

DAY = "2026-12-10"
CARDS = [AccountInfo(f"acct-{n}", f"Fake Card {n}", None, "credit", "credit card") for n in (1, 2, 3)]
FAKE_SPEC = [
    {"name": "Fake Gas Card", "issuer": "Test Bank", "account_id": 1, "annual_fee": "95", "cents_per_point": "0.6",
     "apr": "27.49", "interest": "no", "promo_end_date": "2027-05-26", "to_confirm": "the annual fee",
     "rules": [{"category": "TRANSPORTATION_GAS", "rate": "5", "cap": "500", "period": "month"}, {"rate": "1"}]},
    {"name": "Fake Unlinked", "rules": [{"rate": "1.5"}]},
]


class CardCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        self.gw = FakeGateway(accounts=CARDS)
        link.save_item(self.conn, self.gw, "public-1")

    def card(self, name, rate, account_id=None, **details):
        card_id = rewards.create_card(self.conn, name, account_id=account_id)
        rewards.add_rule(self.conn, card_id, None, rate)
        rewards.update_card(self.conn, card_id, **details)
        return card_id

    def interest(self, account_id, date, cents=2500):
        self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
            " VALUES (?, ?, ?, 'INTEREST', ?, 'BANK_FEES_INTEREST_CHARGE')", (account_id, f"i{account_id}{date}", date, cents))

    def rank(self, amount=10000, date=DAY):
        return rewards.best_cards(self.conn, None, amount, date)

    def names(self, **kw):
        return [r["card_name"] for r in self.rank(**kw)]


class RankingTests(CardCase):
    def test_card_charging_interest_is_last_despite_best_rate(self):
        self.card("Costly", 500, 1, balance_cents=90000)
        self.card("Plain", 100, 2, balance_cents=5000)
        self.interest(1, "2026-12-02")
        ranking = self.rank()
        self.assertEqual([r["card_name"] for r in ranking], ["Plain", "Costly"])
        self.assertEqual([r["accruing_interest"] for r in ranking], [False, True])

    def test_promo_card_is_exempt_through_its_last_day(self):
        self.card("Promo", 500, 1, balance_cents=90000, promo_end_date=DAY)
        self.card("Plain", 100, 2)
        self.interest(1, "2026-12-02")
        self.assertEqual(self.names()[0], "Promo")
        self.assertEqual(self.names(date="2026-12-11")[0], "Plain")

    def test_paid_in_full_is_exempt(self):
        self.card("Balance, no interest", 500, 1, balance_cents=90000)
        self.card("Zero now", 400, 2, balance_cents=0)
        self.card("Plain", 100, 3)
        self.interest(2, "2026-12-02")
        self.assertEqual(self.names(), ["Balance, no interest", "Zero now", "Plain"])

    def test_old_interest_and_interest_refunds_dont_count(self):
        self.card("Old", 500, 1, balance_cents=100)
        self.card("Refunded", 400, 2, balance_cents=100)
        self.interest(1, "2026-10-01")
        self.interest(2, "2026-12-02", cents=-2500)
        self.assertEqual([r["accruing_interest"] for r in self.rank()], [False, False])

    def test_unlinked_card_is_unknown_until_you_say(self):
        card_id = self.card("Unlinked", 500)
        self.card("Plain", 100, 2)
        self.assertIsNone(self.rank()[0]["accruing_interest"])
        rewards.update_card(self.conn, card_id, interest_override=1)
        self.assertEqual(self.names()[-1], "Unlinked")

    def test_math_adds_up_when_a_cap_splits_the_purchase(self):
        card_id = rewards.create_card(self.conn, "Capped", cents_per_point_x100=60)
        rewards.add_rule(self.conn, card_id, None, 500, 6000, "month")
        [r] = self.rank()
        self.assertEqual(r["math"], [{"amount_cents": 6000, "multiplier_x100": 500}, {"amount_cents": 4000, "multiplier_x100": 100}])
        shown = sum(p["amount_cents"] * p["multiplier_x100"] for p in r["math"]) * r["cents_per_point_x100"]
        self.assertEqual(shown, r["value_e6"])
        self.assertEqual(r["value_cents"], 204)  # ($60 x 5 + $40 x 1) x 0.6 cents


class BalanceTests(CardCase):
    def test_refresh_updates_linked_cards_and_keeps_manual_limit(self):
        self.card("A", 100, 1, credit_limit_cents=700000)
        self.card("Unlinked", 100, balance_cents=123)
        self.gw.balances = {"acct-1": (4567, None), "acct-2": (1, 2)}
        self.assertEqual(card_balances.refresh(self.conn, self.gw, DAY), {"updated": 1, "errors": []})
        rows = [tuple(r) for r in self.conn.execute("SELECT balance_cents, credit_limit_cents, balance_date FROM cards ORDER BY id")]
        self.assertEqual(rows, [(4567, 700000, DAY), (123, None, None)])

    def test_failed_bank_is_reported_and_changes_nothing(self):
        self.card("A", 100, 1, balance_cents=5)
        self.gw.balance_error = "ITEM_LOGIN_REQUIRED"
        result = card_balances.refresh(self.conn, self.gw, DAY)
        self.assertEqual((result["updated"], result["errors"][0]["error"]), (0, "ITEM_LOGIN_REQUIRED"))
        self.assertEqual(self.conn.execute("SELECT balance_cents FROM cards").fetchone()[0], 5)

    def test_gateway_reads_credit_accounts_only(self):
        def account(id, type, current, limit):
            return NS(account_id=id, type=type, balances=NS(current=current, limit=limit))
        accounts = [account("c", "credit", 12.3, 5000.0), account("n", "credit", None, None), account("x", "investment", 0.12345, None)]
        gateway = PlaidGateway(NS(accounts=NS(get=lambda access_token: NS(accounts=accounts))))
        self.assertEqual(gateway.get_card_balances("fake"), {"c": (1230, 500000), "n": (None, None)})


class SeedTests(CardCase):
    def test_seed_creates_cards_and_rules(self):
        seed_cards.seed(self.conn, FAKE_SPEC)
        gas, unlinked = rewards.list_cards(self.conn)
        self.assertEqual((gas["annual_fee_cents"], gas["cents_per_point_x100"], gas["promo_end_date"], gas["to_confirm"]),
                         (9500, 60, "2027-05-26", "the annual fee"))
        self.assertEqual([(r["match_category"], r["multiplier_x100"], r["cap_cents"]) for r in gas["rules"]],
                         [("TRANSPORTATION_GAS", 500, 50000), (None, 100, None)])
        self.assertEqual((gas["apr_x100"], gas["interest_override"]), (2749, 0))
        self.assertEqual((unlinked["account_id"], unlinked["apr_x100"], unlinked["interest_override"]), (None, None, None))

    def test_seed_is_all_or_nothing(self):
        for bad in ({"name": "Fake Unlinked"}, {"name": "X", "account_id": 99}, {"name": "X", "aprr": "1"}, {"name": "X", "interest": "maybe"},
                    {"name": "X", "rules": [{"rate": "1", "cap": "5"}]}):
            with self.subTest(bad=bad), self.assertRaises(UserError):
                seed_cards.seed(self.conn, FAKE_SPEC + [bad])
            self.assertEqual(rewards.list_cards(self.conn), [])

    def test_command_rehearses_by_default_and_backs_up_before_applying(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
                "SPENDMAX_HOME": tmp, "PLAID_CLIENT_ID": "fake", "PLAID_SECRET": "fake", "PLAID_ENV": "sandbox"}):
            os.environ.pop("SPENDMAX_DB", None)
            path = Path(tmp) / "spendmax.db"
            conn = db.init_db(path)
            link.save_item(conn, self.gw, "public-1")
            conn.close()
            spec = Path(tmp) / "cards.json"
            spec.write_text(json.dumps(FAKE_SPEC))
            before = path.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                seed_cards.main([str(spec)])
            self.assertIn("nothing was changed", out.getvalue())
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse((Path(tmp) / "backups").exists())
            with contextlib.redirect_stdout(io.StringIO()):
                seed_cards.main([str(spec), "--apply"])
            conn = db.connect(path)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0], 2)
            conn.close()
            self.assertEqual(len(list((Path(tmp) / "backups").glob("*.db"))), 1)


class ApiTests(unittest.TestCase):
    def test_details_can_be_set_cleared_and_confirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            gw = FakeGateway(accounts=CARDS)
            gw.balances = {"acct-1": (1000, 200000)}
            with TestClient(create_app(gw, Path(tmp) / "c.db"), base_url="http://127.0.0.1") as client:
                client.post("/api/exchange", json={"public_token": "public-1"})
                cid = client.post("/api/cards", json={"name": "Fake", "account_id": 1}).json()["id"]
                url = f"/api/cards/{cid}"
                get = lambda: client.get("/api/cards").json()["cards"][0]
                self.assertEqual(client.patch(url, json={"apr": "27.49", "promo_end_date": "2027-01-31", "interest": "yes"}).status_code, 200)
                self.assertEqual((get()["apr_x100"], get()["promo_end_date"], get()["accruing_interest"]), (2749, "2027-01-31", True))
                self.assertEqual(client.post("/api/cards/refresh-balances").json()["updated"], 1)
                self.assertEqual((get()["balance_cents"], get()["credit_limit_cents"]), (1000, 200000))
                client.patch(url, json={"apr": "", "promo_end_date": "", "interest": "auto", "confirmed": True})
                self.assertEqual((get()["apr_x100"], get()["promo_end_date"], get()["interest_override"], get()["to_confirm"]), (None,) * 4)
                for bad in ({"apr": "150"}, {"credit_limit": "-1"}, {"promo_end_date": "soon"}):
                    self.assertEqual(client.patch(url, json=bad).status_code, 400, bad)


if __name__ == "__main__":
    unittest.main()
