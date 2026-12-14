from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import (
    DemoPaymentRequest,
    DemoPaymentResponse,
    PaymentAttemptResponse,
    PaymentReconciliationResponse,
    PaymentRecoveryResponse,
    PaymentVerifyRequest,
    PaymentVerifyResponse,
    WebhookResponse,
)
from app.security import AuthenticatedCustomer, get_current_customer
from app.services import payments
from app.services.razorpay import (
    RazorpayClient,
    RazorpayConfigurationError,
    get_razorpay_client,
)

router = APIRouter(tags=["payments"])


def _get_client() -> RazorpayClient:
    try:
        return get_razorpay_client()
    except RazorpayConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _translate_error(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except payments.PaymentError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _attempt_response(
    attempt, provider: RazorpayClient
) -> PaymentAttemptResponse:
    return PaymentAttemptResponse(
        id=attempt.id,
        order_id=attempt.order_id,
        attempt_number=attempt.attempt_number,
        razorpay_order_id=(
            attempt.razorpay_order_id
            if attempt.status in {"pending", "failed", "paid"}
            else None
        ),
        amount_paise=attempt.amount_paise,
        currency=attempt.currency,
        status=attempt.status,
        key_id=provider.key_id,
    )


@router.post(
    "/orders/{order_id}/payments",
    response_model=PaymentAttemptResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_order_payment(
    order_id: UUID,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
    provider: Annotated[RazorpayClient, Depends(_get_client)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=128)
    ],
) -> PaymentAttemptResponse:
    normalized_key = idempotency_key.strip()
    if not normalized_key:
        raise HTTPException(
            status_code=422, detail="Idempotency-Key must not be blank."
        )
    attempt, _created = _translate_error(
        payments.start_payment,
        db,
        current.customer.id,
        order_id,
        normalized_key,
        provider,
    )
    return _attempt_response(attempt, provider)


@router.post(
    "/orders/{order_id}/demo-payment",
    response_model=DemoPaymentResponse,
)
def record_demo_payment(
    order_id: UUID,
    payload: DemoPaymentRequest,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=128)
    ],
) -> DemoPaymentResponse:
    normalized_key = idempotency_key.strip()
    if not normalized_key:
        raise HTTPException(
            status_code=422, detail="Idempotency-Key must not be blank."
        )
    result = _translate_error(
        payments.process_demo_payment,
        db,
        customer_id=current.customer.id,
        order_id=order_id,
        payment_method=payload.payment_method,
        idempotency_key=normalized_key,
    )
    attempt = result["attempt"]
    order = result["order"]
    return DemoPaymentResponse(
        attempt_id=attempt.id,
        order_id=order.id,
        order_number=order.order_number,
        amount_paise=attempt.amount_paise,
        currency=attempt.currency,
        payment_method=result["payment_method"],
        transaction_reference=result["transaction_reference"],
        paid_at=order.paid_at,
    )


@router.post("/payments/verify", response_model=PaymentVerifyResponse)
def verify_payment(
    payload: PaymentVerifyRequest,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
    provider: Annotated[RazorpayClient, Depends(_get_client)],
) -> PaymentVerifyResponse:
    result = _translate_error(
        payments.verify_checkout_payment,
        db,
        customer_id=current.customer.id,
        attempt_id=payload.attempt_id,
        razorpay_order_id=payload.razorpay_order_id,
        razorpay_payment_id=payload.razorpay_payment_id,
        razorpay_signature=payload.razorpay_signature,
        provider=provider,
    )
    attempt = result["attempt"]
    return PaymentVerifyResponse(
        attempt_id=attempt.id,
        order_id=attempt.order_id,
        payment_status=result["payment_status"],
        attempt_status=attempt.status,
        attention_required=result["attention_required"],
    )


@router.get(
    "/orders/{order_id}/payment-recovery",
    response_model=PaymentRecoveryResponse,
)
def payment_recovery(
    order_id: UUID,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> PaymentRecoveryResponse:
    result = _translate_error(
        payments.get_payment_recovery, db, current.customer.id, order_id
    )
    return PaymentRecoveryResponse(**result)


@router.post(
    "/orders/{order_id}/payments/reconcile",
    response_model=PaymentReconciliationResponse,
)
def reconcile_order_payment(
    order_id: UUID,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
    provider: Annotated[RazorpayClient, Depends(_get_client)],
) -> PaymentReconciliationResponse:
    result = _translate_error(
        payments.reconcile_payment,
        db,
        current.customer.id,
        order_id,
        provider,
    )
    if result["outcome"] not in {"recovered", "failed", "paid", "already_linked"}:
        result["razorpay_order_id"] = None
    return PaymentReconciliationResponse(**result)


@router.post("/webhooks/razorpay", response_model=WebhookResponse)
async def razorpay_webhook(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    signature: Annotated[str | None, Header(alias="X-Razorpay-Signature")] = None,
    event_id: Annotated[str | None, Header(alias="X-Razorpay-Event-Id")] = None,
) -> WebhookResponse:
    secret = payments.webhook_secret()
    if not secret:
        raise HTTPException(status_code=503, detail="Razorpay webhook is not configured.")
    raw_body = await request.body()
    if not payments.verify_signature(secret, raw_body, signature or ""):
        raise HTTPException(status_code=400, detail="Invalid Razorpay webhook signature.")
    payload = _translate_error(payments.webhook_payload, raw_body)
    payload_event_id = payload.get("id") or payload.get("event_id")
    if isinstance(payload_event_id, str):
        resolved_event_id = payload_event_id.strip()
    elif event_id:
        resolved_event_id = event_id.strip()
    else:
        resolved_event_id = None
    if not resolved_event_id or len(resolved_event_id) > 128:
        raise HTTPException(status_code=400, detail="Razorpay event ID is required.")
    result = _translate_error(
        payments.process_webhook,
        db,
        event_id=resolved_event_id,
        raw_body=raw_body,
        payload=payload,
    )
    return WebhookResponse(**result)
