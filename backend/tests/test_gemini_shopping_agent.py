import json
import logging

import pytest
import requests

from app.services.gemini import GeminiRequirementExtractor


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        return None

    def json(self):
        return self.body


def _candidate(extracted):
    return {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": json.dumps(extracted)}],
                }
            }
        ]
    }


def test_gemini_extracts_requirements_using_configured_model_and_header(
    monkeypatch,
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-flash")
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return FakeResponse(
            _candidate(
                {
                    "category": "laptops",
                    "min_budget": None,
                    "max_budget": 50000,
                    "keywords": ["programming"],
                    "preferences": ["battery life"],
                }
            )
        )

    monkeypatch.setattr("app.services.gemini.requests.post", fake_post)

    requirements = GeminiRequirementExtractor().extract(
        "Find a laptop under 50000 for programming",
        ["Laptops", "Phones"],
    )

    assert captured["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-test-flash:generateContent"
    )
    assert captured["headers"] == {
        "x-goog-api-key": "test-key-not-a-real-credential"
    }
    assert captured["timeout"] == (3.05, 8.0)
    generation_config = captured["json"]["generationConfig"]
    assert "temperature" not in generation_config
    assert "topP" not in generation_config
    assert "topK" not in generation_config
    assert generation_config["maxOutputTokens"] == 1024
    assert generation_config["responseMimeType"] == "application/json"
    assert "responseSchema" in generation_config
    prompt_data = json.loads(
        captured["json"]["contents"][0]["parts"][0]["text"]
    )
    assert prompt_data == {
        "query": "Find a laptop under 50000 for programming",
        "categories": ["Laptops", "Phones"],
    }
    assert requirements.category == "Laptops"
    assert requirements.max_budget == 50000
    assert requirements.keywords == ["programming"]
    assert requirements.preferences == ["battery life"]


@pytest.mark.parametrize("configured_model", [None, "   "])
def test_gemini_uses_default_model_when_env_unset_or_blank(
    monkeypatch, configured_model
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-a-real-credential")
    if configured_model is None:
        monkeypatch.delenv("GEMINI_MODEL", raising=False)
    else:
        monkeypatch.setenv("GEMINI_MODEL", configured_model)
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return FakeResponse(
            _candidate(
                {
                    "category": "Laptops",
                    "min_budget": None,
                    "max_budget": 50000,
                    "keywords": ["programming"],
                    "preferences": [],
                }
            )
        )

    monkeypatch.setattr("app.services.gemini.requests.post", fake_post)

    requirements = GeminiRequirementExtractor().extract(
        "Find a laptop under 50000",
        ["Laptops", "Phones"],
    )

    assert captured["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-3.8-flash:generateContent"
    )
    generation_config = captured["json"]["generationConfig"]
    assert "temperature" not in generation_config
    assert generation_config["maxOutputTokens"] == 1024
    assert requirements.category == "Laptops"
    assert requirements.max_budget == 50000


def test_gemini_ignores_thought_parts_and_reads_json_output(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    def fake_post(url, **kwargs):
        assert url.endswith("/gemini-3.8-flash:generateContent")
        assert kwargs["headers"] == {
            "x-goog-api-key": "test-key-not-a-real-credential"
        }
        return FakeResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "Let me analyze..."},
                                {
                                    "text": json.dumps(
                                        {
                                            "category": "Laptops",
                                            "min_budget": None,
                                            "max_budget": 50000,
                                            "keywords": ["coding"],
                                            "preferences": ["portable"],
                                        }
                                    )
                                },
                            ]
                        }
                    }
                ]
            }
        )

    monkeypatch.setattr("app.services.gemini.requests.post", fake_post)

    requirements = GeminiRequirementExtractor().extract(
        "Find a portable laptop under 50000 for coding",
        ["Laptops", "Phones"],
    )

    assert requirements.category == "Laptops"
    assert requirements.max_budget == 50000
    assert requirements.keywords == ["coding"]
    assert requirements.preferences == ["portable"]


def test_missing_api_key_uses_local_extractor_without_http(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    def unexpected_request(*args, **kwargs):
        raise AssertionError(
            "Unexpected Gemini request with "
            f"{len(args)} positional and {len(kwargs)} keyword arguments"
        )

    monkeypatch.setattr("app.services.gemini.requests.post", unexpected_request)

    requirements = GeminiRequirementExtractor().extract(
        "Find a laptop under ₹50,000",
        ["Laptops", "Phones"],
    )

    assert requirements.category == "Laptops"
    assert requirements.max_budget == 50000


@pytest.mark.parametrize(
    "sensitive_value",
    [
        "email customer@example.com",
        "api_key=test-secret-value",
        "card 4111 1111 1111 1111",
    ],
)
def test_sensitive_query_uses_local_extractor_without_http(
    monkeypatch, sensitive_value
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-a-real-credential")

    def unexpected_request(*args, **kwargs):
        raise AssertionError(
            "Sensitive shopping input triggered an unexpected request with "
            f"{len(args)} positional and {len(kwargs)} keyword arguments"
        )

    monkeypatch.setattr("app.services.gemini.requests.post", unexpected_request)

    requirements = GeminiRequirementExtractor().extract(
        f"Find a laptop under 50000; {sensitive_value}",
        ["Laptops", "Phones"],
    )

    assert requirements.category == "Laptops"
    assert requirements.max_budget == 50000


def test_provider_failure_uses_local_extractor_without_logging_sensitive_data(
    monkeypatch, caplog
):
    api_key = "test-key-not-a-real-credential"
    query = "Find a laptop under 50000"
    monkeypatch.setenv("GEMINI_API_KEY", api_key)

    def failing_request(*args, **kwargs):
        assert args and kwargs
        raise requests.Timeout(f"{api_key} {query}")

    monkeypatch.setattr("app.services.gemini.requests.post", failing_request)
    caplog.set_level(logging.WARNING, logger="app.services.gemini")

    requirements = GeminiRequirementExtractor().extract(
        query,
        ["Laptops", "Phones"],
    )

    assert requirements.category == "Laptops"
    assert requirements.max_budget == 50000
    assert "Timeout" in caplog.text
    assert api_key not in caplog.text
    assert query not in caplog.text


def test_invalid_model_configuration_uses_local_extractor_without_request(
    monkeypatch,
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-a-real-credential")
    monkeypatch.setenv("GEMINI_MODEL", "../invalid-model")

    def unexpected_request(*args, **kwargs):
        raise AssertionError(
            "Unexpected Gemini request with "
            f"{len(args)} positional and {len(kwargs)} keyword arguments"
        )

    monkeypatch.setattr("app.services.gemini.requests.post", unexpected_request)

    requirements = GeminiRequirementExtractor().extract(
        "Find a laptop",
        ["Laptops"],
    )

    assert requirements.category == "Laptops"


def test_malformed_gemini_output_falls_back_to_local_extraction(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-a-real-credential")

    def malformed_response(*args, **kwargs):
        assert args and kwargs
        return FakeResponse({"candidates": []})

    monkeypatch.setattr(
        "app.services.gemini.requests.post",
        malformed_response,
    )

    requirements = GeminiRequirementExtractor().extract(
        "Find a laptop under ₹50,000",
        ["Laptops"],
    )

    assert requirements.category == "Laptops"
    assert requirements.max_budget == 50000
