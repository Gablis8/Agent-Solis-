import json
import logging
import time
import urllib.error
import urllib.request

from backend import config_manager

logger = logging.getLogger(__name__)

OLLAMA_DEFAULT_HOST = "http://localhost:11434"
OLLAMA_DEFAULT_MODEL = "qwen3:14b"

TEST_PROMPT = "Respond with 'OK'."

# 5xx errors are transient server-side capacity problems; they get one
# bounded retry. Everything else (404, 400, connection refused, ...) is
# returned to the user immediately.
_RETRYABLE_CODES = {500, 502, 503}
_MAX_ATTEMPTS = 2
_RETRY_DELAYS = (1.5,)
_TIMEOUT = 120

_ROLE_ASSISTANT = "assistant"
_ROLE_USER = "user"


def _friendly_error(exc):
    """Map an Ollama/HTTP exception to a safe, user-understandable message."""
    if isinstance(exc, urllib.error.HTTPError):
        code = exc.code
        if code == 404:
            return (
                "Ollama model not found. Make sure Qwen3 14B is pulled "
                "(e.g. `ollama pull qwen3:14b`)."
            )
        if code in (400, 422):
            return "Ollama rejected the request. The message or model configuration may be invalid."
        return "Ollama request failed (HTTP %d). Check that the Ollama server is running." % code
    if isinstance(exc, (urllib.error.URLError, ConnectionError, TimeoutError, OSError)):
        return "Could not reach the local Ollama server. Make sure Ollama is running."
    return "Ollama request failed. Please try again."


def _is_retryable(exc):
    code = getattr(exc, "code", None)
    return code in _RETRYABLE_CODES


def _statuses(attempts):
    return [attempt.get("status") for attempt in attempts]


def _build_ollama_messages(messages):
    """Convert [(role, content)] into the Ollama /api/chat messages format.

    Ollama uses "assistant" where Gemini used "model"; unknown roles fall
    back to "user".
    """
    out = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else _ROLE_USER
        if role == "model":
            role = _ROLE_ASSISTANT
        if role not in (_ROLE_USER, _ROLE_ASSISTANT):
            role = _ROLE_USER
        text = message.get("content") if isinstance(message, dict) else str(message)
        out.append({"role": role, "content": text or ""})
    return out


def _chat_once(host, model, messages):
    body = json.dumps(
        {"model": model, "messages": messages, "stream": False}
    ).encode("utf-8")
    req = urllib.request.Request(
        host.rstrip("/") + "/api/chat",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _chat_with_retry(host, model, messages):
    """Call Ollama /api/chat, retrying only transient 5xx errors once.

    Returns {"ok": True, "payload": ...} or {"ok": False, "error": exc}.
    """
    last_error = None
    attempts = []
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        if last_error is not None:
            delay = _RETRY_DELAYS[attempt - 2]
            logger.info("Ollama 5xx error (%s), retrying in %.1fs", type(last_error).__name__, delay)
            time.sleep(delay)
        try:
            payload = _chat_once(host, model, messages)
            attempts.append({"status": 200, "type": "ok"})
            return {"ok": True, "payload": payload, "attempts": attempts}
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


def test_connection(host=None, model=None):
    effective_host = (host or config_manager.get_ollama_host()).strip()
    effective_model = (model or config_manager.get_ollama_model()).strip()

    try:
        call = _chat_with_retry(
            effective_host,
            effective_model,
            [{"role": _ROLE_USER, "content": TEST_PROMPT}],
        )
        logger.info(
            "Ollama connection test: %d request(s), statuses=%s",
            len(call["attempts"]),
            _statuses(call["attempts"]),
        )
        if not call["ok"]:
            raise call["error"]
        payload = call["payload"]
        text = (payload.get("message") or {}).get("content")
        if not text:
            return {"success": False, "error": "Empty response from Ollama server."}
        return {
            "success": True,
            "host": effective_host,
            "model": effective_model,
            "requests": len(call["attempts"]),
            "statuses": _statuses(call["attempts"]),
        }
    except Exception as e:
        logger.warning(
            "Ollama connection test failed (%s): %s",
            type(e).__name__,
            _friendly_error(e),
        )
        return {"success": False, "error": _friendly_error(e)}


def generate_chat_response(messages, model=None, host=None):
    """Send a conversation (list of {"role", "content"}) to a local Ollama model.

    Returns {"success": True, "text": ..., "requests": N, "statuses": [...]}
    or a safe error dict.
    """
    if not messages:
        return {"success": False, "error": "No messages to send."}

    effective_host = (host or config_manager.get_ollama_host()).strip()
    effective_model = (model or config_manager.get_ollama_model()).strip()

    call = _chat_with_retry(
        effective_host,
        effective_model,
        _build_ollama_messages(messages),
    )
    base = {
        "requests": len(call["attempts"]),
        "statuses": _statuses(call["attempts"]),
    }
    if not call["ok"]:
        return {**base, "success": False, "error": _friendly_error(call["error"])}

    payload = call["payload"]
    text = (payload.get("message") or {}).get("content")
    if not text:
        return {**base, "success": False, "error": "Ollama returned an empty response."}
    return {**base, "success": True, "text": text}