from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Merchant
from app.schemas import (
    MerchantLoginRequest,
    MerchantRegistrationRequest,
    MerchantTokenResponse,
)
from app.security import (
    AuthenticatedMerchant,
    create_merchant_session,
    get_current_merchant,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["merchant authentication"])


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
    merchant: Merchant, access_token: str, expires_at: datetime
) -> MerchantTokenResponse:
    return MerchantTokenResponse(
        access_token=access_token,
        expires_at=expires_at,
        merchant_id=merchant.id,
    )


@router.post(
    "/register",
    response_model=MerchantTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_merchant(
    payload: MerchantRegistrationRequest,
    db: Annotated[Session, Depends(get_db)],
) -> MerchantTokenResponse:
    existing_merchant_id = db.scalar(
        select(Merchant.id).where(func.lower(Merchant.email) == payload.email)
    )
    if existing_merchant_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with that email already exists.",
        )

    merchant = Merchant(
        name=payload.name,
        email=payload.email,
        password_hash=hash_password(payload.password),
    )
    access_token, merchant_session = create_merchant_session(merchant)
    db.add(merchant)
    db.add(merchant_session)
    _commit_or_conflict(db, "An account with that email already exists.")
    return _token_response(merchant, access_token, merchant_session.expires_at)


@router.post("/login", response_model=MerchantTokenResponse)
def login_merchant(
    payload: MerchantLoginRequest,
    db: Annotated[Session, Depends(get_db)],
) -> MerchantTokenResponse:
    merchant = db.scalar(
        select(Merchant).where(func.lower(Merchant.email) == payload.email)
    )
    if merchant is None or not verify_password(
        payload.password, merchant.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token, merchant_session = create_merchant_session(merchant)
    db.add(merchant_session)
    _commit_or_conflict(db, "Unable to create an authentication session.")
    return _token_response(merchant, access_token, merchant_session.expires_at)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout_merchant(
    current: Annotated[AuthenticatedMerchant, Depends(get_current_merchant)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    current.session.revoked_at = datetime.now(timezone.utc)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
