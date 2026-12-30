"""Thin wrapper around the Plaid SDK (plaid-python >= 48, the Fern client).

This is the only module that imports plaid. It returns plain Python values,
so the rest of the app can be tested with a fake gateway. Errors are
re-raised as PlaidError carrying only Plaid's error code, type and
request_id: never headers or request bodies, which could hold secrets.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import httpx  # plaid-python's HTTP layer

from spendmax.config import Config
from spendmax.money import to_cents

CLIENT_NAME = "SpendMax"
CLIENT_USER_ID = "spendmax-local-user"  # single-user app: one fixed, non-identifying id
PRODUCTS = ["transactions"]
HISTORY_DAYS = 730  # Plaid's maximum; fixed for good once an Item is linked (default: 90)
COUNTRY_CODES = ["US"]
SANDBOX_INSTITUTION = "ins_109508"  # Plaid's "First Platypus Bank" test institution


class PlaidError(Exception):
    """A failed Plaid call, reduced to non-sensitive fields."""

    def __init__(self, code: str, error_type: str | None = None, request_id: str | None = None):
        self.code = code
        self.error_type = error_type
        self.request_id = request_id
        super().__init__(f"Plaid error {code} ({error_type or 'unknown'}), request_id={request_id}")

    @classmethod
    def from_api_error(cls, err: Exception) -> "PlaidError":
        body = getattr(err, "body", None)
        # Typed errors carry a pydantic PlaidError model; generic ones may carry a dict.
        get = body.get if isinstance(body, dict) else (lambda k: getattr(body, k, None))
        code = get("error_code") if body is not None and not isinstance(body, str) else None
        if code:
            return cls(
                code=str(code),
                error_type=str(get("error_type")) if get("error_type") else None,
                request_id=get("request_id"),
            )
        status = getattr(err, "status_code", None)
        return cls(code=f"HTTP_{status}" if status else type(err).__name__)


@dataclass(frozen=True)
class AccountInfo:
    plaid_account_id: str
    name: str
    official_name: str | None
    type: str
    subtype: str | None


@dataclass(frozen=True)
class TransactionInfo:
    plaid_transaction_id: str
    plaid_account_id: str
    date: str  # ISO 'YYYY-MM-DD'
    name: str
    merchant_name: str | None
    amount_cents: int  # Plaid sign: positive = money out
    pending: bool
    plaid_category: str | None  # personal_finance_category.detailed, e.g. FOOD_AND_DRINK_COFFEE
    pending_transaction_id: str | None


@dataclass(frozen=True)
class SyncPage:
    added: list[TransactionInfo]
    modified: list[TransactionInfo]
    removed: list[str]  # plaid_transaction_ids
    accounts: list[AccountInfo]
    next_cursor: str
    has_more: bool
    update_status: str


class SandboxOnlyError(RuntimeError):
    pass


def _round_cents(amount) -> int | None:
    return None if amount is None else int((Decimal(str(amount)) * 100).to_integral_value(ROUND_HALF_UP))


def _account_info(a) -> AccountInfo:
    return AccountInfo(
        plaid_account_id=a.account_id,
        name=a.name,
        official_name=a.official_name,
        type=str(a.type),
        subtype=str(a.subtype) if a.subtype is not None else None,
    )


def _transaction_info(t) -> TransactionInfo:
    pfc = t.personal_finance_category
    return TransactionInfo(
        plaid_transaction_id=t.transaction_id,
        plaid_account_id=t.account_id,
        date=t.date.isoformat(),
        name=t.name,
        merchant_name=t.merchant_name,
        amount_cents=to_cents(t.amount),
        pending=bool(t.pending),
        plaid_category=(pfc.detailed or pfc.primary) if pfc is not None else None,
        pending_transaction_id=t.pending_transaction_id,
    )


class PlaidGateway:
    def __init__(self, client):
        self._client = client

    @classmethod
    def from_config(cls, cfg: Config) -> "PlaidGateway":
        from plaid import Plaid, PlaidEnvironment

        # The SDK defaults to PRODUCTION, so always pass the environment.
        env = PlaidEnvironment.SANDBOX if cfg.plaid_env == "sandbox" else PlaidEnvironment.PRODUCTION
        return cls(Plaid(environment=env, client_id=cfg.plaid_client_id, secret=cfg.plaid_secret))

    def _call(self, fn, **kwargs):
        from plaid.core.api_error import ApiError

        try:
            return fn(**kwargs)
        except ApiError as err:
            raise PlaidError.from_api_error(err) from None
        except httpx.HTTPError:
            raise PlaidError("NETWORK_ERROR") from None

    def create_link_token(self, access_token: str | None = None) -> str:
        """A Link token for a new Item, or for update mode (re-login) on an existing one."""
        kwargs = {
            "client_name": CLIENT_NAME,
            "language": "en",
            "country_codes": COUNTRY_CODES,
            "user": {"client_user_id": CLIENT_USER_ID},
        }
        if access_token:
            kwargs["access_token"] = access_token  # update mode: no products
        else:
            kwargs["products"] = PRODUCTS
            kwargs["transactions"] = {"days_requested": HISTORY_DAYS}
        return self._call(self._client.link.create_token, **kwargs).link_token

    def remove_item(self, access_token: str) -> None:
        """Revoke the access token at Plaid (also ends per-Item billing)."""
        self._call(self._client.item.remove, access_token=access_token)

    def rotate_access_token(self, access_token: str) -> str:
        """A new token for the same Item. The old one stops working immediately."""
        return self._call(self._client.item.invalidate_access_token, access_token=access_token).new_access_token

    def exchange_public_token(self, public_token: str) -> tuple[str, str]:
        """Returns (access_token, plaid_item_id)."""
        resp = self._call(self._client.item.exchange_public_token, public_token=public_token)
        return resp.access_token, resp.item_id

    def get_accounts(self, access_token: str) -> tuple[str | None, list[AccountInfo]]:
        """Returns (institution_name, accounts). Masks are deliberately dropped."""
        resp = self._call(self._client.accounts.get, access_token=access_token)
        return resp.item.institution_name, [_account_info(a) for a in resp.accounts]

    def get_card_balances(self, access_token: str) -> dict[str, tuple[int | None, int | None]]:
        """Credit accounts only: plaid_account_id -> (balance owed, credit limit) in cents.
        Uses the free cached data, not the billed real-time Balance product."""
        resp = self._call(self._client.accounts.get, access_token=access_token)
        return {a.account_id: (_round_cents(a.balances.current), _round_cents(a.balances.limit))
                for a in resp.accounts if str(a.type) == "credit"}

    def get_account_balances(self, access_token: str) -> dict[str, int | None]:
        """Checking, savings and loans: plaid_account_id -> current balance in cents.
        For a loan that's what is still owed, as a positive number.
        Uses the free cached data, not the billed real-time Balance product."""
        resp = self._call(self._client.accounts.get, access_token=access_token)
        return {a.account_id: _round_cents(a.balances.current) for a in resp.accounts
                if str(a.type) in ("depository", "loan")}

    def sync_transactions(self, access_token: str, cursor: str | None) -> SyncPage:
        """One page of /transactions/sync. A None cursor starts from the beginning."""
        kwargs = {"access_token": access_token, "count": 500}
        if cursor:
            kwargs["cursor"] = cursor
        resp = self._call(self._client.transactions.sync, **kwargs)
        return SyncPage(
            added=[_transaction_info(t) for t in resp.added],
            modified=[_transaction_info(t) for t in resp.modified],
            removed=[r.transaction_id for r in resp.removed],
            accounts=[_account_info(a) for a in resp.accounts],
            next_cursor=resp.next_cursor,
            has_more=bool(resp.has_more),
            update_status=str(resp.transactions_update_status),
        )

    def create_sandbox_public_token(self, institution_id: str = SANDBOX_INSTITUTION) -> str:
        resp = self._call(
            self._client.sandbox.create_public_token,
            institution_id=institution_id,
            initial_products=PRODUCTS,
        )
        return resp.public_token
