import logging
import re
import threading
import time

from google import genai

from backend import config_manager, gemini_key_pool

logger = logging.getLogger(__name__)

TEST_PROMPT = "Respond with 'OK'."

_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{20,}")

_ROLE_MODEL = "model"
_ROLE_USER = "user"

# 429 (rate limit / quota) is NOT retried on the SAME key: a quota is a hard
# API-side limit, retrying it only burns more of the minute/token budget.
# Instead generate_chat_response() SWITCHES to the next key in the pool and,
# if every key is cooling, WAITS until quota returns (Faz 1: sonsuz bekleme).
# Only transient server-side capacity errors (5xx) get one bounded retry.
_RETRYABLE_CODES = {500, 502, 503}
_MAX_ATTEMPTS = 2
_RETRY_DELAYS = (1.5,)
# Bos yanit (bos metin) kurtarmasinin AZAMI TEKRAR SINIRI (F4): tum anahtarlar
# bos donerse uygulama sonsuz dongude kalmamali.
_EMPTY_RECOVERY_LIMIT = 3

# Kota bekleme dilimi (sn): bekleme kesik kesik yapilir, her dilimde iptal
# kontrolu calisir (uygulama kapanisi / proje degisimi en gec ~1 sn sonra aninda).
_WAIT_SLICE = 60.0

# --- iptal (Faz 1 API'si; baglantisi Faz 2'de kurulur) ---
# Nesil (generation) sayaci: cancel_waiting() bir sonraki bekleme dongusunu
# kapatir; yeni cagrilari etkilemez (bayrak yarisi yok).
_cancel_lock = threading.Lock()
_cancel_gen = 0


def cancel_waiting():
    """Kota bekleme dongusunu iptal eder (uygulama kapanisi / proje degisimi)."""
    global _cancel_gen
    with _cancel_lock:
        _cancel_gen += 1
    logger.info("Gemini kota beklemesi iptal istendi.")


def _cancel_token():
    with _cancel_lock:
        return _cancel_gen


def _interruptible_sleep(seconds, token):
    """Sureyi kesik kesik uyur; iptal edilirse True doner (uyanir uyanmaz)."""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if _cancel_token() != token:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.5, remaining))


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


def _build_generate_config(system_instruction=None, include_thinking=True, max_output_tokens=None):
    """`generate_content` için `GenerateContentConfig` üretir (F2).

    - `system_instruction`: varsa eklenir (Gemini rol listesinde `system` yoktur).
    - `max_output_tokens`: büyük çıktının kesilmemesi için yüksek tavan.
    - `thinking_config`: düşünme token bütçesi (varsayılan 0 = KAPALI). Düşünme
      token'ları çıktı bütçesini yiyip **boş yanıt** üretebildiği için kapatılır.

    `include_thinking=False` -> ThinkingConfig EKLENMEZ (model ThinkingConfig'i
    desteklemiyorsa güvenli geri dönüş için).

    `thinking_budget == 0` (KAPALI) iken thinking_config HIC GONDERILMEZ:
    gemini-3.5-flash-lite bu alanı istekte `400 INVALID_ARGUMENT` ile reddeder
    (FAZ C canli dogrulamasi). Butce 0 iken alanin kendisini gondermenin bir
    katkisi yok; bos-yanit korumasi zaten "dusunme token'i harcanmamasi" ile saglanir.
    """
    from google.genai import types

    kwargs = {
        "max_output_tokens": int(max_output_tokens or config_manager.get_max_output_tokens())
    }
    if system_instruction:
        kwargs["system_instruction"] = system_instruction
    budget = config_manager.gemini_thinking_budget()
    if include_thinking and budget:
        kwargs["thinking_config"] = types.ThinkingConfig(
            thinking_budget=budget
        )
    return types.GenerateContentConfig(**kwargs)


def _is_thinking_unsupported(exc):
    """Model `ThinkingConfig`'i desteklemiyorsa True (güvenli geri dönüş tetikler)."""
    code = getattr(exc, "code", None)
    text = (str(exc) + " " + str(getattr(exc, "details", "") or "")).lower()
    if code in (400, 422):
        # FAZ C: gemini-3.5-flash-lite thinking_config ile 400 dondurur ve
        # hata metninde "thinking" gecmez ("invalid argument"). Bu durumda da
        # ayarsiz yeniden deneme denenir (akip kirilmaz).
        if "thinking" in text:
            return True
        if "invalid argument" in text or "invalid_argument" in text:
            return True
    for needle in (
        "not supported",
        "unsupported",
        "unknown field",
        "unexpected",
        "cannot find field",
        "invalid json payload",
    ):
        if needle in text:
            return True
    return False


def _generate_with_retry(client, model, contents, system_instruction=None, max_output_tokens=None):
    """Call generate_content, retrying only transient 5xx errors once.

    Every SDK call below maps to exactly one HTTP request (the SDK is
    configured with no automatic retry). The returned dict carries an
    attempt log so the number of requests per user message is observable
    without ever logging the API key.

    F2: her çağrıya `max_output_tokens` + `thinking_config` uygulanır. Model
    ThinkingConfig'i desteklemiyorsa ayar OLMADAN bir kez daha denenir (akış
    kırılmaz).
    """
    last_error = None
    attempts = []
    include_thinking = True
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        if last_error is not None and _is_retryable(last_error):
            delay = _RETRY_DELAYS[min(attempt - 2, len(_RETRY_DELAYS) - 1)]
            logger.info("Gemini 5xx error (%s), retrying in %.1fs", _redact(last_error), delay)
            time.sleep(delay)
        try:
            kwargs = {}
            try:
                kwargs["config"] = _build_generate_config(
                    system_instruction,
                    include_thinking=include_thinking,
                    max_output_tokens=max_output_tokens,
                )
            except Exception:
                logger.debug(
                    "GenerateContentConfig oluşturulamadı; ayarsız deneniyor", exc_info=True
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
            if include_thinking and _is_thinking_unsupported(exc):
                # Model ThinkingConfig'i desteklemiyor: ayarsız tekrar dene.
                include_thinking = False
                continue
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


_FINISH_REASON_MAP = {
    "STOP": "stop",
    "MAX_TOKENS": "max_tokens",
    "SAFETY": "safety",
    "RECITATION": "recitation",
    "BLOCKLIST": "safety",
    "PROHIBITED_CONTENT": "safety",
    "SPII": "safety",
    "IMAGE_SAFETY": "safety",
    "MALFORMED_FUNCTION_CALL": "other",
    "OTHER": "other",
}


def _extract_text(response):
    """Yanıttan metni GÜVENLE çıkarır (F3).

    `response.text` erişimcisi metin parçası yoksa None dönebilir veya istisna
    atabilir (güvenlik filtresi / yalnız-düşünme yanıtı). Bu yüzden önce `.text`
    denenir; olmazsa `candidates[*].content.parts[*].text` elle toplanır.
    """
    if response is None:
        return ""
    try:
        text = response.text
        if text:
            return text
    except Exception:
        logger.debug("response.text okunamadı; parts taranıyor", exc_info=True)
    try:
        chunks = []
        for cand in getattr(response, "candidates", None) or []:
            content = getattr(cand, "content", None)
            for part in getattr(content, "parts", None) or []:
                piece = getattr(part, "text", None)
                if piece:
                    chunks.append(piece)
        return "".join(chunks)
    except Exception:
        return ""


def _finish_reason(response):
    """Yanıtın bitiş nedenini normalize eder (F3).

    Döner: "stop" | "max_tokens" | "safety" | "recitation" | "other" | "unknown".
    Birden çok aday varsa İLK aday baz alınır.
    """
    if response is None:
        return "unknown"
    try:
        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            return "unknown"
        raw = getattr(candidates[0], "finish_reason", None)
    except Exception:
        return "unknown"
    if raw is None:
        return "unknown"
    name = getattr(raw, "name", None) or str(raw)
    name = str(name).strip().upper()
    if not name or name.endswith("FINISH_REASON_UNSPECIFIED"):
        return "unknown"
    if name in _FINISH_REASON_MAP:
        return _FINISH_REASON_MAP[name]
    short = name.split(".")[-1]
    return _FINISH_REASON_MAP.get(short, "other")


def _classify_empty(finish_reason):
    """Boş yanıtın nedenini sınıflar (F3).

    Döner: "max_tokens" | "safety" | "recitation" | "empty".
    """
    if finish_reason == "max_tokens":
        return "max_tokens"
    if finish_reason in ("safety", "recitation"):
        return finish_reason
    return "empty"


def _bigger_output_budget(base):
    """MAX_TOKENS boş yanıt kurtarması için daha büyük çıktı bütçesi (F4).

    Taban değer ikiye katlanır; 262144 üst sınırı aşmaz. Taban geçersizse
    config varsayılına düşer.
    """
    try:
        base = int(base)
    except (TypeError, ValueError):
        base = 0
    if base <= 0:
        base = config_manager.MAX_OUTPUT_TOKENS_DEFAULT
    return min(base * 2, 262144)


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
        if not _extract_text(response):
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


def _make_client(api_key):
    """genai.Client uretimi (self-test bunu takar/degistirir)."""
    return genai.Client(api_key=api_key)


def _is_auth_error(exc):
    """Gecersiz anahtar (kota degil): sadece bu anahtari devre disi birakir."""
    code = getattr(exc, "code", None)
    details = str(getattr(exc, "details", "") or "")
    if code in (401, 403):
        return True
    if code == 400 and "API_KEY_INVALID" in details:
        return True
    return False


def _is_quota_or_rate_error(exc):
    """429 / quota / resource exhausted -> anahtar Kotada (gecilmeli, denenmemeli)."""
    code = getattr(exc, "code", None)
    details = str(getattr(exc, "details", "") or "")
    s = (str(exc) + " " + details).lower()
    if code == 429:
        return True
    for k in ("quotaexceeded", "rateexceeded", "resourceexhausted", "insufficient_quota", "quota exceeded", "rate limit", "resource exhausted"):
        if k in s:
            return True
    return False


def _base_fields(switch_count, waited, key_index, attempts_all):
    """Donus sozlesmesine eklenen izleme alanlari + istek logu."""
    return {
        "requests": len(attempts_all),
        "statuses": _statuses(attempts_all),
        "switch_count": switch_count,
        "waited": int(waited),
        "key_index": key_index,
    }


def _emit(on_event, kind, **fields):
    """Izleme olayi yayinlar (UI callback'i patlasa bile akis bozulmaz).

    Olay tipleri (Faz 2 — otonom izleme paneli):
      {"type": "all_cooling", "seconds": N, "total_keys": K}
      {"type": "switch", "from": A, "to": B, "reason": "quota"|"invalid"}
      {"type": "wait_done", "waited": N}
      {"type": "invalid", "index": K}
      {"type": "cancelled"}
    """
    if on_event is None:
        return
    try:
        on_event({"type": kind, **fields})
    except Exception:
        logger.debug("on_event callback failed", exc_info=True)


def generate_chat_response(messages, model=None, on_wait=None, on_event=None, critical=True):
    """Send a conversation (list of {"role", "content"}) to Gemini — HAVUZLU (Faz 1).

    Anahtar 429/quota yerse otomatik olarak siradaki anahtara GECER; tum
    anahtarlar doluysa kota donene dek BEKLER (sonsuz — iptal: cancel_waiting()).
    Tek API: promptlar yalnizca Gemini'den (gemini-3.5-flash-lite) uretilir.

    critical=True  (varsayilan): bugunku davranis — kota donene dek bekle.
    critical=False (arka plan cagrilar; MEMORY FAZ 2 damitmasi): hicbir kosulda
        sonsuz bekleme YAPMAZ. Anahtar yok/tumu kotada ise hemen
        {"success": False, "skipped": True} doner; uygulama akisi durmaz.

    on_wait(kalan_sure_sn, toplam_anahtar): bekleme dongusunde her dilimde cagrilir.
    on_event(olay: dict): canli izleme olaylari (Faz 2 — "OTONOM IZLEME"
        paneli). Tipler icin `_emit` dokumantasyonuna bakilir.

    Returns {"success": True, "text": ..., "requests": N, "statuses": [...],
             "switch_count": G, "waited": SN, "key_index": K}
    veya guvenli hata dict'i (ayni alanlar + "cancelled"/"skipped" olabilir).
    The API key is never included in returned data or logged.
    """
    if not messages:
        return {"success": False, "error": "No messages to send."}

    pool = gemini_key_pool.get_pool()
    if not pool.configured():
        if not critical:
            return {
                "success": False,
                "skipped": True,
                "error": "Gemini API key is not configured.",
            }
        return {"success": False, "error": "Gemini API key is not configured."}

    effective_model = model or config_manager.get_model()
    token = _cancel_token()
    attempts_all = []
    switch_count = 0
    waited = 0.0
    last_err = None
    key_index = 0
    last_index = 0          # son DENENEN anahtar sirasi (trace "A -> B")
    pending_reason = None   # "quota" | "invalid" (gecis trace'i icin)
    was_waiting = False     # bekleme sonrasi "devam edildi" trace'i icin
    empty_attempts = 0      # BOŞ YANIT kurtarma denemesi (F4; sinirli — sonsuz dongu yok)

    while True:
        if _cancel_token() != token:
            _emit(on_event, "cancelled", waited=int(waited))
            return {
                **_base_fields(switch_count, waited, key_index, attempts_all),
                "success": False,
                "cancelled": True,
                "error": "Request cancelled while waiting for API quota.",
            }

        key = pool.get_next_key()

        # ---- Tum anahtarlar kotada: kota donene dek BEKLE (sonsuz) ----
        if key is None:
            if not pool.configured():
                # Hic GECERLI anahtar yok (tumu gecersiz/bos): beklemenin anlami
                # yoktur -> hemen hata (sonsuz bekleme tuzagi yok).
                return {
                    **_base_fields(switch_count, waited, key_index, attempts_all),
                    "success": False,
                    "error": "Gemini API key is not configured or all keys are invalid.",
                }
            if not critical:
                # ARKA PLAN (kritik olmayan) cagri: bekleme YOK -> hemen don.
                # (Damıtma atlanır, ana akış hiç durmaz; sonraki adımda tekrar denenir.)
                return {
                    **_base_fields(switch_count, waited, key_index, attempts_all),
                    "success": False,
                    "skipped": True,
                    "error": "All Gemini keys are cooling (non-critical call skipped).",
                }
            wait = min(pool.next_available_in(), _WAIT_SLICE)
            wait = max(wait, 1.0)
            was_waiting = True
            _emit(
                on_event,
                "all_cooling",
                seconds=int(round(wait)),
                total_keys=pool.keys_count(),
            )
            if on_wait is not None:
                try:
                    on_wait(wait, pool.keys_count())
                except Exception:
                    logger.debug("on_wait callback failed", exc_info=True)
            if _interruptible_sleep(wait, token):
                continue  # iptal -> dongu basindaki kontrol dondurur
            waited += wait
            continue

        key_index = pool.position_of(key) or 1

        # Bekleme bittiyse ve simdi anahtar alinabildiyse: "devam ediliyor" olayi.
        if was_waiting:
            was_waiting = False
            _emit(on_event, "wait_done", waited=int(round(waited)))

        # Kota/gecersizlik sonrasi BASKA anahtara gecildiyse geciş trace'i.
        if pending_reason is not None and key_index != last_index:
            _emit(
                on_event,
                "switch",
                **{"from": last_index or key_index, "to": key_index, "reason": pending_reason},
            )
        pending_reason = None
        last_index = key_index

        # ---- Cagri ----
        try:
            client = _make_client(key)
            contents, system_instruction = _build_contents(messages)
            call = _generate_with_retry(
                client, effective_model, contents, system_instruction=system_instruction
            )
        except Exception as e:  # beklenmeyen (ag vs.)
            last_err = e
            call = None

        if call is not None:
            attempts_all.extend(call.get("attempts", []))

        base = _base_fields(switch_count, waited, key_index, attempts_all)

        if call is not None and call.get("ok"):
            if _cancel_token() != token:
                return {
                    **base,
                    "success": False,
                    "cancelled": True,
                    "error": "Request cancelled.",
                }
            pool.mark_ok(key)
            response = call["response"]
            text = _extract_text(response)
            finish = _finish_reason(response)
            logger.info(
                "Gemini chat request for %d message(s) took %d request(s): %s "
                "(key #%d, switches=%d, waited=%ds, finish=%s, text_len=%d)",
                len(contents),
                len(attempts_all),
                _statuses(attempts_all),
                key_index,
                switch_count,
                int(waited),
                finish,
                len(text),
            )
            if text:
                return {
                    **base,
                    "success": True,
                    "text": text,
                    "reason": "ok",
                    "finish_reason": finish,
                }

            # ---- BOŞ YANIT KURTARMA (F4) ----
            # Eski davranış: burada anında hata donerdi (anahtar DEGISMEZDI).
            # Artik: sinirli sayida siradaki anahtara GECILIR; MAX_TOKENS'ta once
            # AYNI anahtarla daha buyuk cikti butcesi denenir. Anahtar asla
            # kota/gecersiz SAYILMAZ.
            empty_reason = _classify_empty(finish)
            empty_attempts += 1
            logger.info(
                "Gemini empty response (finish=%s, key #%d, reason=%s, recovery %d/%d).",
                finish,
                key_index,
                empty_reason,
                empty_attempts,
                _EMPTY_RECOVERY_LIMIT,
            )
            if empty_attempts > _EMPTY_RECOVERY_LIMIT:
                # Tum anahtarlar bos dondu: kilitlenmeden net hata don.
                return {
                    **base,
                    "success": False,
                    "reason": empty_reason,
                    "finish_reason": finish,
                    "error": "Gemini returned an empty response.",
                }

            if empty_reason == "max_tokens":
                # MAX_TOKENS -> AYNI anahtari daha buyuk cikti butcesiyle dene.
                boosted = _bigger_output_budget(config_manager.get_max_output_tokens())
                try:
                    retry_call = _generate_with_retry(
                        _make_client(key),
                        effective_model,
                        contents,
                        system_instruction=system_instruction,
                        max_output_tokens=boosted,
                    )
                except Exception as exc:
                    retry_call = None
                    last_err = exc
                if retry_call is not None:
                    attempts_all.extend(retry_call.get("attempts", []))
                base = _base_fields(switch_count, waited, key_index, attempts_all)
                if retry_call is not None and retry_call.get("ok"):
                    retry_response = retry_call["response"]
                    retry_text = _extract_text(retry_response)
                    if retry_text:
                        pool.mark_ok(key)
                        logger.info(
                            "Gemini MAX_TOKENS recovered with bigger budget "
                            "(key #%d, budget=%d).",
                            key_index,
                            boosted,
                        )
                        return {
                            **base,
                            "success": True,
                            "text": retry_text,
                            "reason": "ok",
                            "finish_reason": _finish_reason(retry_response),
                        }
                # Hala bos -> asagidaki siradaki-anahtar gecisine gec.

            # Bos yanitta anahtar KOTA/GECSIZ SAYILMAZ; sadece siradakine gec.
            switch_count += 1
            pending_reason = "empty"
            continue

        # ---- Hata siniflandirma ----
        last_err = (call or {}).get("error") or last_err
        if last_err is None:
            return {**base, "success": False, "error": "Gemini request failed."}

        if _is_quota_or_rate_error(last_err):
            # KOTA / RATE LIMIT -> anahtari cooldown'a al, SIRADAKINE GEC.
            cooldown = pool.cooldown_for(key)
            pool.mark_rate_limited(key, cooldown)
            switch_count += 1
            pending_reason = "quota"
            logger.info(
                "Gemini key #%d hit quota; switching (cooldown ~%ds, total keys=%d).",
                key_index,
                cooldown,
                pool.keys_count(),
            )
            continue

        if _is_auth_error(last_err):
            # GECERSIZ ANAHTAR -> devre disi, diger anahtara gec (becermeyi bekleme).
            pool.mark_invalid(key)
            switch_count += 1
            pending_reason = "invalid"
            _emit(on_event, "invalid", index=key_index)
            continue

        # Anahtardan bagimsiz hata (400/404/bos yanit/5xx tukendi): BEKLEME, DON.
        logger.warning(
            "Gemini chat request failed (%s): %s",
            type(last_err).__name__,
            _redact(last_err),
        )
        return {**base, "success": False, "error": _friendly_error(last_err)}


def embed_text(text, model=None, critical=False):
    """Bir metni embedding vektörüne cevirir (MEMORY FAZ 3 — anlamsal arama).

    Havuzlu ve QUOTA-FARKINDA: `critical=False` (varsayilan) oldugu icin hicbir
    kosulda sonsuz beklemez. Kota/gecersiz anahtarlarda siradaki anahtara gecer;
    hicbir anahtar basaramazsa `{"success": False, "skipped": True, "error": ...}`
    doner. Vektor dict'i: {"success": True, "values": [...],
    "dim": N, "model": str, "switch_count": G} veya guvenli hata dict'i.
    """
    text = (text or "").strip()
    if not text:
        return {"success": False, "skipped": True, "error": "Empty text to embed."}

    pool = gemini_key_pool.get_pool()
    if not pool.configured():
        return {
            "success": False,
            "skipped": True,
            "error": "Gemini API key is not configured.",
        }

    effective_model = model or config_manager.get_embedding_model()
    switch_count = 0
    key_index = 0

    # Anahtar sayisi kadar sinirli deneme (sonsuz dongu/ikmal yok).
    for _ in range(max(1, pool.keys_count())):
        key = pool.get_next_key()
        if key is None:
            break
        key_index = pool.position_of(key) or 1
        try:
            client = _make_client(key)
            response = client.models.embed_content(
                model=effective_model, contents=[text]
            )
            values = _extract_embedding(response)
            if values:
                pool.mark_ok(key)
                return {
                    "success": True,
                    "values": values,
                    "dim": len(values),
                    "model": effective_model,
                    "switch_count": switch_count,
                }
            # Bos vektor: anahtari bozuk sayma, siradakine gec.
            switch_count += 1
            continue
        except Exception as exc:
            if _is_quota_or_rate_error(exc):
                pool.mark_rate_limited(key, pool.cooldown_for(key))
                switch_count += 1
                continue
            if _is_auth_error(exc):
                pool.mark_invalid(key)
                switch_count += 1
                continue
            logger.warning(
                "Gemini embed request failed (%s): %s", type(exc).__name__, _redact(exc)
            )
            return {
                "success": False,
                "skipped": True,
                "switch_count": switch_count,
                "error": _friendly_error(exc),
            }

    return {
        "success": False,
        "skipped": True,
        "switch_count": switch_count,
        "key_index": key_index,
        "error": "No Gemini key available for embedding (quota/invalid).",
    }


def _extract_embedding(response):
    """genai embed_content yanitindan ilk vektorun degerlerini cikarir."""
    try:
        embeddings = getattr(response, "embeddings", None)
        if not embeddings:
            return []
        first = embeddings[0]
        values = getattr(first, "values", None)
        if values is None:
            return []
        return [float(v) for v in values]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Offline self-test (gercek API anahtari / ag gerektirmez)
# ---------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, text):
        self.text = text


class _FakeEmbedding:
    def __init__(self, values):
        self.values = values


class _FakeEmbedResponse:
    def __init__(self, values):
        self.embeddings = [_FakeEmbedding(values)]


class _FakeAPIError(Exception):
    """google-genai hatalarinin code/details ozelluklerini taklit eder."""

    def __init__(self, code, details=""):
        super().__init__(details or "error")
        self.code = code
        self.details = details


class _FakePart:
    def __init__(self, text):
        self.text = text


class _FakeContent:
    def __init__(self, parts):
        self.parts = parts


class _FakeCandidate:
    def __init__(self, finish_reason, parts=None):
        self.finish_reason = finish_reason
        self.content = _FakeContent(parts or [])


class _FakeEnum:
    """SDK finish_reason enum'unu taklit eder (`.name` ozelligi)."""

    def __init__(self, name):
        self.name = name


class _FakeRichResponse:
    """finish_reason + candidates iceren yanit taklidi (F3 testleri icin).

    `.text` erisimi ya bos metin doner ya da istisna firlatir (parcacik yoksa).
    """

    def __init__(self, text=None, candidates=None, raise_text=False):
        self._text = text
        self.candidates = candidates or []
        self._raise = raise_text

    @property
    def text(self):
        if self._raise:
            raise ValueError("The `response.text` quick accessor requires the response to contain the first part or no parts.")
        return self._text


def _self_test():
    """Havuz gecisi / kota bekleme / iptal / gecersiz-anahtar senaryolari."""
    from backend import config_manager as cm
    from backend import gemini_key_pool as kp

    K1 = "AIzaFAKEY1AAAAAAAAAAAAAAAAA"
    K2 = "AIzaFAKEY2BBBBBBBBBBBBBBBBB"
    K3 = "AIzaFAKEY3CCCCCCCCCCCCCCCCC"

    # --- config'i gecici olarak sahte anahtarlarla calistir ---
    orig = (
        cm.get_gemini_api_keys,
        cm.get_gemini_api_key,
        globals()["_make_client"],
        globals()["_WAIT_SLICE"],
    )
    plan = {}       # key -> [( "ok", metin ) | ( "err", code, details )]
    cursor = {}

    def fake_factory(api_key):
        steps = plan.get(api_key) or []
        if not steps:
            raise AssertionError("plan yok: %r" % (api_key,))

        class _M:
            def generate_content(self, model=None, contents=None, **kw):
                i = cursor.get(api_key, 0)
                step = steps[min(i, len(steps) - 1)]
                cursor[api_key] = i + 1
                if step[0] == "ok":
                    return _FakeResponse(step[1])
                raise _FakeAPIError(step[1], step[2])

            def embed_content(self, model=None, contents=None, **kw):
                i = cursor.get(api_key, 0)
                step = steps[min(i, len(steps) - 1)]
                cursor[api_key] = i + 1
                if step[0] == "ok":
                    payload = step[1]
                    values = payload if isinstance(payload, list) else [1.0, 0.0]
                    return _FakeEmbedResponse(values)
                raise _FakeAPIError(step[1], step[2])

        class _C:
            models = _M()

        return _C()

    waits = {"n": 0}

    def on_wait_count(seconds, total):
        waits["n"] += 1

    try:
        cm.get_gemini_api_keys = lambda: list(plan.keys())
        cm.get_gemini_api_key = lambda: (list(plan.keys()) or [""])[0]
        globals()["_make_client"] = fake_factory
        globals()["_WAIT_SLICE"] = 0.2   # test hizi: bekleme dilimi kisa

        msgs = [{"role": "user", "content": "merhaba"}]
        events = []

        def on_event(e):
            events.append(e)

        # --- 1) kota gecisi: anahtar1 429 -> anahtar2 basari ---
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        plan.clear(); cursor.clear(); events.clear()
        plan[K1] = [("err", 429, "RESOURCE_EXHAUSTED: quota")]
        plan[K2] = [("ok", "ikinci anahtar basarili")]
        r = generate_chat_response(msgs, on_event=on_event)
        assert r["success"] is True, r
        assert r["switch_count"] >= 1, r
        assert 429 in r["statuses"], r
        assert r["key_index"] >= 1, r
        kinds = [e["type"] for e in events]
        assert "switch" in kinds, events
        sw = [e for e in events if e["type"] == "switch"][0]
        assert sw["reason"] == "quota" and sw["from"] == 1 and sw["to"] == 2, sw
        # anahtar1 cooldown'a girdi mi (uyarlanabilir: ~60 sn)
        with kp.get_pool()._lock:
            left = kp.get_pool()._cooldown_until.get(K1, 0) - time.time()
        assert 55 <= left <= 61, left
        print("[OK] 1) kota gecisi: 429 -> siradaki anahtar -> basari (+switch olayi)")

        # --- 2) TUM anahtarlar kotada -> bekle -> kota donunce devam ---
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        plan.clear(); cursor.clear()
        plan[K1] = [("err", 429, "quota exceeded"), ("ok", "kota dondu")]
        plan[K2] = [("err", 429, "quota exceeded"), ("ok", "kota dondu 2")]
        waits["n"] = 0

        def expire_cooldowns(seconds, total):
            waits["n"] += 1
            # "kota dondu" simulasyonu: cooldown'lari sil
            kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0

        r = generate_chat_response(msgs, on_wait=expire_cooldowns, on_event=on_event)
        assert r["success"] is True, r
        assert waits["n"] >= 1, waits
        assert r["waited"] >= 0.2, r        # bekleme gercekten yapildi
        assert r["switch_count"] >= 2, r    # iki anahtar da kota yedi
        kinds = [e["type"] for e in events]
        assert "all_cooling" in kinds, events
        assert "wait_done" in kinds, events
        print("[OK] 2) tumu kotada -> bekle -> kota donunce otomatik devam (+bekleme olaylari)")

        # --- 3) gecersiz anahtar -> devre disi -> diger anahtarla basari ---
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        plan.clear(); cursor.clear(); events.clear()
        plan[K1] = [("err", 400, "API_KEY_INVALID")]
        plan[K2] = [("ok", "gecersiz anahtar atlandi")]
        r = generate_chat_response(msgs, on_event=on_event)
        assert r["success"] is True, r
        assert K1 in kp.get_pool()._invalid, "invalid anahtar isaretlenmeli"
        assert r["switch_count"] >= 1, r
        kinds = [e["type"] for e in events]
        assert "invalid" in kinds, events
        inv = [e for e in events if e["type"] == "invalid"][0]
        assert inv["index"] == 1, inv
        sw = [e for e in events if e["type"] == "switch"]
        assert sw and sw[0]["reason"] == "invalid", events
        print("[OK] 3) gecersiz anahtar -> devre disi -> diger anahtarla basari (+invalid olayi)")
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0

        # --- 4) iptal: bekleme sirasinda cancel_waiting() ---
        plan.clear(); cursor.clear()
        plan[K1] = [("err", 429, "quota")]
        plan[K2] = [("err", 429, "quota")]
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        kp.get_pool().mark_rate_limited(K1, 3600)
        kp.get_pool().mark_rate_limited(K2, 3600)

        cancel_calls = {"n": 0}

        def cancel_once(seconds, total):
            if cancel_calls["n"] == 0:
                cancel_calls["n"] += 1
                cancel_waiting()

        t0 = time.time()
        r = generate_chat_response(msgs, on_wait=cancel_once)
        assert r.get("cancelled") is True, r
        assert r["success"] is False, r
        assert time.time() - t0 < 5, "iptal aninda olmali"
        print("[OK] 4) bekleme sirasinda cancel_waiting() -> aninda iptal")
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0

        # --- 5) hic anahtar yoksa hata ---
        plan.clear(); cursor.clear()
        cm.get_gemini_api_keys = lambda: []
        cm.get_gemini_api_key = lambda: ""
        r = generate_chat_response(msgs)
        assert r["success"] is False and "not configured" in r["error"], r
        print("[OK] 5) anahtar yok -> 'not configured' hatasi (bekleme yok)")

        # --- 6) bekleme iptal edilebilir mi (dilim kontrolu) ---
        token = _cancel_token()
        t0 = time.time()
        assert _interruptible_sleep(1.0, token) is False  # iptal yok -> sure dolu
        assert time.time() - t0 >= 0.9
        print("[OK] 6) _interruptible_sleep (kisa sure testi, ~1sn)")
        token = _cancel_token()
        cancel_waiting()
        t0 = time.time()
        assert _interruptible_sleep(10, token) is True   # iptal -> hemen uyan
        assert time.time() - t0 < 1
        print("[OK] 7) _interruptible_sleep -> iptalde aninda uyanis")

        # --- 8) critical=False: TUM anahtarlar kotada -> BEKLEMEYEN skipped ---
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        plan.clear(); cursor.clear()
        plan[K1] = [("ok", "x")]
        plan[K2] = [("ok", "y")]
        kp.get_pool().mark_rate_limited(K1, 3600)
        kp.get_pool().mark_rate_limited(K2, 3600)
        waits["n"] = 0
        t0 = time.time()
        r = generate_chat_response(msgs, on_wait=on_wait_count, critical=False)
        assert r["success"] is False and r.get("skipped") is True, r
        assert time.time() - t0 < 1.0, "critical=False BEKLEMEMELI"
        assert waits["n"] == 0, "critical=False'da on_wait hic cagrilamaz"
        print("[OK] 8) critical=False: tumu kotada -> beklemeden skipped")
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0

        # --- 9) critical=False + anahtar YOK -> skipped (kritikte eski davranis) ---
        cm.get_gemini_api_keys = lambda: []
        cm.get_gemini_api_key = lambda: ""
        r = generate_chat_response(msgs, critical=False)
        assert r["success"] is False and r.get("skipped") is True, r
        r = generate_chat_response(msgs, critical=True)
        assert r["success"] is False and "skipped" not in r, r
        print("[OK] 9) critical=False: anahtar yok -> skipped (kritikte eski davranis)")
        cm.get_gemini_api_keys = lambda: list(plan.keys())
        cm.get_gemini_api_key = lambda: (list(plan.keys()) or [""])[0]

        # --- 10) embed_text (MEMORY FAZ 3): kota -> siradaki anahtar -> vektor ---
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        plan.clear(); cursor.clear()
        plan[K1] = [("err", 429, "RESOURCE_EXHAUSTED: quota")]
        plan[K2] = [("ok", [0.5, 0.25, 0.75])]
        r = embed_text("kuş oyunu nasıl yapılır")
        assert r["success"] is True, r
        assert r["values"] == [0.5, 0.25, 0.75], r
        assert r["dim"] == 3, r
        assert r["switch_count"] >= 1, r
        print("[OK] 10) embed_text: kota -> siradaki anahtar -> vektor (+switch)")

        # --- 11) embed_text: TUM anahtarlar kotada -> BEKLEMEDEN skipped ---
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        plan.clear(); cursor.clear()
        plan[K1] = [("ok", [1.0])]
        plan[K2] = [("ok", [1.0])]
        kp.get_pool().mark_rate_limited(K1, 3600)
        kp.get_pool().mark_rate_limited(K2, 3600)
        t0 = time.time()
        r = embed_text("baska sorgu")
        assert r["success"] is False and r.get("skipped") is True, r
        assert time.time() - t0 < 1.0, "embed_text BEKLEMEMELI (critical=False)"
        print("[OK] 11) embed_text: tumu kotada -> beklemeden skipped")
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0

        # --- 12) embed_text: anahtar yok -> skipped; bos metin -> skipped ---
        cm.get_gemini_api_keys = lambda: []
        cm.get_gemini_api_key = lambda: ""
        r = embed_text("sorgu")
        assert r["success"] is False and r.get("skipped") is True, r
        assert embed_text("   ").get("skipped") is True
        print("[OK] 12) embed_text: anahtar yok / bos metin -> skipped")
        cm.get_gemini_api_keys = lambda: list(plan.keys())
        cm.get_gemini_api_key = lambda: (list(plan.keys()) or [""])[0]

        # --- 13) F2: max_output_tokens + thinking_config cagriya uygulaniyor ---
        orig_factory = globals()["_make_client"]
        captured = []

        class _RecM:
            def generate_content(self, model=None, contents=None, **kw):
                captured.append(kw.get("config"))
                return _FakeResponse("tamam")

        class _RecC:
            models = _RecM()

        o_budget, o_think = cm.get_max_output_tokens, cm.gemini_thinking_budget
        cm.get_max_output_tokens = lambda: 4096
        cm.gemini_thinking_budget = lambda: 0
        cm.get_gemini_api_keys = lambda: [K1]
        cm.get_gemini_api_key = lambda: K1
        globals()["_make_client"] = lambda api_key: _RecC()
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        try:
            msgs_sys = [
                {"role": "system", "content": "KURAL"},
                {"role": "user", "content": "merhaba"},
            ]
            r = generate_chat_response(msgs_sys)
            assert r["success"] is True, r
            assert captured and captured[0] is not None, "config gonderilmeli"
            cfg = captured[0]
            assert getattr(cfg, "max_output_tokens", None) == 4096, cfg
            # FAZ C: butce 0 (KAPALI) iken thinking_config HIC gonderilmez
            # (gemini-3.5-flash-lite bu alanla 400 dondurur).
            tc = getattr(cfg, "thinking_config", None)
            assert tc is None, ("butce 0 iken thinking_config gonderilmemeli", tc)
            assert getattr(cfg, "system_instruction", None), "system_instruction kaybolmamali"
            # Butce >0 iken alan gonderilir (destekleyen modeller icin).
            cm.gemini_thinking_budget = lambda: 512
            r2 = generate_chat_response(msgs_sys)
            assert r2["success"] is True, r2
            cfg2 = captured[-1]
            tc2 = getattr(cfg2, "thinking_config", None)
            assert tc2 is not None and getattr(tc2, "thinking_budget", None) == 512, cfg2
            print("[OK] 13) F2: butce 0 -> thinking_config YOK; butce>0 -> VAR")
        finally:
            cm.get_max_output_tokens = o_budget
            cm.gemini_thinking_budget = o_think
            globals()["_make_client"] = orig_factory

        # --- 14) F2: ThinkingConfig desteklenmezse AYARSIZ tekrar dener ---
        calls = {"n": 0, "configs": []}

        class _UnsupM:
            def generate_content(self, model=None, contents=None, **kw):
                calls["n"] += 1
                calls["configs"].append(kw.get("config"))
                cfg = kw.get("config")
                if cfg is not None and getattr(cfg, "thinking_config", None) is not None:
                    raise _FakeAPIError(
                        400, "Invalid JSON payload: Unknown name 'thinking_config'"
                    )
                return _FakeResponse("ayarsiz basarili")

        class _UnsupC:
            models = _UnsupM()

        o_think2 = cm.gemini_thinking_budget
        cm.gemini_thinking_budget = lambda: 512  # alan GONDERILSIN diye acik
        cm.get_gemini_api_keys = lambda: [K1]
        cm.get_gemini_api_key = lambda: K1
        globals()["_make_client"] = lambda api_key: _UnsupC()
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        try:
            r = generate_chat_response(msgs)
            assert r["success"] is True, r
            assert calls["n"] >= 2, calls
            first_cfg = calls["configs"][0]
            last_cfg = calls["configs"][-1]
            assert first_cfg is not None and getattr(first_cfg, "thinking_config", None) is not None, first_cfg
            assert last_cfg is not None and getattr(last_cfg, "thinking_config", None) is None, last_cfg
            print("[OK] 14) F2: thinking desteklenmezse ayarsiz tekrar dener (guvenli geri donus)")
        finally:
            cm.gemini_thinking_budget = o_think2
            globals()["_make_client"] = orig_factory

        # --- 14b) FAZ C: "invalid argument" (thinking gecmeyen 400) da ayarsiz
        #     yeniden deneme tetikler (gemini-3.5-flash-lite davranisi). ---
        calls_b = {"n": 0, "configs": []}

        class _InvArgM:
            def generate_content(self, model=None, contents=None, **kw):
                calls_b["n"] += 1
                calls_b["configs"].append(kw.get("config"))
                cfg = kw.get("config")
                if cfg is not None and getattr(cfg, "thinking_config", None) is not None:
                    raise _FakeAPIError(400, "Request contains an invalid argument.")
                return _FakeResponse("cevap")

        class _InvArgC:
            models = _InvArgM()

        cm.gemini_thinking_budget = lambda: 512
        globals()["_make_client"] = lambda api_key: _InvArgC()
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        try:
            r = generate_chat_response(msgs)
            assert r["success"] is True, r
            assert calls_b["n"] >= 2, calls_b
            last_b = calls_b["configs"][-1]
            assert last_b is not None and getattr(last_b, "thinking_config", None) is None, last_b
            print("[OK] 14b) F2: 'invalid argument' 400 -> thinking'siz tekrar dener")
        finally:
            cm.gemini_thinking_budget = o_think2
            globals()["_make_client"] = orig_factory

        # --- 15) F3: guvenli metin cikarma + finish_reason + bos yanit sinifi ---
        assert _extract_text(None) == ""
        assert _extract_text(_FakeRichResponse(text="abc")) == "abc"
        # .text istisna atarsa parts'tan toplanir (F3: korumasiz erisim YOK)
        r_raise = _FakeRichResponse(
            raise_text=True,
            candidates=[_FakeCandidate("STOP", [_FakePart("bir"), _FakePart("iki")])],
        )
        assert _extract_text(r_raise) == "biriki", _extract_text(r_raise)
        assert _extract_text(_FakeRichResponse(raise_text=True, candidates=[_FakeCandidate("SAFETY", [])])) == ""
        # finish_reason normalizasyonu (str + enum + on ekli)
        assert _finish_reason(_FakeRichResponse(candidates=[_FakeCandidate("STOP")])) == "stop"
        assert _finish_reason(_FakeRichResponse(candidates=[_FakeCandidate("MAX_TOKENS")])) == "max_tokens"
        assert _finish_reason(_FakeRichResponse(candidates=[_FakeCandidate("SAFETY")])) == "safety"
        assert _finish_reason(_FakeRichResponse(candidates=[_FakeCandidate(_FakeEnum("RECITATION"))])) == "recitation"
        assert _finish_reason(_FakeRichResponse(candidates=[_FakeCandidate("FinishReason.MAX_TOKENS")])) == "max_tokens"
        assert _finish_reason(_FakeRichResponse()) == "unknown"
        assert _finish_reason(None) == "unknown"
        # bos yanit siniflandirmasi
        assert _classify_empty("max_tokens") == "max_tokens"
        assert _classify_empty("safety") == "safety"
        assert _classify_empty("recitation") == "recitation"
        assert _classify_empty("stop") == "empty"
        print("[OK] 15) F3: _extract_text + _finish_reason + _classify_empty")

        # --- 16) F3: bos yanitta reason ALANI (anahtar gecisi YOK — F4'te gelecek) ---
        class _EmptyM:
            def __init__(self, finish):
                self._finish = finish

            def generate_content(self, model=None, contents=None, **kw):
                return _FakeRichResponse(text="", candidates=[_FakeCandidate(self._finish)])

        class _EmptyC:
            def __init__(self, finish):
                self.models = _EmptyM(finish)

        cm.get_gemini_api_keys = lambda: [K1]
        cm.get_gemini_api_key = lambda: K1
        globals()["_make_client"] = lambda api_key: _EmptyC("MAX_TOKENS")
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        r = generate_chat_response(msgs)
        assert r["success"] is False and r.get("reason") == "max_tokens", r
        assert r.get("finish_reason") == "max_tokens", r

        globals()["_make_client"] = lambda api_key: _EmptyC("SAFETY")
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        r = generate_chat_response(msgs)
        assert r["success"] is False and r.get("reason") == "safety", r

        globals()["_make_client"] = lambda api_key: _EmptyC("STOP")
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        r = generate_chat_response(msgs)
        assert r["success"] is False and r.get("reason") == "empty", r
        globals()["_make_client"] = orig_factory
        print("[OK] 16) F3: bos yanit reason ALANI (max_tokens/safety/empty siniflandirmasi)")

        # --- 17) F4: bos yanit -> ANAHTAR DEGISTIRME (kota/invalid isaretleme YOK) ---
        class _CondM:
            """bos_finish verilirse bos yanit, verilmezse metin ureten sahte istemci."""

            def __init__(self, bos_finish, text_value):
                self._bos_finish = bos_finish
                self._text = text_value

            def generate_content(self, model=None, contents=None, **kw):
                if self._bos_finish:
                    return _FakeRichResponse(text="", candidates=[_FakeCandidate(self._bos_finish)])
                return _FakeResponse(self._text)

        class _CondC:
            def __init__(self, bos_finish, text_value):
                self.models = _CondM(bos_finish, text_value)

        def two_keys_factory(api_key):
            if api_key == K1:
                return _CondC("SAFETY", None)      # bos (filtre)
            return _CondC(None, "k2 metni")        # ikinci anahtar basarili

        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        events.clear()
        cm.get_gemini_api_keys = lambda: [K1, K2]
        cm.get_gemini_api_key = lambda: K1
        globals()["_make_client"] = two_keys_factory
        r = generate_chat_response(msgs, on_event=on_event)
        assert r["success"] is True, r
        assert r.get("text") == "k2 metni", r
        assert r.get("switch_count", 0) >= 1, r
        kinds = [e["type"] for e in events]
        assert "switch" in kinds, events
        sw = [e for e in events if e["type"] == "switch"][0]
        assert sw.get("reason") == "empty", sw
        assert K1 not in kp.get_pool()._invalid, "bos yanit INVALID YAPMAMALI"
        with kp.get_pool()._lock:
            assert K1 not in kp.get_pool()._cooldown_until, "bos yanit COOLDOWN KOYMAMALI"
        globals()["_make_client"] = orig_factory
        print("[OK] 17) F4: bos yanit -> siradaki anahtar -> basari (+bos switch olayi; kota/invalid ISARETLEME YOK)")

        # --- 18) F4: MAX_TOKENS -> AYNI anahtar + BUYUK butce ile kurtarma ---
        boost_calls = []

        class _BoostM:
            def generate_content(self, model=None, contents=None, **kw):
                cfg = kw.get("config")
                budget = getattr(cfg, "max_output_tokens", None) if cfg is not None else None
                boost_calls.append(budget)
                if budget and budget > cm.get_max_output_tokens():
                    return _FakeRichResponse(
                        text="buyuk butceyle cevap",
                        candidates=[_FakeCandidate("STOP")],
                    )
                return _FakeRichResponse(text="", candidates=[_FakeCandidate("MAX_TOKENS")])

        class _BoostC:
            models = _BoostM()

        o_budget = cm.get_max_output_tokens
        cm.get_max_output_tokens = lambda: 4096
        cm.get_gemini_api_keys = lambda: [K1]
        cm.get_gemini_api_key = lambda: K1
        globals()["_make_client"] = lambda api_key: _BoostC()
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        try:
            r = generate_chat_response(msgs)
            assert r["success"] is True, r
            assert r.get("text") == "buyuk butceyle cevap", r
            assert r.get("reason") == "ok" and r.get("finish_reason") == "stop", r
            assert boost_calls and boost_calls[0] == 4096, boost_calls
            assert boost_calls[-1] > 4096, boost_calls
            print("[OK] 18) F4: MAX_TOKENS -> ayni anahtar + buyuk butce ile kurtarma")
        finally:
            cm.get_max_output_tokens = o_budget
            globals()["_make_client"] = orig_factory

        # --- 19) F4: TUM anahtarlarda bos -> SINIRLI deneme (kilitlenme YOK) ---
        call_count = {"n": 0}

        class _AlwaysEmptyM:
            def generate_content(self, model=None, contents=None, **kw):
                call_count["n"] += 1
                if call_count["n"] > 40:
                    raise AssertionError("SONSUZ DONGU: cagri sayisi asti")
                return _FakeRichResponse(text="", candidates=[_FakeCandidate("SAFETY")])

        class _AlwaysEmptyC:
            models = _AlwaysEmptyM()

        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0
        cm.get_gemini_api_keys = lambda: [K1, K2]
        cm.get_gemini_api_key = lambda: K1
        globals()["_make_client"] = lambda api_key: _AlwaysEmptyC()
        t0 = time.time()
        r = generate_chat_response(msgs)
        assert r["success"] is False, r
        assert r.get("reason") == "safety", r
        assert call_count["n"] <= 40, call_count
        assert time.time() - t0 < 10, "kurtarma KILITLENMEMELI"
        globals()["_make_client"] = orig_factory
        print("[OK] 19) F4: tumu bos -> SINIRLI deneme (kilitlenme/sonsuz dongu YOK)")

    finally:
        cm.get_gemini_api_keys = orig[0]
        cm.get_gemini_api_key = orig[1]
        globals()["_make_client"] = orig[2]
        globals()["_WAIT_SLICE"] = orig[3]
        kp.get_pool().clear_cooldown(); kp.get_pool()._index = 0

    print("[OK] gemini_client self-test gecti.")


if __name__ == "__main__":
    _self_test()

