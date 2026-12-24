import random
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from spendmax import budget, categories, db, link, rules, sync
from spendmax.errors import NotFound, UserError
from spendmax.plaid_gateway import AccountInfo
from spendmax.web import create_app
from tests.fakes import FakeGateway

ACCOUNTS = [AccountInfo("chk", "Checking", None, "depository", "checking"),
            AccountInfo("sav", "Savings", None, "depository", "savings"),
            AccountInfo("inv", "Brokerage", None, "investment", "brokerage"),
            AccountInfo("loan", "Car Loan", None, "loan", "auto"),
            AccountInfo("cc", "Gold Card", None, "credit", "credit card")]
PAYMENT = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
MONTH = "2026-12"


class RulesCase(unittest.TestCase):
    def setUp(self):
        self.conn = db.init_db(":memory:")
        self.addCleanup(self.conn.close)
        link.save_item(self.conn, FakeGateway(accounts=ACCOUNTS), "public-1")
        categories.seed_defaults(self.conn)
        self.n = 0
        self.refresh()

    def refresh(self):
        self.cat = {c["name"]: c["id"] for c in categories.list_categories(self.conn)}

    def add(self, cents, name, plaid=None, account="chk", day=5, merchant="same", month=MONTH):
        self.n += 1
        return self.conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, merchant_name, amount_cents, plaid_category)"
            " VALUES ((SELECT id FROM accounts WHERE plaid_account_id = ?), ?, ?, ?, ?, ?, ?)",
            (account, f"t{self.n}", f"{month}-{day:02d}", name, name if merchant == "same" else merchant, cents, plaid)).lastrowid

    def rule(self, pattern, category=None, **kw):
        kw.setdefault("action", "category" if category else "review")
        return rules.add_draft(self.conn, pattern, category_id=self.cat[category] if category else None, **kw)

    def filed(self, txn_id):
        return self.conn.execute("SELECT c.name FROM transactions t LEFT JOIN categories c ON c.id = t.category_id"
                                 " WHERE t.id = ?", (txn_id,)).fetchone()[0]

    def month(self):
        b = budget.month_budget(self.conn, MONTH)
        return b, {l.name: l.available for l in b.lines + b.payments}


class EngineTests(RulesCase):
    def test_same_merchant_by_direction_and_account(self):
        for name, kind in (("Delivery", "income"), ("CVS pay", "income"), ("Eating out", "expense"), ("Health", "expense")):
            categories.create_category(self.conn, name, kind=kind)
        self.refresh()
        self.rule("DoorDash", "Delivery", direction="in", scope="cash")
        self.rule("DoorDash", "Eating out")
        self.rule("CVS", "CVS pay", direction="in", scope="cash")
        self.rule("CVS", "Health")
        self.rule("Uber", "Delivery", direction="in", scope="cash")
        self.rule("Uber", "Transportation")
        self.rule("Uber Eats", "Eating out", direction="out")
        ids = {
            self.add(-9000, "DOORDASH, INC. PAYOUT", "INCOME_WAGES"): "Delivery",
            self.add(2500, "DD *DOORDASH CHIPOTLE", account="cc"): "Eating out",
            self.add(-2500, "DOORDASH refund", account="cc"): "Eating out",
            self.add(-50000, "CVS PAYROLL", "INCOME_WAGES", merchant=None): "CVS pay",
            self.add(1200, "CVS/PHARMACY #01", account="cc"): "Health",
            self.add(-1200, "CVS/PHARMACY #01", account="cc"): "Health",
            self.add(1800, "UBER *TRIP", account="cc"): "Transportation",
            self.add(2200, "UBER *EATS", account="cc"): "Eating out",
            self.add(-7000, "UBER PAYOUT", "INCOME_WAGES"): "Delivery",
        }
        rules.apply(self.conn)
        self.assertEqual({i: self.filed(i) for i in ids}, ids)

    def test_short_patterns_match_whole_words_only(self):
        self.rule("BP", "Transportation")
        a, b = self.add(100, "BP #123", "X"), self.add(100, "BPLUS STORE", "X")
        rules.apply(self.conn)
        self.assertEqual((self.filed(a), self.filed(b)), ("Transportation", None))

    def test_bank_rule_is_weaker_than_name_rule(self):
        self.rule("FOOD_AND_DRINK", "Groceries", match_on="bank")
        self.rule("Chipotle", "Dining Out")
        a = self.add(100, "Chipotle", "FOOD_AND_DRINK_FAST_FOOD", account="cc")
        b = self.add(100, "Other", "FOOD_AND_DRINK_FAST_FOOD", account="cc")
        rules.apply(self.conn)
        self.assertEqual((self.filed(a), self.filed(b)), ("Dining Out", "Groceries"))

    def test_review_queue_instead_of_guessing(self):
        for p in ("Venmo", "Zelle", "ATM"):
            self.rule(p)
        self.rule("FOOD_AND_DRINK", "Dining Out", match_on="bank")  # doesn't vouch for unknown merchants
        ids = [self.add(5000, "VENMO CASHOUT", "TRANSFER_OUT_ACCOUNT_TRANSFER"),
               self.add(-5000, "Zelle from someone", "TRANSFER_IN_ACCOUNT_TRANSFER", account="sav"),  # equal, but not a pair
               self.add(6000, "ATM withdrawal", "TRANSFER_OUT_WITHDRAWAL"),
               self.add(4000, "MYSTERY CATERING", "FOOD_AND_DRINK_RESTAURANT", merchant=None, account="cc"),
               self.add(7700, "To outside account", "TRANSFER_OUT_ACCOUNT_TRANSFER"),
               self.add(8800, "SOME CARD PMT", PAYMENT)]
        rules.apply(self.conn)
        self.assertEqual([self.filed(i) for i in ids], [None] * 6)
        self.assertEqual(self.month()[0].uncategorized_count, 6)

    def test_transfers_in_are_income_only_by_name_or_by_hand(self):
        self.rule("TRANSFER_IN", "Income", match_on="bank")
        self.rule("Statement credit", "Income", direction="in")
        venmo = self.add(-5000, "Venmo", "TRANSFER_IN_TRANSFER_IN_FROM_APPS")
        chime = self.add(-4000, "CHIME FINANCIAL", "TRANSFER_IN_OTHER_TRANSFER_IN")
        credit = self.add(-300, "STATEMENT CREDIT", "TRANSFER_IN_OTHER_TRANSFER_IN", account="cc")
        rules.apply(self.conn)
        self.assertEqual([self.filed(i) for i in (venmo, chime, credit)], [None, None, "Income"])
        self.assertEqual(self.month()[0].income, 0)
        categories.set_transaction_category(self.conn, venmo, self.cat["Income"])
        self.assertEqual((self.filed(venmo), self.month()[0].income), ("Income", 5000))

    def test_transfers_between_linked_accounts_are_found(self):
        a = self.add(10000, "To savings", "TRANSFER_OUT_SAVINGS", day=3)
        b = self.add(-10000, "From checking", "TRANSFER_IN_SAVINGS", account="sav", day=5)
        late = self.add(-10000, "From checking", "TRANSFER_IN_SAVINGS", account="sav", day=20)
        rules.apply(self.conn)
        self.assertEqual([self.filed(i) for i in (a, b, late)], ["Transfers", "Transfers", None])
        self.assertEqual(self.month()[0].ready_to_assign, 0)

    def test_investment_and_loan_accounts_are_not_cash(self):
        pay = self.add(30000, "Car lender", "LOAN_PAYMENTS_CAR_PAYMENT")
        loan_side = self.add(-30000, "Payment", "LOAN_PAYMENTS_CAR_PAYMENT", account="loan")
        moved = self.add(20000, "To brokerage", "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS")
        self.add(-20000, "From bank", "TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS", account="inv")
        self.add(-500, "Dividend", "INCOME_DIVIDENDS", account="inv")
        rules.apply(self.conn)
        self.assertEqual([self.filed(i) for i in (pay, loan_side, moved)], ["Loan Payments", "Transfers", None])
        b, left = self.month()
        self.assertEqual((b.income, b.ready_to_assign, left["Loan Payments"]), (0, 0, -30000))

    def test_refund_follows_original_even_if_pinned(self):
        buy = self.add(3000, "Amazon", "GENERAL_MERCHANDISE_ONLINE", account="cc", day=2)
        categories.set_transaction_category(self.conn, buy, self.cat["Medical"])
        self.rule("Amazon", "Shopping")
        refund = self.add(-3000, "Amazon", "GENERAL_MERCHANDISE_ONLINE", account="cc", day=9)
        rules.apply(self.conn)
        self.assertEqual(self.filed(refund), "Medical")
        # Two possible originals in different categories: use the normal rule.
        self.add(8000, "Amazon", "GENERAL_MERCHANDISE_ONLINE", account="cc", day=3)
        unsure = self.add(-1000, "Amazon", "GENERAL_MERCHANDISE_ONLINE", account="cc", day=10)
        rules.apply(self.conn)
        self.assertEqual(self.filed(unsure), "Shopping")

    def test_manual_pick_wins_and_future_syncs_use_rules(self):
        t = self.add(100, "Chewy", "GENERAL_MERCHANDISE", account="cc")
        categories.set_transaction_category(self.conn, t, self.cat["Medical"])
        self.rule("Chewy", "Home")
        rules.apply(self.conn)
        self.assertEqual(self.filed(t), "Medical")
        new = self.add(200, "Chewy", "GENERAL_MERCHANDISE", account="cc")
        sync.sync_all(self.conn, FakeGateway(accounts=ACCOUNTS))
        self.assertEqual((self.filed(t), self.filed(new)), ("Medical", "Home"))

    def test_drafts_do_nothing_until_applied(self):
        t = self.add(100, "Chewy", "GENERAL_MERCHANDISE", account="cc")
        categories.apply_rules(self.conn)
        self.rule("Chewy", "Home")
        sync.sync_all(self.conn, FakeGateway(accounts=ACCOUNTS))
        self.assertEqual(self.filed(t), "Shopping")

    def test_preview_matches_apply_and_changes_nothing(self):
        t = self.add(100, "Chewy", "GENERAL_MERCHANDISE", account="cc")
        self.add(100, "Chewy", "GENERAL_MERCHANDISE", account="cc", month="2026-11")
        categories.apply_rules(self.conn)
        self.rule("Chewy", "Home")
        dump = list(self.conn.iterdump())
        p = rules.preview(self.conn, MONTH)
        self.assertEqual(list(self.conn.iterdump()), dump)
        self.assertEqual([(c["id"], c["from"], c["to"]) for c in p["changes"]], [(t, "Shopping", "Home")])
        self.assertEqual((p["other_months"], p["changes"][0]["reason"]), (1, "rule: CHEWY"))
        self.assertEqual(rules.apply(self.conn)["changed"], 2)
        self.assertEqual(rules.preview(self.conn, MONTH)["changes"], [])

    def test_new_draft_replaces_active_rule_on_apply(self):
        t = self.add(100, "Chewy", "X", account="cc")
        self.rule("Chewy", "Home"); rules.apply(self.conn)
        self.rule("Chewy", "Shopping")
        self.assertEqual(len(rules.list_rules(self.conn)), 2)
        rules.apply(self.conn)
        [r] = rules.list_rules(self.conn)
        self.assertEqual((self.filed(t), r["active"]), ("Shopping", True))
        rules.delete_rule(self.conn, r["id"])
        self.assertIsNone(self.filed(t))

    def test_validation(self):
        for kw in ({"pattern": "!"}, {"pattern": "OK", "direction": "up"}, {"pattern": "OK", "action": "category"}):
            with self.subTest(kw=kw), self.assertRaises(UserError):
                rules.add_draft(self.conn, **kw)
        with self.assertRaises(NotFound):
            rules.add_draft(self.conn, "OK", category_id=999)


class PaymentBucketTests(RulesCase):
    def test_purchase_funds_bucket_and_payment_draws_it_down(self):
        budget.set_start(self.conn, MONTH, 100000)
        budget.set_allocation(self.conn, MONTH, self.cat["Groceries"], 30000)
        self.add(20000, "Market", "FOOD_AND_DRINK_GROCERIES", account="cc", day=2)
        self.add(-5000, "Market", "FOOD_AND_DRINK_GROCERIES", account="cc", day=3)
        rules.apply(self.conn)
        b, left = self.month()
        self.assertEqual((b.ready_to_assign, left["Groceries"], left["Gold Card"]), (70000, 15000, 15000))

        out = self.add(15000, "CARD AUTOPAY", PAYMENT, day=10)
        self.add(-15000, "PAYMENT THANK YOU", PAYMENT, account="cc", day=11)
        rules.apply(self.conn)
        b, left = self.month()
        self.assertEqual((b.ready_to_assign, left["Groceries"], left["Gold Card"]), (70000, 15000, 0))
        self.assertEqual(self.filed(out), "Gold Card")
        self.assertEqual(b.income, 0)

    def test_paying_old_debt_shows_short_until_assigned(self):
        budget.set_start(self.conn, MONTH, 100000)
        self.add(40000, "CARD AUTOPAY", PAYMENT, day=10)
        self.add(-40000, "PAYMENT THANK YOU", PAYMENT, account="cc", day=10)
        rules.apply(self.conn)
        b, left = self.month()
        self.assertEqual((b.ready_to_assign, left["Gold Card"]), (100000, -40000))
        budget.set_allocation(self.conn, MONTH, self.cat["Gold Card"], 40000)
        b, left = self.month()
        self.assertEqual((b.ready_to_assign, left["Gold Card"], b.assigned), (60000, 0, 40000))

    def test_linking_a_card_with_old_debt_leaves_ready_to_assign_alone(self):
        budget.set_start(self.conn, MONTH, 100000)
        self.add(4200000, "Old purchases", "GENERAL_MERCHANDISE", account="cc", month="2026-08")
        rules.apply(self.conn)
        b, left = self.month()
        self.assertEqual((b.ready_to_assign, left["Gold Card"]), (100000, 0))

    def test_rewards_credited_to_a_card_are_not_cash(self):
        cid = categories.create_category(self.conn, "Rewards", kind="income"); self.refresh()
        self.rule("Cashback", "Rewards", direction="in")
        on_card = self.add(-2500, "CASHBACK CREDIT", account="cc")
        self.add(-1000, "CASHBACK DEPOSIT")
        rules.apply(self.conn)
        b, left = self.month()
        self.assertEqual((self.filed(on_card), b.income, b.ready_to_assign, left["Gold Card"]), ("Rewards", 1000, 1000, 0))
        self.assertTrue(cid)

    def test_unlinked_card_draws_from_cash_side_then_merges_once_linked(self):
        categories.create_category(self.conn, "Discover", kind="payment"); self.refresh()
        self.rule("Discover", "Discover", direction="out", scope="cash")
        budget.set_allocation(self.conn, MONTH, self.cat["Discover"], 6000)
        self.add(10000, "DISCOVER E-PAYMENT", PAYMENT)
        rules.apply(self.conn)
        self.assertEqual(self.month()[1]["Discover"], -4000)

        self.conn.execute("INSERT INTO accounts (item_id, plaid_account_id, name, type) VALUES (1, 'disc', 'Discover it', 'credit')")
        categories.ensure_payment_buckets(self.conn); self.refresh()
        self.add(-10000, "PAYMENT RECEIVED", PAYMENT, account="disc")
        with self.assertRaises(UserError):
            categories.merge_payment_bucket(self.conn, self.cat["Discover it"], self.cat["Gold Card"])
        categories.merge_payment_bucket(self.conn, self.cat["Discover"], self.cat["Discover it"])
        left = self.month()[1]
        self.assertNotIn("Discover", left)
        self.assertEqual(left["Discover it"], -4000)  # counted once

    def test_linked_bucket_is_protected_and_seeding_ignores_buckets(self):
        for change in ({"kind": "expense"}, {"archived": True}):
            with self.assertRaises(UserError):
                categories.update_category(self.conn, self.cat["Gold Card"], **change)
        conn = db.init_db(":memory:"); self.addCleanup(conn.close)
        link.save_item(conn, FakeGateway(accounts=ACCOUNTS), "p")
        categories.seed_defaults(conn)  # a bucket alone doesn't count as "has categories"

    def test_every_dollar_of_cash_is_somewhere(self):
        """Cash = ready to assign + categories + buckets, for random histories."""
        rng = random.Random(7)
        spend = [("Market", "FOOD_AND_DRINK_GROCERIES"), ("Cinema", "ENTERTAINMENT"), ("Interest", "BANK_FEES")]
        for round_ in range(25):
            self.conn.execute("DELETE FROM transactions"); self.conn.execute("DELETE FROM allocations")
            cash = start = rng.randrange(0, 500000)
            budget.set_start(self.conn, MONTH, start)
            for i in range(30):
                day, cents = rng.randrange(1, 28), rng.randrange(100, 90000) * 100 + i  # unique amounts
                move = rng.choice(["cash", "card", "card", "refund", "pay", "income", "transfer"])
                name, plaid = rng.choice(spend)
                if move == "cash": self.add(cents, name, plaid, day=day); cash -= cents
                if move == "card": self.add(cents, name, plaid, account="cc", day=day)
                if move == "refund": self.add(-cents, name, plaid, account="cc", day=day)
                if move == "income": self.add(-cents, "Payroll", "INCOME_WAGES", day=day); cash += cents
                if move == "pay":
                    self.add(cents, "Autopay", PAYMENT, day=day); cash -= cents
                    self.add(-cents, "Thank you", PAYMENT, account="cc", day=day + 1)
                if move == "transfer":
                    self.add(cents, "Move", "TRANSFER_OUT_SAVINGS", day=day)
                    self.add(-cents, "Move", "TRANSFER_IN_SAVINGS", account="sav", day=day)
            for name in ("Groceries", "Entertainment", "Gold Card"):
                budget.set_allocation(self.conn, MONTH, self.cat[name], rng.randrange(0, 90000))
            rules.apply(self.conn)
            b, left = self.month()
            self.assertEqual(b.uncategorized_count, 0)
            self.assertEqual(b.ready_to_assign + sum(left.values()), cash, f"round {round_}")


class ImportTests(RulesCase):
    HEAD = "match,pattern,direction,account,action,category,kind,group,replaces\n"

    def test_import_creates_renames_and_drafts(self):
        budget.set_allocation(self.conn, MONTH, self.cat["Dining Out"], 5000)
        out = rules.import_csv(self.conn, "\ufeff" + self.HEAD
                               + "name,Chipotle,,,,Eating out,,,Dining Out\n"
                               + "name,DoorDash,in,cash,,Income: Delivery,income,,\n"
                               + ",,,,,Taxes,expense,Bills,\n"
                               + "bank,TRANSFER_OUT_WITHDRAWAL,,,review,,,,\n\n")
        self.assertEqual(out, {"rules": 3, "created": ["Income: Delivery", "Taxes"], "renamed": ["Dining Out → Eating out"]})
        self.assertEqual(self.month()[1]["Eating out"], 5000)  # assigned money kept
        self.assertFalse(any(r["active"] for r in rules.list_rules(self.conn)))

    def test_bad_row_imports_nothing(self):
        with self.assertRaises(UserError) as ctx:
            rules.import_csv(self.conn, self.HEAD + "name,Good,,,,New one,,,\nname,Bad,sideways,,,New one,,,\n")
        self.assertIn("line 3", str(ctx.exception))
        self.refresh()
        self.assertNotIn("New one", self.cat)
        self.assertEqual(rules.list_rules(self.conn), [])
        with self.assertRaises(UserError):
            rules.import_csv(self.conn, "nonsense\n1\n")


class RulesApiTests(unittest.TestCase):
    def test_flow(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(), Path(tmp) / "r.db"), base_url="http://127.0.0.1") as c:
            c.post("/api/exchange", json={"public_token": "p"})
            c.post("/api/categories/seed")
            self.assertEqual(c.get("/rules").status_code, 200)
            self.assertEqual([p["name"] for p in c.get("/api/budget/2026-12").json()["payments"]], ["Plaid Credit Card"])
            self.assertEqual(c.post("/api/merchant-rules/import", json={"csv": "pattern,category\nChewy,Pet\n"}).json()["rules"], 1)
            self.assertEqual(c.post("/api/merchant-rules/preview/2026-12").json()["changes"], [])
            self.assertFalse(c.get("/api/merchant-rules").json()["enabled"])
            self.assertEqual(c.post("/api/merchant-rules/apply").json(), {"changed": 0})
            [rule] = c.get("/api/merchant-rules").json()["rules"]
            self.assertTrue(rule["active"])
            self.assertEqual(c.delete(f"/api/merchant-rules/{rule['id']}").status_code, 200)
            self.assertEqual(c.post("/api/merchant-rules/preview/nope").status_code, 400)
            self.assertEqual(c.post("/api/merchant-rules/apply", headers={"Origin": "https://evil.example"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
