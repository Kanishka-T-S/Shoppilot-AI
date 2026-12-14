import argparse
from datetime import datetime, timezone
from getpass import getpass

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.database import get_engine
from app.models import Customer, CustomerSession, Merchant, MerchantSession
from app.security import hash_password


def set_merchant_password(email: str, password: str) -> None:
    normalized_email = email.strip().casefold()
    with Session(get_engine()) as db:
        merchant = db.scalar(
            select(Merchant).where(func.lower(Merchant.email) == normalized_email)
        )
        if merchant is None:
            raise ValueError("No merchant account exists for that email.")
        merchant.password_hash = hash_password(password)
        db.execute(
            update(MerchantSession)
            .where(
                MerchantSession.merchant_id == merchant.id,
                MerchantSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        db.commit()


def set_customer_password(email: str, password: str) -> None:
    normalized_email = email.strip().casefold()
    with Session(get_engine()) as db:
        customer = db.scalar(
            select(Customer).where(func.lower(Customer.email) == normalized_email)
        )
        if customer is None:
            raise ValueError("No customer account exists for that email.")
        customer.password_hash = hash_password(password)
        db.execute(
            update(CustomerSession)
            .where(
                CustomerSession.customer_id == customer.id,
                CustomerSession.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Set or reset an account password without placing it in shell history."
    )
    account = parser.add_mutually_exclusive_group(required=True)
    account.add_argument("--email", help="Merchant account email")
    account.add_argument("--customer-email", help="Customer account email")
    args = parser.parse_args()

    password = getpass("New merchant password (12+ characters): ")
    confirmation = getpass("Confirm new merchant password: ")
    if password != confirmation:
        parser.error("Passwords do not match.")

    try:
        if args.email:
            set_merchant_password(args.email, password)
        else:
            set_customer_password(args.customer_email, password)
    except ValueError as exc:
        parser.error(str(exc))
    print("Merchant password updated." if args.email else "Customer password updated.")


if __name__ == "__main__":
    main()
