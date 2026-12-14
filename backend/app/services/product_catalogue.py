from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.models import Product


def build_product_search_query(
    *,
    q: str | Sequence[str] | None = None,
    category: str | None = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
) -> Select[tuple[Product]]:
    statement = select(Product)

    terms = [q] if isinstance(q, str) else list(q or ())
    term_filters = []
    for term in terms:
        normalized_term = term.strip()
        if not normalized_term:
            continue
        pattern = f"%{normalized_term}%"
        term_filters.append(
            or_(
                Product.name.ilike(pattern),
                Product.description.ilike(pattern),
                Product.category.ilike(pattern),
                Product.sku.ilike(pattern),
            )
        )
    if term_filters:
        statement = statement.where(or_(*term_filters))

    if category is not None:
        statement = statement.where(Product.category.ilike(category.strip()))
    if min_price is not None:
        statement = statement.where(Product.price >= min_price)
    if max_price is not None:
        statement = statement.where(Product.price <= max_price)

    return statement


def search_products(
    db: Session,
    *,
    q: str | Sequence[str] | None = None,
    category: str | None = None,
    min_price: Decimal | None = None,
    max_price: Decimal | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Product]:
    statement = (
        build_product_search_query(
            q=q, category=category, min_price=min_price, max_price=max_price
        )
        .order_by(Product.created_at.desc(), Product.id)
        .offset(offset)
        .limit(limit)
    )
    return list(db.scalars(statement).all())


def get_product_categories(db: Session) -> list[str]:
    statement = select(Product.category).distinct().order_by(Product.category)
    return list(db.scalars(statement).all())
