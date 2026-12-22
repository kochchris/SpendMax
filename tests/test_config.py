import tempfile
import unittest
from pathlib import Path

from spendmax.config import ConfigError, load_config, parse_env_file

FAKE = {"PLAID_CLIENT_ID": "fake-id", "PLAID_SECRET": "fake-secret"}


class LoadConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.no_file = self.dir / "absent.env"

    def tearDown(self):
        self.tmp.cleanup()

    def write_env(self, text: str) -> Path:
        path = self.dir / ".env"
        path.write_text(text)
        return path

    def test_missing_vars_raise_and_name_them(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config({}, env_file=self.no_file)
        self.assertIn("PLAID_CLIENT_ID", str(ctx.exception))
        self.assertIn("PLAID_SECRET", str(ctx.exception))

    def test_blank_values_count_as_missing(self):
        with self.assertRaises(ConfigError):
            load_config({**FAKE, "PLAID_SECRET": "  "}, env_file=self.no_file)

    def test_defaults_to_sandbox(self):
        cfg = load_config(FAKE, env_file=self.no_file)
        self.assertEqual(cfg.plaid_env, "sandbox")

    def test_rejects_unknown_env(self):
        with self.assertRaises(ConfigError):
            load_config({**FAKE, "PLAID_ENV": "prod"}, env_file=self.no_file)

    def test_reads_env_file(self):
        path = self.write_env(
            "# comment\nPLAID_CLIENT_ID=file-id\nexport PLAID_SECRET='file-secret'\n"
        )
        cfg = load_config({}, env_file=path)
        self.assertEqual(cfg.plaid_client_id, "file-id")
        self.assertEqual(cfg.plaid_secret, "file-secret")

    def test_environment_overrides_file(self):
        path = self.write_env("PLAID_CLIENT_ID=file-id\nPLAID_SECRET=file-secret\n")
        cfg = load_config({"PLAID_SECRET": "env-secret"}, env_file=path)
        self.assertEqual(cfg.plaid_secret, "env-secret")
        self.assertEqual(cfg.plaid_client_id, "file-id")

    def test_empty_environment_value_does_not_override_file(self):
        path = self.write_env("PLAID_CLIENT_ID=file-id\nPLAID_SECRET=file-secret\n")
        cfg = load_config({"PLAID_SECRET": ""}, env_file=path)
        self.assertEqual(cfg.plaid_secret, "file-secret")

    def test_secrets_not_in_repr(self):
        cfg = load_config(FAKE, env_file=self.no_file)
        self.assertNotIn("fake-secret", repr(cfg))
        self.assertNotIn("fake-id", repr(cfg))

    def test_malformed_line_raises(self):
        path = self.write_env("NOT_A_PAIR\n")
        with self.assertRaises(ConfigError):
            parse_env_file(path)


if __name__ == "__main__":
    unittest.main()
