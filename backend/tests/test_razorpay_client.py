import base64
import binascii
import logging

import pytest
import requests

from app.services.razorpay import (
    RazorpayClient,
    RazorpayConfigurationError,
    RazorpayProviderError,
    _safe_diagnostic_value,
)


class MockRazorpayResponse:
    def __init__(self, status_code: int, payload: dict[str, object]):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.payload = payload

    def json(self):
        return self.payload


def _client_with_response(monkeypatch, response):
    key_id = "rzp_test_diagnostic_key"
    key_secret = "unit-test-secret-never-log"
    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", key_id)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", key_secret)
    client = RazorpayClient()
    monkeypatch.setattr(client._session, "request", lambda *args, **kwargs: response)
    return client, key_id, key_secret


def test_create_order_uses_requests_basic_auth_and_expected_url(monkeypatch):
    key_id = "rzp_test_fixture_key_id"
    key_secret = "fixture-secret-not-a-real-credential"
    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", key_id)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", key_secret)
    client = RazorpayClient()
    captured = {}

    def prepare_request_without_sending(method, url, **kwargs):
        request = requests.Request(method, url, json=kwargs.get("json"))
        prepared = client._session.prepare_request(request)
        scheme, _, encoded_credentials = prepared.headers.get(
            "Authorization", ""
        ).partition(" ")
        try:
            decoded_credentials = base64.b64decode(
                encoded_credentials, validate=True
            ).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            decoded_credentials = ""
        captured["basic_auth_matches_config"] = (
            scheme.casefold() == "basic"
            and decoded_credentials == f"{key_id}:{key_secret}"
        )
        captured["method"] = prepared.method
        captured["url"] = prepared.url
        return MockRazorpayResponse(200, {"id": "order_test_fixture"})

    monkeypatch.setattr(client._session, "request", prepare_request_without_sending)

    result = client.create_order(
        amount=2_899_900,
        currency="INR",
        receipt="SP-TEST-RECEIPT",
        notes={},
    )

    assert captured["basic_auth_matches_config"] is True
    assert captured["method"] == "POST"
    assert captured["url"] == "https://api.razorpay.com/v1/orders"
    assert result == {"id": "order_test_fixture"}


@pytest.mark.parametrize("mode", ["live", "production"])
def test_razorpay_client_rejects_non_test_mode(monkeypatch, mode):
    monkeypatch.setenv("RAZORPAY_MODE", mode)
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_fixture_key_id")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "fixture-secret-not-real")

    with pytest.raises(RazorpayConfigurationError) as raised:
        RazorpayClient()

    assert str(raised.value) == "Only Razorpay Test Mode is enabled."


def test_razorpay_client_rejects_non_test_key_id(monkeypatch):
    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_live_fixture_key_id")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "fixture-secret-not-real")

    with pytest.raises(RazorpayConfigurationError):
        RazorpayClient()


@pytest.mark.parametrize(
    ("assignment", "sensitive_value"),
    [
        ("token=plain-token-value", "plain-token-value"),
        ('token="quoted token value"', "quoted token value"),
        ("access_token=plain-access-value", "plain-access-value"),
        ("access_token='quoted access value'", "quoted access value"),
        ("refresh_token=plain-refresh-value", "plain-refresh-value"),
        ('refresh_token="quoted refresh value"', "quoted refresh value"),
        ("webhook_secret=plain-webhook-value", "plain-webhook-value"),
        ("webhook_secret='quoted webhook value'", "quoted webhook value"),
    ],
)
def test_safe_diagnostic_value_redacts_token_and_webhook_assignments(
    assignment, sensitive_value
):
    sanitized = _safe_diagnostic_value(
        assignment,
        key_id="rzp_test_redaction_key",
        key_secret="unit-test-redaction-secret",
    )

    assert sensitive_value not in sanitized
    assert "[REDACTED]" in sanitized


def test_bad_request_error_logs_safe_provider_diagnostics(monkeypatch, caplog):
    key_id = "rzp_test_diagnostic_key"
    key_secret = "unit-test-secret-never-log"
    signature = "a" * 64
    response = MockRazorpayResponse(
        400,
        {
            "error": {
                "code": "BAD_REQUEST_ERROR",
                "description": (
                    "Invalid amount; "
                    f"api_key={key_id}; api_secret={key_secret}; "
                    "password=unit-test-password; "
                    f"signature={signature}; "
                    "card_number=4111111111111111; "
                    "authorization=Bearer unit-test-bearer-token"
                ),
                "reason": "The amount is invalid.",
                "field": "amount",
                "source": "business",
                "metadata": {"not_logged": "provider data"},
            }
        },
    )
    client, _, _ = _client_with_response(monkeypatch, response)

    with caplog.at_level(logging.WARNING, logger="app.services.razorpay"):
        with pytest.raises(RazorpayProviderError) as raised:
            client.create_order(
                amount=2_899_900,
                currency="INR",
                receipt="SP-TEST-RECEIPT",
                notes={},
            )

    assert raised.value.code == "BAD_REQUEST_ERROR"
    assert raised.value.definite_failure is True
    assert str(raised.value) == "Razorpay rejected the payment request."
    assert "method=POST" in caplog.text
    assert "endpoint=https://api.razorpay.com/v1/orders" in caplog.text
    assert "request_fields=amount,currency,notes,receipt" in caplog.text
    assert "status_code=400" in caplog.text
    assert "error_source=business" in caplog.text
    assert "error_code=BAD_REQUEST_ERROR" in caplog.text
    assert "Invalid amount" in caplog.text
    assert "The amount is invalid." in caplog.text
    assert "error_field=amount" in caplog.text
    assert "[REDACTED]" in caplog.text
    for sensitive_value in (
        key_id,
        key_secret,
        "unit-test-password",
        signature,
        "4111111111111111",
        "unit-test-bearer-token",
        "provider data",
    ):
        assert sensitive_value not in caplog.text


@pytest.mark.parametrize(
    ("status_code", "definite_failure"),
    [(400, True), (503, False)],
)
def test_provider_failure_classification_is_unchanged(
    monkeypatch, status_code, definite_failure
):
    response = MockRazorpayResponse(
        status_code,
        {"error": {"code": "BAD_REQUEST_ERROR"}},
    )
    client, _, _ = _client_with_response(monkeypatch, response)

    with pytest.raises(RazorpayProviderError) as raised:
        client.fetch_order("order_test_123")

    assert raised.value.definite_failure is definite_failure
    assert raised.value.code == "BAD_REQUEST_ERROR"


def test_razorpay_client_rejects_blank_secret(monkeypatch):
    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_fixture_key_id")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "   ")

    with pytest.raises(RazorpayConfigurationError):
        RazorpayClient()


def test_access_denied_logs_sanitized_diagnostics_with_request_id(
    monkeypatch, caplog
):
    key_id = "rzp_test_access_denied_key"
    key_secret = "unit-test-secret-never-log"
    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", key_id)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", key_secret)
    client = RazorpayClient()

    class ResponseWithHeaders(MockRazorpayResponse):
        headers = {"X-Razorpay-Request-Id": "req_test_access_denied_01"}

    response = ResponseWithHeaders(
        400,
        {
            "error": {
                "code": "BAD_REQUEST_ERROR",
                "description": "Access Denied",
                "source": "business",
                "step": "payment_initiation",
                "reason": "input_validation_failed",
                "metadata": {"order_id": "order_123"},
            }
        },
    )
    monkeypatch.setattr(client._session, "request", lambda *a, **kw: response)

    with caplog.at_level(logging.WARNING, logger="app.services.razorpay"):
        with pytest.raises(RazorpayProviderError) as raised:
            client.create_order(
                amount=25000,
                currency="INR",
                receipt="SP_ACCESS_DENIED",
                notes={"shoppilot_order_id": "ord-1"},
            )

    assert raised.value.definite_failure is True
    assert raised.value.code == "BAD_REQUEST_ERROR"
    assert "Access Denied" in caplog.text
    assert "req_test_access_denied_01" in caplog.text
    assert "metadata_keys=order_id" in caplog.text
    assert key_id not in caplog.text
    assert key_secret not in caplog.text


def test_network_timeout_and_malformed_response_are_uncertain_failures(monkeypatch):
    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_timeout_key")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "unit-test-secret")
    client = RazorpayClient()

    def raise_timeout(*args, **kwargs):
        raise requests.Timeout("timed out")

    monkeypatch.setattr(client._session, "request", raise_timeout)
    with pytest.raises(RazorpayProviderError) as timeout_err:
        client.create_order(amount=1000, currency="INR", receipt="R1", notes={})
    assert timeout_err.value.definite_failure is False

    class ListResponse:
        status_code = 200
        ok = True

        @staticmethod
        def json():
            return ["unexpected-list"]

    monkeypatch.setattr(client._session, "request", lambda *a, **kw: ListResponse())
    with pytest.raises(RazorpayProviderError) as malformed_err:
        client.create_order(amount=1000, currency="INR", receipt="R2", notes={})
    assert malformed_err.value.definite_failure is False
