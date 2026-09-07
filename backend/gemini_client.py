import logging
import re

from google import genai

from backend import config_manager

logger = logging.getLogger(__name__)

TEST_PROMPT = "Respond with 'OK'."

_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{20,}")


def _redact(text):
    return _KEY_PATTERN.sub("[REDACTED]", str(text))


def test_connection(api_key, model=None):
    if not api_key or not api_key.strip():
        return {"success": False, "error": "API key is empty"}

    effective_model = model or config_manager.get_model()

    try:
        client = genai.Client(api_key=api_key.strip())
        response = client.models.generate_content(
            model=effective_model,
            contents=TEST_PROMPT,
        )
        if response is None or not response.text:
            return {"success": False, "error": "Empty response from Gemini API"}
        return {"success": True, "model": effective_model}
    except Exception as e:
        logger.warning(
            "Gemini connection test failed (%s): %s",
            type(e).__name__,
            _redact(e),
        )
        return {"success": False, "error": "Gemini API connection failed"}