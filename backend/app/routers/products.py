import uuid
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Product
from app.schemas import ProductCreate, ProductResponse, ProductUpdate
from app.security import AuthenticatedMerchant, get_current_merchant
from app.services.product_catalogue import search_products

router = APIRouter(prefix="/products", tags=["products"])


def _commit_product_changes(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Product conflicts with an existing record or database constraint.",
        ) from None


@router.post(
    "",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_product(
    payload: ProductCreate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
):
    if payload.merchant_id != current.merchant.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Products can only be created for the authenticated merchant.",
        )

    product = Product(
        **payload.model_dump(exclude={"sku"}),
        sku=payload.sku or f"auto-{uuid.uuid4().hex}",
    )
    db.add(product)
    _commit_product_changes(db)
    db.refresh(product)
    return product


@router.get("", response_model=list[ProductResponse])
def list_products(
    db: Annotated[Session, Depends(get_db)],
    q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    category: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    min_price: Annotated[Decimal | None, Query(ge=0)] = None,
    max_price: Annotated[Decimal | None, Query(ge=0)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="min_price cannot be greater than max_price.",
        )

    if q is not None and not q.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Search query must not be blank.",
        )
    if category is not None and not category.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Category must not be blank.",
        )

    return search_products(
        db,
        q=q,
        category=category,
        min_price=min_price,
        max_price=max_price,
        limit=limit,
        offset=offset,
    )


@router.get("/{product_id}", response_model=ProductResponse)
def get_product(product_id: UUID, db: Annotated[Session, Depends(get_db)]):
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Product not found."
        )
    return product


@router.patch("/{product_id}", response_model=ProductResponse)
def update_product(
    product_id: UUID,
    payload: ProductUpdate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
):
    product = db.get(Product, product_id)
    if product is None or product.merchant_id != current.merchant.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Product not found."
        )

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(product, field, value)
    _commit_product_changes(db)
    db.refresh(product)
    return product


@router.delete("/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_product(
    product_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
):
    product = db.get(Product, product_id)
    if product is None or product.merchant_id != current.merchant.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Product not found."
        )
    db.delete(product)
    _commit_product_changes(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
