import os
from unittest import mock

from spendmax.plaid_gateway import AccountInfo, PlaidError

ACCOUNTS = [
    AccountInfo("acct-chk", "Plaid Checking", "Plaid Gold Standard 0% Interest Checking", "depository", "checking"),
    AccountInfo("acct-cc", "Plaid Credit Card", None, "credit", "credit card"),
]


def without_proxy():
    """Hide proxy settings while a real Plaid client is built. httpx refuses to
    start with a SOCKS proxy it has no package for, and tests never connect."""
    kept = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    return mock.patch.dict(os.environ, kept, clear=True)


class FakeGateway:
    """Stands in for PlaidGateway; tokens are obviously fake."""

    def __init__(self, item_id="item-1", accounts=ACCOUNTS, fail_accounts=False):
        self.item_id = item_id
        self.accounts = list(accounts)
        self.fail_accounts = fail_accounts
        self.exchanged: list[str] = []

    def create_link_token(self, access_token=None) -> str:
        return "link-sandbox-update-fake" if access_token else "link-sandbox-fake"

    def remove_item(self, access_token: str) -> None:
        self.removed = getattr(self, "removed", []) + [access_token]
        if getattr(self, "remove_error", None):
            raise PlaidError(self.remove_error)

    def exchange_public_token(self, public_token: str):
        if public_token == "bad":
            raise PlaidError("INVALID_PUBLIC_TOKEN", "INVALID_INPUT", "req-1")
        self.exchanged.append(public_token)
        return f"access-sandbox-fake-{len(self.exchanged)}", self.item_id

    def get_accounts(self, access_token: str):
        if self.fail_accounts:
            raise PlaidError("PRODUCT_NOT_READY", "ITEM_ERROR", "req-2")
        return "First Platypus Bank", list(self.accounts)

    def get_card_balances(self, access_token: str):
        if getattr(self, "balance_error", None):
            raise PlaidError(self.balance_error)
        return getattr(self, "balances", {})

    def get_account_balances(self, access_token: str):
        if getattr(self, "balance_error", None):
            raise PlaidError(self.balance_error)
        return getattr(self, "cash", {})

    def sync_transactions(self, access_token: str, cursor):
        from spendmax.plaid_gateway import SyncPage
        return SyncPage([], [], [], list(self.accounts), "cursor-fake", False, "HISTORICAL_UPDATE_COMPLETE")
