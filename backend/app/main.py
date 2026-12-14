import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.database import get_engine
from app.routers.auth import router as auth_router
from app.routers.customer_auth import router as customer_auth_router
from app.routers.cart_orders import customer_router as customer_cart_order_router
from app.routers.cart_orders import merchant_router as merchant_order_router
from app.routers.merchant import router as merchant_portal_router
from app.routers.payments import router as payments_router
from app.routers.products import router as products_router
from app.routers.shopping import router as shopping_router

logger = logging.getLogger(__name__)

app = FastAPI(
    title="ShopPilot AI",
    description="Agentic Commerce and Intelligent Shopping Assistant",
    version="1.0.0"
)
_cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOW_ORIGINS", "").split(",")
    if origin.strip()
]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
app.include_router(products_router)
app.include_router(shopping_router)
app.include_router(auth_router)
app.include_router(customer_auth_router)
app.include_router(customer_cart_order_router)
app.include_router(merchant_order_router)
app.include_router(merchant_portal_router)
app.include_router(payments_router)

@app.get("/")
def home():
    return {
        "message": "Welcome to ShopPilot AI!",
        "status": "running"
    }

@app.get("/health")
def health_check():
    return database_health_status()


def database_health_status():
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
    except (SQLAlchemyError, ValueError):
        logger.exception("Database health check failed")
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "database": "unavailable"},
        )

    return {"status": "healthy", "database": "connected"}


@app.get("/health/database")
def database_health_check():
    return database_health_status()