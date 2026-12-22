import unittest
from types import SimpleNamespace

from plaid.core.api_error import ApiError

from spendmax.config import Config
from spendmax.plaid_gateway import PlaidError, PlaidGateway, SandboxOnlyError

SANDBOX = Config(plaid_client_id="fake-id", plaid_secret="fake-secret", plaid_env="sandbox")
PRODUCTION = Config(plaid_client_id="fake-id", plaid_secret="fake-secret", plaid_env="production")


class FromConfigTests(unittest.TestCase):
    def test_sandbox_targets_sandbox_host(self):
        gw = PlaidGateway.from_config(SANDBOX)
        self.assertEqual(gw._client._client_wrapper.get_base_url(), "https://sandbox.plaid.com")

    def test_production_refused_by_default(self):
        with self.assertRaises(SandboxOnlyError):
            PlaidGateway.from_config(PRODUCTION)


class ErrorTests(unittest.TestCase):
    def test_api_error_reduced_to_safe_fields(self):
        err = ApiError(
            status_code=400,
            headers={"plaid-secret": "fake-secret"},
            body={"error_code": "INVALID_PUBLIC_TOKEN", "error_type": "INVALID_INPUT",
                  "request_id": "req-9", "error_message": "detail"},
        )

        def boom(**_):
            raise err

        client = SimpleNamespace(item=SimpleNamespace(exchange_public_token=boom))
        with self.assertRaises(PlaidError) as ctx:
            PlaidGateway(client).exchange_public_token("public-x")
        e = ctx.exception
        self.assertEqual((e.code, e.error_type, e.request_id), ("INVALID_PUBLIC_TOKEN", "INVALID_INPUT", "req-9"))
        self.assertNotIn("fake-secret", str(e))
        self.assertIsNone(e.__cause__)  # original (with headers) not chained

    def test_typed_sdk_error_model(self):
        from plaid.errors.bad_request_error import BadRequestError
        from plaid.types.plaid_error import PlaidError as SdkPlaidError

        body = SdkPlaidError.model_validate({
            "error_type": "INVALID_REQUEST", "error_code": "INVALID_FIELD",
            "error_message": "detail", "display_message": None, "request_id": "req-7",
        })
        e = PlaidError.from_api_error(BadRequestError(body=body, headers={"x": "y"}))
        self.assertEqual((e.code, e.error_type, e.request_id), ("INVALID_FIELD", "INVALID_REQUEST", "req-7"))

    def test_non_dict_body_falls_back_to_status(self):
        self.assertEqual(PlaidError.from_api_error(ApiError(status_code=500, body="oops")).code, "HTTP_500")


class AccountMappingTests(unittest.TestCase):
    def test_accounts_mapped_and_mask_dropped(self):
        resp = SimpleNamespace(
            item=SimpleNamespace(institution_name="First Platypus Bank"),
            accounts=[SimpleNamespace(account_id="a1", name="Checking", official_name=None,
                                      type="depository", subtype="checking", mask="0000")],
        )
        client = SimpleNamespace(accounts=SimpleNamespace(get=lambda **_: resp))
        name, accounts = PlaidGateway(client).get_accounts("access-x")
        self.assertEqual(name, "First Platypus Bank")
        self.assertEqual(accounts[0].type, "depository")
        self.assertFalse(hasattr(accounts[0], "mask"))


if __name__ == "__main__":
    unittest.main()
