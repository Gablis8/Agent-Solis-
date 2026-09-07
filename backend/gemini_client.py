import logging
import re
import time

from google import genai

from backend import config_manager

logger = logging.getLogger(__name__)

TEST_PROMPT = "Respond with 'OK'."

_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{20,}")

_ROLE_MODEL = "model"
_ROLE_USER = "user"

# Gemini returns these codes during transient overload/rate conditions;
# a short retry with backoff usually succeeds without bothering the user.
_RETRYABLE_CODES = {429, 500, 502, 503}
_MAX_ATTEMPTS = 3
_RETRY_DELAYS = (1.0, 2.0)


def _redact(text):
    return _KEY_PATTERN.sub("[REDACTED]", str(text))


def _friendly_error(exc):
    """Map a Gemini/HTTP exception to a safe, user-understandable message.

    Never includes the API key. The internal reason is logged separately.
    """
    code = getattr(exc, "code", None)
    details = str(getattr(exc, "details", "") or "")
    if code == 400 and "API_KEY_INVALID" in details:
        return "Gemini API key is invalid. Please re-enter your API key."
    if code == 400:
        return "Gemini rejected the request. The message or model configuration may be invalid."
    if code in (401, 403):
        return "Gemini authorization failed. Check your API key."
    if code == 404:
        return "Gemini model not found. Check the configured model name."
    if code == 429:
        return "Gemini rate limit exceeded. Please try again later."
    if code in (500, 502, 503):
        return "Gemini service is temporarily unavailable. Please try again later."
    return "Gemini API request failed. Check your internet connection and try again."


def _is_retryable(exc):
    code = getattr(exc, "code", None)
    return code in _RETRYABLE_CODES


def _generate_with_retry(client, model, contents):
    """Call generate_content, retrying transient 429/5xx errors with backoff.

    Raises the last exception if all attempts fail.
    """
    last_error = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        if last_error is not None:
            delay = _RETRY_DELAYS[attempt - 2]
            logger.info("Gemini transient error (%s), retrying in %.1fs", _redact(last_error), delay)
            time.sleep(delay)
        try:
            return client.models.generate_content(model=model, contents=contents)
        except Exception as exc:
            last_error = exc
            if not _is_retryable(exc):
                break
    raise last_error


def _build_contents(messages):
    """Convert [(role, content)] into the google-genai contents format.

    The SDK requires {"role", "parts": [{"text"}]}; the older
    {"role", "content"} shape fails pydantic validation before any request
    is sent.
    """
    contents = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else _ROLE_USER
        if role not in (_ROLE_USER, _ROLE_MODEL):
            role = _ROLE_USER
        text = message.get("content") if isinstance(message, dict) else str(message)
        contents.append({"role": role, "parts": [{"text": text or ""}]})
    return contents


def test_connection(api_key, model=None):
    if not api_key or not api_key.strip():
        return {"success": False, "error": "API key is empty"}

    effective_model = model or config_manager.get_model()

    try:
        client = genai.Client(api_key=api_key.strip())
        response = _generate_with_retry(client, effective_model, TEST_PROMPT)
        if response is None or not response.text:
            return {"success": False, "error": "Empty response from Gemini API"}
        return {"success": True, "model": effective_model}
    except Exception as e:
        logger.warning(
            "Gemini connection test failed (%s): %s",
            type(e).__name__,
            _redact(e),
        )
        return {"success": False, "error": _friendly_error(e)}


def generate_chat_response(messages, model=None):
    """Send a conversation (list of {"role", "content"}) to Gemini.

    Returns {"success": True, "text": ...} or a safe error dict.
    The API key is never included in returned data or logged.
    """
    if not messages:
        return {"success": False, "error": "No messages to send."}

    api_key = config_manager.get_api_key()
    if not api_key:
        return {"success": False, "error": "Gemini API key is not configured."}

    effective_model = model or config_manager.get_model()

    try:
        client = genai.Client(api_key=api_key)
        response = _generate_with_retry(client, effective_model, _build_contents(messages))
        if response is None or not response.text:
            return {"success": False, "error": "Gemini returned an empty response."}
        return {"success": True, "text": response.text}
    except Exception as e:
        logger.warning(
            "Gemini chat request failed (%s): %s",
            type(e).__name__,
            _redact(e),
        )
        return {"success": False, "error": _friendly_error(e)}