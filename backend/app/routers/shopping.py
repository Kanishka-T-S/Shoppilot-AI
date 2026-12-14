import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import (
    ProductCompareRequest,
    ProductCompareResponse,
    ShoppingChatRequest,
    ShoppingChatResponse,
)
from app.services.gemini import GeminiComparisonExplainer, GeminiRequirementExtractor
from app.services.product_comparison import ProductComparisonService
from app.services.shopping_agent import (
    ShoppingAgentService,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/shopping", tags=["shopping"])
shopping_agent = ShoppingAgentService(GeminiRequirementExtractor())
product_comparison_service = ProductComparisonService(GeminiComparisonExplainer())


@router.post("/chat", response_model=ShoppingChatResponse)
def shopping_chat(
    payload: ShoppingChatRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ShoppingChatResponse:
    try:
        return shopping_agent.recommend(db, payload.query)
    except (SQLAlchemyError, ValueError):
        logger.exception("Shopping agent could not query the product catalogue")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "status": "unavailable",
                "message": "The product catalogue is temporarily unavailable.",
            },
        ) from None


@router.post("/compare", response_model=ProductCompareResponse)
def compare_products(
    payload: ProductCompareRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ProductCompareResponse:
    try:
        return product_comparison_service.compare(
            db, payload.product_ids, focus=payload.focus
        )
    except HTTPException:
        raise
    except SQLAlchemyError:
        logger.exception("Product comparison could not query the product catalogue")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "status": "unavailable",
                "message": "The product catalogue is temporarily unavailable.",
            },
        ) from None
