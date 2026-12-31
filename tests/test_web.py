import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from spendmax.web import PAGES, STATIC_DIR, create_app
from tests.fakes import FakeGateway


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        app = create_app(FakeGateway(), Path(self.tmp.name) / "web.db")
        self.client = TestClient(app, base_url="http://127.0.0.1")

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def test_pages_served(self):
        for path in ("/", "/transactions", "/categories", "/link", "/settings", "/static/app.js"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
        self.assertIn("cdn.plaid.com/link", self.client.get("/link").text)

    def test_link_token(self):
        res = self.client.post("/api/link-token")
        self.assertEqual(res.json(), {"link_token": "link-sandbox-fake"})

    def test_exchange_then_list_without_tokens(self):
        res = self.client.post("/api/exchange", json={"public_token": "public-sandbox-1"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["item"]["institution_name"], "First Platypus Bank")
        listing = self.client.get("/api/items")
        self.assertEqual(len(listing.json()["items"]), 1)
        for body in (res.text, listing.text):
            self.assertNotIn("access-sandbox", body)

    def test_plaid_error_returns_code_only(self):
        res = self.client.post("/api/exchange", json={"public_token": "bad"})
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.json(), {"error": "INVALID_PUBLIC_TOKEN"})

    def test_empty_public_token_rejected(self):
        res = self.client.post("/api/exchange", json={"public_token": ""})
        self.assertEqual(res.status_code, 422)

    def test_cross_origin_post_refused(self):
        res = self.client.post("/api/link-token", headers={"Origin": "https://evil.example"})
        self.assertEqual(res.status_code, 403)
        res = self.client.post("/api/link-token", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(res.status_code, 403)

    def test_local_origin_allowed(self):
        res = self.client.post("/api/link-token", headers={"Origin": "http://localhost:8000"})
        self.assertEqual(res.status_code, 200)

    def test_non_local_host_refused(self):
        res = self.client.get("/api/items", headers={"Host": "attacker.example"})
        self.assertEqual(res.status_code, 400)

    def test_browsers_recheck_files_and_never_store_data(self):
        # Without this, an update can pair a new page with an old saved script.
        for path in ("/", "/static/app.js", "/static/app.css"):
            self.assertEqual(self.client.get(path).headers.get("cache-control"), "no-cache", path)
        self.assertEqual(self.client.get("/api/items").headers.get("cache-control"), "no-store")
        etag = self.client.get("/static/app.js").headers["etag"]
        self.assertEqual(self.client.get("/static/app.js", headers={"If-None-Match": etag}).status_code, 304)

    def test_pages_allow_only_our_own_scripts(self):
        for path, filename in PAGES.items():
            with self.subTest(path=path):
                headers = self.client.get(path).headers
                rules = dict(r.split(" ", 1) for r in headers["content-security-policy"].split("; "))
                self.assertEqual((rules["default-src"], rules["frame-ancestors"]), ("'none'", "'none'"))
                self.assertNotIn("unsafe-inline", rules["script-src"])
                self.assertEqual("plaid.com" in rules["script-src"], path == "/link")
                self.assertEqual((headers["x-frame-options"], headers["x-content-type-options"]), ("DENY", "nosniff"))
                html = (STATIC_DIR / filename).read_text()
                self.assertNotRegex(html, r"<script(?![^>]*\ssrc=)")  # an inline script would silently not run
                self.assertNotRegex(html, r"\son[a-z]+=")

    def test_home_screen_app_files(self):
        manifest = self.client.get("/static/manifest.webmanifest").json()
        self.assertEqual((manifest["display"], manifest["start_url"]), ("standalone", "/"))
        for path in [i["src"] for i in manifest["icons"]] + ["/static/icon-180.png", "/static/offline.html", "/sw.js"]:
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertIn("javascript", self.client.get("/sw.js").headers["content-type"])
        for path in PAGES:
            page = self.client.get(path).text
            for link in ('rel="manifest"', 'rel="apple-touch-icon" href="/static/icon-180.png"', 'href="/static/icon.svg"', 'href="/static/favicon-32.png"'):
                self.assertIn(link, page, path)
        for path, kind in (("icon.svg", "image/svg+xml"), ("favicon-32.png", "image/png")):
            res = self.client.get(f"/static/{path}")
            self.assertEqual((res.status_code, res.headers["content-type"]), (200, kind), path)

    def test_only_the_message_page_is_saved_offline(self):
        script = self.client.get("/sw.js").text
        self.assertEqual((script.count(".add("), script.count(".put("), script.count("addAll")), (1, 0, 0))
        self.assertIn("c.add(OFFLINE)", script)

    def test_api_docs_disabled(self):
        self.assertEqual(self.client.get("/docs").status_code, 404)


if __name__ == "__main__":
    unittest.main()
