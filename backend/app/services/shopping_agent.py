import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

from sqlalchemy.orm import Session

from app.models import Product
from app.schemas import (
    ShoppingChatResponse,
    ShoppingRecommendation,
    ShoppingRequirements,
)
from app.services.product_catalogue import (
    build_product_search_query,
    get_product_categories,
)

_AMOUNT = (
    r"(?:₹\s*|rs\.?\s*|inr\s*)?"
    r"\d[\d,]*(?:\.\d+)?\s*(?:k|thousand|lakhs?|lacs?)?"
)
_STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "at",
    "below",
    "budget",
    "buy",
    "find",
    "for",
    "get",
    "good",
    "help",
    "i",
    "in",
    "least",
    "less",
    "me",
    "minimum",
    "maximum",
    "max",
    "min",
    "my",
    "of",
    "or",
    "over",
    "please",
    "price",
    "recommend",
    "rs",
    "rupees",
    "something",
    "than",
    "the",
    "to",
    "under",
    "up",
    "want",
    "within",
    "with",
    "under",
    "above",
    "between",
    "from",
    "lakh",
    "lakhs",
    "lac",
    "lacs",
    "thousand",
    "inr",
}
_PREFERENCE_TERMS = (
    "long battery life",
    "battery life",
    "high performance",
    "budget friendly",
    "energy efficient",
    "programming",
    "coding",
    "gaming",
    "lightweight",
    "portable",
    "wireless",
    "durable",
    "compact",
    "fast",
    "quiet",
)


class RequirementExtractor(Protocol):
    def extract(
        self, query: str, categories: Sequence[str]
    ) -> ShoppingRequirements: ...


class RuleBasedRequirementExtractor:
    def extract(
        self, query: str, categories: Sequence[str]
    ) -> ShoppingRequirements:
        min_budget, max_budget = self._extract_budget(query)
        category = self._match_category(query, categories)
        query_tokens = self._tokens(query)
        category_tokens = {
            self._singular(token)
            for token in self._tokens(category or "")
        }

        preferences = [
            preference
            for preference in _PREFERENCE_TERMS
            if re.search(
                rf"(?<!\w){re.escape(preference)}(?!\w)", query.casefold()
            )
        ]
        keywords = list(
            dict.fromkeys(
                token
                for token in query_tokens
                if token not in _STOP_WORDS
                and not any(character.isdigit() for character in token)
                and not token.startswith(("₹", "rs", "inr"))
                and (
                    category is None
                    or self._singular(token) not in category_tokens
                )
            )
        )

        return ShoppingRequirements(
            category=category,
            min_budget=min_budget,
            max_budget=max_budget,
            keywords=keywords,
            preferences=preferences,
            budget_conflict=(
                min_budget is not None
                and max_budget is not None
                and min_budget > max_budget
            ),
        )

    @staticmethod
    def _tokens(value: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", value.casefold())

    @staticmethod
    def _singular(token: str) -> str:
        if len(token) > 3 and token.endswith("s"):
            return token[:-1]
        return token

    @classmethod
    def _match_category(
        cls, query: str, categories: Sequence[str]
    ) -> str | None:
        query_tokens = {cls._singular(token) for token in cls._tokens(query)}
        for category in sorted(categories, key=len, reverse=True):
            category_tokens = {
                cls._singular(token) for token in cls._tokens(category)
            }
            if category_tokens and category_tokens.issubset(query_tokens):
                return category
        return None

    @classmethod
    def _extract_budget(
        cls, query: str
    ) -> tuple[Decimal | None, Decimal | None]:
        range_patterns = (
            rf"\b(?:between|from)\s*({_AMOUNT})\s*(?:and|to)\s*({_AMOUNT})",
            rf"({_AMOUNT})\s+to\s+({_AMOUNT})",
        )
        for pattern in range_patterns:
            match = re.search(pattern, query, re.IGNORECASE)
            if match:
                first = cls._parse_amount(match.group(1))
                second = cls._parse_amount(match.group(2))
                if first is not None and second is not None:
                    return min(first, second), max(first, second)

        max_match = re.search(
            rf"\b(?:under|below|less\s+than|at\s+most|up\s+to|maximum|max|within)\s*({_AMOUNT})",
            query,
            re.IGNORECASE,
        )
        min_match = re.search(
            rf"\b(?:above|over|more\s+than|at\s+least|minimum|min)\s*({_AMOUNT})",
            query,
            re.IGNORECASE,
        )
        max_budget = cls._parse_amount(max_match.group(1)) if max_match else None
        min_budget = cls._parse_amount(min_match.group(1)) if min_match else None

        if max_budget is None and min_budget is None:
            budget_match = re.search(
                rf"\bbudget(?:\s+of)?\s*({_AMOUNT})", query, re.IGNORECASE
            )
            currency_match = re.search(
                r"(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d+)?\s*(?:k|thousand|lakhs?|lacs?)?)",
                query,
                re.IGNORECASE,
            )
            single_match = budget_match or currency_match
            if single_match:
                max_budget = cls._parse_amount(single_match.group(1))

        return min_budget, max_budget

    @staticmethod
    def _parse_amount(value: str) -> Decimal | None:
        match = re.search(
            r"(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|lakhs?|lacs?)?\s*$",
            value.strip(),
            re.IGNORECASE,
        )
        if match is None:
            return None

        amount = Decimal(match.group(1).replace(",", ""))
        suffix = (match.group(2) or "").casefold()
        if suffix == "k" or suffix == "thousand":
            amount *= 1_000
        elif suffix.startswith(("lakh", "lac")):
            amount *= 100_000
        return amount


class ShoppingAgentService:
    def __init__(self, extractor: RequirementExtractor):
        self._extractor = extractor

    def recommend(self, db: Session, query: str) -> ShoppingChatResponse:
        categories = get_product_categories(db)
        requirements = self._extractor.extract(query, categories)

        if requirements.budget_conflict:
            return ShoppingChatResponse(
                status="needs_clarification",
                message="The minimum budget is higher than the maximum budget. Please clarify your budget range.",
                requirements=requirements,
            )

        if (
            requirements.category is None
            and not requirements.keywords
            and requirements.min_budget is None
            and requirements.max_budget is None
        ):
            return ShoppingChatResponse(
                status="needs_clarification",
                message="What type of product are you looking for? A category or a few keywords will help me search.",
                requirements=requirements,
            )

        statement = build_product_search_query(
            q=None if requirements.category else requirements.keywords,
            category=requirements.category,
            min_price=requirements.min_budget,
            max_price=requirements.max_budget,
        )
        products = list(db.scalars(statement).all())
        if not products:
            return ShoppingChatResponse(
                status="no_matches",
                message="I couldn't find products matching those requirements. Try changing the category, keywords, or budget.",
                requirements=requirements,
            )

        available_products = [
            product for product in products if product.stock_quantity > 0
        ]
        if not available_products:
            return ShoppingChatResponse(
                status="out_of_stock",
                message="I found matching products, but they are currently out of stock.",
                requirements=requirements,
            )

        ranked = sorted(
            available_products,
            key=lambda product: (
                -self._relevance_score(product, requirements),
                product.price,
                product.name.casefold(),
            ),
        )[:5]
        recommendations = [
            self._recommendation(product, requirements)
            for product in ranked
        ]

        notes = []
        if requirements.min_budget is None and requirements.max_budget is None:
            notes.append("No budget was specified, so I prioritized relevance.")
        if requirements.category is None:
            notes.append(
                "I couldn't identify a catalogue category, so I searched using your keywords."
            )
        message = "Here are the best matches."
        if notes:
            message = f"{message} {' '.join(notes)}"
        return ShoppingChatResponse(
            status="success",
            message=message,
            requirements=requirements,
            recommendations=recommendations,
        )

    @classmethod
    def _relevance_score(
        cls, product: Product, requirements: ShoppingRequirements
    ) -> float:
        searchable_text = " ".join(
            (product.name, product.description or "", product.category, product.sku)
        ).casefold()
        keyword_matches = sum(
            1 for keyword in requirements.keywords if keyword.casefold() in searchable_text
        )
        preference_matches = sum(
            1
            for preference in requirements.preferences
            if preference.casefold() in searchable_text
        )

        score = 0.0
        if requirements.keywords:
            score += 4 * keyword_matches / len(requirements.keywords)
        if requirements.preferences:
            score += 3 * preference_matches / len(requirements.preferences)
        score += 2 * cls._budget_suitability(product.price, requirements)
        return score

    @staticmethod
    def _budget_suitability(
        price: Decimal, requirements: ShoppingRequirements
    ) -> float:
        product_price = float(price)
        minimum = (
            float(requirements.min_budget)
            if requirements.min_budget is not None
            else None
        )
        maximum = (
            float(requirements.max_budget)
            if requirements.max_budget is not None
            else None
        )
        if minimum is not None and maximum is not None:
            midpoint = (minimum + maximum) / 2
            half_range = (maximum - minimum) / 2
            if half_range == 0:
                return 1.0
            return max(0.0, 1 - abs(product_price - midpoint) / half_range)
        if maximum is not None:
            return max(0.0, 1 - product_price / maximum) if maximum else 1.0
        if minimum is not None:
            return min(1.0, minimum / product_price) if product_price else 1.0
        return 0.0

    @classmethod
    def _recommendation(
        cls,
        product: Product,
        requirements: ShoppingRequirements,
    ) -> ShoppingRecommendation:
        searchable_text = " ".join(
            (product.name, product.description or "", product.category, product.sku)
        ).casefold()
        reasons = []
        if requirements.category:
            reasons.append(f"Matches the {requirements.category} category")
        matched_keywords = [
            keyword
            for keyword in requirements.keywords
            if keyword.casefold() in searchable_text
        ]
        if matched_keywords:
            reasons.append(f"matches {', '.join(matched_keywords)}")
        matched_preferences = [
            preference
            for preference in requirements.preferences
            if preference.casefold() in searchable_text
        ]
        if matched_preferences:
            reasons.append(f"fits your preference for {', '.join(matched_preferences)}")
        if (
            requirements.min_budget is not None
            and requirements.max_budget is not None
        ):
            reasons.append(
                "is within your budget range of "
                f"₹{requirements.min_budget:,.0f} to "
                f"₹{requirements.max_budget:,.0f}"
            )
        elif requirements.max_budget is not None:
            reasons.append(
                f"is within your maximum budget of ₹{requirements.max_budget:,.0f}"
            )
        elif requirements.min_budget is not None:
            reasons.append(
                f"meets your minimum budget of ₹{requirements.min_budget:,.0f}"
            )
        reasons.append(f"has {product.stock_quantity} in stock")

        return ShoppingRecommendation(
            product_id=product.id,
            name=product.name,
            price=product.price,
            currency=product.currency,
            description=product.description,
            category=product.category,
            stock_quantity=product.stock_quantity,
            image_url=product.image_url,
            explanation="This product " + "; ".join(reasons) + ".",
        )
