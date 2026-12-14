"""Resume model client using a configured OpenAI-compatible gateway."""

import argparse
import json
import os
from types import SimpleNamespace
from urllib.parse import urlsplit

import requests


class GeminiModel:
    def __init__(self, model_name):
        self.model_name = model_name

    def generate_content(self, prompt, generation_config=None):
        api_key = (genai.api_key or "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        if api_key.startswith("ENC("):
            raise RuntimeError("GEMINI_API_KEY is unresolved")
        base_url = os.getenv("RESUME_MODEL_BASE_URL", "").strip().rstrip("/")
        parsed = urlsplit(base_url)
        host = (parsed.hostname or "").rstrip(".")
        if (parsed.scheme != "https" or not host or parsed.username is not None
                or parsed.query or parsed.fragment or host == "googleapis.com"
                or host.endswith(".googleapis.com")):
            raise RuntimeError("RESUME_MODEL_BASE_URL must be a company HTTPS gateway")
        if not self.model_name:
            raise RuntimeError("RESUME_MODEL_ID is not configured")
        body = {"model": self.model_name, "messages": [{"role": "user", "content": prompt}]}
        if (generation_config or {}).get("response_mime_type") == "application/json":
            body["response_format"] = {"type": "json_object"}
        response = requests.post(
            base_url + "/chat/completions",
            headers={"Authorization": "Bearer " + api_key},
            json=body,
            timeout=(5, 20),
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise RuntimeError("Model gateway redirected the request")
        response.raise_for_status()
        try:
            text = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ValueError("Model gateway response did not contain text") from None
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Model gateway response did not contain text")
        return SimpleNamespace(text=text)


class GeminiClient:
    api_key = None
    GenerativeModel = GeminiModel

    @classmethod
    def configure(cls, api_key):
        cls.api_key = api_key


genai = GeminiClient


def check_connection():
    parser = argparse.ArgumentParser(description="Check the resume model credential in this environment.")
    parser.add_argument("--key-only", action="store_true", help="Check credential availability without calling a model.")
    args = parser.parse_args()

    import kms_setup

    print("KMS initialization:", "enabled" if kms_setup.initialized else "inactive")
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key or key.startswith("ENC("):
        print("GEMINI_API_KEY is missing or unresolved")
        return 1
    print("GEMINI_API_KEY is available in the process")
    if args.key_only:
        return 0
    genai.configure(api_key=key)
    try:
        result = GeminiModel(os.getenv("RESUME_MODEL_ID", "").strip()).generate_content(
            'Return this JSON object: {"ok": true}',
            generation_config={"response_mime_type": "application/json"},
        )
        if json.loads(result.text) != {"ok": True}:
            raise ValueError("Unexpected probe response")
    except requests.HTTPError as error:
        print("Gateway HTTP status:", error.response.status_code)
        return 1
    except RuntimeError as error:
        print(str(error))
        return 1
    except (requests.RequestException, ValueError) as error:
        print("Gateway check failed:", type(error).__name__)
        return 1
    print("Gateway JSON generation succeeded")
    return 0


if __name__ == "__main__":
    raise SystemExit(check_connection())
