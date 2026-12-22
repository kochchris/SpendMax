"""Thin wrapper around the Plaid SDK (plaid-python >= 48, the Fern client).

This is the only module that imports plaid. It returns plain Python values,
so the rest of the app can be tested with a fake gateway. Errors are
re-raised as PlaidError carrying only Plaid's error code, type and
request_id: never headers or request bodies, which could hold secrets.
"""

from __future__ import annotations

from dataclasses import dataclass

from spendmax.config import Config

CLIENT_NAME = "SpendMax"
CLIENT_USER_ID = "spendmax-local-user"  # single-user app: one fixed, non-identifying id
PRODUCTS = ["transactions"]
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


class SandboxOnlyError(RuntimeError):
    pass


class PlaidGateway:
    def __init__(self, client):
        self._client = client

    @classmethod
    def from_config(cls, cfg: Config, *, allow_production: bool = False) -> "PlaidGateway":
        from plaid import Plaid, PlaidEnvironment

        if cfg.plaid_env != "sandbox" and not allow_production:
            raise SandboxOnlyError(
                "SpendMax is sandbox-only until the sandbox flow is verified. "
                "Set PLAID_ENV=sandbox."
            )
        # The SDK defaults to PRODUCTION, so always pass the environment.
        env = PlaidEnvironment.SANDBOX if cfg.plaid_env == "sandbox" else PlaidEnvironment.PRODUCTION
        return cls(Plaid(environment=env, client_id=cfg.plaid_client_id, secret=cfg.plaid_secret))

    def _call(self, fn, **kwargs):
        from plaid.core.api_error import ApiError

        try:
            return fn(**kwargs)
        except ApiError as err:
            raise PlaidError.from_api_error(err) from None

    def create_link_token(self) -> str:
        resp = self._call(
            self._client.link.create_token,
            client_name=CLIENT_NAME,
            language="en",
            country_codes=COUNTRY_CODES,
            user={"client_user_id": CLIENT_USER_ID},
            products=PRODUCTS,
        )
        return resp.link_token

    def exchange_public_token(self, public_token: str) -> tuple[str, str]:
        """Returns (access_token, plaid_item_id)."""
        resp = self._call(self._client.item.exchange_public_token, public_token=public_token)
        return resp.access_token, resp.item_id

    def get_accounts(self, access_token: str) -> tuple[str | None, list[AccountInfo]]:
        """Returns (institution_name, accounts). Masks are deliberately dropped."""
        resp = self._call(self._client.accounts.get, access_token=access_token)
        accounts = [
            AccountInfo(
                plaid_account_id=a.account_id,
                name=a.name,
                official_name=a.official_name,
                type=str(a.type),
                subtype=str(a.subtype) if a.subtype is not None else None,
            )
            for a in resp.accounts
        ]
        return resp.item.institution_name, accounts

    def create_sandbox_public_token(self, institution_id: str = SANDBOX_INSTITUTION) -> str:
        resp = self._call(
            self._client.sandbox.create_public_token,
            institution_id=institution_id,
            initial_products=PRODUCTS,
        )
        return resp.public_token
