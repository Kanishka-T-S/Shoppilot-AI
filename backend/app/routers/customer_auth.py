from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Customer
from app.schemas import (
    CustomerLoginRequest,
    CustomerRegistrationRequest,
    CustomerTokenResponse,
)
from app.security import (
    AuthenticatedCustomer,
    create_customer_session,
    get_current_customer,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/customer-auth", tags=["customer authentication"])


def _commit_or_conflict(db: Session, detail: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=detail,
        ) from None


def _token_response(
    customer: Customer, access_token: str, expires_at: datetime
) -> CustomerTokenResponse:
    return CustomerTokenResponse(
        access_token=access_token,
        expires_at=expires_at,
        customer_id=customer.id,
    )


@router.post(
    "/register",
    response_model=CustomerTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_customer(
    payload: CustomerRegistrationRequest,
    db: Annotated[Session, Depends(get_db)],
) -> CustomerTokenResponse:
    existing_customer_id = db.scalar(
        select(Customer.id).where(func.lower(Customer.email) == payload.email)
    )
    if existing_customer_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with that email already exists.",
        )

    customer = Customer(
        name=payload.name,
        email=payload.email,
        phone=payload.phone,
        password_hash=hash_password(payload.password),
    )
    access_token, customer_session = create_customer_session(customer)
    db.add(customer)
    db.add(customer_session)
    _commit_or_conflict(db, "An account with that email already exists.")
    return _token_response(customer, access_token, customer_session.expires_at)


@router.post("/login", response_model=CustomerTokenResponse)
def login_customer(
    payload: CustomerLoginRequest,
    db: Annotated[Session, Depends(get_db)],
) -> CustomerTokenResponse:
    customer = db.scalar(
        select(Customer).where(func.lower(Customer.email) == payload.email)
    )
    if customer is None or not verify_password(
        payload.password, customer.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token, customer_session = create_customer_session(customer)
    db.add(customer_session)
    _commit_or_conflict(db, "Unable to create an authentication session.")
    return _token_response(customer, access_token, customer_session.expires_at)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout_customer(
    current: Annotated[AuthenticatedCustomer, Depends(get_current_customer)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    current.session.revoked_at = datetime.now(timezone.utc)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
