from datetime import datetime
from decimal import Decimal
import re
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

_http_url_adapter = TypeAdapter(AnyHttpUrl)


def _normalize_specifications(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("specifications must be an object mapping key to value.")
    normalized: dict[str, str] = {}
    for raw_key, raw_val in value.items():
        if not isinstance(raw_key, str):
            raise ValueError("Specification keys must be strings.")
        key = raw_key.strip()
        if not key:
            continue
        if len(key) > 100:
            raise ValueError("Specification key must be at most 100 characters.")
        if raw_val is None:
            continue
        if isinstance(raw_val, (dict, list)):
            raise ValueError(f"Specification '{key}' must be a scalar value.")
        val = str(raw_val).strip()
        if not val:
            continue
        if len(val) > 300:
            raise ValueError(
                f"Specification '{key}' value must be at most 300 characters."
            )
        normalized[key] = val
    if len(normalized) > 30:
        raise ValueError("At most 30 specifications are allowed per product.")
    return normalized or None


class ProductCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    category: str = Field(min_length=1, max_length=100)
    stock_quantity: int = Field(ge=0)
    image_url: str | None = Field(default=None, max_length=2048)
    merchant_id: UUID
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    specifications: dict[str, str] | None = None

    @field_validator("specifications", mode="before")
    @classmethod
    def validate_specifications(cls, value: Any) -> dict[str, str] | None:
        return _normalize_specifications(value)

    @field_validator("image_url")
    @classmethod
    def validate_image_url(cls, value: str | None) -> str | None:
        if value is not None:
            return str(_http_url_adapter.validate_python(value))
        return value

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()


class ProductUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    price: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=2
    )
    category: str | None = Field(default=None, min_length=1, max_length=100)
    stock_quantity: int | None = Field(default=None, ge=0)
    image_url: str | None = Field(default=None, max_length=2048)
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    specifications: dict[str, str] | None = None

    @field_validator("specifications", mode="before")
    @classmethod
    def validate_specifications(cls, value: Any) -> dict[str, str] | None:
        return _normalize_specifications(value)

    @field_validator("image_url")
    @classmethod
    def validate_image_url(cls, value: str | None) -> str | None:
        if value is not None:
            return str(_http_url_adapter.validate_python(value))
        return value

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one product field must be provided.")
        for field in (
            "name",
            "price",
            "category",
            "stock_quantity",
            "sku",
            "currency",
        ):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null.")
        return self


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sku: str
    name: str
    description: str | None
    price: Decimal
    category: str
    stock_quantity: int
    image_url: str | None
    currency: str
    merchant_id: UUID
    specifications: dict[str, str] | None = None
    created_at: datetime


class ShoppingChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    query: str = Field(min_length=3, max_length=1000)


class ShoppingRequirements(BaseModel):
    category: str | None = None
    min_budget: Decimal | None = Field(default=None, ge=0)
    max_budget: Decimal | None = Field(default=None, ge=0)
    keywords: list[str] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)
    budget_conflict: bool = False


class ShoppingRecommendation(BaseModel):
    product_id: UUID
    name: str
    price: Decimal
    currency: str
    description: str | None
    category: str
    stock_quantity: int
    image_url: str | None
    explanation: str


class ShoppingChatResponse(BaseModel):
    status: Literal[
        "success", "no_matches", "out_of_stock", "needs_clarification"
    ]
    message: str
    requirements: ShoppingRequirements
    recommendations: list[ShoppingRecommendation] = Field(default_factory=list)


class MerchantRegistrationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=256)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Name must not be blank.")
        return normalized

    @field_validator("password")
    @classmethod
    def reject_blank_password(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Password must not be blank.")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("Enter a valid email address.")
        return normalized


class MerchantLoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("Enter a valid email address.")
        return normalized


class MerchantTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    merchant_id: UUID


class CustomerRegistrationRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=256)
    phone: str | None = Field(default=None, max_length=32)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Name must not be blank.")
        return normalized

    @field_validator("password")
    @classmethod
    def reject_blank_password(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Password must not be blank.")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("Enter a valid email address.")
        return normalized

    @field_validator("phone")
    @classmethod
    def normalize_phone(cls, value: str | None) -> str | None:
        normalized = value.strip() if value is not None else None
        return normalized or None


class CustomerLoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("Enter a valid email address.")
        return normalized


class CustomerTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    customer_id: UUID


class CartItemCreate(BaseModel):
    product_id: UUID
    quantity: int = Field(gt=0, le=1000)


class CartItemUpdate(BaseModel):
    quantity: int = Field(gt=0, le=1000)


class CartLineResponse(BaseModel):
    product_id: UUID
    product_name: str
    quantity: int
    unit_price: Decimal
    subtotal: Decimal
    currency: str
    available_stock: int


class CartResponse(BaseModel):
    items: list[CartLineResponse] = Field(default_factory=list)
    subtotal: Decimal
    currency: str | None = None
    merchant_id: UUID | None = None


class OrderItemResponse(BaseModel):
    product_id: UUID
    product_name: str | None
    quantity: int
    unit_price: Decimal

    model_config = ConfigDict(from_attributes=True)


class OrderCreateResponse(BaseModel):
    id: UUID
    order_number: str
    customer_id: UUID
    merchant_id: UUID
    status: Literal["pending", "processing", "shipped", "delivered", "cancelled"]
    payment_status: Literal["unpaid", "pending", "failed", "paid"]
    paid_at: datetime | None
    payment_attention_required: bool
    currency: str
    subtotal: Decimal
    total: Decimal
    idempotency_key: str | None
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemResponse]

    model_config = ConfigDict(from_attributes=True)


class OrderStatusUpdate(BaseModel):
    status: Literal["processing", "shipped", "delivered", "cancelled"]


class PaymentAttemptResponse(BaseModel):
    id: UUID
    order_id: UUID
    attempt_number: int
    razorpay_order_id: str | None
    amount_paise: int
    currency: str
    status: Literal["creating", "pending", "failed", "paid", "unresolved"]
    key_id: str


class PaymentVerifyRequest(BaseModel):
    attempt_id: UUID
    razorpay_order_id: str = Field(min_length=1, max_length=64)
    razorpay_payment_id: str = Field(min_length=1, max_length=64)
    razorpay_signature: str = Field(min_length=1, max_length=256)


class PaymentVerifyResponse(BaseModel):
    attempt_id: UUID
    order_id: UUID
    payment_status: Literal["unpaid", "pending", "failed", "paid"]
    attempt_status: Literal["creating", "pending", "failed", "paid", "unresolved"]
    attention_required: bool


class PaymentRecoveryResponse(BaseModel):
    order_id: UUID
    order_status: str
    payment_status: Literal["unpaid", "pending", "failed", "paid"]
    action: Literal[
        "none",
        "start_payment",
        "retry_payment",
        "continue_payment",
        "await_reconciliation",
        "order_cancelled",
        "manual_reconciliation",
    ]
    message: str
    can_retry: bool
    payment_attention_required: bool
    latest_attempt_id: UUID | None


class PaymentReconciliationResponse(BaseModel):
    outcome: Literal[
        "recovered",
        "failed",
        "paid",
        "not_found",
        "ambiguous",
        "mismatch",
        "provider_unavailable",
        "in_progress",
        "already_linked",
        "not_reconcilable",
    ]
    attempt_id: UUID
    order_id: UUID
    attempt_status: Literal["creating", "pending", "failed", "paid", "unresolved"]
    razorpay_order_id: str | None


class WebhookResponse(BaseModel):
    status: Literal["processed", "ignored", "duplicate", "unmatched"]
    event_id: str


class DemoPaymentRequest(BaseModel):
    payment_method: Literal["upi", "card", "net_banking"]


class DemoPaymentResponse(BaseModel):
    attempt_id: UUID
    order_id: UUID
    order_number: str
    payment_status: Literal["paid"] = "paid"
    order_status: Literal["processing"] = "processing"
    attempt_status: Literal["paid"] = "paid"
    amount_paise: int
    currency: str
    payment_method: Literal["upi", "card", "net_banking"]
    transaction_reference: str
    is_demo: Literal[True] = True
    paid_at: datetime


class MerchantAnalyticsResponse(BaseModel):
    total_products: int
    total_orders: int
    pending_orders: int
    completed_orders: int
    eligible_paid_revenue: Decimal
    demo_paid_orders: int
    demo_revenue: Decimal
    currency: str = "INR"


class ProductCompareRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    product_ids: list[UUID] = Field(min_length=2, max_length=4)
    focus: str | None = Field(default=None, max_length=300)

    @field_validator("product_ids")
    @classmethod
    def validate_unique_product_ids(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Duplicate product IDs are not allowed.")
        return value


class ProductComparisonItem(BaseModel):
    id: UUID
    sku: str
    name: str
    description: str | None
    price: Decimal
    category: str
    stock_quantity: int
    in_stock: bool
    image_url: str | None
    currency: str
    specifications: dict[str, str] = Field(default_factory=dict)


class ComparisonRow(BaseModel):
    key: str
    label: str
    values: dict[str, str]


class ProductCompareResponse(BaseModel):
    products: list[ProductComparisonItem]
    comparison_rows: list[ComparisonRow]
    summary: str
    trade_offs: list[str]
    source: Literal["gemini", "deterministic"]
