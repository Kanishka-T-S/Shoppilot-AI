import hashlib
import hmac
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Order,
    PaymentAttempt,
    PaymentCapture,
    PaymentRecoveryEvent,
    PaymentWebhookEvent,
)
from app.services.razorpay import (
    RazorpayClient,
    RazorpayConfigurationError,
    RazorpayProviderError,
)

_RECONCILIATION_MINIMUM_AGE = timedelta(seconds=30)
_RECONCILIATION_LEASE_DURATION = timedelta(seconds=90)
_RAZORPAY_PAYMENT_ID_PATTERN = re.compile(r"pay_[A-Za-z0-9_-]{1,60}\Z")


class PaymentError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def verify_signature(secret: str, message: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


def checkout_signature_message(order_id: str, payment_id: str) -> bytes:
    return f"{order_id}|{payment_id}".encode("utf-8")


def _get_order_for_customer(
    db: Session, order_id: uuid.UUID, customer_id: uuid.UUID, *, lock: bool = False
) -> Order:
    query = select(Order).where(
        Order.id == order_id,
        Order.customer_id == customer_id,
    )
    if lock:
        query = query.with_for_update()
    order = db.scalar(query)
    if order is None:
        raise PaymentError(404, "Order not found.")
    return order


def _get_attempt_for_customer(
    db: Session, attempt_id: uuid.UUID, customer_id: uuid.UUID
) -> PaymentAttempt:
    attempt = db.scalar(
        select(PaymentAttempt)
        .join(Order, Order.id == PaymentAttempt.order_id)
        .where(
            PaymentAttempt.id == attempt_id,
            Order.customer_id == customer_id,
        )
    )
    if attempt is None:
        raise PaymentError(404, "Payment attempt not found.")
    return attempt


def _commit(db: Session, detail: str) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        _rollback_preserving_error(db, exc)
        raise PaymentError(409, detail) from None
    except BaseException as exc:
        _rollback_preserving_error(db, exc)
        raise


def _rollback_preserving_error(db: Session, error: BaseException) -> None:
    try:
        db.rollback()
    except BaseException as rollback_error:
        error.add_note(
            "Database rollback also failed: "
            f"{type(rollback_error).__name__}."
        )


def _valid_razorpay_payment_id(payment_id: Any) -> bool:
    return (
        isinstance(payment_id, str)
        and len(payment_id) <= 64
        and _RAZORPAY_PAYMENT_ID_PATTERN.fullmatch(payment_id) is not None
    )


def _attempt_amount_paise(total: Decimal) -> int:
    paise = total * 100
    if paise != paise.to_integral_value() or paise <= 0:
        raise PaymentError(409, "Order total is not a valid Razorpay amount.")
    amount_paise = int(paise)
    if amount_paise > 999_999_999_999:
        raise PaymentError(409, "Order total exceeds the supported payment amount.")
    return amount_paise


def _record_recovery_event(
    db: Session,
    attempt: PaymentAttempt,
    *,
    event_type: str,
    outcome: str,
    actor_customer_id: uuid.UUID | None = None,
    provider_order_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    key_hash = (
        hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        if idempotency_key
        else None
    )
    db.add(
        PaymentRecoveryEvent(
            payment_attempt_id=attempt.id,
            actor_customer_id=actor_customer_id,
            event_type=event_type,
            outcome=outcome,
            provider_order_id=provider_order_id,
            idempotency_key_sha256=key_hash,
        )
    )


def _expected_receipt(attempt: PaymentAttempt, order: Order) -> str:
    if attempt.razorpay_receipt:
        return attempt.razorpay_receipt
    return f"{order.order_number}-{attempt.attempt_number}"


def _provider_order_mismatch(
    remote_order: dict[str, Any],
    *,
    attempt: PaymentAttempt,
    order: Order,
    receipt: str,
) -> str | None:
    notes = remote_order.get("notes")
    if (
        not isinstance(remote_order.get("id"), str)
        or not remote_order["id"]
        or len(remote_order["id"]) > 64
        or remote_order.get("receipt") != receipt
        or not isinstance(notes, dict)
        or notes.get("shoppilot_order_id") != str(order.id)
        or notes.get("shoppilot_attempt_id") != str(attempt.id)
        or type(remote_order.get("amount")) is not int
        or remote_order.get("amount") != attempt.amount_paise
        or remote_order.get("currency") != attempt.currency
    ):
        return "provider_order_mismatch"
    return None


def start_payment(
    db: Session,
    customer_id: uuid.UUID,
    order_id: uuid.UUID,
    idempotency_key: str,
    provider: RazorpayClient,
) -> tuple[PaymentAttempt, bool]:
    order = _get_order_for_customer(db, order_id, customer_id, lock=True)
    existing_for_key = db.scalar(
        select(PaymentAttempt).where(
            PaymentAttempt.order_id == order.id,
            PaymentAttempt.idempotency_key == idempotency_key,
        )
    )
    if existing_for_key is not None:
        return existing_for_key, False
    if order.payment_status == "paid":
        raise PaymentError(409, "This order is already paid.")
    if order.status == "cancelled":
        raise PaymentError(409, "Payment cannot be started for a cancelled order.")
    if order.status != "pending":
        raise PaymentError(409, "Payment can only be started for a pending order.")
    normalized_currency = order.currency.strip().upper()
    if normalized_currency != "INR":
        raise PaymentError(409, "Razorpay payments currently support INR orders only.")

    latest_attempt = db.scalar(
        select(PaymentAttempt)
        .where(PaymentAttempt.order_id == order.id)
        .order_by(PaymentAttempt.attempt_number.desc())
        .with_for_update()
    )
    if latest_attempt is not None and latest_attempt.status in {
        "creating",
        "pending",
        "unresolved",
        "paid",
    }:
        return latest_attempt, False
    if (
        latest_attempt is not None
        and latest_attempt.status == "failed"
        and latest_attempt.razorpay_order_id is not None
    ):
        latest_attempt.status = "pending"
        latest_attempt.failure_code = None
        latest_attempt.failure_description = None
        order.payment_status = "pending"
        _record_recovery_event(
            db,
            latest_attempt,
            event_type="customer_retry",
            outcome="reused_provider_order",
            actor_customer_id=customer_id,
            provider_order_id=latest_attempt.razorpay_order_id,
            idempotency_key=idempotency_key,
        )
        _commit(db, "Unable to prepare the existing payment order for retry.")
        return latest_attempt, False

    attempt_number = (latest_attempt.attempt_number + 1) if latest_attempt else 1
    attempt_id = uuid.uuid4()
    attempt = PaymentAttempt(
        id=attempt_id,
        order_id=order.id,
        attempt_number=attempt_number,
        idempotency_key=idempotency_key,
        razorpay_receipt=f"SP{attempt_id.hex.upper()}",
        amount_paise=_attempt_amount_paise(order.total),
        currency=normalized_currency,
        status="creating",
    )
    order.payment_status = "pending"
    db.add(attempt)
    _record_recovery_event(
        db, attempt, event_type="provider_order_create", outcome="requested"
    )
    _commit(db, "A payment attempt for this order already exists.")

    try:
        remote_order = provider.create_order(
            amount=attempt.amount_paise,
            currency=attempt.currency,
            receipt=attempt.razorpay_receipt,
            notes={
                "shoppilot_order_id": str(order.id),
                "shoppilot_attempt_id": str(attempt.id),
            },
        )
        remote_id = remote_order.get("id")
        if (
            not isinstance(remote_id, str)
            or not remote_id
            or _provider_order_mismatch(
                remote_order,
                attempt=attempt,
                order=order,
                receipt=attempt.razorpay_receipt,
            )
        ):
            raise RazorpayProviderError(
                "Razorpay returned mismatched order details; payment requires reconciliation.",
                definite_failure=False,
            )
    except RazorpayConfigurationError as exc:
        attempt.status = "failed"
        attempt.failure_code = "configuration_error"
        attempt.failure_description = str(exc)[:500]
        order.payment_status = "failed"
        _record_recovery_event(
            db, attempt, event_type="provider_order_create", outcome="rejected"
        )
        _commit(db, "Unable to save the failed payment attempt.")
        raise PaymentError(503, str(exc)) from exc
    except RazorpayProviderError as exc:
        attempt.status = "failed" if exc.definite_failure else "unresolved"
        attempt.failure_code = exc.code or ("provider_rejected" if exc.definite_failure else "provider_unavailable")
        attempt.failure_description = str(exc)[:500]
        order.payment_status = "failed" if exc.definite_failure else "pending"
        _record_recovery_event(
            db,
            attempt,
            event_type="provider_order_create",
            outcome="rejected" if exc.definite_failure else "unresolved",
        )
        _commit(db, "Unable to save the payment provider result.")
        raise PaymentError(502 if exc.definite_failure else 503, str(exc)) from exc

    attempt.razorpay_order_id = remote_id
    attempt.status = "pending"
    _record_recovery_event(
        db,
        attempt,
        event_type="provider_order_create",
        outcome="linked",
        provider_order_id=remote_id,
    )
    _commit(db, "Unable to save the Razorpay order reference.")
    return attempt, True


def _reconciliation_result(
    attempt: PaymentAttempt, outcome: str, *, provider_order_id: str | None = None
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "attempt_id": attempt.id,
        "order_id": attempt.order_id,
        "attempt_status": attempt.status,
        "razorpay_order_id": provider_order_id or attempt.razorpay_order_id,
    }


def reconcile_payment(
    db: Session,
    customer_id: uuid.UUID,
    order_id: uuid.UUID,
    provider: RazorpayClient,
) -> dict[str, Any]:
    order = _get_order_for_customer(db, order_id, customer_id, lock=True)
    attempt = db.scalar(
        select(PaymentAttempt)
        .where(PaymentAttempt.order_id == order.id)
        .order_by(PaymentAttempt.attempt_number.desc())
        .with_for_update()
    )
    if attempt is None:
        raise PaymentError(404, "Payment attempt not found.")

    now = datetime.now(timezone.utc)
    has_unmatched_webhook = bool(
        attempt.razorpay_order_id
        and db.scalar(
            select(PaymentWebhookEvent.id)
            .where(
                PaymentWebhookEvent.razorpay_order_id == attempt.razorpay_order_id,
                PaymentWebhookEvent.processing_status == "unmatched",
            )
            .limit(1)
        )
    )
    if (
        attempt.razorpay_order_id
        and attempt.status not in {"creating", "unresolved", "pending", "failed"}
        and not has_unmatched_webhook
    ):
        return _reconciliation_result(attempt, "already_linked")
    if (
        not attempt.razorpay_order_id
        and attempt.status not in {"creating", "unresolved"}
    ):
        return _reconciliation_result(attempt, "not_reconcilable")
    if (
        not attempt.razorpay_order_id
        and attempt.updated_at > now - _RECONCILIATION_MINIMUM_AGE
    ):
        return _reconciliation_result(attempt, "in_progress")
    if (
        attempt.reconciliation_lease_until is not None
        and attempt.reconciliation_lease_until > now
    ):
        _record_recovery_event(
            db,
            attempt,
            event_type="reconciliation",
            outcome="lease_busy",
            actor_customer_id=customer_id,
            provider_order_id=attempt.razorpay_order_id,
        )
        _commit(db, "Unable to record the reconciliation request.")
        return _reconciliation_result(attempt, "in_progress")

    receipt = _expected_receipt(attempt, order)
    if not receipt or len(receipt) > 40:
        attempt.status = "unresolved"
        _record_recovery_event(
            db,
            attempt,
            event_type="reconciliation",
            outcome="invalid_legacy_receipt",
            actor_customer_id=customer_id,
        )
        _commit(db, "Unable to record the reconciliation outcome.")
        return _reconciliation_result(attempt, "mismatch")

    lease_token = uuid.uuid4()
    attempt.razorpay_receipt = receipt
    attempt.reconciliation_lease_token = lease_token
    attempt.reconciliation_lease_until = now + _RECONCILIATION_LEASE_DURATION
    attempt.reconciliation_count += 1
    _record_recovery_event(
        db,
        attempt,
        event_type="reconciliation",
        outcome="started",
        actor_customer_id=customer_id,
        provider_order_id=attempt.razorpay_order_id,
    )
    _commit(db, "Unable to claim payment reconciliation.")

    attempt_id = attempt.id
    local_order_id = order.id
    expected_amount = attempt.amount_paise
    expected_currency = attempt.currency
    existing_provider_order_id = attempt.razorpay_order_id

    result = "provider_unavailable"
    remote_order: dict[str, Any] | None = None
    payments: list[dict[str, Any]] = []
    provider_order_id: str | None = existing_provider_order_id
    mismatch = False
    try:
        if provider_order_id is None:
            search_result = provider.list_orders_by_receipt(receipt)
            items = search_result.get("items")
            if not isinstance(items, list):
                mismatch = True
                result = "mismatch"
            elif any(
                not isinstance(item, dict) or item.get("receipt") != receipt
                for item in items
            ):
                mismatch = True
                result = "mismatch"
            else:
                if not items:
                    result = "not_found"
                elif len(items) > 1:
                    result = "ambiguous"
                else:
                    provider_order_id = items[0].get("id")
                    if (
                        not isinstance(provider_order_id, str)
                        or not provider_order_id
                        or _provider_order_mismatch(
                            items[0],
                            attempt=attempt,
                            order=order,
                            receipt=receipt,
                        )
                    ):
                        mismatch = True
                        result = "mismatch"
        if result not in {"not_found", "ambiguous", "mismatch"}:
            if not isinstance(provider_order_id, str) or not provider_order_id:
                mismatch = True
                result = "mismatch"
            else:
                remote_order = provider.fetch_order(provider_order_id)
                if _provider_order_mismatch(
                    remote_order,
                    attempt=attempt,
                    order=order,
                    receipt=receipt,
                ):
                    mismatch = True
                    result = "mismatch"
                else:
                    payment_result = provider.fetch_order_payments(provider_order_id)
                    payment_items = payment_result.get("items")
                    if not isinstance(payment_items, list):
                        mismatch = True
                        result = "mismatch"
                    else:
                        payments = [
                            item for item in payment_items if isinstance(item, dict)
                        ]
                        if len(payments) != len(payment_items):
                            mismatch = True
                            result = "mismatch"
                        elif any(
                            payment.get("order_id") != provider_order_id
                            or type(payment.get("amount")) is not int
                            or payment.get("amount") != expected_amount
                            or payment.get("currency") != expected_currency
                            or not _valid_razorpay_payment_id(payment.get("id"))
                            or payment.get("status")
                            not in {"created", "authorized", "failed", "captured"}
                            for payment in payments
                        ):
                            mismatch = True
                            result = "mismatch"
                        else:
                            captured = [
                                payment
                                for payment in payments
                                if payment.get("status") == "captured"
                            ]
                            provider_paid = (
                                remote_order.get("status") == "paid"
                                or remote_order.get("amount_paid") == expected_amount
                            )
                            paid_amount = remote_order.get("amount_paid")
                            amount_due = remote_order.get("amount_due")
                            if (
                                (
                                    paid_amount is not None
                                    and (
                                        type(paid_amount) is not int
                                        or paid_amount not in (0, expected_amount)
                                    )
                                )
                                or (
                                    amount_due is not None
                                    and (
                                        type(amount_due) is not int
                                        or amount_due not in (0, expected_amount)
                                    )
                                )
                                or (
                                    captured
                                    and amount_due not in (None, 0)
                                )
                                or (
                                    captured
                                    and paid_amount not in (None, expected_amount)
                                )
                                or (provider_paid and not captured)
                            ):
                                mismatch = True
                                result = "mismatch"
                            elif captured:
                                result = "paid"
                            elif payments and all(
                                payment.get("status") == "failed"
                                for payment in payments
                            ):
                                result = "failed"
                            else:
                                result = "recovered"
    except RazorpayProviderError:
        result = "provider_unavailable"

    order = db.scalar(
        select(Order).where(Order.id == local_order_id).with_for_update()
    )
    attempt = db.scalar(
        select(PaymentAttempt)
        .where(PaymentAttempt.id == attempt_id)
        .with_for_update()
    )
    if order is None or attempt is None:
        raise PaymentError(404, "Payment attempt not found during reconciliation.")
    if attempt.reconciliation_lease_token != lease_token:
        _record_recovery_event(
            db,
            attempt,
            event_type="reconciliation",
            outcome="lease_lost",
            actor_customer_id=customer_id,
            provider_order_id=provider_order_id,
        )
        _commit(db, "Unable to record the reconciliation result.")
        return _reconciliation_result(attempt, "in_progress")

    attempt.reconciliation_lease_token = None
    attempt.reconciliation_lease_until = None
    attempt.last_reconciled_at = datetime.now(timezone.utc)
    if result in {"recovered", "failed", "paid"} and provider_order_id:
        attempt.razorpay_order_id = provider_order_id
        if result == "paid":
            captured = {
                payment["id"]: payment
                for payment in payments
                if payment.get("status") == "captured"
            }
            for captured_payment in captured.values():
                outcome = _mark_captured(
                    db,
                    attempt,
                    order,
                    payment_id=captured_payment["id"],
                    source="reconciliation",
                )
                if outcome == "payment_id_conflict_attention":
                    attempt.status = "unresolved"
                    result = "mismatch"
                    break
            if len(captured) > 1:
                order.payment_attention_required = True
                if result != "mismatch":
                    outcome = "multiple_captures_attention"
        elif result == "failed":
            failed_payment = payments[-1]
            outcome = _mark_failed(db, attempt, order, failed_payment)
        else:
            attempt.status = "pending"
            order.payment_status = "pending"
            outcome = "recovered_pending"

        unmatched_events = db.scalars(
            select(PaymentWebhookEvent).where(
                PaymentWebhookEvent.razorpay_order_id == provider_order_id,
                PaymentWebhookEvent.processing_status == "unmatched",
            )
        ).all()
        for event in unmatched_events:
            event.payment_attempt_id = attempt.id
            event.processing_status = "reconciled"
            event.processing_error = None
            event.processed_at = datetime.now(timezone.utc)
        if unmatched_events:
            _record_recovery_event(
                db,
                attempt,
                event_type="webhook_reconciliation",
                outcome="linked",
                actor_customer_id=customer_id,
                provider_order_id=provider_order_id,
            )
    else:
        attempt.status = "unresolved"
        if mismatch or result in {"ambiguous", "mismatch"}:
            order.payment_attention_required = True
        outcome = result

    _record_recovery_event(
        db,
        attempt,
        event_type="reconciliation",
        outcome=outcome,
        actor_customer_id=customer_id,
        provider_order_id=provider_order_id,
    )
    _commit(db, "Unable to persist the payment reconciliation result.")
    return _reconciliation_result(attempt, result, provider_order_id=provider_order_id)


def _mark_failed(
    db: Session,
    attempt: PaymentAttempt,
    order: Order,
    payment: dict[str, Any],
) -> str:
    if order.payment_status == "paid" or attempt.status == "paid":
        return "ignored_paid_order"
    attempt.status = "failed"
    attempt.razorpay_payment_id = payment.get("id") or attempt.razorpay_payment_id
    attempt.failure_code = str(payment.get("error_code") or "payment_failed")[:100]
    attempt.failure_description = str(
        payment.get("error_description") or payment.get("error_reason") or "Payment failed."
    )[:500]
    another_active_attempt = db.scalar(
        select(PaymentAttempt.id)
        .where(
            PaymentAttempt.order_id == order.id,
            PaymentAttempt.id != attempt.id,
            PaymentAttempt.status.in_(("creating", "pending", "unresolved")),
        )
        .limit(1)
    )
    order.payment_status = "pending" if another_active_attempt else "failed"
    return "processed_failed"


def _record_captured_payment(
    db: Session,
    attempt: PaymentAttempt,
    *,
    payment_id: str | None,
    source: str,
) -> tuple[bool, bool, bool]:
    if payment_id is None:
        return False, False, False
    if not _valid_razorpay_payment_id(payment_id):
        return False, False, False

    existing = db.scalar(
        select(PaymentCapture).where(
            PaymentCapture.razorpay_payment_id == payment_id
        )
    )
    if existing is not None:
        return False, existing.payment_attempt_id != attempt.id, True

    previous_capture = db.scalar(
        select(PaymentCapture.id)
        .where(PaymentCapture.payment_attempt_id == attempt.id)
        .limit(1)
    )
    db.add(
        PaymentCapture(
            payment_attempt_id=attempt.id,
            razorpay_payment_id=payment_id,
            amount_paise=attempt.amount_paise,
            currency=attempt.currency,
            source=source,
        )
    )
    try:
        db.flush()
    except IntegrityError as exc:
        _rollback_preserving_error(db, exc)
        raise PaymentError(409, "Razorpay payment is already recorded.") from None
    return True, False, previous_capture is not None


def _mark_captured(
    db: Session,
    attempt: PaymentAttempt,
    order: Order,
    *,
    payment_id: str | None,
    source: str,
) -> str:
    is_new_capture, payment_id_conflict, has_previous_capture = (
        _record_captured_payment(
            db, attempt, payment_id=payment_id, source=source
        )
    )
    if payment_id_conflict:
        order.payment_attention_required = True
        return "payment_id_conflict_attention"
    multiple_captures = is_new_capture and has_previous_capture
    if multiple_captures:
        order.payment_attention_required = True
    if payment_id and is_new_capture and not has_previous_capture:
        attempt.razorpay_payment_id = payment_id

    if order.payment_status == "paid":
        if attempt.status != "paid" or multiple_captures:
            order.payment_attention_required = True
            attempt.status = "paid"
            return (
                "multiple_captures_attention"
                if multiple_captures
                else "duplicate_capture_attention"
            )
        attempt.status = "paid"
        return "processed_paid"

    attempt.status = "paid"
    order.payment_status = "paid"
    order.paid_at = datetime.now(timezone.utc)
    if order.status == "cancelled":
        order.payment_attention_required = True
    elif order.status == "pending":
        order.status = "processing"
    if multiple_captures:
        return "multiple_captures_attention"
    return "processed_paid"


def verify_checkout_payment(
    db: Session,
    *,
    customer_id: uuid.UUID,
    attempt_id: uuid.UUID,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
    provider: RazorpayClient,
) -> dict[str, Any]:
    attempt = _get_attempt_for_customer(db, attempt_id, customer_id)
    order = _get_order_for_customer(db, attempt.order_id, customer_id)
    if attempt.razorpay_order_id != razorpay_order_id:
        raise PaymentError(400, "Payment does not match this order attempt.")
    if not _valid_razorpay_payment_id(razorpay_payment_id):
        raise PaymentError(400, "Invalid Razorpay payment ID.")
    if not verify_signature(
        provider.key_secret,
        checkout_signature_message(razorpay_order_id, razorpay_payment_id),
        razorpay_signature,
    ):
        raise PaymentError(400, "Invalid Razorpay payment signature.")
    if order.payment_status == "paid" and attempt.status == "paid":
        return {
            "attempt": attempt,
            "payment_status": order.payment_status,
            "attention_required": order.payment_attention_required,
        }

    try:
        payment = provider.fetch_payment(razorpay_payment_id)
    except RazorpayProviderError as exc:
        raise PaymentError(503, str(exc)) from exc
    if (
        payment.get("id") != razorpay_payment_id
        or payment.get("order_id") != razorpay_order_id
        or payment.get("amount") != attempt.amount_paise
        or payment.get("currency") != attempt.currency
    ):
        raise PaymentError(400, "Razorpay payment details do not match the order.")

    order = _get_order_for_customer(db, order.id, customer_id, lock=True)
    attempt = db.scalar(
        select(PaymentAttempt)
        .where(PaymentAttempt.id == attempt_id)
        .with_for_update()
    )
    if attempt is None:
        raise PaymentError(404, "Payment attempt not found.")
    payment_status = payment.get("status")
    if payment_status == "captured":
        outcome = _mark_captured(
            db,
            attempt,
            order,
            payment_id=razorpay_payment_id,
            source="checkout_verification",
        )
    elif payment_status == "failed":
        outcome = _mark_failed(db, attempt, order, payment)
    else:
        attempt.status = "pending"
        order.payment_status = "pending"
        outcome = "pending"
    _commit(db, "Unable to update order payment status.")
    return {
        "attempt": attempt,
        "payment_status": order.payment_status,
        "attention_required": order.payment_attention_required,
        "outcome": outcome,
    }


def get_payment_recovery(
    db: Session, customer_id: uuid.UUID, order_id: uuid.UUID
) -> dict[str, Any]:
    order = _get_order_for_customer(db, order_id, customer_id)
    latest_attempt = db.scalar(
        select(PaymentAttempt)
        .where(PaymentAttempt.order_id == order.id)
        .order_by(PaymentAttempt.attempt_number.desc())
    )
    if order.payment_attention_required:
        action, message, can_retry = (
            "manual_reconciliation",
            "This payment needs manual review, such as a late or duplicate capture. Contact support; do not retry.",
            False,
        )
    elif order.payment_status == "paid":
        action, message, can_retry = (
            "none",
            "Payment is confirmed for this order.",
            False,
        )
    elif order.status == "cancelled":
        action, message, can_retry = (
            "manual_reconciliation" if order.payment_attention_required else "order_cancelled",
            "This order is cancelled. Contact support if payment was captured.",
            False,
        )
    elif latest_attempt is None:
        action, message, can_retry = (
            "start_payment",
            "Start a payment for this existing order.",
            True,
        )
    elif latest_attempt.status == "failed":
        action, message, can_retry = (
            "retry_payment",
            "The last attempt failed. You can securely retry on this same order.",
            True,
        )
    elif latest_attempt.status in {"creating", "unresolved"}:
        action, message, can_retry = (
            "await_reconciliation",
            "Payment status is not yet confirmed. Do not start another attempt; check the payment status to reconcile the existing provider order.",
            False,
        )
    else:
        action, message, can_retry = (
            "continue_payment",
            "Continue the existing Razorpay payment attempt.",
            False,
        )
    return {
        "order_id": order.id,
        "order_status": order.status,
        "payment_status": order.payment_status,
        "action": action,
        "message": message,
        "can_retry": can_retry,
        "payment_attention_required": order.payment_attention_required,
        "latest_attempt_id": latest_attempt.id if latest_attempt else None,
    }


def process_webhook(
    db: Session,
    *,
    event_id: str,
    raw_body: bytes,
    payload: dict[str, Any],
) -> dict[str, Any]:
    existing_event = db.scalar(
        select(PaymentWebhookEvent).where(PaymentWebhookEvent.event_id == event_id)
    )
    if existing_event is not None:
        return {"status": "duplicate", "event_id": event_id}

    event_type = payload.get("event")
    if not isinstance(event_type, str):
        raise PaymentError(400, "Webhook event type is missing.")
    event_payload = payload.get("payload")
    event_payload = event_payload if isinstance(event_payload, dict) else {}
    payment_wrapper = event_payload.get("payment")
    payment = payment_wrapper.get("entity") if isinstance(payment_wrapper, dict) else None
    order_wrapper = event_payload.get("order")
    remote_order = order_wrapper.get("entity") if isinstance(order_wrapper, dict) else None
    payment = payment if isinstance(payment, dict) else {}
    remote_order = remote_order if isinstance(remote_order, dict) else {}

    remote_order_id = payment.get("order_id") or remote_order.get("id")
    payment_id = payment.get("id")
    event = PaymentWebhookEvent(
        event_id=event_id,
        event_type=event_type[:100],
        razorpay_order_id=str(remote_order_id)[:64] if remote_order_id else None,
        razorpay_payment_id=str(payment_id)[:64] if payment_id else None,
        payload_sha256=hashlib.sha256(raw_body).hexdigest(),
        processing_status="ignored",
    )
    db.add(event)

    attempt = None
    order = None
    outcome = "ignored"
    error = None
    unmatched = False
    if event_type == "payment.captured" and not _valid_razorpay_payment_id(
        payment_id
    ):
        error = "Captured webhook has an invalid payment ID."
    elif event_type in {"payment.captured", "payment.failed", "order.paid"}:
        attempt_reference = None
        if remote_order_id:
            attempt_reference = db.scalar(
                select(PaymentAttempt).where(
                    PaymentAttempt.razorpay_order_id == str(remote_order_id)
                )
            )
        if attempt_reference is None:
            error = "Awaiting authenticated provider-order reconciliation."
            unmatched = bool(remote_order_id)
        else:
            order = db.scalar(
                select(Order)
                .where(Order.id == attempt_reference.order_id)
                .with_for_update()
            )
            attempt = db.scalar(
                select(PaymentAttempt)
                .where(PaymentAttempt.id == attempt_reference.id)
                .with_for_update()
            )
            if attempt is None:
                error = "The local payment attempt no longer exists."
            else:
                event.payment_attempt_id = attempt.id
            if order is None:
                error = "The local order for this payment attempt no longer exists."
            elif attempt is None:
                error = "The local payment attempt no longer exists."
            elif event_type in {"payment.captured", "payment.failed"}:
                if (
                    payment.get("order_id") != attempt.razorpay_order_id
                    or payment.get("amount") != attempt.amount_paise
                    or payment.get("currency") != attempt.currency
                ):
                    error = "Webhook payment does not match the recorded attempt."
                elif event_type == "payment.captured":
                    if payment.get("status") != "captured":
                        error = "Captured event has a non-captured payment status."
                    elif (
                        type(payment.get("amount")) is not int
                        or payment.get("id") != payment_id
                    ):
                        error = "Captured webhook payment details are invalid."
                    else:
                        outcome = _mark_captured(
                            db,
                            attempt,
                            order,
                            payment_id=payment_id,
                            source="webhook",
                        )
                        if outcome == "payment_id_conflict_attention":
                            error = "Captured payment ID is already recorded for another attempt."
                else:
                    outcome = _mark_failed(db, attempt, order, payment)
            else:
                if payment:
                    is_paid = (
                        _valid_razorpay_payment_id(payment.get("id"))
                        and type(payment.get("amount")) is int
                        and payment.get("order_id") == attempt.razorpay_order_id
                        and payment.get("amount") == attempt.amount_paise
                        and payment.get("currency") == attempt.currency
                        and payment.get("status") == "captured"
                    )
                    paid_payment_id = payment.get("id")
                else:
                    paid_amount = remote_order.get("amount_paid")
                    amount_due = remote_order.get("amount_due")
                    is_paid = (
                        remote_order.get("id") == attempt.razorpay_order_id
                        and paid_amount == attempt.amount_paise
                        and remote_order.get("currency") == attempt.currency
                        and (amount_due is None or amount_due == 0)
                    )
                    paid_payment_id = None
                if not is_paid:
                    error = "Paid order event does not match the recorded attempt."
                else:
                    outcome = _mark_captured(
                        db,
                        attempt,
                        order,
                        payment_id=paid_payment_id,
                        source="order_paid_webhook",
                    )
                    if outcome == "payment_id_conflict_attention":
                        error = "Paid payment ID is already recorded for another attempt."

    event.processing_status = (
        "unmatched" if unmatched else outcome if error is None else "ignored"
    )
    event.processing_error = error[:500] if error else None
    event.processed_at = datetime.now(timezone.utc)
    try:
        db.commit()
    except IntegrityError as exc:
        _rollback_preserving_error(db, exc)
        try:
            existing_event = db.scalar(
                select(PaymentWebhookEvent).where(
                    PaymentWebhookEvent.event_id == event_id
                )
            )
        except BaseException as exc:
            _rollback_preserving_error(db, exc)
            raise
        if existing_event is not None:
            return {"status": "duplicate", "event_id": event_id}
        raise PaymentError(409, "Unable to record the webhook event.") from None
    except BaseException as exc:
        _rollback_preserving_error(db, exc)
        raise
    status = (
        "unmatched"
        if unmatched
        else "processed"
        if error is None
        else "ignored"
    )
    return {"status": status, "event_id": event_id}


def webhook_secret() -> str:
    return os.getenv("RAZORPAY_WEBHOOK_SECRET", "")


def webhook_payload(raw_body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PaymentError(400, "Webhook body is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise PaymentError(400, "Webhook body must be a JSON object.")
    return payload


def _demo_transaction_reference(attempt_id: uuid.UUID) -> str:
    return f"DEMO-{attempt_id.hex[:12].upper()}"


def process_demo_payment(
    db: Session,
    *,
    customer_id: uuid.UUID,
    order_id: uuid.UUID,
    payment_method: str,
    idempotency_key: str,
) -> dict[str, Any]:
    order = _get_order_for_customer(db, order_id, customer_id, lock=True)
    existing_for_key = db.scalar(
        select(PaymentAttempt).where(
            PaymentAttempt.order_id == order.id,
            PaymentAttempt.idempotency_key == idempotency_key,
        )
    )
    if existing_for_key is not None:
        if existing_for_key.status != "paid" or order.payment_status != "paid":
            raise PaymentError(
                409,
                "Idempotency key is already associated with a non-demo payment attempt.",
            )
        return {
            "attempt": existing_for_key,
            "order": order,
            "payment_method": payment_method,
            "transaction_reference": _demo_transaction_reference(
                existing_for_key.id
            ),
        }

    if order.payment_attention_required:
        raise PaymentError(
            409,
            "This order requires manual payment review and cannot use demo checkout.",
        )
    if order.payment_status == "paid":
        raise PaymentError(409, "This order is already paid.")
    if order.status == "cancelled":
        raise PaymentError(409, "Payment cannot be recorded for a cancelled order.")
    if order.status != "pending":
        raise PaymentError(409, "Payment can only be recorded for a pending order.")

    normalized_currency = order.currency.strip().upper()
    if normalized_currency != "INR":
        raise PaymentError(409, "Demo payments currently support INR orders only.")

    latest_attempt = db.scalar(
        select(PaymentAttempt)
        .where(PaymentAttempt.order_id == order.id)
        .order_by(PaymentAttempt.attempt_number.desc())
        .with_for_update()
    )
    attempt_number = (latest_attempt.attempt_number + 1) if latest_attempt else 1
    attempt_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    attempt = PaymentAttempt(
        id=attempt_id,
        order_id=order.id,
        attempt_number=attempt_number,
        idempotency_key=idempotency_key,
        razorpay_order_id=None,
        razorpay_payment_id=None,
        razorpay_receipt=None,
        amount_paise=_attempt_amount_paise(order.total),
        currency=normalized_currency,
        status="paid",
    )
    order.payment_status = "paid"
    order.paid_at = now
    order.status = "processing"
    db.add(attempt)
    _record_recovery_event(
        db,
        attempt,
        event_type="demo_payment",
        outcome=f"demo_paid_{payment_method}",
        actor_customer_id=customer_id,
        idempotency_key=idempotency_key,
    )
    _commit(db, "Unable to record the demo payment.")
    db.refresh(attempt)
    db.refresh(order)
    return {
        "attempt": attempt,
        "order": order,
        "payment_method": payment_method,
        "transaction_reference": _demo_transaction_reference(attempt.id),
    }
