import uuid
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import CartItem, Customer, Order, OrderItem, Product
from app.schemas import CartLineResponse, CartResponse

_MAX_CART_QUANTITY = 1000


class CartOrderError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _lock_customer(db: Session, customer_id: uuid.UUID) -> Customer:
    customer = db.scalar(
        select(Customer).where(Customer.id == customer_id).with_for_update()
    )
    if customer is None:
        raise CartOrderError(401, "Customer account is no longer available.")
    return customer


def _commit(
    db: Session,
    detail: str = "The cart or order conflicts with current data.",
) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise CartOrderError(409, detail) from None


def get_cart(db: Session, customer_id: uuid.UUID) -> CartResponse:
    rows = db.execute(
        select(CartItem, Product)
        .join(Product, Product.id == CartItem.product_id)
        .where(CartItem.customer_id == customer_id)
        .order_by(CartItem.created_at, CartItem.id)
    ).all()
    lines = [
        CartLineResponse(
            product_id=product.id,
            product_name=product.name,
            quantity=item.quantity,
            unit_price=product.price,
            subtotal=product.price * item.quantity,
            currency=product.currency,
            available_stock=product.stock_quantity,
        )
        for item, product in rows
    ]
    currencies = {product.currency for _, product in rows}
    merchants = {product.merchant_id for _, product in rows}
    return CartResponse(
        items=lines,
        subtotal=sum((line.subtotal for line in lines), Decimal("0.00")),
        currency=next(iter(currencies)) if len(currencies) == 1 else None,
        merchant_id=next(iter(merchants)) if len(merchants) == 1 else None,
    )


def add_cart_item(
    db: Session,
    customer_id: uuid.UUID,
    product_id: uuid.UUID,
    quantity: int,
) -> CartResponse:
    _lock_customer(db, customer_id)
    product = db.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if product is None:
        raise CartOrderError(404, "Product not found.")

    cart_rows = db.execute(
        select(CartItem, Product)
        .join(Product, Product.id == CartItem.product_id)
        .where(CartItem.customer_id == customer_id)
    ).all()
    if any(
        existing_product.merchant_id != product.merchant_id
        or existing_product.currency != product.currency
        for _, existing_product in cart_rows
    ):
        raise CartOrderError(
            409, "A cart can contain products from only one merchant and currency."
        )

    cart_item = db.scalar(
        select(CartItem)
        .where(
            CartItem.customer_id == customer_id,
            CartItem.product_id == product_id,
        )
        .with_for_update()
    )
    new_quantity = quantity + (cart_item.quantity if cart_item is not None else 0)
    if new_quantity > product.stock_quantity:
        raise CartOrderError(409, "Requested quantity exceeds available stock.")
    if new_quantity > _MAX_CART_QUANTITY:
        raise CartOrderError(422, "Cart quantity cannot exceed 1000 per product.")

    if cart_item is None:
        db.add(
            CartItem(
                customer_id=customer_id,
                product_id=product_id,
                quantity=new_quantity,
            )
        )
    else:
        cart_item.quantity = new_quantity
    _commit(db)
    return get_cart(db, customer_id)


def update_cart_item(
    db: Session,
    customer_id: uuid.UUID,
    product_id: uuid.UUID,
    quantity: int,
) -> CartResponse:
    _lock_customer(db, customer_id)
    cart_item = db.scalar(
        select(CartItem)
        .where(
            CartItem.customer_id == customer_id,
            CartItem.product_id == product_id,
        )
        .with_for_update()
    )
    if cart_item is None:
        raise CartOrderError(404, "Cart item not found.")

    product = db.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if product is None:
        raise CartOrderError(409, "Product is no longer available.")
    if quantity > product.stock_quantity:
        raise CartOrderError(409, "Requested quantity exceeds available stock.")

    cart_item.quantity = quantity
    _commit(db)
    return get_cart(db, customer_id)


def remove_cart_item(
    db: Session, customer_id: uuid.UUID, product_id: uuid.UUID
) -> None:
    _lock_customer(db, customer_id)
    cart_item = db.scalar(
        select(CartItem)
        .where(
            CartItem.customer_id == customer_id,
            CartItem.product_id == product_id,
        )
        .with_for_update()
    )
    if cart_item is None:
        raise CartOrderError(404, "Cart item not found.")
    db.delete(cart_item)
    _commit(db)


def _order_for_customer(
    db: Session, order_id: uuid.UUID, customer_id: uuid.UUID
) -> Order:
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id, Order.customer_id == customer_id)
    )
    if order is None:
        raise CartOrderError(404, "Order not found.")
    return order


def create_order(
    db: Session, customer_id: uuid.UUID, idempotency_key: str
) -> Order:
    _lock_customer(db, customer_id)
    existing_order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(
            Order.customer_id == customer_id,
            Order.idempotency_key == idempotency_key,
        )
    )
    if existing_order is not None:
        return existing_order

    cart_items = db.scalars(
        select(CartItem)
        .where(CartItem.customer_id == customer_id)
        .order_by(CartItem.product_id)
        .with_for_update()
    ).all()
    if not cart_items:
        raise CartOrderError(409, "Cannot create an order from an empty cart.")

    product_ids = [item.product_id for item in cart_items]
    products = db.scalars(
        select(Product)
        .where(Product.id.in_(product_ids))
        .order_by(Product.id)
        .with_for_update()
    ).all()
    products_by_id = {product.id: product for product in products}
    if len(products_by_id) != len(cart_items):
        raise CartOrderError(409, "One or more cart products are no longer available.")

    merchants = {product.merchant_id for product in products}
    currencies = {product.currency for product in products}
    if len(merchants) != 1 or len(currencies) != 1:
        raise CartOrderError(
            409, "A cart can contain products from only one merchant and currency."
        )

    subtotal = Decimal("0.00")
    order_items = []
    for cart_item in cart_items:
        product = products_by_id[cart_item.product_id]
        if cart_item.quantity > product.stock_quantity:
            raise CartOrderError(
                409, f"Insufficient stock for product '{product.name}'."
            )
        subtotal += product.price * cart_item.quantity
        product.stock_quantity -= cart_item.quantity
        order_items.append(
            OrderItem(
                product_id=product.id,
                product_name=product.name,
                quantity=cart_item.quantity,
                unit_price=product.price,
            )
        )

    order = Order(
        order_number=f"SP-{uuid.uuid4().hex.upper()}",
        customer_id=customer_id,
        merchant_id=next(iter(merchants)),
        status="pending",
        currency=next(iter(currencies)),
        subtotal=subtotal,
        total=subtotal,
        idempotency_key=idempotency_key,
        items=order_items,
    )
    db.add(order)
    db.execute(delete(CartItem).where(CartItem.customer_id == customer_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_order = db.scalar(
            select(Order)
            .options(selectinload(Order.items))
            .where(
                Order.customer_id == customer_id,
                Order.idempotency_key == idempotency_key,
            )
        )
        if existing_order is not None:
            return existing_order
        raise CartOrderError(409, "Unable to create the order from this cart.") from None
    db.refresh(order)
    return order


def list_customer_orders(db: Session, customer_id: uuid.UUID) -> list[Order]:
    return list(
        db.scalars(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.customer_id == customer_id)
            .order_by(Order.created_at.desc(), Order.id)
        ).all()
    )


def get_customer_order(
    db: Session, order_id: uuid.UUID, customer_id: uuid.UUID
) -> Order:
    return _order_for_customer(db, order_id, customer_id)


def _restore_order_stock(db: Session, order: Order) -> None:
    order_items = list(order.items)
    product_ids = [item.product_id for item in order_items]
    products = db.scalars(
        select(Product)
        .where(Product.id.in_(product_ids))
        .order_by(Product.id)
        .with_for_update()
    ).all()
    products_by_id = {product.id: product for product in products}
    for item in order_items:
        product = products_by_id.get(item.product_id)
        if product is None:
            raise CartOrderError(
                409, "Cannot restore reserved stock because a product is missing."
            )
        product.stock_quantity += item.quantity


def cancel_customer_order(
    db: Session, order_id: uuid.UUID, customer_id: uuid.UUID
) -> Order:
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id, Order.customer_id == customer_id)
        .with_for_update()
    )
    if order is None:
        raise CartOrderError(404, "Order not found.")
    if order.status == "cancelled":
        return order
    if order.status != "pending":
        raise CartOrderError(409, "Only pending orders can be cancelled.")
    _restore_order_stock(db, order)
    order.status = "cancelled"
    _commit(db, "Unable to cancel the order.")
    db.refresh(order)
    return order


def list_merchant_orders(db: Session, merchant_id: uuid.UUID) -> list[Order]:
    return list(
        db.scalars(
            select(Order)
            .options(selectinload(Order.items))
            .where(Order.merchant_id == merchant_id)
            .order_by(Order.created_at.desc(), Order.id)
        ).all()
    )


def update_merchant_order_status(
    db: Session, order_id: uuid.UUID, merchant_id: uuid.UUID, new_status: str
) -> Order:
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(Order.id == order_id, Order.merchant_id == merchant_id)
        .with_for_update()
    )
    if order is None:
        raise CartOrderError(404, "Order not found.")
    if order.status == new_status:
        return order
    if new_status == "processing" and order.payment_status != "paid":
        raise CartOrderError(409, "An order cannot be processed before payment is captured.")

    valid_transitions = {
        "pending": {"processing", "cancelled"},
        "processing": {"shipped"},
        "shipped": {"delivered"},
        "delivered": set(),
        "cancelled": set(),
    }
    if new_status not in valid_transitions[order.status]:
        raise CartOrderError(
            409, f"Order cannot transition from {order.status} to {new_status}."
        )
    if new_status == "cancelled":
        _restore_order_stock(db, order)
    order.status = new_status
    _commit(db, "Unable to update order status.")
    db.refresh(order)
    return order
