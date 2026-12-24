"""Load SpendMax settings from the environment and an optional .env file.

Real environment variables win over values in .env. Secrets are never
included in repr() or error messages.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from spendmax.access import Phone

PLAID_ENVS = ("sandbox", "production")
REQUIRED = ("PLAID_CLIENT_ID", "PLAID_SECRET")


def data_dir() -> Path:
    """Where .env, the databases and backups live. Kept out of the project folder,
    which may be synced to iCloud (Desktop and Documents often are)."""
    custom = os.environ.get("SPENDMAX_HOME")
    return Path(custom).expanduser() if custom else Path.home() / "Library" / "Application Support" / "SpendMax"


class ConfigError(Exception):
    """Raised when required settings are missing or invalid."""


@dataclass(frozen=True)
class Config:
    plaid_client_id: str = field(repr=False)
    plaid_secret: str = field(repr=False)
    plaid_env: str = "sandbox"
    phone: Phone | None = None  # set by `python -m spendmax.phone`


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines; ignores blanks and # comments."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for lineno, raw in enumerate(path.read_text().splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key:
            raise ConfigError(f"{path.name}:{lineno}: expected KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def env_file_warning(path: Path | str | None = None) -> str | None:
    """A warning if other users on this machine can access the .env file."""
    path = Path(path) if path is not None else data_dir() / ".env"
    if path.is_file() and path.stat().st_mode & 0o077:
        return f"Warning: other users can access {path.name}, which holds your Plaid secret. Run: chmod 600 '{path}'"
    return None


def load_config(
    environ: Mapping[str, str] | None = None,
    env_file: Path | str | None = None,
) -> Config:
    """Build a Config, raising ConfigError naming any missing variables."""
    env_file = Path(env_file) if env_file is not None else data_dir() / ".env"
    merged = parse_env_file(env_file)
    source = os.environ if environ is None else environ
    # An empty shell variable must not blank out a value set in .env.
    merged.update({k: v for k, v in source.items() if v.strip()})

    missing = [name for name in REQUIRED if not merged.get(name, "").strip()]
    if missing:
        raise ConfigError(
            "Missing required settings: " + ", ".join(missing)
            + f". Copy .env.example to {env_file} and fill them in."
        )

    plaid_env = merged.get("PLAID_ENV", "").strip().lower() or "sandbox"
    if plaid_env not in PLAID_ENVS:
        raise ConfigError(
            f"PLAID_ENV must be one of {', '.join(PLAID_ENVS)}, got {plaid_env!r}"
        )

    host, login = (merged.get(k, "").strip() for k in ("SPENDMAX_PHONE_HOST", "SPENDMAX_PHONE_LOGIN"))
    if bool(host) != bool(login) or (host and not host.endswith(".ts.net")):
        raise ConfigError("SPENDMAX_PHONE_HOST and SPENDMAX_PHONE_LOGIN don't look right. Run: python -m spendmax.phone")

    return Config(
        plaid_client_id=merged["PLAID_CLIENT_ID"].strip(),
        plaid_secret=merged["PLAID_SECRET"].strip(),
        plaid_env=plaid_env,
        phone=Phone(host.lower(), login) if host else None,
    )
