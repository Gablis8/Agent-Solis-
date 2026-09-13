import logging

from openai import (
    APIConnectionError,
    APIStatusError,
    AuthenticationError,
    NotFoundError,
    OpenAI,
    PermissionDeniedError,
    RateLimitError,
)

from backend import config_manager

logger = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"

TEST_PROMPT = "Respond with 'OK'."

_ROLE_ASSISTANT = "assistant"
_ROLE_SYSTEM = "system"
_ROLE_USER = "user"


def _make_client(api_key):
    """Build a Groq client (OpenAI-compatible endpoint).

    The OpenAI SDK sends a User-Agent that Groq's CDN (Cloudflare) accepts;
    raw urllib requests get blocked with HTTP 403 (error code 1010).
    """
    return OpenAI(api_key=api_key, base_url=GROQ_BASE_URL, max_retries=2)


def _build_messages(messages):
    """Convert [(role, content)] into the OpenAI/Groq chat messages format.

    Groq uses "assistant" where Gemini used "model"; unknown roles fall
    back to "user". A "system" role (orchestrator kurallari) is passthrough.
    """
    out = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else _ROLE_USER
        if role == "model":
            role = _ROLE_ASSISTANT
        if role not in (_ROLE_USER, _ROLE_ASSISTANT, _ROLE_SYSTEM):
            role = _ROLE_USER
        text = message.get("content") if isinstance(message, dict) else str(message)
        out.append({"role": role, "content": text or ""})
    return out


def _extract_text(response):
    try:
        return response.choices[0].message.content or ""
    except Exception:
        return ""


def _status_code(exc):
    return getattr(exc, "status_code", None)


def _friendly_error(exc, model):
    """Map a Groq SDK exception to a safe, user-understandable message.

    Never includes the API key.
    """
    if isinstance(exc, AuthenticationError):
        return "Groq API key is invalid. Please re-enter your API key."
    if isinstance(exc, PermissionDeniedError):
        return (
            "Groq permission denied. The model '%s' may be restricted on your "
            "account or your credits are exhausted. Enable it at "
            "https://console.groq.com/settings/limits or check "
            "https://console.groq.com/settings/usage." % model
        )
    if isinstance(exc, NotFoundError):
        return "Groq model not found: %s. Check the configured model name." % model
    if isinstance(exc, RateLimitError):
        return "Groq rate limit exceeded. Wait about a minute, then try again."
    if isinstance(exc, APIConnectionError):
        return "Could not reach the Groq API. Check your internet connection and try again."
    if isinstance(exc, APIStatusError):
        return "Groq API request failed (HTTP %s)." % exc.status_code
    return "Groq API request failed. Check your internet connection and try again."


def test_connection(api_key, model=None):
    if not api_key or not api_key.strip():
        return {"success": False, "error": "API key is empty"}

    effective_model = (model or config_manager.get_groq_model()).strip()
    client = _make_client(api_key.strip())

    try:
        response = client.chat.completions.create(
            model=effective_model,
            messages=[{"role": _ROLE_USER, "content": TEST_PROMPT}],
        )
        logger.info("Groq connection test succeeded for model %s", effective_model)
        if not _extract_text(response):
            return {"success": False, "error": "Empty response from Groq API."}
        return {
            "success": True,
            "model": effective_model,
            "requests": 1,
            "statuses": [200],
        }
    except Exception as e:
        logger.warning("Groq connection test failed (%s)", type(e).__name__)
        return {"success": False, "error": _friendly_error(e, effective_model)}


def generate_chat_response(messages, model=None):
    """Send a conversation (list of {"role", "content"}) to Groq.

    Returns {"success": True, "text": ..., "requests": N, "statuses": [...]}
    or a safe error dict (with requests/statuses on failure too).
    The API key is never included in returned data or logged.
    """
    if not messages:
        return {"success": False, "error": "No messages to send."}

    api_key = config_manager.get_api_key()
    if not api_key:
        return {"success": False, "error": "Groq API key is not configured."}

    effective_model = (model or config_manager.get_groq_model()).strip()
    client = _make_client(api_key)

    try:
        response = client.chat.completions.create(
            model=effective_model,
            messages=_build_messages(messages),
        )
        text = _extract_text(response)
        if not text:
            return {"success": False, "error": "Groq returned an empty response."}
        return {"success": True, "text": text, "requests": 1, "statuses": [200]}
    except Exception as e:
        logger.warning("Groq chat request failed (%s)", type(e).__name__)
        code = _status_code(e)
        base = {}
        if code is not None:
            base = {"requests": 1, "statuses": [code]}
        return {**base, "success": False, "error": _friendly_error(e, effective_model)}