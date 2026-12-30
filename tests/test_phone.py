"""Phone access, the background app and the Tailscale setup. Nothing here runs
launchctl or tailscale, and every address and login is made up."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from spendmax import config, phone, service
from spendmax.access import PHONE_CHANGES, SAFE_METHODS, Phone
from spendmax.web import create_app
from tests.fakes import FakeGateway

HOST = "test-mac.example.ts.net"
ME = Phone(HOST, "me@example.com")
VIA = {"Host": HOST, "Tailscale-User-Login": "me@example.com", "X-Forwarded-For": "100.64.0.2", "X-Forwarded-Proto": "https"}
STATUS = {"BackendState": "Running", "CertDomains": [HOST], "Self": {"DNSName": f"{HOST}.", "UserID": 7},
          "User": {"7": {"LoginName": "me@example.com"}}}


class AccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = create_app(FakeGateway(), Path(tmp.name) / "p.db", phone=ME)
        self.client = TestClient(self.app, base_url="http://127.0.0.1")
        self.addCleanup(self.client.close)
        self.client.post("/api/exchange", json={"public_token": "p"})
        self.client.post("/api/categories", json={"name": "Food"})

    def call(self, method, path, drop=(), **headers):
        sent = {k: v for k, v in VIA.items() if k not in drop} | {k.replace("_", "-"): v for k, v in headers.items()}
        return self.client.request(method, path, headers=sent, json={} if method not in SAFE_METHODS else None)

    def test_phone_can_look_and_is_told_it_is_a_phone(self):
        for path in ("/", "/link", "/api/items", "/api/overview/2026-12"):
            self.assertEqual(self.call("GET", path).status_code, 200, path)
        self.assertTrue(self.call("GET", "/api/status").json()["phone"])
        self.assertFalse(self.client.get("/api/status").json()["phone"])

    def test_wrong_or_missing_identity_is_refused_even_for_reading(self):
        for case, res in {
            "someone else": self.call("GET", "/api/items", Tailscale_User_Login="other@example.com"),
            "no login": self.call("GET", "/api/items", drop=("Tailscale-User-Login",)),
            "public Funnel": self.call("GET", "/api/items", Tailscale_Funnel_Request="?1"),
            "local address through a proxy": self.call("GET", "/api/items", Host="127.0.0.1"),
            "forwarded with no login": self.client.get("/api/items", headers={"X-Forwarded-For": "100.64.0.9"}),
            "bare address": self.client.get("/", headers={"Host": HOST}),
        }.items():
            with self.subTest(case=case):
                self.assertEqual(res.status_code, 403)
                self.assertNotIn("example.com", res.text)
        self.assertEqual(self.call("GET", "/", Host="other.example.ts.net").status_code, 400)
        two = [("Host", HOST), ("Tailscale-User-Login", "me@example.com"), ("Tailscale-User-Login", "other@example.com")]
        self.assertEqual(self.client.get("/api/items", headers=two).status_code, 403)

    def test_every_route_that_changes_something_is_mac_only_unless_listed(self):
        """Walks the real routes, so a new one can't reach the phone by accident."""
        def routes(items):
            for r in items:
                inner = getattr(r, "original_router", None)
                yield from routes(inner.routes) if inner is not None else [r]

        allowed = set()
        seen = 0
        for route in routes(self.app.routes):
            for method in (getattr(route, "methods", None) or set()) - set(SAFE_METHODS):
                seen += 1
                path = re.sub(r"\{due_date\}", "2026-12-05", re.sub(r"\{key\}", "buffer_target_cents", route.path))
                res = self.call(method, re.sub(r"\{\w+\}", "1", path))
                if res.status_code != 403:
                    allowed.add((method, route.path))
        self.assertGreater(seen, 20)
        self.assertEqual(allowed, {
            ("PUT", "/api/transactions/{transaction_id}/category"), ("POST", "/api/categories"), ("PATCH", "/api/categories/{category_id}"),
            ("POST", "/api/bills"), ("PUT", "/api/bills/{bill_id}"), ("DELETE", "/api/bills/{bill_id}"),
            ("PUT", "/api/bills/{bill_id}/paid/{due_date}"), ("DELETE", "/api/bills/{bill_id}/paid/{due_date}"),
            ("PUT", "/api/targets/{key}"), ("POST", "/api/sync")})
        self.assertEqual(len(allowed), len(PHONE_CHANGES))
        self.assertEqual(len(self.client.get("/api/items").json()["items"]), 1)  # the bank is still linked

    def test_changes_need_the_right_origin(self):
        self.assertEqual(self.call("POST", "/api/sync", Origin=f"https://{HOST}").status_code, 200)
        for bad in ("https://evil.example", f"http://{HOST}", "http://127.0.0.1:8000", "null"):
            self.assertEqual(self.call("POST", "/api/sync", Origin=bad).status_code, 403, bad)
        self.assertEqual(self.call("POST", "/api/sync", Sec_Fetch_Site="cross-site").status_code, 403)
        self.assertEqual(self.client.post("/api/sync", headers={"Origin": f"https://{HOST}"}).status_code, 403)

    def test_nothing_gets_in_before_the_phone_is_set_up(self):
        with tempfile.TemporaryDirectory() as tmp, \
                TestClient(create_app(FakeGateway(), Path(tmp) / "n.db"), base_url="http://127.0.0.1") as c:
            self.assertEqual(c.get("/", headers=VIA).status_code, 400)
            self.assertEqual(c.get("/", headers=VIA | {"Host": "127.0.0.1"}).status_code, 403)


class ConfigTests(unittest.TestCase):
    BASE = {"PLAID_CLIENT_ID": "a", "PLAID_SECRET": "b"}

    def load(self, **extra):
        return config.load_config(self.BASE | extra, "/nonexistent/.env")

    def test_phone_settings(self):
        self.assertIsNone(self.load().phone)
        cfg = self.load(SPENDMAX_PHONE_HOST=HOST, SPENDMAX_PHONE_LOGIN="me@example.com")
        self.assertEqual(cfg.phone, ME)
        self.assertNotIn("me@example.com", repr(cfg))
        for bad in ({"SPENDMAX_PHONE_HOST": HOST}, {"SPENDMAX_PHONE_LOGIN": "x"},
                    {"SPENDMAX_PHONE_HOST": "evil.example", "SPENDMAX_PHONE_LOGIN": "x"}):
            with self.assertRaises(config.ConfigError):
                self.load(**bad)


class ServiceTests(unittest.TestCase):
    def test_agent_is_local_private_and_restarts(self):
        a = service.agent()
        self.assertEqual(a["ProgramArguments"][1:], ["-m", "spendmax", "--no-browser", "--no-request-log", "--port=8010"])
        self.assertTrue(a["RunAtLoad"] and a["KeepAlive"])
        self.assertEqual(a["Umask"], 0o077)
        self.assertNotIn("EnvironmentVariables", a)  # keys stay in .env


class PhoneSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = Path(tmp.name) / ".env"
        self.env.write_text("# keys\nPLAID_SECRET=fake\nSPENDMAX_PHONE_HOST=old.ts.net\n")
        self.calls = []
        self.serve_status = "{}"
        for patch in (mock.patch.dict("os.environ", {"SPENDMAX_HOME": tmp.name}),
                      mock.patch.object(phone, "find_cli", return_value="tailscale"),
                      mock.patch.object(phone, "run", side_effect=self.run_cli),
                      mock.patch.object(phone, "check", return_value=None),
                      mock.patch.object(service, "install", return_value=True), mock.patch.object(service, "restart")):
            patch.start(); self.addCleanup(patch.stop)

    def run_cli(self, cli, *args):
        self.calls.append(args)
        return json.dumps(STATUS) if args[0] == "status" else self.serve_status if args[1] == "status" else ""

    def test_set_up_saves_settings_and_prints_no_login(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            phone.main([])
        self.assertEqual(config.parse_env_file(self.env), {"PLAID_SECRET": "fake", "SPENDMAX_PHONE_HOST": HOST, "SPENDMAX_PHONE_LOGIN": "me@example.com"})
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.calls[-1], ("serve", "--bg", "--https=443", "http://127.0.0.1:8010"))
        self.assertIn(f"https://{HOST}", out.getvalue())
        self.assertNotIn("me@example.com", out.getvalue())

    def test_public_sharing_stops_the_setup_before_anything_changes(self):
        self.serve_status = json.dumps({"AllowFunnel": {f"{HOST}:443": True}})
        before = self.env.read_text()
        with self.assertRaises(SystemExit) as ctx:
            phone.main([])
        self.assertIn("Funnel", str(ctx.exception))
        self.assertEqual(self.env.read_text(), before)

    def test_what_is_missing_is_explained(self):
        for change, words in (({"BackendState": "NeedsLogin"}, "sign in"), ({"CertDomains": None}, "HTTPS"),
                              ({"Self": STATUS["Self"] | {"Tags": ["tag:x"]}}, "tag")):
            with self.subTest(words=words), self.assertRaisesRegex(phone.SetupProblem, words):
                phone.identify(STATUS | change)

    def test_off_forgets_the_phone(self):
        with contextlib.redirect_stdout(io.StringIO()):
            phone.main(["--off"])
        self.assertEqual(config.parse_env_file(self.env), {"PLAID_SECRET": "fake"})
        service.restart.assert_called_once()


if __name__ == "__main__":
    unittest.main()
