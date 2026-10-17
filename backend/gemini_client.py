import logging
import re
import time

from google import genai

from backend import config_manager, gemini_key_pool

logger = logging.getLogger(__name__)

TEST_PROMPT = "Respond with 'OK'."

_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{20,}")

_ROLE_MODEL = "model"
_ROLE_USER = "user"

# 429 (rate limit / quota) is NOT retried: a quota is a hard API-side limit,
# retrying it only burns more of the minute/token budget. Only transient
# server-side capacity errors (5xx) get one bounded retry.
_RETRYABLE_CODES = {500, 502, 503}
_MAX_ATTEMPTS = 2
_RETRY_DELAYS = (1.5,)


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
        return "Gemini rate limit exceeded. Wait about a minute, then try again."
    if code in (500, 502, 503):
        return "Gemini service is temporarily unavailable. Please try again later."
    return "Gemini API request failed. Check your internet connection and try again."


def _is_retryable(exc):
    code = getattr(exc, "code", None)
    return code in _RETRYABLE_CODES


def _statuses(attempts):
    """Safe status signature of every HTTP request made for one call."""
    return [attempt.get("status") for attempt in attempts]


def _generate_with_retry(client, model, contents, system_instruction=None):
    """Call generate_content, retrying only transient 5xx errors once.

    Every SDK call below maps to exactly one HTTP request (the SDK is
    configured with no automatic retry). The returned dict carries an
    attempt log so the number of requests per user message is observable
    without ever logging the API key.
    """
    last_error = None
    attempts = []
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        if last_error is not None:
            delay = _RETRY_DELAYS[attempt - 2]
            logger.info("Gemini 5xx error (%s), retrying in %.1fs", _redact(last_error), delay)
            time.sleep(delay)
        try:
            kwargs = {}
            if system_instruction:
                from google.genai import types

                kwargs["config"] = types.GenerateContentConfig(
                    system_instruction=system_instruction
                )
            response = client.models.generate_content(
                model=model, contents=contents, **kwargs
            )
            attempts.append({"status": 200, "type": "ok"})
            return {"ok": True, "response": response, "attempts": attempts}
        except Exception as exc:
            last_error = exc
            attempts.append(
                {
                    "status": getattr(exc, "code", None),
                    "type": type(exc).__name__,
                }
            )
            if not _is_retryable(exc):
                break
    return {"ok": False, "error": last_error, "attempts": attempts}


def _build_contents(messages):
    """Convert [(role, content)] into the google-genai contents format.

    The SDK requires {"role", "parts": [{"text"}]}; the older
    {"role", "content"} shape fails pydantic validation before any request
    is sent. `system` rolündeki mesajlar ayrıştırılıp `system_instruction`
    olarak döndürülür (Gemini rol listesinde system yoktur).
    """
    system_parts = []
    contents = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else _ROLE_USER
        text = message.get("content") if isinstance(message, dict) else str(message)
        if role == "system":
            if text:
                system_parts.append(text)
            continue
        if role not in (_ROLE_USER, _ROLE_MODEL):
            role = _ROLE_USER
        contents.append({"role": role, "parts": [{"text": text or ""}]})
    return contents, "\n\n".join(system_parts)


def test_connection(api_key, model=None):
    if not api_key or not api_key.strip():
        return {"success": False, "error": "API key is empty"}

    effective_model = model or config_manager.get_model()

    try:
        client = genai.Client(api_key=api_key.strip())
        call = _generate_with_retry(client, effective_model, TEST_PROMPT)
        logger.info(
            "Gemini connection test: %d request(s), statuses=%s",
            len(call["attempts"]),
            _statuses(call["attempts"]),
        )
        if not call["ok"]:
            raise call["error"]
        response = call["response"]
        if response is None or not response.text:
            return {"success": False, "error": "Empty response from Gemini API"}
        return {
            "success": True,
            "model": effective_model,
            "requests": len(call["attempts"]),
            "statuses": _statuses(call["attempts"]),
        }
    except Exception as e:
        logger.warning(
            "Gemini connection test failed (%s): %s",
            type(e).__name__,
            _redact(e),
        )
        return {"success": False, "error": _friendly_error(e)}


def generate_chat_response(messages, model=None):
    """Send a conversation (list of {"role", "content"}) to Gemini.

    Returns {"success": True, "text": ..., "requests": N, "statuses": [...]}
    or a safe error dict (with requests/statuses on failure too).
    The API key is never included in returned data or logged.
    """
    if not messages:
        return {"success": False, "error": "No messages to send."}

    api_key = config_manager.get_gemini_api_key()
    if not api_key:
        return {"success": False, "error": "Gemini API key is not configured."}

    effective_model = model or config_manager.get_model()

    call = None
    try:
        client = genai.Client(api_key=api_key)
        contents, system_instruction = _build_contents(messages)
        call = _generate_with_retry(
            client, effective_model, contents, system_instruction=system_instruction
        )
        logger.info(
            "Gemini chat request for %d message(s) took %d request(s): %s",
            len(contents),
            len(call["attempts"]),
            _statuses(call["attempts"]),
        )
        base = {
            "requests": len(call["attempts"]),
            "statuses": _statuses(call["attempts"]),
        }
        if not call["ok"]:
            raise call["error"]
        response = call["response"]
        if response is None or not response.text:
            return {**base, "success": False, "error": "Gemini returned an empty response."}
        return {**base, "success": True, "text": response.text}
    except Exception as e:
        logger.warning(
            "Gemini chat request failed (%s): %s",
            type(e).__name__,
            _redact(e),
        )
        if call is not None:
            return {
                **{
                    "requests": len(call["attempts"]),
                    "statuses": _statuses(call["attempts"]),
                },
                "success": False,
                "error": _friendly_error(e),
            }
        return {"success": False, "error": _friendly_error(e)}

def _is_quota_or_rate_error(exc):
    code = getattr(exc, "code", None)
    details = str(getattr(exc, "details", "") or "")
    s = (str(exc) + " " + details).lower()
    if code == 429:
        return True
    for k in ("quotaexceeded", "rateexceeded", "resourceexhausted", "insufficient_quota", "quota exceeded", "rate limit", "resource exhausted"):
        if k in s:
            return True
    return False


def generate_chat_response_with_pool(messages, model=None):
    if not messages:
        return {"success": False, "error": "No messages to send."}
    pool = gemini_key_pool.get_pool()
    keys = pool._keys() if hasattr(pool, "_keys") else []
    total = len(keys) or (1 if config_manager.get_gemini_api_key() else 0)
    attempts_all = []
    last_err = None
    for _ in range(max(1, total) if total else 1):
        key = pool.get_next_key()
        if not key:
            break
        try:
            client = genai.Client(api_key=key)
            contents, system_instruction = _build_contents(messages)
            call = _generate_with_retry(client, model or config_manager.get_model(), contents, system_instruction=system_instruction)
            attempts_all.extend(call.get("attempts", []))
            if call.get("ok"):
                pool.mark_ok(key)
                return {"success": True, "text": call["response"].text, "requests": len(attempts_all), "statuses": _statuses(attempts_all)}
            last_err = call.get("error")
            if _is_quota_or_rate_error(last_err):
                pool.mark_rate_limited(key, 90)
                continue
            break
        except Exception as e:
            last_err = e
            if _is_quota_or_rate_error(e):
                pool.mark_rate_limited(key, 90)
                continue
            break
    if last_err:
        return {"success": False, "error": _friendly_error(last_err), "requests": len(attempts_all), "statuses": _statuses(attempts_all)}
    return {"success": False, "error": "No available Gemini API key"}
