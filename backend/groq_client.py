import logging
import threading
import time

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

RATE_LIMIT_PARK_DELAYS = (30.0, 60.0, 60.0)
RATE_LIMIT_PARK_CAP = 180.0
AUTO_COOLDOWN_SPACING = 60.0

_ROLE_ASSISTANT = "assistant"
_ROLE_SYSTEM = "system"
_ROLE_USER = "user"

_retry_mode = config_manager.get_autonomous_mode()
_LAST_REQUEST_TS = 0.0
_REQUEST_SPACING_LOCK = threading.Lock()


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


def get_rate_limit_mode():
    """Current autonomous retry mode: config_manager.AUTONOMOUS_MODE_FULL or _SEMI."""
    return _retry_mode


def set_rate_limit_mode(mode):
    """Switch the 429 park-retry policy at runtime (no disk write).

    'full' -> unlimited parks (keeps working all day);
    'semi' -> bounded parks (3) then a safe stop.
    """
    global _retry_mode
    if mode in (config_manager.AUTONOMOUS_MODE_FULL, config_manager.AUTONOMOUS_MODE_SEMI):
        _retry_mode = mode
        return True
    return False


def _park_delay(base_delay, exc):
    """Resolve the sleep for a rate-limit park.

    Honors Groq's `retry-after` header when present, clamped to
    RATE_LIMIT_PARK_CAP so a broken header can never stall the app.
    """
    headers = getattr(exc, "headers", None)
    if isinstance(headers, dict):
        raw = headers.get("retry-after")
        if raw is not None:
            try:
                retry_after = float(raw)
            except (TypeError, ValueError):
                retry_after = 0.0
            if retry_after > 0:
                return min(max(base_delay, retry_after), RATE_LIMIT_PARK_CAP)
    return base_delay


def _throttle_request():
    """Enforce AUTO_COOLDOWN_SPACING between full-autonomy prompts.

    Only active in AUTONOMOUS_MODE_FULL; the spacer sleeps on the worker
    thread so the UI stays responsive. Prevents Groq rate limits by spacing
    consecutive prompts ~60s apart.
    """
    global _LAST_REQUEST_TS
    if get_rate_limit_mode() != config_manager.AUTONOMOUS_MODE_FULL or AUTO_COOLDOWN_SPACING <= 0:
        return
    with _REQUEST_SPACING_LOCK:
        now = time.monotonic()
        wait = AUTO_COOLDOWN_SPACING - (now - _LAST_REQUEST_TS)
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST_TS = time.monotonic()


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
    _throttle_request()

    attempts = []
    parks_done = 0
    last_error = None
    while True:
        try:
            response = client.chat.completions.create(
                model=effective_model,
                messages=_build_messages(messages),
            )
            text = _extract_text(response)
            statuses = attempts + [200]
            if not text:
                return {
                    "success": False,
                    "error": "Groq returned an empty response.",
                    "requests": len(attempts) + 1,
                    "statuses": statuses,
                }
            logger.info(
                "Groq chat succeeded after %d attempt(s).",
                len(attempts) + 1,
            )
            return {
                "success": True,
                "text": text,
                "requests": len(attempts) + 1,
                "statuses": statuses,
            }
        except RateLimitError as e:
            attempts.append(429)
            last_error = e
            if get_rate_limit_mode() != config_manager.AUTONOMOUS_MODE_FULL and parks_done >= len(RATE_LIMIT_PARK_DELAYS):
                break
            delay = RATE_LIMIT_PARK_DELAYS[min(parks_done, len(RATE_LIMIT_PARK_DELAYS) - 1)]
            delay = _park_delay(delay, e)
            parks_done += 1
            logger.info(
                "Groq rate limited (park %d/%s). Waiting %.1fs before retry.",
                parks_done,
                "unlimited" if get_rate_limit_mode() == config_manager.AUTONOMOUS_MODE_FULL
                else str(len(RATE_LIMIT_PARK_DELAYS)),
                delay,
            )
            time.sleep(delay)
        except Exception as e:
            attempts.append(_status_code(e) or 0)
            last_error = e
            logger.warning("Groq chat request failed (%s)", type(e).__name__)
            break

    return {
        "requests": len(attempts),
        "statuses": attempts,
        "success": False,
        "error": _friendly_error(last_error, effective_model),
    }