from decimal import Decimal

from app.services.shopping_agent import RuleBasedRequirementExtractor


def test_extracts_category_budget_keywords_and_preferences():
    requirements = RuleBasedRequirementExtractor().extract(
        "Find me a laptop under ₹50,000 for programming.",
        ["Laptops", "Phones"],
    )

    assert requirements.category == "Laptops"
    assert requirements.min_budget is None
    assert requirements.max_budget == Decimal("50000")
    assert requirements.keywords == ["programming"]
    assert requirements.preferences == ["programming"]


def test_extracts_budget_range_and_detects_conflicting_limits():
    extractor = RuleBasedRequirementExtractor()

    requirements = extractor.extract(
        "Find a laptop between ₹20,000 and ₹50k",
        ["Laptops"],
    )
    conflict = extractor.extract(
        "Find a laptop above ₹60,000 under ₹50,000",
        ["Laptops"],
    )

    assert requirements.min_budget == Decimal("20000")
    assert requirements.max_budget == Decimal("50000")
    assert not requirements.budget_conflict
    assert conflict.budget_conflict


def test_unknown_category_is_left_for_keyword_search():
    requirements = RuleBasedRequirementExtractor().extract(
        "Find a camera for travel",
        ["Laptops", "Phones"],
    )

    assert requirements.category is None
    assert "camera" in requirements.keywords
    assert "travel" in requirements.keywords
