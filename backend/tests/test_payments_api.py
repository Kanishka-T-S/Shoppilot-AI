import hashlib
import hmac
import json
import threading
import uuid
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database import get_engine, get_session_factory
from app.init_db import initialize_database
from app.main import app
from app.models import (
    Customer,
    CustomerSession,
    Merchant,
    Order,
    PaymentAttempt,
    PaymentCapture,
    PaymentRecoveryEvent,
    PaymentWebhookEvent,
)
from app.services.payments import (
    PaymentError,
    _attempt_amount_paise,
    process_webhook,
    reconcile_payment,
    start_payment,
)
from app.routers.payments import _get_client
from app.services.razorpay import (
    RazorpayClient,
    RazorpayConfigurationError,
    RazorpayProviderError,
)

_TEST_SECRET = "unit-test-razorpay-secret"
_PASSWORD = "Customer-Payment-Test-Password-1"


def test_razorpay_client_rejects_live_mode_and_non_test_key(monkeypatch):
    monkeypatch.setenv("RAZORPAY_MODE", "live")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_live_example")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "not-a-real-secret")
    with pytest.raises(RazorpayConfigurationError):
        RazorpayClient()

    monkeypatch.setenv("RAZORPAY_MODE", "test")
    with pytest.raises(RazorpayConfigurationError):
        RazorpayClient()


def test_razorpay_client_uses_read_only_order_reconciliation_endpoints(monkeypatch):
    monkeypatch.setenv("RAZORPAY_MODE", "test")
    monkeypatch.setenv("RAZORPAY_KEY_ID", "rzp_test_example")
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", "test-secret")
    client = RazorpayClient()
    calls = []

    class Response:
        ok = True

        @staticmethod
        def json():
            return {"items": []}

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return Response()

    client._session.request = fake_request
    client.list_orders_by_receipt("SP123")
    client.fetch_order("order/test")
    client.fetch_order_payments("order/test")

    assert calls[0] == (
        "GET",
        "https://api.razorpay.com/v1/orders",
        {"timeout": (3.05, 15), "allow_redirects": False, "params": {"receipt": "SP123", "count": 100}},
    )
    assert calls[1][0:2] == (
        "GET",
        "https://api.razorpay.com/v1/orders/order%2Ftest",
    )
    assert calls[2][0:2] == (
        "GET",
        "https://api.razorpay.com/v1/orders/order%2Ftest/payments",
    )


class FakeRazorpayClient:
    key_id = "rzp_test_public_key"
    key_secret = _TEST_SECRET

    def __init__(self):
        self.created_orders = []
        self.fetch_results = {}
        self.create_error = None
        self.lookup_error = None
        self.search_results = None
        self.order_payments = {}
        self.search_calls = []
        self.search_entered = None
        self.search_release = None

    def create_order(self, *, amount, currency, receipt, notes):
        remote_order = {
            "id": f"order_test_{len(self.created_orders) + 1}",
            "amount": amount,
            "currency": currency,
            "receipt": receipt,
            "notes": notes,
            "status": "created",
            "amount_paid": 0,
            "amount_due": amount,
        }
        self.created_orders.append(remote_order)
        if self.create_error is not None:
            raise self.create_error
        return remote_order

    def fetch_payment(self, payment_id):
        return self.fetch_results[payment_id]

    def list_orders_by_receipt(self, receipt):
        self.search_calls.append(receipt)
        if self.search_entered is not None:
            self.search_entered.set()
        if self.search_release is not None:
            assert self.search_release.wait(timeout=5)
        if self.lookup_error is not None:
            raise self.lookup_error
        if self.search_results is not None:
            return {"items": self.search_results}
        return {
            "items": [
                order
                for order in self.created_orders
                if order["receipt"] == receipt
            ]
        }

    def fetch_order(self, order_id):
        if self.lookup_error is not None:
            raise self.lookup_error
        return next(order for order in self.created_orders if order["id"] == order_id)

    def fetch_order_payments(self, order_id):
        if self.lookup_error is not None:
            raise self.lookup_error
        return {"items": self.order_payments.get(order_id, [])}


@pytest.fixture(scope="module", autouse=True)
def migrated_database():
    initialize_database()


@pytest.fixture
def payment_context(monkeypatch):
    provider = FakeRazorpayClient()
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", _TEST_SECRET)
    app.dependency_overrides[_get_client] = lambda: provider
    client = TestClient(app)
    suffix = uuid.uuid4().hex[:12]
    registered = client.post(
        "/customer-auth/register",
        json={
            "name": "Payment Customer",
            "email": f"payment-{suffix}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert registered.status_code == 201, registered.text
    customer_token = registered.json()

    with Session(get_engine()) as db:
        merchant = Merchant(
            name="Payment Seller", email=f"payment-seller-{suffix}@example.invalid"
        )
        db.add(merchant)
        db.flush()
        order = Order(
            order_number=f"SP-PAY-{suffix.upper()}",
            customer_id=uuid.UUID(customer_token["customer_id"]),
            merchant_id=merchant.id,
            status="pending",
            currency="INR",
            subtotal=Decimal("125.50"),
            total=Decimal("125.50"),
            idempotency_key=f"payment-order-{suffix}",
        )
        db.add(order)
        db.commit()
        context = {
            "order_id": str(order.id),
            "customer_id": str(customer_token["customer_id"]),
            "merchant_id": str(merchant.id),
            "customer_headers": {
                "Authorization": f"Bearer {customer_token['access_token']}"
            },
        }

    yield client, provider, context

    with Session(get_engine()) as db:
        provider_order_ids = db.scalars(
            select(PaymentAttempt.razorpay_order_id).where(
                PaymentAttempt.order_id == uuid.UUID(context["order_id"]),
                PaymentAttempt.razorpay_order_id.is_not(None),
            )
        ).all()
        db.execute(
            delete(PaymentWebhookEvent).where(
                PaymentWebhookEvent.payment_attempt_id.in_(
                    select(PaymentAttempt.id).where(
                        PaymentAttempt.order_id == uuid.UUID(context["order_id"])
                    )
                )
                | PaymentWebhookEvent.razorpay_order_id.in_(provider_order_ids)
            )
        )
        db.execute(delete(Order).where(Order.id == uuid.UUID(context["order_id"])))
        db.execute(
            delete(CustomerSession).where(
                CustomerSession.customer_id == uuid.UUID(context["customer_id"])
            )
        )
        db.execute(delete(Customer).where(Customer.id == uuid.UUID(context["customer_id"])))
        db.execute(delete(Merchant).where(Merchant.id == uuid.UUID(context["merchant_id"])))
        db.commit()
    app.dependency_overrides.pop(_get_client, None)


def _start_payment(client, context, key="payment-attempt-001"):
    return client.post(
        f"/orders/{context['order_id']}/payments",
        headers={**context["customer_headers"], "Idempotency-Key": key},
    )


def _signed_webhook(client, payload, event_id, *, signature_override=None):
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(_TEST_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    if signature_override is not None:
        signature = signature_override
    return client.post(
        "/webhooks/razorpay",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": signature,
            "X-Razorpay-Event-Id": event_id,
        },
    )


def _mark_attempt_stale(context, *, status=None, clear_provider_order=False):
    with Session(get_engine()) as db:
        attempt = db.scalar(
            select(PaymentAttempt)
            .where(PaymentAttempt.order_id == uuid.UUID(context["order_id"]))
            .order_by(PaymentAttempt.attempt_number.desc())
        )
        assert attempt is not None
        if status is not None:
            attempt.status = status
        if clear_provider_order:
            attempt.razorpay_order_id = None
        attempt.updated_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db.commit()
        return attempt.id


def _payment_event(event_type, order_id, *, payment_id, amount=12550, status=None):
    entity = {
        "id": payment_id,
        "order_id": order_id,
        "amount": amount,
        "currency": "INR",
    }
    if status:
        entity["status"] = status
    if event_type == "payment.failed":
        entity.update(
            {"error_code": "BAD_REQUEST_ERROR", "error_description": "Payment declined"}
        )
    return {
        "entity": "event",
        "event": event_type,
        "payload": {"payment": {"entity": entity}},
    }


def test_payment_attempt_uses_existing_order_and_is_idempotent(payment_context):
    client, provider, context = payment_context
    headers = context["customer_headers"]
    first = _start_payment(client, context)
    assert first.status_code == 201, first.text
    attempt = first.json()
    assert attempt["amount_paise"] == 12550
    assert attempt["currency"] == "INR"
    assert attempt["key_id"] == provider.key_id
    assert provider.key_secret not in first.text
    assert provider.created_orders[0]["receipt"].startswith("SP")
    assert len(provider.created_orders[0]["receipt"]) <= 40

    replay = _start_payment(client, context)
    assert replay.status_code == 201
    assert replay.json()["id"] == attempt["id"]
    active_attempt = _start_payment(client, context, "new-key-while-pending-01")
    assert active_attempt.status_code == 201
    assert active_attempt.json()["id"] == attempt["id"]
    assert len(provider.created_orders) == 1
    recovery = client.get(
        f"/orders/{context['order_id']}/payment-recovery", headers=headers
    )
    assert recovery.json()["action"] == "continue_payment"
    assert len(client.get("/orders", headers=headers).json()) == 1


def test_checkout_signature_and_authoritative_provider_payment_verification(
    payment_context,
):
    client, provider, context = payment_context
    attempt_response = _start_payment(client, context)
    attempt = attempt_response.json()
    provider_order_id = attempt["razorpay_order_id"]
    payment_id = "pay_test_captured_1"
    payload = {
        "attempt_id": attempt["id"],
        "razorpay_order_id": provider_order_id,
        "razorpay_payment_id": payment_id,
        "razorpay_signature": "not-a-valid-signature",
    }
    invalid_signature = client.post(
        "/payments/verify", json=payload, headers=context["customer_headers"]
    )
    assert invalid_signature.status_code == 400
    assert payment_id not in provider.fetch_results

    signed_message = f"{provider_order_id}|{payment_id}".encode()
    payload["razorpay_signature"] = hmac.new(
        _TEST_SECRET.encode(), signed_message, hashlib.sha256
    ).hexdigest()
    provider.fetch_results[payment_id] = {
        "id": payment_id,
        "order_id": provider_order_id,
        "amount": 12549,
        "currency": "INR",
        "status": "captured",
    }
    mismatched_payment = client.post(
        "/payments/verify", json=payload, headers=context["customer_headers"]
    )
    assert mismatched_payment.status_code == 400

    provider.fetch_results[payment_id]["amount"] = 12550
    verified = client.post(
        "/payments/verify", json=payload, headers=context["customer_headers"]
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["payment_status"] == "paid"
    assert verified.json()["attempt_status"] == "paid"
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "paid"
    assert order["status"] == "processing"

    duplicate = client.post(
        "/payments/verify", json=payload, headers=context["customer_headers"]
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["payment_status"] == "paid"
    another_attempt = _start_payment(client, context, "paid-order-extra-key")
    assert another_attempt.status_code == 409
    assert len(provider.created_orders) == 1


def test_failed_webhook_is_deduplicated_and_retry_keeps_same_order(payment_context):
    client, provider, context = payment_context
    first_attempt = _start_payment(client, context).json()
    payload = _payment_event(
        "payment.failed",
        first_attempt["razorpay_order_id"],
        payment_id="pay_test_failed_1",
        status="failed",
    )
    first_delivery = _signed_webhook(client, payload, "evt_failed_001")
    assert first_delivery.status_code == 200, first_delivery.text
    assert first_delivery.json()["status"] == "processed"

    duplicate_delivery = _signed_webhook(client, payload, "evt_failed_001")
    assert duplicate_delivery.status_code == 200
    assert duplicate_delivery.json()["status"] == "duplicate"

    recovery = client.get(
        f"/orders/{context['order_id']}/payment-recovery",
        headers=context["customer_headers"],
    )
    assert recovery.status_code == 200
    assert recovery.json()["action"] == "retry_payment"
    assert recovery.json()["can_retry"] is True

    second_response = _start_payment(client, context, "payment-attempt-002")
    assert second_response.status_code == 201, second_response.text
    second_attempt = second_response.json()
    assert second_attempt["id"] == first_attempt["id"]
    assert second_attempt["attempt_number"] == 1
    assert second_attempt["order_id"] == context["order_id"]
    assert second_attempt["razorpay_order_id"] == first_attempt["razorpay_order_id"]
    assert len(provider.created_orders) == 1
    with Session(get_engine()) as db:
        assert db.scalar(
            select(func.count()).select_from(Order).where(
                Order.id == uuid.UUID(context["order_id"])
            )
        ) == 1
        assert db.scalar(
            select(func.count()).select_from(PaymentAttempt).where(
                PaymentAttempt.order_id == uuid.UUID(context["order_id"])
            )
        ) == 1
        assert db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 1


def test_capture_webhook_and_order_paid_event_update_order_once(payment_context):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    captured = _payment_event(
        "payment.captured",
        attempt["razorpay_order_id"],
        payment_id="pay_test_captured_webhook",
        status="captured",
    )
    response = _signed_webhook(client, captured, "evt_captured_001")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "processed"

    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "paid"
    assert order["status"] == "processing"

    paid_event = {
        "entity": "event",
        "event": "order.paid",
        "payload": {
            "order": {
                "entity": {
                    "id": attempt["razorpay_order_id"],
                    "amount_paid": 12550,
                    "amount_due": 0,
                    "currency": "INR",
                }
            }
        },
    }
    repeated_paid = _signed_webhook(client, paid_event, "evt_order_paid_001")
    assert repeated_paid.status_code == 200
    assert repeated_paid.json()["status"] == "processed"
    final_order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert final_order["payment_status"] == "paid"
    assert final_order["payment_attention_required"] is False
    with Session(get_engine()) as db:
        captures = db.scalars(
            select(PaymentCapture).where(
                PaymentCapture.payment_attempt_id == uuid.UUID(attempt["id"])
            )
        ).all()
        assert [capture.razorpay_payment_id for capture in captures] == [
            "pay_test_captured_webhook"
        ]


def test_invalid_webhook_signature_and_mismatched_amount_do_not_mark_paid(
    payment_context,
):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    payload = _payment_event(
        "payment.captured",
        attempt["razorpay_order_id"],
        payment_id="pay_test_mismatch",
        amount=12549,
        status="captured",
    )
    invalid = _signed_webhook(
        client, payload, "evt_invalid_signature", signature_override="invalid"
    )
    assert invalid.status_code == 400

    mismatch = _signed_webhook(client, payload, "evt_amount_mismatch")
    assert mismatch.status_code == 200
    assert mismatch.json()["status"] == "ignored"
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "pending"
    with Session(get_engine()) as db:
        assert db.scalar(select(func.count()).select_from(PaymentWebhookEvent)) == 1


def test_late_capture_after_cancellation_flags_reconciliation(payment_context):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    cancelled = client.post(
        f"/orders/{context['order_id']}/cancel",
        headers=context["customer_headers"],
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    payload = _payment_event(
        "payment.captured",
        attempt["razorpay_order_id"],
        payment_id="pay_test_late_capture",
        status="captured",
    )
    captured = _signed_webhook(client, payload, "evt_late_capture_001")
    assert captured.status_code == 200
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "paid"
    assert order["status"] == "cancelled"
    assert order["payment_attention_required"] is True

    recovery = client.get(
        f"/orders/{context['order_id']}/payment-recovery",
        headers=context["customer_headers"],
    ).json()
    assert recovery["action"] == "manual_reconciliation"
    assert recovery["can_retry"] is False


def test_distinct_capture_ids_are_all_preserved_and_flag_manual_review(
    payment_context,
):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    first = _signed_webhook(
        client,
        _payment_event(
            "payment.captured",
            attempt["razorpay_order_id"],
            payment_id="pay_capture_distinct_001",
            status="captured",
        ),
        "evt_distinct_capture_001",
    )
    second = _signed_webhook(
        client,
        _payment_event(
            "payment.captured",
            attempt["razorpay_order_id"],
            payment_id="pay_capture_distinct_002",
            status="captured",
        ),
        "evt_distinct_capture_002",
    )
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["status"] == "processed"

    with Session(get_engine()) as db:
        persisted_attempt = db.get(PaymentAttempt, uuid.UUID(attempt["id"]))
        captures = db.scalars(
            select(PaymentCapture)
            .where(
                PaymentCapture.payment_attempt_id == uuid.UUID(attempt["id"])
            )
            .order_by(PaymentCapture.razorpay_payment_id)
        ).all()
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert persisted_attempt is not None
        assert persisted_attempt.razorpay_payment_id == "pay_capture_distinct_001"
        assert [capture.razorpay_payment_id for capture in captures] == [
            "pay_capture_distinct_001",
            "pay_capture_distinct_002",
        ]
        assert order is not None
        assert order.payment_attention_required is True
        assert order.status == "processing"


def test_duplicate_capture_events_are_idempotent(payment_context):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    payload = _payment_event(
        "payment.captured",
        attempt["razorpay_order_id"],
        payment_id="pay_duplicate_capture_001",
        status="captured",
    )
    first = _signed_webhook(client, payload, "evt_duplicate_capture_001")
    repeated = _signed_webhook(client, payload, "evt_duplicate_capture_002")
    assert first.status_code == 200
    assert repeated.status_code == 200
    assert repeated.json()["status"] == "processed"

    with Session(get_engine()) as db:
        captures = db.scalars(
            select(PaymentCapture).where(
                PaymentCapture.payment_attempt_id == uuid.UUID(attempt["id"])
            )
        ).all()
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert len(captures) == 1
        assert order is not None
        assert order.payment_attention_required is False


@pytest.mark.parametrize(
    "payment_id",
    [
        None,
        "",
        "pay_",
        "pay_invalid with space",
        "not-a-payment-id",
        "pay_" + "a" * 61,
        123,
        {"id": "pay_nested_value"},
    ],
)
def test_capture_webhooks_with_missing_or_malformed_payment_ids_are_ignored(
    payment_context, payment_id
):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    payload = _payment_event(
        "payment.captured",
        attempt["razorpay_order_id"],
        payment_id=payment_id,
        status="captured",
    )
    response = _signed_webhook(
        client, payload, f"evt_invalid_capture_{uuid.uuid4().hex}"
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ignored"
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "pending"
    assert order["status"] == "pending"
    with Session(get_engine()) as db:
        assert db.scalar(
            select(func.count())
            .select_from(PaymentCapture)
            .where(
                PaymentCapture.payment_attempt_id == uuid.UUID(attempt["id"])
            )
        ) == 0


def test_failed_capture_event_followed_by_successful_capture(payment_context):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    failed = _signed_webhook(
        client,
        _payment_event(
            "payment.failed",
            attempt["razorpay_order_id"],
            payment_id="pay_failed_then_captured",
            status="failed",
        ),
        "evt_failed_then_captured",
    )
    captured = _signed_webhook(
        client,
        _payment_event(
            "payment.captured",
            attempt["razorpay_order_id"],
            payment_id="pay_captured_after_failed",
            status="captured",
        ),
        "evt_captured_after_failed",
    )
    assert failed.status_code == 200
    assert captured.status_code == 200
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "paid"
    assert order["status"] == "processing"


def test_failed_capture_event_after_successful_capture_does_not_reverse_payment(
    payment_context,
):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    captured = _signed_webhook(
        client,
        _payment_event(
            "payment.captured",
            attempt["razorpay_order_id"],
            payment_id="pay_captured_before_failed",
            status="captured",
        ),
        "evt_captured_before_failed",
    )
    failed = _signed_webhook(
        client,
        _payment_event(
            "payment.failed",
            attempt["razorpay_order_id"],
            payment_id="pay_late_failed_event",
            status="failed",
        ),
        "evt_failed_after_captured",
    )
    assert captured.status_code == 200
    assert failed.status_code == 200
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "paid"
    assert order["status"] == "processing"
    assert order["payment_attention_required"] is False


def test_webhook_commit_failure_rolls_back_state_and_preserves_exception(
    payment_context, monkeypatch
):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    payload = _payment_event(
        "payment.captured",
        attempt["razorpay_order_id"],
        payment_id="pay_webhook_commit_failure",
        status="captured",
    )
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    with Session(get_engine()) as db:
        original_commit = db.commit
        original_rollback = db.rollback
        rollback_calls = 0

        def fail_commit():
            raise OperationalError(
                "COMMIT", {}, RuntimeError("simulated webhook commit failure")
            )

        def track_rollback():
            nonlocal rollback_calls
            rollback_calls += 1
            original_rollback()

        monkeypatch.setattr(db, "commit", fail_commit)
        monkeypatch.setattr(db, "rollback", track_rollback)
        with pytest.raises(OperationalError, match="simulated webhook commit failure"):
            process_webhook(
                db,
                event_id="evt_commit_failure",
                raw_body=raw_body,
                payload=payload,
            )
        assert rollback_calls == 1
        monkeypatch.setattr(db, "commit", original_commit)
        monkeypatch.setattr(db, "rollback", original_rollback)
        assert db.scalar(
            select(func.count()).select_from(PaymentWebhookEvent).where(
                PaymentWebhookEvent.event_id == "evt_commit_failure"
            )
        ) == 0
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert order is not None
        assert order.payment_status == "pending"


def test_unresolved_provider_timeout_blocks_new_attempts_and_guides_recovery(
    payment_context,
):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    failed_request = _start_payment(client, context)
    assert failed_request.status_code == 503
    retry_same_key = _start_payment(client, context)
    assert retry_same_key.status_code == 201
    assert retry_same_key.json()["status"] == "unresolved"
    another_key = _start_payment(client, context, "payment-attempt-ambiguous-02")
    assert another_key.status_code == 201
    assert another_key.json()["id"] == retry_same_key.json()["id"]
    assert len(provider.created_orders) == 1

    recovery = client.get(
        f"/orders/{context['order_id']}/payment-recovery",
        headers=context["customer_headers"],
    ).json()
    assert recovery["action"] == "await_reconciliation"
    assert recovery["can_retry"] is False


def test_lost_create_order_response_is_reconciled_without_another_post(payment_context):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    lost_response = _start_payment(client, context)
    assert lost_response.status_code == 503
    local_attempt = _start_payment(client, context).json()
    assert local_attempt["razorpay_order_id"] is None
    assert len(provider.created_orders) == 1
    _mark_attempt_stale(context)

    reconciled = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert reconciled.status_code == 200, reconciled.text
    assert reconciled.json()["outcome"] == "recovered"
    assert reconciled.json()["attempt_status"] == "pending"
    assert (
        reconciled.json()["razorpay_order_id"] == provider.created_orders[0]["id"]
    )
    assert len(provider.created_orders) == 1
    with Session(get_engine()) as db:
        attempt = db.get(PaymentAttempt, uuid.UUID(local_attempt["id"]))
        assert attempt is not None
        assert attempt.razorpay_receipt == provider.created_orders[0]["receipt"]
        assert attempt.razorpay_order_id == provider.created_orders[0]["id"]
        assert attempt.reconciliation_count == 1


def test_reconciliation_refreshes_linked_pending_attempt_after_missed_failure_webhook(
    payment_context,
):
    client, provider, context = payment_context
    attempt = _start_payment(client, context).json()
    provider_order_id = attempt["razorpay_order_id"]
    provider.order_payments[provider_order_id] = [
        {
            "id": "pay_test_failed_reconcile",
            "order_id": provider_order_id,
            "amount": attempt["amount_paise"],
            "currency": attempt["currency"],
            "status": "failed",
            "error_code": "BAD_REQUEST_ERROR",
            "error_description": "Payment declined",
        }
    ]

    response = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )

    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "failed"
    assert response.json()["attempt_status"] == "failed"
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["status"] == "pending"
    assert order["payment_status"] == "failed"
    assert len(provider.created_orders) == 1


def test_process_crash_leaves_creating_attempt_recoverable(payment_context):
    _, provider, context = payment_context
    original_create = provider.create_order

    def crash_after_provider_create(**kwargs):
        original_create(**kwargs)
        raise SystemExit("simulated worker crash")

    provider.create_order = crash_after_provider_create
    with Session(get_engine()) as db:
        with pytest.raises(SystemExit, match="simulated worker crash"):
            start_payment(
                db,
                uuid.UUID(context["customer_id"]),
                uuid.UUID(context["order_id"]),
                "crash-before-save-001",
                provider,
            )
    provider.create_order = original_create
    _mark_attempt_stale(context, status="creating")

    client = TestClient(app)
    recovered = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["outcome"] == "recovered"
    assert len(provider.created_orders) == 1


def test_database_commit_failure_after_provider_create_is_recoverable(
    payment_context, monkeypatch
):
    _, provider, context = payment_context
    commit_calls = 0
    rollback_calls = 0

    def fail_second_commit():
        nonlocal commit_calls
        commit_calls += 1
        if commit_calls == 2:
            raise OperationalError("COMMIT", {}, RuntimeError("simulated commit failure"))
        original_commit()

    def track_rollback():
        nonlocal rollback_calls
        rollback_calls += 1
        original_rollback()

    with Session(get_engine()) as db:
        original_commit = db.commit
        original_rollback = db.rollback
        monkeypatch.setattr(db, "commit", fail_second_commit)
        monkeypatch.setattr(db, "rollback", track_rollback)
        with pytest.raises(OperationalError, match="simulated commit failure"):
            start_payment(
                db,
                uuid.UUID(context["customer_id"]),
                uuid.UUID(context["order_id"]),
                "commit-failure-after-create",
                provider,
            )
        assert rollback_calls == 1
        monkeypatch.setattr(db, "commit", original_commit)
        monkeypatch.setattr(db, "rollback", original_rollback)
        assert db.scalar(select(func.count()).select_from(PaymentAttempt)) >= 1
    assert commit_calls == 2
    assert len(provider.created_orders) == 1
    _mark_attempt_stale(context, status="creating")

    client = TestClient(app)
    recovered = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["outcome"] == "recovered"
    assert len(provider.created_orders) == 1


def test_reconciliation_commit_failure_rolls_back_and_expired_lease_can_retry(
    payment_context, monkeypatch
):
    _, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    with Session(get_engine()) as db:
        with pytest.raises(PaymentError):
            start_payment(
                db,
                uuid.UUID(context["customer_id"]),
                uuid.UUID(context["order_id"]),
                "reconciliation-commit-failure",
                provider,
            )
    _mark_attempt_stale(context)

    with Session(get_engine()) as db:
        original_commit = db.commit
        original_rollback = db.rollback
        commit_calls = 0
        rollback_calls = 0

        def fail_final_commit():
            nonlocal commit_calls
            commit_calls += 1
            if commit_calls == 2:
                raise OperationalError(
                    "COMMIT", {}, RuntimeError("reconciliation commit failure")
                )
            original_commit()

        def track_rollback():
            nonlocal rollback_calls
            rollback_calls += 1
            original_rollback()

        monkeypatch.setattr(db, "commit", fail_final_commit)
        monkeypatch.setattr(db, "rollback", track_rollback)
        with pytest.raises(OperationalError, match="reconciliation commit failure"):
            reconcile_payment(
                db,
                uuid.UUID(context["customer_id"]),
                uuid.UUID(context["order_id"]),
                provider,
            )
        assert rollback_calls == 1
        monkeypatch.setattr(db, "commit", original_commit)
        monkeypatch.setattr(db, "rollback", original_rollback)

    with Session(get_engine()) as db:
        db.execute(
            update(PaymentAttempt)
            .where(PaymentAttempt.order_id == uuid.UUID(context["order_id"]))
            .values(
                reconciliation_lease_until=datetime.now(timezone.utc)
                - timedelta(seconds=1),
                updated_at=datetime.now(timezone.utc) - timedelta(minutes=5),
            )
        )
        db.commit()

    with Session(get_engine()) as db:
        result = reconcile_payment(
            db,
            uuid.UUID(context["customer_id"]),
            uuid.UUID(context["order_id"]),
            provider,
        )
    assert result["outcome"] == "recovered"
    assert len(provider.created_orders) == 1


@pytest.mark.parametrize(
    ("search_results", "expected_outcome"),
    [
        ([], "not_found"),
        ("duplicate", "ambiguous"),
        ("receipt_mismatch", "mismatch"),
        ("notes_mismatch", "mismatch"),
        ("amount_mismatch", "mismatch"),
        ("currency_mismatch", "mismatch"),
    ],
)
def test_reconciliation_requires_one_fully_matching_provider_order(
    payment_context, search_results, expected_outcome
):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    assert _start_payment(client, context).status_code == 503
    local_attempt = _start_payment(client, context).json()
    provider.create_error = None
    provider_order = provider.created_orders[0]
    if search_results == "duplicate":
        duplicate = dict(provider_order)
        duplicate["id"] = "order_test_duplicate"
        provider.search_results = [provider_order, duplicate]
    elif search_results == "receipt_mismatch":
        mismatch = dict(provider_order)
        mismatch["receipt"] = "another-receipt"
        provider.search_results = [mismatch]
    elif search_results == "notes_mismatch":
        mismatch = dict(provider_order)
        mismatch["notes"] = {"shoppilot_order_id": "another-order"}
        provider.search_results = [mismatch]
    elif search_results == "amount_mismatch":
        mismatch = dict(provider_order)
        mismatch["amount"] = 99999
        provider.search_results = [mismatch]
    elif search_results == "currency_mismatch":
        mismatch = dict(provider_order)
        mismatch["currency"] = "USD"
        provider.search_results = [mismatch]
    else:
        provider.search_results = search_results
    _mark_attempt_stale(context)

    response = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == expected_outcome
    assert response.json()["razorpay_order_id"] is None
    assert response.json()["attempt_status"] == "unresolved"
    assert len(provider.created_orders) == 1
    with Session(get_engine()) as db:
        attempt = db.get(PaymentAttempt, uuid.UUID(local_attempt["id"]))
        assert attempt is not None
        assert attempt.razorpay_order_id is None
        assert db.scalar(
            select(func.count()).select_from(PaymentRecoveryEvent).where(
                PaymentRecoveryEvent.payment_attempt_id == attempt.id
            )
        ) >= 3


def test_legacy_receipt_is_used_and_persisted_during_reconciliation(payment_context):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    assert _start_payment(client, context).status_code == 503
    _start_payment(client, context)
    with Session(get_engine()) as db:
        order = db.get(Order, uuid.UUID(context["order_id"]))
        attempt = db.scalar(
            select(PaymentAttempt).where(
                PaymentAttempt.order_id == uuid.UUID(context["order_id"])
            )
        )
        assert order is not None and attempt is not None
        legacy_receipt = f"{order.order_number}-{attempt.attempt_number}"
        attempt.razorpay_receipt = None
        provider.created_orders[0]["receipt"] = legacy_receipt
        provider.search_results = [provider.created_orders[0]]
        db.commit()
    _mark_attempt_stale(context)

    response = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "recovered"
    assert provider.search_calls[-1] == legacy_receipt
    with Session(get_engine()) as db:
        attempt = db.scalar(
            select(PaymentAttempt).where(
                PaymentAttempt.order_id == uuid.UUID(context["order_id"])
            )
        )
        assert attempt is not None
        assert attempt.razorpay_receipt == legacy_receipt


def test_reconciliation_is_repeatable_and_lease_blocks_concurrent_lookups(
    payment_context,
):
    _, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    with Session(get_engine()) as db:
        with pytest.raises(PaymentError):
            start_payment(
                db,
                uuid.UUID(context["customer_id"]),
                uuid.UUID(context["order_id"]),
                "concurrent-reconcile-key",
                provider,
            )
    _mark_attempt_stale(context)
    provider.search_entered = threading.Event()
    provider.search_release = threading.Event()

    def reconcile_in_session():
        with Session(get_engine()) as db:
            return reconcile_payment(
                db,
                uuid.UUID(context["customer_id"]),
                uuid.UUID(context["order_id"]),
                provider,
            )

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(reconcile_in_session)
        assert provider.search_entered.wait(timeout=5)
        second = reconcile_in_session()
        assert second["outcome"] == "in_progress"
        provider.search_release.set()
        first_result = first.result(timeout=5)
    assert first_result["outcome"] == "recovered"
    assert len(provider.search_calls) == 1
    repeated = reconcile_in_session()
    assert repeated["outcome"] == "recovered"
    assert len(provider.created_orders) == 1


def test_provider_lookup_timeout_keeps_attempt_unresolved_for_later_retry(
    payment_context,
):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    assert _start_payment(client, context).status_code == 503
    _start_payment(client, context)
    _mark_attempt_stale(context)
    provider.lookup_error = RazorpayProviderError(
        "lookup timeout", definite_failure=False
    )

    unavailable = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert unavailable.status_code == 200, unavailable.text
    assert unavailable.json()["outcome"] == "provider_unavailable"
    assert unavailable.json()["attempt_status"] == "unresolved"
    assert unavailable.json()["razorpay_order_id"] is None
    provider.lookup_error = None
    _mark_attempt_stale(context)
    recovered = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["outcome"] == "recovered"
    assert len(provider.created_orders) == 1


def test_early_webhook_is_reconciled_and_paid_provider_order_is_linked(
    payment_context,
):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    assert _start_payment(client, context).status_code == 503
    _start_payment(client, context)
    remote_order = provider.created_orders[0]
    remote_order["status"] = "paid"
    remote_order["amount_paid"] = 12550
    remote_order["amount_due"] = 0
    provider.order_payments[remote_order["id"]] = [
        {
            "id": "pay_recovered_capture",
            "order_id": remote_order["id"],
            "amount": 12550,
            "currency": "INR",
            "status": "captured",
        }
    ]
    webhook = _signed_webhook(
        client,
        _payment_event(
            "payment.captured",
            remote_order["id"],
            payment_id="pay_recovered_capture",
            status="captured",
        ),
        "evt_early_capture_001",
    )
    assert webhook.status_code == 200, webhook.text
    assert webhook.json()["status"] == "unmatched"
    _mark_attempt_stale(context)

    recovered = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["outcome"] == "paid"
    assert recovered.json()["attempt_status"] == "paid"
    assert recovered.json()["razorpay_order_id"] == remote_order["id"]
    assert len(provider.created_orders) == 1
    with Session(get_engine()) as db:
        event = db.scalar(
            select(PaymentWebhookEvent).where(
                PaymentWebhookEvent.event_id == "evt_early_capture_001"
            )
        )
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert event is not None
        assert event.processing_status == "reconciled"
        assert event.payment_attempt_id is not None
        assert order is not None
        assert order.payment_status == "paid"
        assert order.status == "processing"


def test_reconciliation_preserves_all_distinct_captured_payment_ids(payment_context):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    assert _start_payment(client, context).status_code == 503
    attempt = _start_payment(client, context).json()
    remote_order = provider.created_orders[0]
    remote_order["status"] = "paid"
    remote_order["amount_paid"] = 12550
    remote_order["amount_due"] = 0
    provider.order_payments[remote_order["id"]] = [
        {
            "id": "pay_reconciled_capture_001",
            "order_id": remote_order["id"],
            "amount": 12550,
            "currency": "INR",
            "status": "captured",
        },
        {
            "id": "pay_reconciled_capture_002",
            "order_id": remote_order["id"],
            "amount": 12550,
            "currency": "INR",
            "status": "captured",
        },
    ]
    _mark_attempt_stale(context)

    recovered = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["outcome"] == "paid"
    with Session(get_engine()) as db:
        persisted_attempt = db.get(PaymentAttempt, uuid.UUID(attempt["id"]))
        captures = db.scalars(
            select(PaymentCapture)
            .where(
                PaymentCapture.payment_attempt_id == uuid.UUID(attempt["id"])
            )
            .order_by(PaymentCapture.razorpay_payment_id)
        ).all()
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert persisted_attempt is not None
        assert persisted_attempt.razorpay_payment_id == "pay_reconciled_capture_001"
        assert [capture.razorpay_payment_id for capture in captures] == [
            "pay_reconciled_capture_001",
            "pay_reconciled_capture_002",
        ]
        assert order is not None
        assert order.payment_attention_required is True
        assert order.status == "processing"


def test_recovered_capture_does_not_fulfill_a_cancelled_order(payment_context):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "timeout", definite_failure=False
    )
    assert _start_payment(client, context).status_code == 503
    _start_payment(client, context)
    remote_order = provider.created_orders[0]
    remote_order["status"] = "paid"
    remote_order["amount_paid"] = 12550
    remote_order["amount_due"] = 0
    provider.order_payments[remote_order["id"]] = [
        {
            "id": "pay_cancelled_recovery",
            "order_id": remote_order["id"],
            "amount": 12550,
            "currency": "INR",
            "status": "captured",
        }
    ]
    cancelled = client.post(
        f"/orders/{context['order_id']}/cancel",
        headers=context["customer_headers"],
    )
    assert cancelled.status_code == 200
    _mark_attempt_stale(context)

    recovered = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=context["customer_headers"],
    )
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["outcome"] == "paid"
    order = client.get(
        f"/orders/{context['order_id']}", headers=context["customer_headers"]
    ).json()
    assert order["payment_status"] == "paid"
    assert order["status"] == "cancelled"
    assert order["payment_attention_required"] is True


def test_lowercase_currency_is_canonicalized_before_razorpay_create(payment_context):
    client, provider, context = payment_context
    with Session(get_engine()) as db:
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert order is not None
        order.currency = "inr"
        db.commit()

    response = _start_payment(client, context)
    assert response.status_code == 201, response.text
    assert response.json()["currency"] == "INR"
    assert provider.created_orders[0]["currency"] == "INR"


def test_non_inr_order_is_rejected_before_provider_order_creation(payment_context):
    client, provider, context = payment_context
    with Session(get_engine()) as db:
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert order is not None
        order.currency = "USD"
        db.commit()

    response = _start_payment(client, context)

    assert response.status_code == 409
    assert "INR orders only" in response.json()["detail"]
    assert provider.created_orders == []
    with Session(get_engine()) as db:
        assert db.scalar(
            select(func.count()).select_from(PaymentAttempt).where(
                PaymentAttempt.order_id == uuid.UUID(context["order_id"])
            )
        ) == 0
        order = db.get(Order, uuid.UUID(context["order_id"]))
        assert order is not None
        assert order.payment_status == "unpaid"


def test_payment_amount_has_supported_paise_upper_bound(payment_context):
    with pytest.raises(PaymentError) as exc_info:
        _attempt_amount_paise(Decimal("10000000000.00"))
    assert exc_info.value.status_code == 409


def test_webhook_payload_event_id_is_used_when_header_is_absent(payment_context):
    client, _, context = payment_context
    attempt = _start_payment(client, context).json()
    payload = _payment_event(
        "payment.captured",
        attempt["razorpay_order_id"],
        payment_id="pay_test_payload_event_id",
        status="captured",
    )
    payload["id"] = "evt_payload_id_001"
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(_TEST_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()

    response = client.post(
        "/webhooks/razorpay",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": signature,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["event_id"] == "evt_payload_id_001"


def test_concurrent_payment_starts_create_only_one_razorpay_order(payment_context):
    _, provider, context = payment_context

    def start(key: str):
        with get_session_factory()() as db:
            return start_payment(
                db,
                uuid.UUID(context["customer_id"]),
                uuid.UUID(context["order_id"]),
                key,
                provider,
            )[0].id

    with ThreadPoolExecutor(max_workers=4) as executor:
        ids = list(executor.map(start, [f"concurrent-key-{index}" for index in range(4)]))

    assert len(set(ids)) == 1
    assert len(provider.created_orders) == 1


def test_payment_routes_are_customer_scoped_and_payment_status_blocks_fulfillment(
    payment_context,
):
    client, _, context = payment_context
    unauthorized = client.post(
        f"/orders/{context['order_id']}/payments",
        headers={"Idempotency-Key": "unauthenticated-01"},
    )
    assert unauthorized.status_code == 401

    other_customer = client.post(
        "/customer-auth/register",
        json={
            "name": "Other customer",
            "email": f"other-{uuid.uuid4().hex[:12]}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert other_customer.status_code == 201
    other_headers = {
        "Authorization": f"Bearer {other_customer.json()['access_token']}"
    }
    inaccessible = client.post(
        f"/orders/{context['order_id']}/payments",
        headers={**other_headers, "Idempotency-Key": "other-customer-01"},
    )
    assert inaccessible.status_code == 404
    inaccessible_reconciliation = client.post(
        f"/orders/{context['order_id']}/payments/reconcile",
        headers=other_headers,
    )
    assert inaccessible_reconciliation.status_code == 404

    merchant_token = client.post(
        "/auth/register",
        json={
            "name": "Payment state seller",
            "email": f"state-seller-{uuid.uuid4().hex[:12]}@example.invalid",
            "password": _PASSWORD,
        },
    )
    assert merchant_token.status_code == 201
    fulfillment = client.patch(
        f"/merchant/orders/{context['order_id']}/status",
        json={"status": "processing"},
        headers={"Authorization": f"Bearer {merchant_token.json()['access_token']}"},
    )
    assert fulfillment.status_code == 404

    with Session(get_engine()) as db:
        other_id = uuid.UUID(other_customer.json()["customer_id"])
        other_merchant_id = uuid.UUID(merchant_token.json()["merchant_id"])
        db.execute(delete(CustomerSession).where(CustomerSession.customer_id == other_id))
        db.execute(delete(Customer).where(Customer.id == other_id))
        db.execute(delete(Merchant).where(Merchant.id == other_merchant_id))
        db.commit()


def test_access_denied_from_razorpay_marks_attempt_failed_and_keeps_order_pending(
    payment_context,
):
    client, provider, context = payment_context
    provider.create_error = RazorpayProviderError(
        "Razorpay rejected the payment request.",
        definite_failure=True,
        code="BAD_REQUEST_ERROR",
    )

    response = _start_payment(client, context, "access-denied-key-01")
    assert response.status_code == 502

    order = client.get(
        f"/orders/{context['order_id']}",
        headers=context["customer_headers"],
    ).json()
    assert order["status"] == "pending"
    assert order["payment_status"] == "failed"

    with Session(get_engine()) as db:
        attempt = db.scalar(
            select(PaymentAttempt).where(
                PaymentAttempt.order_id == uuid.UUID(context["order_id"])
            )
        )
        assert attempt is not None
        assert attempt.status == "failed"
        assert attempt.failure_code == "BAD_REQUEST_ERROR"
        assert attempt.razorpay_order_id is None


@pytest.mark.parametrize(
    "invalid_total",
    [Decimal("0.00"), Decimal("-10.00"), Decimal("10.005")],
)
def test_invalid_order_amounts_are_rejected_before_provider_call(invalid_total):
    with pytest.raises(PaymentError) as exc_info:
        _attempt_amount_paise(invalid_total)
    assert exc_info.value.status_code == 409


def test_demo_payment_succeeds_is_idempotent_and_prevents_duplicates(
    payment_context,
):
    client, provider, context = payment_context

    first = client.post(
        f"/orders/{context['order_id']}/demo-payment",
        headers={
            **context["customer_headers"],
            "Idempotency-Key": "demo-pay-key-001",
        },
        json={"payment_method": "upi"},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["is_demo"] is True
    assert body["payment_status"] == "paid"
    assert body["order_status"] == "processing"
    assert body["attempt_status"] == "paid"
    assert body["payment_method"] == "upi"
    assert body["transaction_reference"].startswith("DEMO-")
    assert body["amount_paise"] == 12550
    assert provider.created_orders == []

    # Same idempotency key returns the same simulated payment without creating a duplicate row
    replay = client.post(
        f"/orders/{context['order_id']}/demo-payment",
        headers={
            **context["customer_headers"],
            "Idempotency-Key": "demo-pay-key-001",
        },
        json={"payment_method": "upi"},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["attempt_id"] == body["attempt_id"]
    assert replay.json()["transaction_reference"] == body["transaction_reference"]

    # Different idempotency key on already-paid order is rejected with 409
    duplicate = client.post(
        f"/orders/{context['order_id']}/demo-payment",
        headers={
            **context["customer_headers"],
            "Idempotency-Key": "demo-pay-key-002",
        },
        json={"payment_method": "card"},
    )
    assert duplicate.status_code == 409

    order = client.get(
        f"/orders/{context['order_id']}",
        headers=context["customer_headers"],
    ).json()
    assert order["status"] == "processing"
    assert order["payment_status"] == "paid"
    assert order["paid_at"] is not None

    with Session(get_engine()) as db:
        attempts = db.scalars(
            select(PaymentAttempt).where(
                PaymentAttempt.order_id == uuid.UUID(context["order_id"])
            )
        ).all()
        assert len(attempts) == 1
        assert attempts[0].status == "paid"
        assert attempts[0].razorpay_order_id is None
        assert attempts[0].razorpay_payment_id is None


def test_demo_payment_rejects_cancelled_and_missing_orders(payment_context):
    client, _, context = payment_context
    cancelled = client.post(
        f"/orders/{context['order_id']}/cancel",
        headers=context["customer_headers"],
    )
    assert cancelled.status_code == 200

    rejected = client.post(
        f"/orders/{context['order_id']}/demo-payment",
        headers={
            **context["customer_headers"],
            "Idempotency-Key": "demo-pay-cancelled-01",
        },
        json={"payment_method": "net_banking"},
    )
    assert rejected.status_code == 409

    missing = client.post(
        f"/orders/{uuid.uuid4()}/demo-payment",
        headers={
            **context["customer_headers"],
            "Idempotency-Key": "demo-pay-missing-01",
        },
        json={"payment_method": "card"},
    )
    assert missing.status_code == 404
