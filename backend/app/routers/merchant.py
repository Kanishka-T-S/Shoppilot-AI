from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Order, PaymentAttempt, Product
from app.schemas import MerchantAnalyticsResponse, ProductResponse
from app.security import AuthenticatedMerchant, get_current_merchant

router = APIRouter(prefix="/merchant", tags=["merchant portal"])


@router.get("/products", response_model=list[ProductResponse])
def list_merchant_products(
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ProductResponse]:
    products = list(
        db.scalars(
            select(Product)
            .where(Product.merchant_id == current.merchant.id)
            .order_by(Product.created_at.desc(), Product.id)
            .offset(offset)
            .limit(limit)
        ).all()
    )
    return [ProductResponse.model_validate(product) for product in products]


@router.get("/analytics", response_model=MerchantAnalyticsResponse)
def get_merchant_analytics(
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
    db: Annotated[Session, Depends(get_db)],
) -> MerchantAnalyticsResponse:
    merchant_id = current.merchant.id

    total_products = db.scalar(
        select(func.count())
        .select_from(Product)
        .where(Product.merchant_id == merchant_id)
    ) or 0

    total_orders = db.scalar(
        select(func.count())
        .select_from(Order)
        .where(Order.merchant_id == merchant_id)
    ) or 0

    pending_orders = db.scalar(
        select(func.count())
        .select_from(Order)
        .where(Order.merchant_id == merchant_id, Order.status == "pending")
    ) or 0

    completed_orders = db.scalar(
        select(func.count())
        .select_from(Order)
        .where(Order.merchant_id == merchant_id, Order.status == "delivered")
    ) or 0

    has_real_capture = (
        select(PaymentAttempt.id)
        .where(
            PaymentAttempt.order_id == Order.id,
            PaymentAttempt.status == "paid",
            PaymentAttempt.razorpay_payment_id.is_not(None),
        )
        .exists()
    )
    has_demo_capture = (
        select(PaymentAttempt.id)
        .where(
            PaymentAttempt.order_id == Order.id,
            PaymentAttempt.status == "paid",
            PaymentAttempt.razorpay_order_id.is_(None),
            PaymentAttempt.razorpay_payment_id.is_(None),
        )
        .exists()
    )

    real_revenue = db.scalar(
        select(func.coalesce(func.sum(Order.total), 0)).where(
            Order.merchant_id == merchant_id,
            Order.payment_status == "paid",
            Order.status != "cancelled",
            Order.payment_attention_required.is_(False),
            has_real_capture,
        )
    )

    demo_paid_orders = db.scalar(
        select(func.count())
        .select_from(Order)
        .where(
            Order.merchant_id == merchant_id,
            Order.payment_status == "paid",
            Order.status != "cancelled",
            ~has_real_capture,
            has_demo_capture,
        )
    ) or 0

    demo_revenue = db.scalar(
        select(func.coalesce(func.sum(Order.total), 0)).where(
            Order.merchant_id == merchant_id,
            Order.payment_status == "paid",
            Order.status != "cancelled",
            ~has_real_capture,
            has_demo_capture,
        )
    )

    return MerchantAnalyticsResponse(
        total_products=int(total_products),
        total_orders=int(total_orders),
        pending_orders=int(pending_orders),
        completed_orders=int(completed_orders),
        eligible_paid_revenue=Decimal(str(real_revenue or 0)).quantize(
            Decimal("0.01")
        ),
        demo_paid_orders=int(demo_paid_orders),
        demo_revenue=Decimal(str(demo_revenue or 0)).quantize(Decimal("0.01")),
        currency="INR",
    )
