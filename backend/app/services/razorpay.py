import logging
import os
import re
from typing import Any
from urllib.parse import quote

import requests

_RAZORPAY_API = "https://api.razorpay.com/v1"
_SENSITIVE_ASSIGNMENT = re.compile(
    r"""(?ix)
    \b(
        api[_ -]?key
        | key[_ -]?id
        | key[_ -]?secret
        | api[_ -]?secret
        | webhook[_ -]?secret
        | access[_ -]?token
        | refresh[_ -]?token
        | token
        | secret
        | authorization
        | password
        | signature
        | card(?:[_ -]?(?:number|no))?
        | pan
        | cvv
        | cvc
        | security[_ -]?code
    )\b\s*[:=]\s*
    (?:"[^"]*"|'[^']*'|[^\s,;]+)
    """
)
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+\S+")
_CARD_NUMBER = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_HEX_SIGNATURE = re.compile(r"(?i)\b[a-f0-9]{64}\b")
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
logger = logging.getLogger(__name__)


def _diagnostic_endpoint(path: str) -> str:
    parts = path.strip("/").split("/")
    if parts == ["orders"]:
        route = "/orders"
    elif parts == ["payments"]:
        route = "/payments"
    elif len(parts) == 2 and parts[0] in {"orders", "payments"}:
        route = f"/{parts[0]}/{{id}}"
    elif len(parts) == 3 and parts[0] == "orders" and parts[2] == "payments":
        route = "/orders/{id}/payments"
    else:
        route = "/[redacted]"
    return f"{_RAZORPAY_API}{route}"


def _diagnostic_request_fields(kwargs: dict[str, Any]) -> str:
    field_names = {
        key
        for container in ("json", "params")
        if isinstance(kwargs.get(container), dict)
        for key in kwargs[container]
        if isinstance(key, str)
    }
    return ",".join(sorted(field_names)) or "-"


def _safe_diagnostic_value(
    value: Any, *, key_id: str, key_secret: str
) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return "-"

    text = _CONTROL_CHARACTERS.sub(" ", str(value)).strip()
    for credential in (key_id, key_secret):
        if credential:
            text = text.replace(credential, "[REDACTED]")
    text = _BEARER_TOKEN.sub("Bearer [REDACTED]", text)
    text = _SENSITIVE_ASSIGNMENT.sub(r"\1=[REDACTED]", text)
    text = _CARD_NUMBER.sub("[REDACTED_CARD_NUMBER]", text)
    text = _HEX_SIGNATURE.sub("[REDACTED_SIGNATURE]", text)
    return text[:256] or "-"


class RazorpayConfigurationError(RuntimeError):
    pass


class RazorpayProviderError(RuntimeError):
    def __init__(self, message: str, *, definite_failure: bool, code: str | None = None):
        self.definite_failure = definite_failure
        self.code = code
        super().__init__(message)


class RazorpayClient:
    def __init__(self) -> None:
        mode = os.getenv("RAZORPAY_MODE", "test").strip().casefold()
        self.key_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
        self.key_secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
        if mode != "test":
            raise RazorpayConfigurationError("Only Razorpay Test Mode is enabled.")
        if not self.key_id.startswith("rzp_test_") or not self.key_secret:
            raise RazorpayConfigurationError(
                "Razorpay Test Mode key ID and key secret are not configured."
            )
        self._session = requests.Session()
        self._session.auth = (self.key_id, self.key_secret)
        self._session.headers.update({"Accept": "application/json"})

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._session.request(
                method,
                f"{_RAZORPAY_API}{path}",
                timeout=(3.05, 15),
                allow_redirects=False,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise RazorpayProviderError(
                "Razorpay could not be reached; payment status requires reconciliation.",
                definite_failure=False,
            ) from exc

        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.ok:
            error = body.get("error") if isinstance(body, dict) else None
            step = error.get("step") if isinstance(error, dict) else None
            metadata = error.get("metadata") if isinstance(error, dict) else None

            metadata_keys = (
                ",".join(sorted(k for k in metadata if isinstance(k, str)))
                if isinstance(metadata, dict)
                else "-"
            )

            headers = getattr(response, "headers", None) or {}
            request_id = (
                headers.get("X-Razorpay-Request-Id")
                or headers.get("X-Request-Id")
                or "-"
            )
            code = error.get("code") if isinstance(error, dict) else None
            logger.warning(
                "Razorpay API request rejected: method=%s endpoint=%s "
                "request_fields=%s status_code=%s error_source=%s error_code=%s "
                "error_description=%s error_reason=%s error_field=%s "
                "error_step=%s metadata_keys=%s request_id=%s",
                method.upper(),
                _diagnostic_endpoint(path),
                _diagnostic_request_fields(kwargs),
                response.status_code,
                _safe_diagnostic_value(
                    error.get("source") if isinstance(error, dict) else None,
                    key_id=self.key_id,
                    key_secret=self.key_secret,
                ),
                _safe_diagnostic_value(
                    code, key_id=self.key_id, key_secret=self.key_secret
                ),
                _safe_diagnostic_value(
                    error.get("description") if isinstance(error, dict) else None,
                    key_id=self.key_id,
                    key_secret=self.key_secret,
                ),
                _safe_diagnostic_value(
                    error.get("reason") if isinstance(error, dict) else None,
                    key_id=self.key_id,
                    key_secret=self.key_secret,
                ),
                _safe_diagnostic_value(
                    error.get("field") if isinstance(error, dict) else None,
                    key_id=self.key_id,
                    key_secret=self.key_secret,
                ),
                _safe_diagnostic_value(
                    step, key_id=self.key_id, key_secret=self.key_secret
                ),
                metadata_keys or "-",
                _safe_diagnostic_value(
                    request_id, key_id=self.key_id, key_secret=self.key_secret
                ),
            )
            definite_failure = response.status_code not in (408, 429) and response.status_code < 500
            raise RazorpayProviderError(
                "Razorpay rejected the payment request.",
                definite_failure=definite_failure,
                code=str(code)[:100] if code else None,
            )
        if not isinstance(body, dict):
            raise RazorpayProviderError(
                "Razorpay returned an invalid response; payment status requires reconciliation.",
                definite_failure=False,
            )
        return body

    def create_order(
        self,
        *,
        amount: int,
        currency: str,
        receipt: str,
        notes: dict[str, str],
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/orders",
            json={
                "amount": amount,
                "currency": currency,
                "receipt": receipt,
                "notes": notes,
            },
        )

    def fetch_payment(self, payment_id: str) -> dict[str, Any]:
        return self._request("GET", f"/payments/{quote(payment_id, safe='')}")

    def list_orders_by_receipt(self, receipt: str) -> dict[str, Any]:
        return self._request(
            "GET",
            "/orders",
            params={"receipt": receipt, "count": 100},
        )

    def fetch_order(self, order_id: str) -> dict[str, Any]:
        return self._request("GET", f"/orders/{quote(order_id, safe='')}")

    def fetch_order_payments(self, order_id: str) -> dict[str, Any]:
        return self._request(
            "GET", f"/orders/{quote(order_id, safe='')}/payments"
        )


def get_razorpay_client() -> RazorpayClient:
    return RazorpayClient()
