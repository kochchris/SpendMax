"""Data location, token rotation and the pre-commit check. All secrets are fake,
and token-shaped ones are built at run time so the check itself allows this file."""

import contextlib
import io
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from spendmax import backup, config, db, link, rotate_tokens, sync, tokens
from spendmax.errors import NotFound
from spendmax.plaid_gateway import PlaidError
from tests.fakes import FakeGateway

REPO = Path(__file__).resolve().parent.parent


class HomeCase(unittest.TestCase):
    """A temporary SpendMax data folder, so tests never see the real one."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.home = self.tmp / "home"
        patcher = mock.patch.dict(os.environ, {"SPENDMAX_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("SPENDMAX_DB", "PLAID_SECRET", "PLAID_CLIENT_ID", "PLAID_ENV"):
            os.environ.pop(name, None)


class DataFolderTests(HomeCase):
    def test_default_is_outside_the_project_and_icloud_folders(self):
        del os.environ["SPENDMAX_HOME"]
        self.assertEqual(config.data_dir(), Path.home() / "Library/Application Support/SpendMax")

    def test_everything_lives_in_the_data_folder(self):
        db.open_for("production").close()
        self.assertEqual(self.home.stat().st_mode & 0o777, 0o700)
        path = self.home / "spendmax-live.db"
        self.assertEqual((path.exists(), path.stat().st_mode & 0o777), (True, 0o600))
        self.assertEqual(backup.backup(path).parent, self.home / "backups")
        (self.home / ".env").write_text("PLAID_CLIENT_ID=fake-id\nPLAID_SECRET=fake-secret\n")
        self.assertEqual(config.load_config({}).plaid_secret, "fake-secret")

    def test_missing_settings_say_where_the_file_goes(self):
        with self.assertRaises(config.ConfigError) as ctx:
            config.load_config({})
        self.assertIn(str(self.home / ".env"), str(ctx.exception))


class RotateTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.conn = db.open_for("sandbox")
        self.addCleanup(self.conn.close)
        for n in (1, 2):
            link.save_item(self.conn, FakeGateway(item_id=f"item-{n}", accounts=[]), f"public-{n}")
            tokens.put(self.conn, f"item-{n}", f"old-{n}")
        self.conn.execute("UPDATE plaid_items SET sync_cursor = 'cursor'")
        self.gateway = mock.Mock(rotate_access_token=mock.Mock(side_effect=lambda t: t.replace("old", "new")))

    def tokens(self):
        return [tokens.get(self.conn, f"item-{n}") for n in (1, 2)]

    def test_replaces_one_token_and_keeps_the_sync_position(self):
        rotate_tokens.rotate(self.conn, self.gateway, 1)
        self.assertEqual(self.tokens(), ["new-1", "old-2"])
        self.assertEqual(self.conn.execute("SELECT sync_cursor FROM plaid_items").fetchone()[0], "cursor")

    def test_plaid_error_keeps_the_old_token(self):
        self.gateway.rotate_access_token.side_effect = PlaidError("NETWORK_ERROR")
        with self.assertRaises(PlaidError):
            rotate_tokens.rotate(self.conn, self.gateway, 1)
        with self.assertRaises(NotFound):
            rotate_tokens.rotate(self.conn, self.gateway, 99)
        self.assertEqual(self.tokens(), ["old-1", "old-2"])

    def test_plaid_is_not_asked_if_the_database_is_busy(self):
        self.conn.execute("PRAGMA busy_timeout = 0")
        other = db.connect(self.home / "spendmax.db")
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        with self.assertRaises(sqlite3.OperationalError):
            rotate_tokens.rotate(self.conn, self.gateway, 1)
        self.gateway.rotate_access_token.assert_not_called()

    def run_main(self, *argv):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"PLAID_CLIENT_ID": "fake-id", "PLAID_SECRET": "fake-secret"}), \
                mock.patch("spendmax.plaid_gateway.PlaidGateway.from_config", return_value=self.gateway), \
                contextlib.redirect_stdout(out):
            rotate_tokens.main(list(argv))
        return out.getvalue()

    def test_command_lists_by_default_and_never_prints_tokens(self):
        self.assertIn("Nothing changed", self.run_main())
        self.assertEqual(self.tokens(), ["old-1", "old-2"])
        out = self.run_main("--only", "2") + self.run_main("--all")
        self.assertEqual(self.tokens(), ["new-1", "new-2"])
        self.assertNotIn("old-", out); self.assertNotIn("new-", out)


class TokenFileTests(HomeCase):
    def old_database(self, path, token):
        """A database from just before tokens moved out of it."""
        with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:db.TOKENS_MOVED - 1]), \
                mock.patch.object(db, "SCHEMA_VERSION", db.TOKENS_MOVED - 1):
            conn = db.init_db(path)
        conn.execute("INSERT INTO plaid_items (plaid_item_id, access_token, sync_cursor) VALUES ('item-1', ?, 'c')", (token,))
        conn.close()

    def test_upgrade_moves_tokens_and_leaves_no_trace(self):
        self.home.mkdir()
        path = self.home / "spendmax.db"
        self.old_database(path, "fake-token-to-move")
        self.assertIn(b"fake-token-to-move", path.read_bytes())
        conn = db.init_db(path)
        self.addCleanup(conn.close)
        self.assertEqual(tokens.get(conn, "item-1"), "fake-token-to-move")
        self.assertEqual(conn.execute("SELECT sync_cursor FROM plaid_items").fetchone()[0], "c")
        self.assertEqual((self.home / "spendmax-tokens.json").stat().st_mode & 0o777, 0o600)
        for file in (path, backup.backup(path)):
            self.assertNotIn(b"fake-token-to-move", file.read_bytes())
        self.assertEqual([f.name for f in self.home.iterdir() if f.name.startswith(".")], [])

    def test_restoring_an_old_backup_keeps_the_newer_token(self):
        self.home.mkdir()
        path = self.home / "spendmax.db"
        self.old_database(path, "older")
        (self.home / "spendmax-tokens.json").write_text('{"item-1": "newer"}')
        conn = db.init_db(path)
        self.addCleanup(conn.close)
        self.assertEqual(tokens.get(conn, "item-1"), "newer")

    def test_unlinking_removes_the_token_and_a_lost_token_is_reported(self):
        conn = db.open_for("sandbox")
        self.addCleanup(conn.close)
        for n in (1, 2):
            link.save_item(conn, FakeGateway(item_id=f"item-{n}", accounts=[]), f"public-{n}")
        link.remove_item(conn, FakeGateway(), 1)
        with self.assertRaises(PlaidError):
            tokens.get(conn, "item-1")
        tokens.delete(conn, "item-2")
        [result] = sync.sync_all(conn, FakeGateway())
        self.assertEqual(result.error, "TOKEN_MISSING")


class PreCommitTests(HomeCase):
    """Real commits in a throwaway repository that uses the real hook. Skipped
    where hooks can't run at all: git would ignore ours and let everything in."""

    def setUp(self):
        super().setUp()
        if not shutil.which("git"):
            self.skipTest("git isn't installed")
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for folder in (".githooks", "tools", "spendmax"):
            shutil.copytree(REPO / folder, self.repo / folder, ignore=shutil.ignore_patterns("__pycache__", "static"))
        if not os.access(self.repo / ".githooks" / "pre-commit", os.X_OK):
            self.skipTest("git can't run the pre-commit hook here: .githooks/pre-commit isn't executable"
                          " (chmod +x it), or the temporary folder doesn't allow running programs")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
        self.git("init", "-q"); self.git("config", "core.hooksPath", ".githooks")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True)

    def commit(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        self.git("add", "-f", name)
        result = self.git("commit", "-q", "-m", "x")
        self.git("rm", "-q", "--cached", "-f", name) if result.returncode else None
        return result

    def test_normal_files_and_this_repo_pass(self):
        self.git("add", ".")
        self.assertEqual(self.git("commit", "-q", "-m", "x").returncode, 0)
        self.assertEqual(self.commit(".env.example", "PLAID_SECRET=\n").returncode, 0)
        self.assertEqual(self.commit("a.py", 'secret = "fake-secret"\n').returncode, 0)

    def test_private_files_blocked(self):
        for name in (".env", "sub/.env.local", "x.db", "x.db-wal", "backups/a.txt", "x-tokens.json", "private/r.csv",
                     "december-categorization-rules.md"):
            with self.subTest(name=name):
                result = self.commit(name, "harmless\n")
                self.assertEqual(result.returncode, 1)
                self.assertIn(name, result.stderr)

    def test_secret_shapes_blocked_without_printing_them(self):
        token = "access-production-" + str(uuid.uuid4())
        key = uuid.uuid4().hex[:30]
        for content in (f"t = '{token}'", f"PLAID_SECRET={key}", "-----BEGIN " + "PRIVATE KEY-----"):
            with self.subTest(kind=content[:12]):
                result = self.commit("notes.txt", "ok\n" + content + "\n")
                self.assertEqual(result.returncode, 1)
                self.assertIn("notes.txt:2", result.stderr)
                self.assertNotIn(token, result.stderr); self.assertNotIn(key, result.stderr)

    def test_this_machines_own_secrets_blocked_in_any_form(self):
        conn = db.open_for("sandbox")
        link.save_item(conn, FakeGateway(accounts=[]), "p")
        tokens.put(conn, "item-1", "unusual fake token")
        conn.close()
        (self.home / ".env").write_text("PLAID_CLIENT_ID=fake-client\nPLAID_SECRET=unusual-fake-value\n")
        for value in ("unusual fake token", "unusual-fake-value"):
            result = self.commit("notes.txt", f"note: {value}")
            self.assertEqual(result.returncode, 1)
            self.assertIn("real SpendMax secrets", result.stderr)
            self.assertNotIn(value, result.stderr)

    def test_checks_what_is_staged_and_blocks_if_it_cannot_run(self):
        path = self.repo / "notes.txt"
        path.write_text("access-sandbox-" + str(uuid.uuid4()))
        self.git("add", "notes.txt")
        path.write_text("cleaned up, but not staged")
        self.assertEqual(self.git("commit", "-q", "-m", "x").returncode, 1)
        self.home.mkdir(exist_ok=True)
        (self.home / ".env").write_text("broken line\n")
        self.git("add", "notes.txt")
        self.assertIn("couldn't run", self.git("commit", "-q", "-m", "x").stderr)


if __name__ == "__main__":
    unittest.main()
