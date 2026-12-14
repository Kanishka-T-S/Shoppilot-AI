from collections.abc import Callable
from typing import Annotated
from typing import ParamSpec, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import (
    CartItemCreate,
    CartItemUpdate,
    CartResponse,
    OrderCreateResponse,
    OrderStatusUpdate,
)
from app.security import (
    AuthenticatedCustomer,
    AuthenticatedMerchant,
    get_current_customer,
    get_current_merchant,
)
from app.services import cart_orders

customer_router = APIRouter(tags=["customer cart and orders"])
merchant_router = APIRouter(prefix="/merchant", tags=["merchant orders"])
_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


def _translate_error(
    action: Callable[_Params, _Result], *args: _Params.args
) -> _Result:
    try:
        return action(*args)
    except cart_orders.CartOrderError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@customer_router.get("/cart", response_model=CartResponse)
def get_customer_cart(
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> CartResponse:
    return _translate_error(cart_orders.get_cart, db, current.customer.id)


@customer_router.post(
    "/cart/items",
    response_model=CartResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_customer_cart_item(
    payload: CartItemCreate,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> CartResponse:
    return _translate_error(
        cart_orders.add_cart_item,
        db,
        current.customer.id,
        payload.product_id,
        payload.quantity,
    )


@customer_router.patch("/cart/items/{product_id}", response_model=CartResponse)
def update_customer_cart_item(
    product_id: UUID,
    payload: CartItemUpdate,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> CartResponse:
    return _translate_error(
        cart_orders.update_cart_item,
        db,
        current.customer.id,
        product_id,
        payload.quantity,
    )


@customer_router.delete(
    "/cart/items/{product_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_customer_cart_item(
    product_id: UUID,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    _translate_error(
        cart_orders.remove_cart_item, db, current.customer.id, product_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@customer_router.post(
    "/orders",
    response_model=OrderCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_customer_order(
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=8, max_length=128)
    ],
) -> OrderCreateResponse:
    normalized_key = idempotency_key.strip()
    if not normalized_key:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Idempotency-Key must not be blank.",
        )
    return _translate_error(
        cart_orders.create_order, db, current.customer.id, normalized_key
    )


@customer_router.get("/orders", response_model=list[OrderCreateResponse])
def list_customer_orders(
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> list[OrderCreateResponse]:
    return _translate_error(cart_orders.list_customer_orders, db, current.customer.id)


@customer_router.get("/orders/{order_id}", response_model=OrderCreateResponse)
def get_customer_order(
    order_id: UUID,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> OrderCreateResponse:
    return _translate_error(
        cart_orders.get_customer_order, db, order_id, current.customer.id
    )


@customer_router.post("/orders/{order_id}/cancel", response_model=OrderCreateResponse)
def cancel_customer_order(
    order_id: UUID,
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> OrderCreateResponse:
    return _translate_error(
        cart_orders.cancel_customer_order, db, order_id, current.customer.id
    )


@merchant_router.get("/orders", response_model=list[OrderCreateResponse])
def list_merchant_orders(
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
    db: Annotated[Session, Depends(get_db)],
) -> list[OrderCreateResponse]:
    return _translate_error(
        cart_orders.list_merchant_orders, db, current.merchant.id
    )


@merchant_router.patch(
    "/orders/{order_id}/status", response_model=OrderCreateResponse
)
def update_order_status(
    order_id: UUID,
    payload: OrderStatusUpdate,
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
    db: Annotated[Session, Depends(get_db)],
) -> OrderCreateResponse:
    return _translate_error(
        cart_orders.update_merchant_order_status,
        db,
        order_id,
        current.merchant.id,
        payload.status,
    )
