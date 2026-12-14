import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Customer, CustomerSession, Merchant, MerchantSession

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
SESSION_LIFETIME = timedelta(hours=12)
bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedMerchant:
    merchant: Merchant
    session: MerchantSession


@dataclass(frozen=True)
class AuthenticatedCustomer:
    customer: Customer
    session: CustomerSession


def hash_password(password: str) -> str:
    if not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError("Password must contain between 12 and 256 characters.")

    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
        maxmem=128 * 1024 * 1024,
    )
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii").rstrip("=")
    digest_text = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_text}${digest_text}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    if stored_hash is None:
        return False
    try:
        scheme, n_text, r_text, p_text, salt_text, digest_text = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_text), int(r_text), int(p_text)
        if (n, r, p) != (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P):
            return False
        salt = _decode_base64(salt_text)
        expected_digest = _decode_base64(digest_text)
        actual_digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected_digest),
            maxmem=128 * 1024 * 1024,
        )
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual_digest, expected_digest)


def _decode_base64(value: str) -> bytes:
    padded_value = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded_value.encode("ascii"))


def hash_access_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_merchant_session(
    merchant: Merchant,
) -> tuple[str, MerchantSession]:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    session = MerchantSession(
        merchant=merchant,
        token_hash=hash_access_token(token),
        expires_at=now + SESSION_LIFETIME,
    )
    return token, session


def create_customer_session(
    customer: Customer,
) -> tuple[str, CustomerSession]:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    session = CustomerSession(
        customer=customer,
        token_hash=hash_access_token(token),
        expires_at=now + SESSION_LIFETIME,
    )
    return token, session


def get_current_merchant(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
    db: Annotated[Session, Depends(get_db)],
) -> AuthenticatedMerchant:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Valid merchant authentication is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.casefold() != "bearer":
        raise unauthorized

    now = datetime.now(timezone.utc)
    merchant_session = db.scalar(
        select(MerchantSession).where(
            MerchantSession.token_hash == hash_access_token(credentials.credentials),
            MerchantSession.revoked_at.is_(None),
            MerchantSession.expires_at > now,
        )
    )
    if merchant_session is None:
        raise unauthorized

    merchant = db.get(Merchant, merchant_session.merchant_id)
    if merchant is None:
        raise unauthorized
    return AuthenticatedMerchant(merchant=merchant, session=merchant_session)


def get_current_customer(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
    db: Annotated[Session, Depends(get_db)],
) -> AuthenticatedCustomer:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Valid customer authentication is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.casefold() != "bearer":
        raise unauthorized

    now = datetime.now(timezone.utc)
    customer_session = db.scalar(
        select(CustomerSession).where(
            CustomerSession.token_hash == hash_access_token(credentials.credentials),
            CustomerSession.revoked_at.is_(None),
            CustomerSession.expires_at > now,
        )
    )
    if customer_session is None:
        raise unauthorized

    customer = db.get(Customer, customer_session.customer_id)
    if customer is None:
        raise unauthorized
    return AuthenticatedCustomer(customer=customer, session=customer_session)
