import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from spendmax import db
from spendmax.routes_budget import parse_money
from spendmax.web import create_app
from tests.fakes import FakeGateway


class BudgetApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "api.db"
        self.client = TestClient(create_app(FakeGateway(), self.db_path), base_url="http://127.0.0.1")
        self.client.post("/api/exchange", json={"public_token": "public-1"})

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def ok(self, res):
        self.assertLess(res.status_code, 300, res.text)
        return res.json()

    def add_txn(self, tid, amount_cents, plaid_category):
        conn = db.connect(self.db_path)
        conn.execute(
            "INSERT INTO transactions (account_id, plaid_transaction_id, date, name, amount_cents, plaid_category)"
            " VALUES (1, ?, '2026-12-03', 'x', ?, ?)", (tid, amount_cents, plaid_category))
        conn.close()

    def test_budget_flow(self):
        self.ok(self.client.post("/api/categories/seed"))
        cats = {c["name"]: c["id"] for c in self.ok(self.client.get("/api/categories"))["categories"]}
        self.add_txn("pay", -100000, "INCOME_WAGES")
        self.add_txn("food", 2500, "FOOD_AND_DRINK_GROCERIES")
        self.ok(self.client.post("/api/sync"))  # empty sync; rules are applied afterwards
        self.ok(self.client.put(f"/api/allocations/2026-12/{cats['Groceries']}", json={"amount": "$1,000.00"}))

        b = self.ok(self.client.get("/api/budget/2026-12"))
        self.assertEqual((b["income"], b["ready_to_assign"], b["prev"], b["next"]), (100000, 0, "2026-11", "2027-01"))
        groceries = next(l for l in b["lines"] if l["name"] == "Groceries")
        self.assertEqual(groceries["available"], 97500)

    def test_bad_input_returns_400(self):
        self.ok(self.client.post("/api/categories", json={"name": "Food"}))
        res = self.client.put("/api/allocations/2026-12/1", json={"amount": "12.345"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("not a valid amount", res.json()["error"])
        self.assertEqual(self.client.get("/api/budget/2026-13").status_code, 400)
        self.assertEqual(self.client.post("/api/categories", json={"name": "Food"}).status_code, 400)
        self.assertEqual(self.client.put("/api/allocations/2026-12/999", json={"amount": "1"}).status_code, 404)

    def test_categorize_transaction(self):
        cid = self.ok(self.client.post("/api/categories", json={"name": "Food"}))["id"]
        self.add_txn("t1", 500, "FOOD")
        [t] = self.ok(self.client.get("/api/transactions/2026-12?uncategorized=true"))["transactions"]
        self.ok(self.client.put(f"/api/transactions/{t['id']}/category", json={"category_id": cid}))
        self.assertEqual(self.ok(self.client.get("/api/transactions/2026-12?uncategorized=true"))["transactions"], [])

    def test_writes_from_other_sites_refused(self):
        for method, path in (("put", "/api/settings/start"), ("delete", "/api/rules/FOOD"), ("patch", "/api/categories/1")):
            with self.subTest(path=path):
                res = getattr(self.client, method)(path, headers={"Origin": "https://evil.example"})
                self.assertEqual(res.status_code, 403)


class ParseMoneyTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_money("$1,234.50"), 123450)
        self.assertEqual(parse_money(""), 0)
        self.assertEqual(parse_money(" 7 "), 700)


if __name__ == "__main__":
    unittest.main()
