"""SQLite storage: connection setup and schema migrations.

Conventions:
- Money is INTEGER cents. Plaid's sign convention is kept: positive
  amount_cents is money leaving the account, negative is money coming in.
- Dates are ISO-8601 TEXT ('YYYY-MM-DD'); months are 'YYYY-MM'.
- Multipliers and point values are integers scaled by 100
  (3x -> 300, 1.25 cents/point -> 125).
- No account numbers, masks or access tokens are stored.

Migrations are append-only: never edit a released entry, add a new one.
PRAGMA user_version records how many have been applied.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from spendmax import tokens
from spendmax.config import data_dir

# Sandbox and real data never share a file: tokens from one environment
# are meaningless (and confusing) in the other. Both live in data_dir().
DEFAULT_DB_PATHS = {"sandbox": "spendmax.db", "production": "spendmax-live.db"}


class EnvironmentMismatch(RuntimeError):
    pass

MIGRATIONS: list[str] = [
    # 1: initial schema
    """
    CREATE TABLE plaid_items (
        id               INTEGER PRIMARY KEY,
        plaid_item_id    TEXT NOT NULL UNIQUE,
        institution_name TEXT,
        access_token     TEXT NOT NULL,
        sync_cursor      TEXT,
        created_at       TEXT NOT NULL DEFAULT (datetime('now'))
    ) STRICT;

    CREATE TABLE accounts (
        id               INTEGER PRIMARY KEY,
        item_id          INTEGER NOT NULL REFERENCES plaid_items(id) ON DELETE CASCADE,
        plaid_account_id TEXT NOT NULL UNIQUE,
        name             TEXT NOT NULL,
        official_name    TEXT,
        type             TEXT NOT NULL,
        subtype          TEXT
    ) STRICT;

    CREATE TABLE categories (
        id         INTEGER PRIMARY KEY,
        name       TEXT NOT NULL UNIQUE,
        group_name TEXT,
        is_income  INTEGER NOT NULL DEFAULT 0 CHECK (is_income IN (0, 1)),
        archived   INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    ) STRICT;

    CREATE TABLE transactions (
        id                   INTEGER PRIMARY KEY,
        account_id           INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        plaid_transaction_id TEXT NOT NULL UNIQUE,
        date                 TEXT NOT NULL CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
        name                 TEXT NOT NULL,
        merchant_name        TEXT,
        amount_cents         INTEGER NOT NULL,
        pending              INTEGER NOT NULL DEFAULT 0 CHECK (pending IN (0, 1)),
        plaid_category       TEXT,
        category_id          INTEGER REFERENCES categories(id) ON DELETE SET NULL
    ) STRICT;
    CREATE INDEX transactions_date ON transactions(date);
    CREATE INDEX transactions_category ON transactions(category_id);

    CREATE TABLE allocations (
        month        TEXT NOT NULL CHECK (month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'),
        category_id  INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
        amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
        PRIMARY KEY (month, category_id)
    ) STRICT;

    CREATE TABLE cards (
        id                  INTEGER PRIMARY KEY,
        name                TEXT NOT NULL UNIQUE,
        issuer              TEXT,
        account_id          INTEGER UNIQUE REFERENCES accounts(id) ON DELETE SET NULL,
        annual_fee_cents    INTEGER NOT NULL DEFAULT 0 CHECK (annual_fee_cents >= 0),
        cents_per_point_x100 INTEGER NOT NULL DEFAULT 100 CHECK (cents_per_point_x100 > 0)
    ) STRICT;

    -- match_category NULL = the card's base rate for everything else.
    -- start_date/end_date bound rotating or promotional categories.
    CREATE TABLE reward_rules (
        id             INTEGER PRIMARY KEY,
        card_id        INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
        match_category TEXT,
        multiplier_x100 INTEGER NOT NULL CHECK (multiplier_x100 >= 0),
        cap_cents      INTEGER CHECK (cap_cents > 0),
        cap_period     TEXT CHECK (cap_period IN ('month', 'quarter', 'year')),
        start_date     TEXT,
        end_date       TEXT,
        CHECK ((cap_cents IS NULL) = (cap_period IS NULL)),
        CHECK (end_date IS NULL OR start_date IS NULL OR end_date >= start_date)
    ) STRICT;
    """,
    # 2: budgeting — excluded categories (transfers), manual-vs-rule
    # categorization, Plaid-category rules, key/value settings
    """
    ALTER TABLE categories ADD COLUMN excluded INTEGER NOT NULL DEFAULT 0
        CHECK (excluded IN (0, 1));
    ALTER TABLE transactions ADD COLUMN category_manual INTEGER NOT NULL DEFAULT 0
        CHECK (category_manual IN (0, 1));

    -- plaid_category is a prefix: 'FOOD_AND_DRINK' matches every
    -- FOOD_AND_DRINK_* detailed category; the longest matching prefix wins.
    CREATE TABLE category_rules (
        plaid_category TEXT PRIMARY KEY,
        category_id    INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE
    ) STRICT;

    CREATE TABLE settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    ) STRICT;
    """,
    # 3: per-Item sync status (UTC timestamps, Plaid error code of last failure)
    """
    ALTER TABLE plaid_items ADD COLUMN last_synced_at TEXT;
    ALTER TABLE plaid_items ADD COLUMN last_sync_error TEXT;
    """,
    # 4: card payment buckets and merchant rules. A bucket is a category with
    # is_payment = 1 (and excluded = 1); card_account_id is its linked card,
    # NULL for a card SpendMax can't see. Merchant rules start as drafts.
    """
    ALTER TABLE categories ADD COLUMN is_payment INTEGER NOT NULL DEFAULT 0
        CHECK (is_payment IN (0, 1));
    ALTER TABLE categories ADD COLUMN card_account_id INTEGER
        REFERENCES accounts(id) ON DELETE SET NULL;
    CREATE UNIQUE INDEX categories_card_account ON categories(card_account_id);

    CREATE TABLE merchant_rules (
        id          INTEGER PRIMARY KEY,
        match_on    TEXT NOT NULL CHECK (match_on IN ('name', 'bank')),
        pattern     TEXT NOT NULL,
        direction   TEXT NOT NULL CHECK (direction IN ('any', 'in', 'out')),
        scope       TEXT NOT NULL CHECK (scope IN ('any', 'cash', 'card')),
        action      TEXT NOT NULL CHECK (action IN ('category', 'review', 'payment')),
        category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
        active      INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
        CHECK ((action = 'category') = (category_id IS NOT NULL)),
        UNIQUE (match_on, pattern, direction, scope, active)
    ) STRICT;
    """,
    # 5: card details. APR is percent x100 (27.49% -> 2749). NULL = unknown.
    # interest_override: NULL works it out from the data, 1/0 is your own answer.
    """
    ALTER TABLE cards ADD COLUMN apr_x100 INTEGER CHECK (apr_x100 BETWEEN 0 AND 10000);
    ALTER TABLE cards ADD COLUMN credit_limit_cents INTEGER CHECK (credit_limit_cents >= 0);
    ALTER TABLE cards ADD COLUMN promo_end_date TEXT;
    ALTER TABLE cards ADD COLUMN balance_cents INTEGER;
    ALTER TABLE cards ADD COLUMN balance_date TEXT;
    ALTER TABLE cards ADD COLUMN interest_override INTEGER CHECK (interest_override IN (0, 1));
    ALTER TABLE cards ADD COLUMN to_confirm TEXT;
    """,
    # 6: zero-based budgeting removed; cash balances, what the Overview counts
    # (cash accounts, the buffer, delivery income), and a list of monthly bills
    """
    DROP TABLE allocations;
    DELETE FROM settings WHERE key IN ('budget_start_month', 'starting_funds_cents');

    ALTER TABLE accounts ADD COLUMN balance_cents INTEGER;
    ALTER TABLE accounts ADD COLUMN balance_date TEXT;
    ALTER TABLE accounts ADD COLUMN counts_as_cash INTEGER NOT NULL DEFAULT 0 CHECK (counts_as_cash IN (0, 1));
    ALTER TABLE accounts ADD COLUMN is_buffer INTEGER NOT NULL DEFAULT 0 CHECK (is_buffer IN (0, 1));
    ALTER TABLE categories ADD COLUMN is_delivery INTEGER NOT NULL DEFAULT 0 CHECK (is_delivery IN (0, 1));

    CREATE TABLE bills (
        id           INTEGER PRIMARY KEY,
        name         TEXT NOT NULL,
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        due_day      INTEGER NOT NULL CHECK (due_day BETWEEN 1 AND 31),
        card_id      INTEGER REFERENCES cards(id) ON DELETE SET NULL
    ) STRICT;
    """,
    # 7: what a bill's amount is: a card's minimum, a balance paid to avoid
    # interest (statement or adjusted), or a fixed bill
    """
    ALTER TABLE bills ADD COLUMN payment_type TEXT NOT NULL DEFAULT 'fixed'
        CHECK (payment_type IN ('minimum', 'statement', 'adjusted', 'fixed'));
    """,
    # 8: access tokens live in their own file (tokens.py); migrate() moves them
    # there first, and clears what the dropped column leaves behind
    """
    ALTER TABLE plaid_items DROP COLUMN access_token;
    """,
    # 9: what a merchant codes as, for the card lookup (merchants.py). A
    # lookup_only rule never files transactions.
    """
    ALTER TABLE merchant_rules ADD COLUMN reward_category TEXT;
    ALTER TABLE merchant_rules ADD COLUMN lookup_only INTEGER NOT NULL DEFAULT 0 CHECK (lookup_only IN (0, 1));
    """,
    # 10: where a bill's amount comes from: typed by hand, or the linked card's
    # current balance (statement bills only). amount_cents stays the typed amount.
    """
    ALTER TABLE bills ADD COLUMN amount_source TEXT NOT NULL DEFAULT 'manual'
        CHECK (amount_source = 'manual' OR (amount_source = 'current' AND payment_type = 'statement'));
    """,
    # 11: one balance per account and per card per day (history.py). Today's
    # balances become the first day: nothing earlier was kept, so nothing earlier
    # is made up. A loan's balance was never stored, so it starts at the next sync.
    """
    CREATE TABLE balance_snapshots (
        id                 INTEGER PRIMARY KEY,
        date               TEXT NOT NULL CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
        kind               TEXT NOT NULL CHECK (kind IN ('account', 'card')),
        account_id         INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
        card_id            INTEGER REFERENCES cards(id) ON DELETE CASCADE,
        balance_cents      INTEGER NOT NULL,
        credit_limit_cents INTEGER,
        CHECK ((kind = 'account') = (account_id IS NOT NULL)),
        CHECK ((kind = 'card') = (card_id IS NOT NULL)),
        UNIQUE (date, account_id),
        UNIQUE (date, card_id)
    ) STRICT;
    CREATE INDEX balance_snapshots_date ON balance_snapshots(date);

    INSERT INTO balance_snapshots (date, kind, account_id, balance_cents)
        SELECT date('now', 'localtime'), 'account', id, balance_cents FROM accounts WHERE balance_cents IS NOT NULL;
    INSERT INTO balance_snapshots (date, kind, card_id, balance_cents, credit_limit_cents)
        SELECT date('now', 'localtime'), 'card', id, balance_cents, credit_limit_cents FROM cards WHERE balance_cents IS NOT NULL;
    """,
    # 12: a loan's APR, typed by hand, as percent x100 like cards. NULL = unknown.
    """
    ALTER TABLE accounts ADD COLUMN apr_x100 INTEGER CHECK (apr_x100 BETWEEN 0 AND 10000);
    """,
    # 13: whether a bill pays itself, and which months' bills are paid
    # (bill_payments.py). 'confirm' = paid, but check the amount. 'unpaid' is your
    # own "no, it isn't", so a matching payment can't mark it again.
    """
    ALTER TABLE bills ADD COLUMN autopay INTEGER NOT NULL DEFAULT 0 CHECK (autopay IN (0, 1));
    -- Due dates before this were never asked about, so they can't be past due.
    ALTER TABLE bills ADD COLUMN tracked_from TEXT;
    UPDATE bills SET tracked_from = date('now', 'localtime', '-7 days');

    CREATE TABLE bill_payments (
        id             INTEGER PRIMARY KEY,
        bill_id        INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
        due_date       TEXT NOT NULL CHECK (due_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
        status         TEXT NOT NULL CHECK (status IN ('paid', 'confirm', 'unpaid')),
        source         TEXT NOT NULL CHECK (source IN ('matched', 'manual')),
        paid_date      TEXT,
        amount_cents   INTEGER,
        transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
        UNIQUE (bill_id, due_date),
        CHECK ((status = 'unpaid') = (paid_date IS NULL)),
        CHECK (status = 'paid' OR (status = 'confirm') = (source = 'matched'))
    ) STRICT;
    CREATE INDEX bill_payments_transaction ON bill_payments(transaction_id);
    """,
    # 14: tax you've already paid, typed by hand, for the set-aside (taxes.py).
    # tax_year is the year the income was earned, often not the year it was paid.
    """
    CREATE TABLE tax_payments (
        id           INTEGER PRIMARY KEY,
        tax_year     INTEGER NOT NULL CHECK (tax_year BETWEEN 2000 AND 2100),
        date         TEXT NOT NULL CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
        note         TEXT NOT NULL DEFAULT ''
    ) STRICT;
    """,
    # 15: a 0% offer that may be for transferred balances only, so new purchases on
    # the card could be charged interest. Set by hand until the terms are checked.
    """
    ALTER TABLE cards ADD COLUMN promo_excludes_purchases INTEGER NOT NULL DEFAULT 0
        CHECK (promo_excludes_purchases IN (0, 1));
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)
TOKENS_MOVED = 8


def db_path_for(plaid_env: str) -> str:
    return os.environ.get("SPENDMAX_DB") or str(data_dir() / DEFAULT_DB_PATHS[plaid_env])


def connect(path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    """Open the database with foreign keys on and dict-like rows.

    Uses autocommit mode: callers wrap multi-statement writes in
    `with transaction(conn):`.

    FastAPI may run the steps of one request on different threads, so the
    same-thread check is off. Never share a connection between requests.
    """
    if path is None:
        path = db_path_for("sandbox")
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, factory=tokens.Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


class transaction:
    """Context manager: BEGIN, then COMMIT on success or ROLLBACK on error."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self.conn.execute("BEGIN")
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> None:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations, each atomically. Returns the new version."""
    current = schema_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema v{current} is newer than this code (v{SCHEMA_VERSION})"
        )
    for version in range(current + 1, SCHEMA_VERSION + 1):
        sql = MIGRATIONS[version - 1]
        if version == TOKENS_MOVED:
            tokens.move_out_of_database(conn)
        try:
            conn.executescript(
                f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;"
            )
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    if 0 < current < TOKENS_MOVED <= SCHEMA_VERSION:
        conn.execute("VACUUM")  # rewrite the file, so no trace of the tokens stays in it
    return schema_version(conn)


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
    else:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def init_db(path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    """Connect and bring the schema up to date. The file is owner-only (0600):
    it holds your transactions."""
    if path is None:
        path = db_path_for("sandbox")
    if str(path) != ":memory:":
        if Path(path).parent == data_dir():
            data_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
        # Owner-only before SQLite writes anything; chmod covers existing files.
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        os.chmod(path, 0o600)
    conn = connect(path)
    migrate(conn)
    return conn


def bind_environment(conn: sqlite3.Connection, plaid_env: str) -> None:
    """Tie a database to one Plaid environment; refuse to use it with another."""
    bound = get_setting(conn, "plaid_env")
    if bound is None:
        # Items linked before this check existed could only be sandbox ones.
        has_items = conn.execute("SELECT 1 FROM plaid_items LIMIT 1").fetchone()
        bound = "sandbox" if has_items else plaid_env
        set_setting(conn, "plaid_env", bound)
    if bound != plaid_env:
        raise EnvironmentMismatch(
            f"This database holds {bound} data but PLAID_ENV={plaid_env}. "
            f"Use a separate file (default for {plaid_env}: {DEFAULT_DB_PATHS[plaid_env]}) "
            "or unset SPENDMAX_DB."
        )


def open_for(plaid_env: str) -> sqlite3.Connection:
    """Open (creating/migrating) the database for a Plaid environment."""
    conn = init_db(db_path_for(plaid_env))
    try:
        bind_environment(conn, plaid_env)
    except Exception:
        conn.close()
        raise
    return conn


if __name__ == "__main__":
    from spendmax.config import load_config

    target = db_path_for(load_config().plaid_env)
    c = init_db(target)
    try:
        print(f"{Path(target).resolve()}: schema v{schema_version(c)}")
    finally:
        c.close()
