import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import categories, db, merchants, rewards, rules, seed_merchants
from spendmax.errors import UserError
from spendmax.web import create_app
from tests.fakes import FakeGateway
from tests.test_rules import RulesCase

GAS = "TRANSPORTATION_GAS"


class MerchantCase(RulesCase):
    def code(self, name):
        match = merchants.lookup(self.conn, name)
        return match and match["reward_category"]

    def everything_filed(self):
        return [tuple(r) for r in self.conn.execute("SELECT id, category_id, category_manual FROM transactions ORDER BY id")]


class LookupOptionTests(MerchantCase):
    def test_every_suggested_merchant_resolves(self):
        self.assertEqual(merchants.suggestions(self.conn), [])
        seed_merchants.seed(self.conn)
        merchants.save(self.conn, "Joe's Diner", "FOOD_AND_DRINK_RESTAURANT")
        names = merchants.suggestions(self.conn)
        self.assertEqual(len(names), len(seed_merchants.ALL) + 1)
        self.assertLessEqual({"Chick-fil-A", "McDonald's", "Joes Diner"}, set(names))
        for name in names:
            self.assertIsNotNone(self.code(name), name)

    def test_categories_put_your_cards_rates_first(self):
        card = rewards.create_card(self.conn, "Card")
        rewards.add_rule(self.conn, card, "FOOD_AND_DRINK", 300)
        rewards.add_rule(self.conn, card, "TRAVEL", 500, start_date="2026-01-01", end_date="2026-03-31")
        rewards.add_rule(self.conn, card, None, 100)
        merchants.save(self.conn, "Wawa", GAS)
        options = rewards.category_options(self.conn, "2026-12-10")
        self.assertEqual(options["bonus"], ["FOOD_AND_DRINK"])  # the travel rate has ended
        self.assertLessEqual({GAS, "TRAVEL"}, set(options["other"]))
        self.assertFalse(set(options["bonus"]) & set(options["other"]))
        self.assertFalse([c for c in options["other"] if c.startswith(rewards.NON_PURCHASE_PREFIXES)])

    def test_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(), Path(tmp) / "m.db"), base_url="http://127.0.0.1") as c:
            card = c.post("/api/cards", json={"name": "Card"}).json()["id"]
            c.post(f"/api/cards/{card}/rules", json={"match_category": GAS, "multiplier": "4"})
            c.put("/api/merchant-category", json={"merchant": "Wawa", "category": GAS})
            options = c.get("/api/lookup-options").json()
            self.assertEqual((options["categories"]["bonus"], options["merchants"]), ([GAS], ["Wawa"]))


class LookupTests(MerchantCase):
    def test_wawa_resolves_to_gas_and_ranks_by_gas_rates(self):
        seed_merchants.seed(self.conn)
        for name, category, rate in (("Pump Card", GAS, 500), ("Food Card", "FOOD_AND_DRINK", 400), ("Flat Card", None, 200)):
            rewards.add_rule(self.conn, rewards.create_card(self.conn, name), category, rate)
        self.assertEqual(self.code("Wawa"), GAS)
        ranking = rewards.best_cards(self.conn, self.code("Wawa"), 10000, "2026-12-10")
        self.assertEqual([(r["card_name"], r["value_cents"]) for r in ranking], [("Pump Card", 500), ("Flat Card", 200), ("Food Card", 100)])
        self.assertEqual(ranking, rewards.best_cards(self.conn, GAS, 10000, "2026-12-10"))

    def test_interest_guardrail_still_applies(self):
        merchants.save(self.conn, "Wawa", GAS)
        pump = rewards.create_card(self.conn, "Pump Card")
        rewards.add_rule(self.conn, pump, GAS, 500)
        rewards.create_card(self.conn, "Plain")
        rewards.update_card(self.conn, pump, interest_override=1)
        ranking = rewards.best_cards(self.conn, self.code("wawa"), 10000, "2026-12-10")
        self.assertEqual([r["card_name"] for r in ranking], ["Plain", "Pump Card"])

    def test_unknown_merchant_is_none(self):
        seed_merchants.seed(self.conn)
        for name in ("Corner Market", "", "  ", "!!", "Wawarama", "TJ Maxx"):
            self.assertIsNone(merchants.lookup(self.conn, name), name)

    def test_saving_makes_it_resolve_next_time(self):
        self.assertIsNone(self.code("Joe's Diner"))
        merchants.save(self.conn, "Joe's Diner", "FOOD_AND_DRINK_RESTAURANT")
        for name in ("Joe's Diner", "joes diner", "JOE’S DINER #12", "joesdiner"):
            self.assertEqual(self.code(name), "FOOD_AND_DRINK_RESTAURANT", name)
        merchants.save(self.conn, "joes diner", "FOOD_AND_DRINK_COFFEE")  # changing it doesn't add another
        self.assertEqual(self.code("Joe's Diner"), "FOOD_AND_DRINK_COFFEE")
        self.assertEqual(len(rules.list_rules(self.conn)), 1)

    def test_longest_name_wins_and_spelling_is_forgiving(self):
        seed_merchants.seed(self.conn)
        for name, code in (("Costco", seed_merchants.SUPERSTORE), ("Costco Gas", GAS), ("costco gas #41", GAS),
                           ("Uber", "TRANSPORTATION_TAXIS_AND_RIDE_SHARES"), ("Uber Eats", "FOOD_AND_DRINK_RESTAURANT"),
                           ("ubereats", "FOOD_AND_DRINK_RESTAURANT"), ("BJs", seed_merchants.SUPERSTORE), ("mcdonalds", "FOOD_AND_DRINK_FAST_FOOD"),
                           ("ATT", "RENT_AND_UTILITIES_TELEPHONE"), ("AT&T", "RENT_AND_UTILITIES_TELEPHONE"), ("tmobile", "RENT_AND_UTILITIES_TELEPHONE"),
                           ("Disney Plus", "ENTERTAINMENT_TV_AND_MOVIES"), ("Disney+", "ENTERTAINMENT_TV_AND_MOVIES")):
            self.assertEqual(self.code(name), code, name)

    def test_ordinary_rules_answer_only_when_their_category_is_precise(self):
        self.rule("Shell", "Groceries")            # FOOD_AND_DRINK_GROCERIES is the only code filed there
        self.rule("Chipotle", "Dining Out")        # FOOD_AND_DRINK: too broad for a card
        self.rule("Employer", "Groceries", direction="in")
        self.rule("Drafted", "Groceries")
        self.conn.execute("UPDATE merchant_rules SET active = 1 WHERE pattern != 'DRAFTED'")
        self.assertEqual([self.code(n) for n in ("Shell", "Chipotle", "Employer", "Drafted")],
                         ["FOOD_AND_DRINK_GROCERIES", None, None, None])

    def test_validation(self):
        for name, code in (("Wawa", "GAS"), ("Wawa", ""), ("Wawa", "TRANSPORTATION GAS"), ("x", GAS), ("", GAS), ("y" * 81, GAS)):
            with self.subTest(name=name, code=code), self.assertRaises(UserError):
                merchants.save(self.conn, name, code)


class FilingUntouchedTests(MerchantCase):
    def setUp(self):
        super().setUp()
        for cents, name, plaid, account in (
                (900, "WAWA 123", "GENERAL_MERCHANDISE_CONVENIENCE_STORES", "cc"), (4000, "WAWA FUEL", GAS, "chk"),
                (5000, "AMAZON.COM", "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES", "cc"), (700, "TARGET", None, "cc"),
                (-8000, "MOBILE DEPOSIT", "TRANSFER_IN_DEPOSIT", "chk"), (-9000, "DOORDASH PAYOUT", "INCOME_GIG_ECONOMY", "chk"),
                (2500, "DOORDASH", "FOOD_AND_DRINK_RESTAURANT", "cc")):
            self.add(cents, name, plaid, account)
        self.rule("Amazon", "Shopping")
        self.rule("DoorDash", "Income", direction="in", scope="cash")
        self.rule("DoorDash", "Dining Out")
        rules.apply(self.conn)

    def test_seeding_and_saving_never_refile_now_or_on_later_syncs(self):
        before = self.everything_filed()
        result = seed_merchants.seed(self.conn)
        merchants.save(self.conn, "Target", GAS)
        self.assertEqual(self.everything_filed(), before)
        with db.transaction(self.conn):
            rules.categorize(self.conn)      # what every sync does
        self.assertEqual(self.everything_filed(), before)
        self.assertEqual(rules.apply(self.conn), {"changed": 0})
        self.assertEqual({name for _, name, _ in result["kept"]}, {"Amazon", "DoorDash"})

    def test_existing_rules_keep_filing_and_gain_a_card_category(self):
        seed_merchants.seed(self.conn)
        found = {(r["pattern"], r["direction"]): r for r in rules.list_rules(self.conn)}
        amazon, payout = found["AMAZON", "any"], found["DOORDASH", "in"]
        self.assertEqual((amazon["category_name"], amazon["reward_category"], amazon["lookup_only"]), ("Shopping", seed_merchants.ONLINE, False))
        self.assertEqual((payout["category_name"], payout["reward_category"]), ("Income", None))

    def test_seeding_twice_adds_nothing_and_keeps_your_choice(self):
        merchants.save(self.conn, "Wawa", "GENERAL_MERCHANDISE_CONVENIENCE_STORES")
        first = seed_merchants.seed(self.conn)
        self.assertEqual([name for _, name, _ in first["skipped"]], ["Wawa"])
        self.assertIsNone(merchants.lookup(self.conn, "Wawa")["note"])  # the note is about gas
        count = len(rules.list_rules(self.conn))
        again = seed_merchants.seed(self.conn)
        self.assertEqual((again["added"], again["kept"], len(rules.list_rules(self.conn))), ([], [], count))
        self.assertEqual(self.code("Wawa"), "GENERAL_MERCHANDISE_CONVENIENCE_STORES")

    def test_a_later_filing_rule_keeps_the_card_category(self):
        merchants.save(self.conn, "Target", seed_merchants.SUPERSTORE)
        self.rule("Target", "Groceries")
        rules.apply(self.conn)
        [target] = [r for r in rules.list_rules(self.conn) if r["pattern"] == "TARGET"]
        self.assertEqual((target["category_name"], target["reward_category"], target["lookup_only"]), ("Groceries", seed_merchants.SUPERSTORE, False))

    def test_deleting_a_lookup_refiles_nothing(self):
        merchants.save(self.conn, "Wawa", GAS)
        before = self.everything_filed()
        [wawa] = [r for r in rules.list_rules(self.conn) if r["pattern"] == "WAWA"]
        rules.delete_rule(self.conn, wawa["id"])
        self.assertEqual(self.everything_filed(), before)
        self.assertIsNone(self.code("Wawa"))


class SeedListTests(unittest.TestCase):
    def test_list_is_valid(self):
        names = [merchants.clean(name) for _, name, _ in seed_merchants.ALL]
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual(set(seed_merchants.NOTES), {name for _, name, _ in seed_merchants.ALL})
        for _, _, code in seed_merchants.ALL:
            merchants.check_category(code)


class SeedCommandTests(unittest.TestCase):
    def test_preview_changes_nothing_and_apply_backs_up_before_upgrading(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".env").write_text("PLAID_CLIENT_ID=fake\nPLAID_SECRET=fake\nPLAID_ENV=sandbox\n")
            path = home / "spendmax.db"
            with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:8]), mock.patch.object(db, "SCHEMA_VERSION", 8):
                conn = db.init_db(path)
                categories.seed_defaults(conn)
                conn.execute("INSERT INTO merchant_rules (match_on, pattern, direction, scope, action, active)"
                             " VALUES ('name', 'OLD RULE', 'any', 'any', 'review', 1)")
                conn.close()

            def version(p):
                c = db.connect(p)
                try:
                    return db.schema_version(c)
                finally:
                    c.close()

            env = {k: v for k, v in os.environ.items() if not k.startswith(("PLAID_", "SPENDMAX_"))} | {"SPENDMAX_HOME": tmp}
            with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()) as out:
                before = path.read_bytes()
                seed_merchants.main([])
                self.assertIn("nothing was changed", out.getvalue())
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse((home / "backups").exists())
                seed_merchants.main(["--apply"])
            [snapshot] = (home / "backups").iterdir()
            self.assertEqual((version(snapshot), version(path)), (8, db.SCHEMA_VERSION))
            conn = db.connect(path)
            self.addCleanup(conn.close)
            found = {r["pattern"]: r for r in rules.list_rules(conn)}
            self.assertEqual((found["OLD RULE"]["lookup_only"], found["OLD RULE"]["reward_category"]), (False, None))
            self.assertTrue(found["WAWA"]["lookup_only"])


class ApiTests(unittest.TestCase):
    def test_lookup_save_lookup(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(), Path(tmp) / "m.db"), base_url="http://127.0.0.1") as c:
            get = lambda name: c.get("/api/merchant-category", params={"merchant": name}).json()["match"]
            self.assertIsNone(get("Fake Fuel & Co"))
            body = {"merchant": "Fake Fuel & Co", "category": GAS}
            self.assertEqual(c.put("/api/merchant-category", json=body).status_code, 200)
            self.assertEqual(get("fake fuel & co"), {"pattern": "FAKE FUEL CO", "reward_category": GAS, "note": None})
            self.assertEqual(c.put("/api/merchant-category", json=body | {"category": "Gas"}).status_code, 400)
            self.assertEqual(c.put("/api/merchant-category", json=body, headers={"Origin": "https://evil.example"}).status_code, 403)
            [rule] = c.get("/api/merchant-rules").json()["rules"]
            self.assertTrue(rule["lookup_only"])


if __name__ == "__main__":
    unittest.main()
