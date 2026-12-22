"""Link a Plaid Sandbox test bank without a browser: proves the server side.

    python -m spendmax.sandbox_link

Creates a sandbox public_token for Plaid's test institution, then runs the
same exchange-and-store code the web page uses.
"""

from __future__ import annotations

import os

from spendmax import db, link
from spendmax.config import load_config
from spendmax.plaid_gateway import PlaidGateway, SandboxOnlyError


def main() -> None:
    cfg = load_config()
    if cfg.plaid_env != "sandbox":
        raise SandboxOnlyError("sandbox_link only runs with PLAID_ENV=sandbox")
    gateway = PlaidGateway.from_config(cfg)
    conn = db.init_db(os.environ.get("SPENDMAX_DB", db.DEFAULT_DB_PATH))
    try:
        item = link.save_item(conn, gateway, gateway.create_sandbox_public_token())
    finally:
        conn.close()
    print(f"Linked {item.institution_name}: {len(item.account_names)} accounts")
    for name in item.account_names:
        print(f"  - {name}")


if __name__ == "__main__":
    main()
