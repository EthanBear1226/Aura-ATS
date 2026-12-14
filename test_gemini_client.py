from unittest.mock import Mock, patch

import pytest

from gemini_client import GeminiModel, genai


pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def gateway_environment(monkeypatch):
    monkeypatch.setenv("RESUME_MODEL_BASE_URL", "https://models.example.test/v1")
    monkeypatch.setattr(genai, "api_key", "synthetic-key")


def test_gateway_request_uses_bearer_header_and_json_mode():
    response = Mock()
    response.status_code = 200
    response.json.return_value = {
        "choices": [{"message": {"content": "{\"name\":\"Candidate\"}"}}]
    }
    with patch("gemini_client.requests.post", return_value=response) as post:
        result = GeminiModel("internal-model").generate_content(
            "resume prompt", generation_config={"response_mime_type": "application/json"},
        )
    assert result.text == '{"name":"Candidate"}'
    post.assert_called_once_with(
        "https://models.example.test/v1/chat/completions",
        headers={"Authorization": "Bearer synthetic-key"},
        json={"model": "internal-model", "messages": [{"role": "user", "content": "resume prompt"}],
              "response_format": {"type": "json_object"}},
        timeout=(5, 20), allow_redirects=False,
    )
    response.raise_for_status.assert_called_once_with()


def test_gateway_response_without_text_is_rejected():
    response = Mock()
    response.status_code = 200
    response.json.return_value = {"choices": []}
    with patch("gemini_client.requests.post", return_value=response):
        with pytest.raises(ValueError, match="did not contain text"):
            GeminiModel("internal-model").generate_content("prompt")


@pytest.mark.parametrize("key", [None, "ENC(unresolved)"])
def test_gateway_requires_a_resolved_key_before_network_access(monkeypatch, key):
    monkeypatch.setattr(genai, "api_key", key)
    with patch("gemini_client.requests.post") as post:
        with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
            GeminiModel("internal-model").generate_content("prompt")
    post.assert_not_called()


@pytest.mark.parametrize("url", ["", "https://generativelanguage.googleapis.com/v1beta"])
def test_missing_or_google_gateway_does_not_make_a_request(monkeypatch, url):
    monkeypatch.setenv("RESUME_MODEL_BASE_URL", url)
    with patch("gemini_client.requests.post") as post:
        with pytest.raises(RuntimeError, match="RESUME_MODEL_BASE_URL"):
            GeminiModel("internal-model").generate_content("prompt")
    post.assert_not_called()
