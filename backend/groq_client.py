"""Groq (OpenAI-uyumlu) istemcisi.

AgentSpace'te Gemini YALNIZCA kritik isler icin kullanilir (OpenCode kodlama
promptu uretimi + embedding). **Kucuk/arka plan istekleri** (damitma; G2'de
casual sohbet) Groq'a kaydirilir ve boylece Gemini kotasi kritik ise saklanir.
Yonlendirme karari `backend/llm_router.py`'dedir; bu modul yalnizca ham Groq
cagrisini yapar.

Tasarim:
  - `chat()` normalize bir sozluk doner ve **ASLA istisna firlatmaz** (ag hatasi
    dahil; hepsi yutulur):
        {"success": True,  "text": ..., "model": ..., "status": 200}
        {"success": False, "error": ..., "status": int|None, "skipped": bool}
  - `skipped=True` yalnizca **anahtar yok** veya **429 (kota)** durumunda. Cagiran
    bu durumda Gemini fallback'ini uygulayip akisi kesintisiz surdurur (zarif
    bozulma; ozellik kapaliysa sistem eskisi gibi calisir).
  - 401 -> gecersiz anahtar (`skipped=False`); 403 -> WAF/izin (anahtar
    gecersiz SAYILMAZ); 5xx -> sinirli retry. User-Agent zorunlu (Cloudflare).
  - `json_mode=True` -> `response_format={"type": "json_object"}` (damitma icin).
  - Reasoning modelleri (varsayilan `openai/gpt-oss-120b`): kucuk `max_tokens`
    degerlerinde butceyi "dusunmeye" harcayip `content`'i BOS birakabilir. Bu
    yuzden (a) kucuk islerde `reasoning_effort="low"` gonderilir ve (b) 200
    yanitinda `content` bos gelirse butce buyutulup BIR kez daha denenir.

API anahtari hicbir zaman loglanmaz veya dondurulen veriye konmaz.
"""

import json
import logging
import time
import urllib.error
import urllib.request

from backend import config_manager

logger = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1/chat/completions"
TEST_PROMPT = "Respond with 'OK'."

_DEFAULT_TIMEOUT = 60
_RETRYABLE_STATUS = {500, 502, 503, 504}
_MAX_ATTEMPTS = 2
_RETRY_DELAYS = (1.5,)

# Groq API'si Cloudflare arkasinda; Python urllib'in varsayilan User-Agent'i
# engelleniyor (403, Cloudflare error 1010). Bu baslik olmadan TUM cagrilar 403
# alir. Anlamli bir User-Agent gondermek zorunludur.
_USER_AGENT = "AgentSpace/1.0"

# Reasoning yetenegi olan (dusunme tokenlari ureten) model aileleri. `reasoning_effort`
# yalnizca bunlara gonderilir; diger modellerde parametre 400'e yol acabilir.
_REASONING_MODEL_HINTS = ("gpt-oss", "qwen", "deepseek-r1", "reasoning")

# Bilinen-gecersiz anahtar isaretcisi (zarif bozulma): 401/403 alinan anahtar
# burada tutulur; ayni anahtar tekrar denenmez. Kullanici yeni bir anahtar
# girdiginde isaret eslesmez ve Groq yeniden denenir. Yalnizca RAM'de tutulur.
_invalid_key_marker = None


def is_configured():
    """Groq API anahtari tanimli ve (son bilinen duruma gore) gecerli mi?"""
    key = (config_manager.get_groq_api_key() or "").strip()
    if not key:
        return False
    if _invalid_key_marker is not None and _invalid_key_marker == key:
        return False
    return True


def get_model():
    """Kullanilacak Groq modeli (config'ten; yoksa varsayilan)."""
    m = (config_manager.get_groq_model() or "").strip()
    return m or config_manager.GROQ_MODEL_DEFAULT


def get_groq_api_key():
    """Geriye donuk uyumluluk: config'teki Groq API anahtari."""
    return config_manager.get_groq_api_key()


def get_groq_model():
    """Geriye donuk uyumluluk: kullanilacak Groq modeli (fallback'li)."""
    return get_model()


def _build_messages(messages):
    out = []
    for m in messages or []:
        if isinstance(m, dict):
            role = m.get("role", "user")
            content = m.get("content", "")
        else:
            role = "user"
            content = str(m)
        if role not in ("user", "assistant", "system"):
            role = "user"
        out.append({"role": role, "content": content or ""})
    return out


def _supports_reasoning(model):
    """Model 'dusunme' tokenlari uretiyor mu? (reasoning_effort guvenli mi?)"""
    m = (model or "").lower()
    return any(h in m for h in _REASONING_MODEL_HINTS)


def _extract_content(raw):
    """OpenAI-uyumlu yanit govdesinden metni cikarir (bozuksa "")."""
    try:
        data = json.loads(raw)
    except Exception:
        return ""
    try:
        return data["choices"][0]["message"]["content"] or ""
    except Exception:
        return ""


def _retry_after(headers):
    """429 yanitindaki Retry-After basligini saniye olarak okur (yoksa None)."""
    if not headers:
        return None
    try:
        ra = headers.get("Retry-After")
    except Exception:
        ra = None
    if ra:
        try:
            return float(ra)
        except (TypeError, ValueError):
            return None
    return None


def _post(url, body, key, timeout):
    """Tek HTTP POST. (status, raw_text, headers) doner.

    Yalnizca **ag** hatasinda `urllib.error.URLError` firlatir (cagiran yakalar).
    HTTP hata kodlari (4xx/5xx) istisna DEGIL, `status` olarak doner.
    """
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        return e.code, raw, dict(e.headers or {})


def chat(
    messages,
    *,
    model=None,
    api_key=None,
    temperature=0.2,
    max_tokens=800,
    json_mode=False,
    reasoning_effort=None,
    timeout=_DEFAULT_TIMEOUT,
):
    """Groq chat completion (OpenAI-uyumlu). Normalize dict doner.

    `skipped=True`: anahtar yok veya 429 (kota) -> cagiran Gemini fallback'ine
    gecer. `api_key` verilirse config yerine o kullanilir (baglanti testi icin).
    `reasoning_effort` ("low"/"medium"/"high") yalnizca reasoning destekli
    modellere gonderilir; kucuk islerde maliyeti/hizi iyilestirir.
    """
    key = (api_key or config_manager.get_groq_api_key() or "").strip()
    if not key:
        return {
            "success": False,
            "skipped": True,
            "status": None,
            "error": "Groq API key is not configured.",
        }
    if not messages:
        return {
            "success": False,
            "skipped": False,
            "status": None,
            "error": "No messages to send.",
        }

    mdl = (model or get_model()).strip()
    body = {
        "model": mdl,
        "messages": _build_messages(messages),
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if reasoning_effort and _supports_reasoning(mdl):
        body["reasoning_effort"] = reasoning_effort

    last_error = "Groq request failed."
    status = None
    expanded = False  # reasoning butcesi tuketildiyse butceyi bir kez buyuttuk mu?
    for attempt in range(_MAX_ATTEMPTS):
        if attempt:
            time.sleep(_RETRY_DELAYS[min(attempt - 1, len(_RETRY_DELAYS) - 1)])
        try:
            status, raw, headers = _post(GROQ_BASE_URL, body, key, timeout)
        except urllib.error.URLError as e:
            status = None
            last_error = "Groq network error: %s" % (getattr(e, "reason", e),)
            continue
        except Exception as e:  # beklenmeyen -> akisi kirmadan hata don
            status = None
            last_error = "Groq request error: %s" % type(e).__name__
            continue

        if 200 <= status < 300:
            # Baska bir anahtarla basarili olduysa onceki gecersizlik isaretini temizle.
            if globals().get("_invalid_key_marker"):
                globals()["_invalid_key_marker"] = None
            text = _extract_content(raw)
            if not text and not expanded:
                # Reasoning modeli kucuk max_tokens'ta butceyi dusunmeye harcayip
                # `content`'i bos birakmis olabilir: butceyi buyutup BIR kez dene.
                expanded = True
                body["max_tokens"] = max(int(body.get("max_tokens") or 0) * 4, 512)
                continue
            if not text:
                return {
                    "success": False,
                    "skipped": False,
                    "status": status,
                    "error": "Groq returned an empty response.",
                }
            return {"success": True, "text": text, "model": mdl, "status": status}

        if status == 429:
            ra = _retry_after(headers)
            return {
                "success": False,
                "skipped": True,
                "status": status,
                "error": "Groq rate limit (429)%s."
                % (" — retry ~%ds" % int(ra) if ra else ""),
            }

        if status == 401:
            # Gelecekte ayni anahtari tekrar denememek icin isaretle (bkz. is_configured).
            globals()["_invalid_key_marker"] = key
            return {
                "success": False,
                "skipped": False,
                "status": status,
                "error": "Groq API key is invalid.",
            }

        if status == 403:
            # 403 genelde anahtar degil WAF/izin kaynaklidir (orn. Cloudflare 1010).
            # Anahtari GECERSIZ isaretlemeyiz; sonraki isteklerde yeniden denenebilir.
            return {
                "success": False,
                "skipped": False,
                "status": status,
                "error": "Groq request forbidden (HTTP 403).",
            }

        if status in _RETRYABLE_STATUS and attempt < _MAX_ATTEMPTS - 1:
            last_error = "Groq server error (HTTP %d)." % status
            continue

        # Diger 4xx/5xx (400, 404, ...): yeniden denemek anlamsiz -> hemen don.
        return {
            "success": False,
            "skipped": False,
            "status": status,
            "error": "Groq request failed (HTTP %s)." % status,
        }

    return {"success": False, "skipped": False, "status": status, "error": last_error}


def generate_chat_completion(messages, model=None, temperature=0.2, max_tokens=800):
    """Geriye donuk uyumluluk sarmalayicisi (bkz. `chat`)."""
    return chat(messages, model=model, temperature=temperature, max_tokens=max_tokens)


def test_connection(api_key=None, model=None):
    """Groq baglanti testi. {"success": bool, "text"/"error": ...} doner."""
    key = (api_key or config_manager.get_groq_api_key() or "").strip()
    if not key:
        return {"success": False, "error": "Groq API key is empty"}
    res = chat(
        [{"role": "user", "content": TEST_PROMPT}],
        model=model,
        api_key=key,
        temperature=0.1,
        max_tokens=64,
        reasoning_effort="low",
        timeout=30,
    )
    if res.get("success"):
        return {"success": True, "text": res.get("text", ""), "model": res.get("model")}
    return {"success": False, "error": res.get("error", "unknown error")}


# ---------------------------------------------------------------------------
# Self-test (offline, API gerektirmez): python -m backend.groq_client
# ---------------------------------------------------------------------------


def _self_test():
    failures = 0

    orig_post = globals()["_post"]
    orig_key = config_manager.get_groq_api_key
    orig_model = config_manager.get_groq_model
    seen = {"bodies": [], "calls": 0}

    def _set_key(k):
        config_manager.get_groq_api_key = lambda: k

    try:
        # 1) Anahtar yok -> skipped (cagiran Gemini'ye duser).
        _set_key("")
        r = chat([{"role": "user", "content": "hi"}])
        if r.get("success") or not r.get("skipped"):
            failures += 1
            print("[groq] FAIL: anahtar yok -> skipped beklenir:", r)

        _set_key("gsk_test_key_1234567890")

        # 2) Basarili yanit + json_mode govdeye yansimali.
        def _ok(url, body, key, timeout):
            seen["calls"] += 1
            seen["bodies"].append(body)
            return 200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {}

        globals()["_post"] = _ok
        r = chat([{"role": "user", "content": "hi"}], json_mode=True)
        if not r.get("success") or r.get("text") != "OK":
            failures += 1
            print("[groq] FAIL: basarili yanit beklenirdi:", r)
        if seen["bodies"][-1].get("response_format", {}).get("type") != "json_object":
            failures += 1
            print("[groq] FAIL: json_mode govdeye yansimadi")

        # 3) 429 -> skipped=True + status=429 (kota).
        globals()["_post"] = lambda u, b, k, t: (429, "{}", {"Retry-After": "12"})
        r = chat([{"role": "user", "content": "hi"}])
        if r.get("success") or not r.get("skipped") or r.get("status") != 429:
            failures += 1
            print("[groq] FAIL: 429 -> skipped beklenir:", r)

        # 4) 401 -> gecersiz anahtar (skipped=False) + anahtar isaretlenir.
        globals()["_post"] = lambda u, b, k, t: (401, "{}", {})
        r = chat([{"role": "user", "content": "hi"}])
        if r.get("success") or r.get("skipped") or r.get("status") != 401:
            failures += 1
            print("[groq] FAIL: 401 -> invalid beklenir:", r)

        # 4b) 401 alinan anahtar artik "yapilandirilmis" sayilmaz (tekrar denenmez);
        #     farkli bir anahtar girilirse yeniden denenebilir olur.
        if is_configured():
            failures += 1
            print("[groq] FAIL: 401 sonrasi anahtar gecersiz sayilmali")
        _set_key("gsk_baska_gecerli_gorunen_anahtar")
        if not is_configured():
            failures += 1
            print("[groq] FAIL: yeni anahtar girilince yeniden denenmeli")
        _set_key("gsk_test_key_1234567890")
        globals()["_post"] = _ok
        chat([{"role": "user", "content": "hi"}])
        if not is_configured():
            failures += 1
            print("[groq] FAIL: basarili cagri isareti temizlemeli")

        # 4c) 403 -> WAF/izin (Cloudflare): anahtar GECERSIZ sayilmaz.
        globals()["_post"] = lambda u, b, k, t: (403, "error code: 1010", {})
        r = chat([{"role": "user", "content": "hi"}])
        if r.get("success") or r.get("skipped") or r.get("status") != 403:
            failures += 1
            print("[groq] FAIL: 403 -> forbidden beklenir:", r)
        if not is_configured():
            failures += 1
            print("[groq] FAIL: 403 anahtari gecersiz isaretlememeli")

        # 5) 5xx -> sinirli retry (tam _MAX_ATTEMPTS kez denenir).
        seq = {"i": 0}

        def _500(url, body, key, timeout):
            seq["i"] += 1
            return 500, "{}", {}

        globals()["_post"] = _500
        r = chat([{"role": "user", "content": "hi"}])
        if r.get("success") or seq["i"] != _MAX_ATTEMPTS:
            failures += 1
            print("[groq] FAIL: 5xx retry davranisi:", r, seq)

        # 6) Ag hatasi -> istisna yutulur, success=False.
        def _boom(url, body, key, timeout):
            raise urllib.error.URLError("no route to host")

        globals()["_post"] = _boom
        r = chat([{"role": "user", "content": "hi"}])
        if r.get("success") or "network" not in (r.get("error") or "").lower():
            failures += 1
            print("[groq] FAIL: ag hatasi yutulmadi:", r)

        # 7) Kalici bos yanit -> success=False (butce buyutulup bir kez denenir).
        calls = {"n": 0}

        def _always_empty(u, b, k, t):
            calls["n"] += 1
            return 200, json.dumps({"choices": []}), {}

        globals()["_post"] = _always_empty
        r = chat([{"role": "user", "content": "hi"}], max_tokens=16)
        if r.get("success"):
            failures += 1
            print("[groq] FAIL: bos yanit success olmamali:", r)
        if calls["n"] != 2:
            failures += 1
            print("[groq] FAIL: bos content butceyi buyutup 1 kez tekrar denemeli:", calls)

        # 7b) Reasoning modeli ilk denemede bos, buyutulmus butcede dolu -> success.
        seq2 = {"n": 0}

        def _empty_then_ok(u, b, k, t):
            seq2["n"] += 1
            if seq2["n"] == 1:
                return 200, json.dumps({"choices": [{"message": {"content": ""}}]}), {}
            return 200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {}

        globals()["_post"] = _empty_then_ok
        r = chat([{"role": "user", "content": "hi"}], max_tokens=16)
        if not r.get("success") or r.get("text") != "OK":
            failures += 1
            print("[groq] FAIL: bos content sonrasi butce buyutulunce basarili olmali:", r)

        # 7c) reasoning_effort YALNIZCA reasoning destekli modelde gonderilir.
        captured_bodies = []

        def _capture(u, b, k, t):
            captured_bodies.append(dict(b))
            return 200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {}

        globals()["_post"] = _capture
        chat([{"role": "user", "content": "hi"}], model="openai/gpt-oss-120b", reasoning_effort="low")
        chat([{"role": "user", "content": "hi"}], model="some-plain-model", reasoning_effort="low")
        if captured_bodies[0].get("reasoning_effort") != "low":
            failures += 1
            print("[groq] FAIL: reasoning modeline reasoning_effort gonderilmeli:", captured_bodies[0])
        if "reasoning_effort" in captured_bodies[1]:
            failures += 1
            print("[groq] FAIL: duz modele reasoning_effort gonderilmemeli:", captured_bodies[1])

        # 8) GERCEK _post: User-Agent basligi zorunlu (Cloudflare aksi halde 403/1010).
        captured = {}

        class _FakeResp:
            status = 200
            headers = {}

            def read(self):
                return json.dumps(
                    {"choices": [{"message": {"content": "OK"}}]}
                ).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def _fake_urlopen(req, timeout=None):
            captured["headers"] = dict(getattr(req, "headers", {}) or {})
            return _FakeResp()

        globals()["_post"] = orig_post
        orig_urlopen = urllib.request.urlopen
        urllib.request.urlopen = _fake_urlopen
        try:
            _post(GROQ_BASE_URL, {"model": "m", "messages": []}, "gsk_x", 5)
        finally:
            urllib.request.urlopen = orig_urlopen
        if _USER_AGENT not in list(captured.get("headers", {}).values()):
            failures += 1
            print("[groq] FAIL: User-Agent basligi gonderilmeli:", captured)
    finally:
        globals()["_post"] = orig_post
        globals()["_invalid_key_marker"] = None
        config_manager.get_groq_api_key = orig_key
        config_manager.get_groq_model = orig_model

    if failures:
        raise SystemExit("groq_client self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] groq_client self-test gecti.")


if __name__ == "__main__":
    _self_test()
