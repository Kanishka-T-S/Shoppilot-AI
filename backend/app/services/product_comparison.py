from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Product
from app.schemas import (
    ComparisonRow,
    ProductCompareResponse,
    ProductComparisonItem,
)
from app.services.gemini import GeminiComparisonExplainer

NOT_AVAILABLE = "Not available"

CATEGORY_SPEC_TEMPLATES: dict[str, tuple[str, ...]] = {
    "laptop": ("Processor", "RAM", "Storage", "Display", "Graphics", "Battery"),
    "laptops": ("Processor", "RAM", "Storage", "Display", "Graphics", "Battery"),
    "mobile": ("Processor", "RAM", "Storage", "Display", "Battery", "Camera"),
    "mobiles": ("Processor", "RAM", "Storage", "Display", "Battery", "Camera"),
    "smartphone": ("Processor", "RAM", "Storage", "Display", "Battery", "Camera"),
    "smartphones": ("Processor", "RAM", "Storage", "Display", "Battery", "Camera"),
    "furniture": ("Material", "Dimensions", "Weight", "Colour"),
}


def _format_money(price: Decimal, currency: str) -> str:
    if currency.upper() == "INR":
        return f"₹{price:,.2f}"
    return f"{currency.upper()} {price:,.2f}"


class ProductComparisonService:
    def __init__(
        self, explainer: GeminiComparisonExplainer | None = None
    ) -> None:
        self._explainer = explainer or GeminiComparisonExplainer()

    def compare(
        self,
        db: Session,
        product_ids: list[UUID],
        focus: str | None = None,
    ) -> ProductCompareResponse:
        rows = list(
            db.scalars(select(Product).where(Product.id.in_(product_ids))).all()
        )
        by_id = {product.id: product for product in rows}
        missing = [str(pid) for pid in product_ids if pid not in by_id]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product not found: {missing[0]}.",
            )

        ordered_products = [by_id[pid] for pid in product_ids]
        spec_keys = self._collect_spec_keys(ordered_products)

        comparison_items: list[ProductComparisonItem] = []
        for product in ordered_products:
            raw_specs = product.specifications or {}
            spec_lookup = {
                str(key).strip().casefold(): str(val).strip()
                for key, val in raw_specs.items()
                if str(key).strip() and val is not None and str(val).strip()
            }
            normalized_specs = {
                key: spec_lookup.get(key.casefold(), NOT_AVAILABLE)
                for key in spec_keys
            }
            comparison_items.append(
                ProductComparisonItem(
                    id=product.id,
                    sku=product.sku,
                    name=product.name,
                    description=product.description,
                    price=product.price,
                    category=product.category,
                    stock_quantity=product.stock_quantity,
                    in_stock=product.stock_quantity > 0,
                    image_url=product.image_url,
                    currency=product.currency,
                    specifications=normalized_specs,
                )
            )

        comparison_rows = self._build_comparison_rows(comparison_items, spec_keys)
        fallback_summary, fallback_trade_offs = self._deterministic_explanation(
            comparison_items, spec_keys, focus
        )

        products_payload: list[dict[str, Any]] = [
            {
                "id": str(item.id),
                "name": item.name,
                "category": item.category,
                "price": str(item.price),
                "currency": item.currency,
                "stock_quantity": item.stock_quantity,
                "in_stock": item.in_stock,
                "description": item.description or NOT_AVAILABLE,
                "specifications": item.specifications,
            }
            for item in comparison_items
        ]

        summary, trade_offs, source = self._explainer.explain(
            products_payload=products_payload,
            focus=focus,
            fallback_summary=fallback_summary,
            fallback_trade_offs=fallback_trade_offs,
        )

        return ProductCompareResponse(
            products=comparison_items,
            comparison_rows=comparison_rows,
            summary=summary,
            trade_offs=trade_offs,
            source=source,  # type: ignore[arg-type]
        )

    @staticmethod
    def _collect_spec_keys(products: list[Product]) -> list[str]:
        keys: list[str] = []
        seen_fold: set[str] = set()

        def add_key(candidate: str) -> None:
            cleaned = candidate.strip()
            if not cleaned:
                return
            folded = cleaned.casefold()
            if folded not in seen_fold:
                seen_fold.add(folded)
                keys.append(cleaned)

        for product in products:
            template = CATEGORY_SPEC_TEMPLATES.get(product.category.strip().casefold())
            if template:
                for key in template:
                    add_key(key)

        for product in products:
            if product.specifications:
                for key in product.specifications.keys():
                    add_key(str(key))

        return keys

    @staticmethod
    def _build_comparison_rows(
        items: list[ProductComparisonItem], spec_keys: list[str]
    ) -> list[ComparisonRow]:
        rows: list[ComparisonRow] = [
            ComparisonRow(
                key="price",
                label="Price",
                values={
                    str(item.id): _format_money(item.price, item.currency)
                    for item in items
                },
            ),
            ComparisonRow(
                key="category",
                label="Category",
                values={str(item.id): item.category for item in items},
            ),
            ComparisonRow(
                key="stock",
                label="Availability",
                values={
                    str(item.id): (
                        f"In stock ({item.stock_quantity})"
                        if item.in_stock
                        else "Out of stock"
                    )
                    for item in items
                },
            ),
            ComparisonRow(
                key="sku",
                label="SKU",
                values={str(item.id): item.sku for item in items},
            ),
        ]

        for spec_key in spec_keys:
            rows.append(
                ComparisonRow(
                    key=f"spec:{spec_key}",
                    label=spec_key,
                    values={
                        str(item.id): item.specifications.get(spec_key, NOT_AVAILABLE)
                        for item in items
                    },
                )
            )
        return rows

    @staticmethod
    def _deterministic_explanation(
        items: list[ProductComparisonItem],
        spec_keys: list[str],
        focus: str | None,
    ) -> tuple[str, list[str]]:
        trade_offs: list[str] = []
        cheapest = min(items, key=lambda item: item.price)
        most_expensive = max(items, key=lambda item: item.price)

        if cheapest.price == most_expensive.price:
            trade_offs.append(
                f"All {len(items)} compared products are priced identically at "
                f"{_format_money(cheapest.price, cheapest.currency)}."
            )
        else:
            diff = most_expensive.price - cheapest.price
            trade_offs.append(
                f"Lowest price: {cheapest.name} at "
                f"{_format_money(cheapest.price, cheapest.currency)} "
                f"({_format_money(diff, cheapest.currency)} less than {most_expensive.name})."
            )

        in_stock = [item for item in items if item.in_stock]
        out_of_stock = [item for item in items if not item.in_stock]
        if out_of_stock:
            names = ", ".join(item.name for item in out_of_stock)
            trade_offs.append(f"Currently out of stock: {names}.")
        else:
            highest_stock = max(items, key=lambda item: item.stock_quantity)
            trade_offs.append(
                f"All compared products are in stock; highest availability is "
                f"{highest_stock.name} ({highest_stock.stock_quantity} units)."
            )

        categories = list(dict.fromkeys(item.category for item in items))
        if len(categories) > 1:
            trade_offs.append(
                f"Spans multiple categories: {', '.join(categories)}."
            )

        differing_specs = [
            key
            for key in spec_keys
            if len({item.specifications.get(key, NOT_AVAILABLE) for item in items}) > 1
        ]
        if differing_specs:
            trade_offs.append(
                f"Key specification differences: {', '.join(differing_specs[:5])}."
            )
        elif spec_keys:
            trade_offs.append(
                "No differentiating technical specifications were recorded in the database."
            )

        best_in_stock = (
            min(in_stock, key=lambda item: item.price) if in_stock else None
        )
        summary_parts = [
            f"Comparing {len(items)} products ({', '.join(item.name for item in items)})."
        ]
        if best_in_stock is not None:
            summary_parts.append(
                f"Most affordable in-stock option is {best_in_stock.name} at "
                f"{_format_money(best_in_stock.price, best_in_stock.currency)}."
            )
        else:
            summary_parts.append("None of the compared products are currently in stock.")
        if focus and focus.strip():
            summary_parts.append(
                f"Comparison evaluated strictly from recorded catalogue data for '{focus.strip()}'."
            )
        return " ".join(summary_parts), trade_offs
