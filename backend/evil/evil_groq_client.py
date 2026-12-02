# -*- coding: utf-8 -*-
"""Evil Mode — Groq (OpenAI-uyumlu) istemcisi: GPT-OSS-120B.

Evil Mode'un ana modelidir. Agent Solis'in Gemini entegrasyonundan TAMAMEN
bagimsizdir: `gemini_client`'i import etmez, `gemini_api_key`'i kullanmaz.
Yalnizca `backend.evil.evil_config` uzerinden `evil_groq_api_key` /
`evil_groq_model` okur.

Tasarim:
  - `chat()` normalize bir sozluk doner ve **ASLA istisna firlatmaz** (ag
    hatasi dahil; hepsi yutulur — zarif bozulma):
        {"success": True,  "text", "model", "status", "usage", "duration_sn", "requests"}
        {"success": False, "error", "status", "skipped", "usage", "duration_sn", "requests"}
  - `skipped=True` yalnizca **anahtar yok** veya **429 (kota)** durumunda;
    cagiran (evil_engine) dönguyu `kota_bekliyor` durumuna alir.
  - 401 -> gecersiz anahtar; **403 -> WAF/izin engeli (anahtar gecersiz
    SAYILMAZ)**; 5xx -> sinirli retry; 400/404 -> hemen don. Hata mesajlarina
    yanit govdesinden kisa bir parca gomulur (teşhis kolayligi).
  - **User-Agent basligi ZORUNLUDUR** (Cloudflare 403/error 1010 tuzagi; bkz.
    git a10073a): bu baslik olmadan TUM cagrilar 403 ile engellenir.
  - Reasoning modelleri (gpt-oss-120b): kucuk max_tokens'ta butceyi "dusunmeye"
    harcayip `content`'i BOS birakabilir; `reasoning_effort="low"` + bos
    content'te butceyi buyutup BIR kez yeniden deneme yapilir.
  - `json_mode=True` -> `response_format={"type": "json_object"}`.
  - Her cagri `usage.jsonl`'a tek satir kayit (token/kota takibi, gereksinim §7).

API anahtari hicbir zaman loglanmaz veya dondurulen veriye konmaz.
"""

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

from backend.evil import evil_config

logger = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1/chat/completions"
TEST_PROMPT = "Respond with 'OK'."

_DEFAULT_TIMEOUT = 60
_RETRYABLE_STATUS = {500, 502, 503, 504}
_MAX_ATTEMPTS = 2
_RETRY_DELAYS = (1.5,)

# FIX-1 (rate limit): bir ic ic beklenebilecek azami sure. Groq daha uzun bir
# bekleme istiyorsa chat() pes edip `retry_after_sn` doner; dongu duzeyinde
# geri cekilme orada uygulanir.
_MAKS_BEKLEME_IC = 120.0
# Proaktif throttle: pencerede bu miktardan az kaldiysa istek BEKLETILIR
# (girdi + minimum cikti beklentisi = tahmini ihtiyac; TPM 8.000/dk siniriyla
# olculmus deger, bkz. plan/evil-mode/hata-duzeltme/00-INDEX.md).
_MIN_CIKTI_BEKLENTISI = 1500
# FIX-2: kesik yanitta (finish_reason=length) butce buyutme tavanı.
_MAX_OUTPUT_CEILING = 16384
# FIX-4 (Bug #10): usage.jsonl budama tetigi (bayt).
_USAGE_MAKS_BOYUT = 2 * 1024 * 1024

# Groq API'si Cloudflare arkasinda; urllib'in varsayilan User-Agent'i
# engelleniyor (403, Cloudflare error 1010). Bu baslik olmadan TUM cagrilar
# 403 alir — anlamlı bir User-Agent gondermek zorunludur (git a10073a).
_USER_AGENT = "Agent Solis/1.0"

# Reasoning yetenegi olan (dusunme tokenlari ureten) model aileleri.
# `reasoning_effort` yalnizca bunlara gonderilir; diger modellerde parametre
# 400'e yol acabilir.
_REASONING_MODEL_HINTS = ("gpt-oss", "qwen", "deepseek-r1", "reasoning")

# Bilinen-gecersiz anahtar isaretcisi (zarif bozulma): 401/403 alinan anahtar
# burada tutulur; ayni anahtar tekrar denenmez. Yalnizca RAM'de tutulur.
_invalid_key_marker = None


def is_configured():
    """Groq API anahtari tanimli ve (son bilinen duruma gore) gecerli mi?"""
    key = evil_config.get_evil_groq_api_key()
    if not key:
        return False
    if _invalid_key_marker is not None and _invalid_key_marker == key:
        return False
    return True


def get_model():
    """Kullanilacak Groq modeli (config'ten; varsayilan GPT-OSS-120B)."""
    return evil_config.get_evil_groq_model()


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


def _extract_usage(raw):
    """Yanittaki token kullanimini cikarir (yoksa bos sozluk)."""
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {}
    return {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
    }


def _extract_finish_reason(raw):
    """Yanitin finish_reason'ini cikarir (orn. 'stop' | 'length' | None)."""
    try:
        data = json.loads(raw)
        return (data.get("choices") or [{}])[0].get("finish_reason")
    except Exception:
        return None


def _supports_reasoning(model):
    """Model 'dusunme' tokenlari uretiyor mu? (reasoning_effort guvenli mi?)"""
    m = (model or "").lower()
    return any(h in m for h in _REASONING_MODEL_HINTS)


def _govde_parca(raw, uzunluk=120):
    """Hata mesajina gomebilmek icin yanit govdesinden kisa bir parca."""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if len(text) > uzunluk:
        text = text[: uzunluk - 3].rstrip() + "..."
    return text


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


# ---------------------------------------------------------------------------
# FIX-1: rate limit (TPM) takibi + 429 bekleme suresi cikarimi
# ---------------------------------------------------------------------------

def _sure_saniye(metin):
    """'12m57.599s' / '2m30s' / '45.5s' / '7' gibi sure metinlerini saniyeye cevirir."""
    text = str(metin or "").strip().lower()
    if not text:
        return None
    try:
        dakika = re.search(r"(\d+(?:\.\d+)?)\s*m", text)
        saniye = re.search(r"(\d+(?:\.\d+)?)\s*s", text)
        if not dakika and not saniye:
            return float(text)
        toplam = 0.0
        if dakika:
            toplam += float(dakika.group(1)) * 60
        if saniye:
            toplam += float(saniye.group(1))
        return toplam
    except Exception:
        return None


def _rate_limit(headers):
    """Groq hiz siniri basliklarini okur: kalan_token / kalan_istek / sifirlanma_sn."""
    out = {"kalan_token": None, "kalan_istek": None, "sifirlanma_sn": None}
    try:
        h = {str(k).lower(): v for k, v in (headers or {}).items()}

        def _tam(name):
            v = h.get(name)
            if v is None:
                return None
            try:
                return int(float(v))
            except Exception:
                return None

        out["kalan_token"] = _tam("x-ratelimit-remaining-tokens")
        out["kalan_istek"] = _tam("x-ratelimit-remaining-requests")
        out["sifirlanma_sn"] = _sure_saniye(h.get("x-ratelimit-reset-tokens"))
    except Exception:
        pass
    return out


# Son bilinen hiz siniri durumu (proaktif throttle icin; yalnizca RAM'de).
_son_rate_limit = {"kalan_token": None, "kalan_istek": None, "sifirlanma_sn": None}


def _rate_limit_kaydet(headers):
    """Yanit basliklarindaki hiz siniri durumunu kaydeder."""
    try:
        bilgi = _rate_limit(headers)
        if bilgi.get("kalan_token") is not None:
            _son_rate_limit["kalan_token"] = bilgi["kalan_token"]
            _son_rate_limit["sifirlanma_sn"] = bilgi.get("sifirlanma_sn")
        if bilgi.get("kalan_istek") is not None:
            _son_rate_limit["kalan_istek"] = bilgi["kalan_istek"]
    except Exception:
        pass


def _retry_after_saniye(headers, raw):
    """429'da bekleme suresini cikarir: Retry-After basligi veya govde metni.

    Govde ornekleri: "Please try again in 2m30s" / "try again in 45s".
    Bulunamazsa None.
    """
    ra = _retry_after(headers)
    if ra is not None:
        return max(0.0, float(ra))
    try:
        m = re.search(r"try again in ([\dms.\s]+)", str(raw or ""), re.I)
        if m:
            sure = _sure_saniye(m.group(1))
            if sure is not None:
                return max(0.0, float(sure))
    except Exception:
        pass
    return None


def _bekle(saniye, iptal=None):
    """Interruptible bekleme: 1 sn dilimler; iptal her dilimde kontrol edilir.

    True = sure doldu; False = iptal edildi.
    """
    try:
        saniye = max(0.0, float(saniye))
    except Exception:
        return False
    hedef = time.time() + saniye
    while time.time() < hedef:
        if iptal is not None and iptal():
            return False
        time.sleep(min(1.0, max(hedef - time.time(), 0.05)))
    return True


def _tahmini_ihtiyac(body):
    """Bir istek icin tahmini token ihtiyaci: girdi (yaklasik len/4) + min cikti."""
    try:
        girdi = len(json.dumps(body.get("messages", []), ensure_ascii=False)) // 4
    except Exception:
        girdi = 0
    return girdi + _MIN_CIKTI_BEKLENTISI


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
            # ZORUNLU: Cloudflare, urllib'in varsayilan User-Agent'ini
            # 403/error 1010 ile engeller (bkz. modul docstring'i).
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


def _usage_budama(path):
    """FIX-4 (Bug #10): usage.jsonl'i kisaltir — son N satir tutulur.

    Tetik: dosya > 2 MB veya satir sayisi budama sinirini astiysa.
    Atomik yazim (tmp + os.replace); hata yutar. True = budandi.
    """
    try:
        if not os.path.exists(path):
            return False
        limit = int(evil_config.get_evil_usage_budama_satir())
        boyut = os.path.getsize(path)
        with open(path, "r", encoding="utf-8") as f:
            satirlar = f.readlines()
        if boyut <= _USAGE_MAKS_BOYUT and len(satirlar) <= limit:
            return False
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(satirlar[-limit:])
        os.replace(tmp, path)
        logger.info("usage.jsonl budandi: %d -> %d satir", len(satirlar), limit)
        return True
    except Exception:
        logger.debug("usage.jsonl budanamadi", exc_info=True)
        return False


def _log_usage(stage, model, status, usage, duration_sn, ok):
    """Her cagriyi `usage.jsonl`'a tek satir olarak kaydeder (hata yutar)."""
    try:
        path = evil_config.usage_log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _usage_budama(path)  # FIX-4: sinirdan fazla biriktiyse kisalt
        line = {
            "tarih": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "asama": str(stage or ""),
            "model": str(model or ""),
            "istek_token": int((usage or {}).get("prompt_tokens") or 0),
            "cevap_token": int((usage or {}).get("completion_tokens") or 0),
            "toplam_token": int((usage or {}).get("total_tokens") or 0),
            "sure_sn": round(float(duration_sn or 0.0), 2),
            "durum": "ok" if ok else "hata",
            "http_status": status,
        }
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        logger.debug("usage.jsonl yazilamadi", exc_info=True)


def chat(
    messages,
    *,
    model=None,
    api_key=None,
    temperature=0.6,
    max_tokens=None,
    json_mode=False,
    reasoning_effort=None,
    timeout=_DEFAULT_TIMEOUT,
    stage="",
    iptal=None,
):
    """Groq chat completion (OpenAI-uyumlu). Normalize dict doner; istisna atmaz.

    `api_key` verilirse config yerine o kullanilir (baglanti testi icin).
    `max_tokens` verilmezse `evil_stage_max_tokens` kullanilir.
    `reasoning_effort` ("low"/"medium"/"high") yalnizca reasoning destekli
    modellere gonderilir; kucuk islerde hizi/maliyeti iyilestirir.
    `iptal` verilirse bekleme dilimlerinde kontrol edilir (kill-switch).
    """
    started = time.time()
    key = (api_key or evil_config.get_evil_groq_api_key() or "").strip()
    if not key:
        return {
            "success": False,
            "skipped": True,
            "reason": "anahtar_yok",
            "status": None,
            "error": "Groq API key is not configured.",
            "usage": {},
            "duration_sn": 0.0,
            "requests": 0,
        }
    if not messages:
        return {
            "success": False,
            "skipped": False,
            "reason": "hata",
            "status": None,
            "error": "No messages to send.",
            "usage": {},
            "duration_sn": 0.0,
            "requests": 0,
        }

    mdl = (model or get_model()).strip()
    try:
        limit = int(max_tokens) if max_tokens else evil_config.get_evil_stage_max_tokens()
    except (TypeError, ValueError):
        limit = evil_config.get_evil_stage_max_tokens()
    body = {
        "model": mdl,
        "messages": _build_messages(messages),
        "temperature": temperature,
        "max_tokens": max(1, limit),
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if reasoning_effort and _supports_reasoning(mdl):
        body["reasoning_effort"] = reasoning_effort

    def _done(ok, **extra):
        result = {
            "model": mdl,
            "usage": extra.pop("usage", {}),
            "duration_sn": round(time.time() - started, 2),
            "requests": extra.pop("requests", 1),
            "rate_limit": dict(_son_rate_limit),
        }
        result.update(extra)
        result["success"] = ok
        _log_usage(stage, mdl, result.get("status"), result["usage"], result["duration_sn"], ok)
        return result

    # FIX-1: proaktif TPM throttle — pencerede yeterli token yoksa istek,
    # pencere yenilenene kadar BEKLETILIR (boylece 429 onlenir).
    ihtiyac = _tahmini_ihtiyac(body)
    kalan = _son_rate_limit.get("kalan_token")
    if kalan is not None and kalan < ihtiyac:
        bekle = min(float(_son_rate_limit.get("sifirlanma_sn") or 20.0) + 1.0, _MAKS_BEKLEME_IC)
        logger.info(
            "TPM penceresi dolmaya yakin (kalan %s < ihtiyac %s); %.0f sn beklenecek.",
            kalan,
            ihtiyac,
            bekle,
        )
        _bekle(bekle, iptal=iptal)
        _son_rate_limit["kalan_token"] = None

    last_error = "Groq request failed."
    status = None
    buyutuldu = False  # FIX-2: bos content / kesik yanitta butce bir kez buyutuldu mu?
    for attempt in range(_MAX_ATTEMPTS):
        if attempt:
            time.sleep(_RETRY_DELAYS[min(attempt - 1, len(_RETRY_DELAYS) - 1)])
        try:
            status, raw, headers = _post(GROQ_BASE_URL, body, key, timeout)
            _rate_limit_kaydet(headers)
        except urllib.error.URLError as e:
            status = None
            last_error = "Groq network error: %s" % (getattr(e, "reason", e),)
            continue
        except Exception as e:  # beklenmeyen -> akisi kirmadan hata don
            status = None
            last_error = "Groq request error: %s" % type(e).__name__
            continue

        if 200 <= status < 300:
            globals()["_invalid_key_marker"] = None
            text = _extract_content(raw)
            usage = _extract_usage(raw)
            finish = _extract_finish_reason(raw)
            if (not text or finish == "length") and not buyutuldu:
                # FIX-2: content bos (reasoning butceyi yemis olabilir) veya
                # KESIK (finish_reason=length) ise butceyi buyutup BIR kez dene.
                buyutuldu = True
                body["max_tokens"] = min(
                    max(int(body.get("max_tokens") or 0) * 2, 512), _MAX_OUTPUT_CEILING
                )
                continue
            if not text:
                return _done(
                    False,
                    reason="bos",
                    status=status,
                    error="Groq returned an empty response.",
                    usage=usage,
                    finish_reason=finish,
                    requests=attempt + 1,
                )
            if finish == "length":
                return _done(
                    False,
                    reason="hata",
                    status=status,
                    error="Groq çıktısı bütçeye sığmadı (finish_reason=length); daha yüksek aşama bütçesi gerekli.",
                    usage=usage,
                    finish_reason=finish,
                    requests=attempt + 1,
                )
            return _done(
                True,
                text=text,
                status=status,
                usage=usage,
                finish_reason=finish,
                requests=attempt + 1,
            )

        if status == 429:
            # FIX-1/2/8: Groq'un istedigi bekleme suresini cikar (Retry-After
            # basligi veya govde metni). Uygunsa BIR kez bekle-yeniden dene;
            # degilse `retry_after_sn` ile don ki dongu dogru surede geri gelsin.
            bekle = _retry_after_saniye(headers, raw)
            if bekle is None:
                bekle = float(_son_rate_limit.get("sifirlanma_sn") or 20.0)
            if attempt < _MAX_ATTEMPTS - 1 and bekle <= _MAKS_BEKLEME_IC:
                logger.info("Groq 429; %.0f sn beklenecek ve yeniden denenecek.", bekle)
                _bekle(bekle + 1.0, iptal=iptal)
                continue
            return _done(
                False,
                skipped=True,
                reason="kota",
                status=status,
                retry_after_sn=round(bekle, 1),
                error="Groq rate limit (429) — yaklaşık %d sn sonra tekrar denenecek. Yanıt: %s"
                % (int(bekle), _govde_parca(raw) or "(boş gövde)"),
                requests=attempt + 1,
            )

        if status == 401:
            globals()["_invalid_key_marker"] = key
            return _done(
                False,
                skipped=False,
                reason="gecersiz_anahtar",
                status=status,
                error="Groq API key is invalid.",
                requests=attempt + 1,
            )

        if status == 403:
            # 403 genelde anahtar degil WAF/izin kaynaklidir (orn. Cloudflare
            # 403/error 1010). Anahtari GECERSIZ isaretlemeyiz; sonraki
            # isteklerde yeniden denenebilir.
            return _done(
                False,
                skipped=False,
                reason="waf",
                status=status,
                error="Groq WAF/izin engeli (HTTP 403) — anahtar geçersiz sayılmaz. Yanıt: %s"
                % (_govde_parca(raw) or "(boş gövde)"),
                requests=attempt + 1,
            )

        if status in _RETRYABLE_STATUS and attempt < _MAX_ATTEMPTS - 1:
            last_error = "Groq server error (HTTP %d): %s" % (status, _govde_parca(raw))
            continue

        # Diger 4xx/5xx (400, 404, ...): yeniden denemek anlamsiz -> hemen don.
        return _done(
            False,
            skipped=False,
            reason="hata",
            status=status,
            error="Groq request failed (HTTP %s): %s"
            % (status, _govde_parca(raw) or "(boş gövde)"),
            requests=attempt + 1,
        )

    return _done(
        False,
        skipped=False,
        reason="ag",
        status=status,
        error=last_error,
        requests=_MAX_ATTEMPTS,
    )


def test_connection(api_key=None, model=None):
    """Groq baglanti testi. {"success", "text"/"error", "model", "status"} doner."""
    key = (api_key or evil_config.get_evil_groq_api_key() or "").strip()
    if not key:
        return {"success": False, "error": "Groq API key is empty", "status": None}
    res = chat(
        [{"role": "user", "content": TEST_PROMPT}],
        model=model,
        api_key=key,
        temperature=0.1,
        max_tokens=64,
        reasoning_effort="low",
        timeout=30,
        stage="baglanti-testi",
    )
    if res.get("success"):
        return {
            "success": True,
            "text": res.get("text", ""),
            "model": res.get("model"),
            "status": res.get("status"),
        }
    return {
        "success": False,
        "error": res.get("error", "unknown error"),
        "status": res.get("status"),
    }


# ---------------------------------------------------------------------------
# Offline self-test (gercek API/config'e DOKUNMAZ):
#   python -m backend.evil.evil_groq_client
# ---------------------------------------------------------------------------


def _self_test():
    import shutil
    import tempfile

    global _invalid_key_marker
    failures = 0
    tmp = tempfile.mkdtemp(prefix="evil_groq_test_")
    orig_post = globals()["_post"]
    orig_bekle = globals().get("_bekle")
    orig_root = evil_config.get_evil_projects_root
    seen = {"bodies": [], "calls": 0}

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print(f"[evil_groq] FAIL: {label}")

    def _set_key(k):
        evil_config.get_evil_groq_api_key = lambda: k

    try:
        evil_config.get_evil_projects_root = lambda: tmp

        # 1) Anahtar yok -> skipped (döngü kota_bekliyor'a duser).
        _set_key("")
        r = chat([{"role": "user", "content": "hi"}])
        check("anahtar yok -> skipped", (not r.get("success")) and r.get("skipped"))
        check("anahtar yok -> requests=0", r.get("requests") == 0)
        check("anahtar yok -> reason anahtar_yok", r.get("reason") == "anahtar_yok")

        _set_key("gsk_test_key_1234567890")

        # 2) Basarili yanit + usage + json_mode govdeye yansimali.
        def _ok(url, body, key, timeout):
            seen["calls"] += 1
            seen["bodies"].append(body)
            return 200, json.dumps(
                {
                    "choices": [{"message": {"content": "OK"}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
                }
            ), {}

        globals()["_post"] = _ok
        r = chat([{"role": "user", "content": "hi"}], json_mode=True, stage="test")
        check("basarili yanit", r.get("success") and r.get("text") == "OK")
        check("json_mode govdeye yansidi", seen["bodies"][-1].get("response_format", {}).get("type") == "json_object")
        check("usage ayristirildi", (r.get("usage") or {}).get("total_tokens") == 10)
        check("sure_sn var", isinstance(r.get("duration_sn"), float))

        # 2b) usage.jsonl'a satir yazildi.
        log_path = os.path.join(tmp, "usage.jsonl")
        check("usage.jsonl olustu", os.path.exists(log_path))
        if os.path.exists(log_path):
            with open(log_path, "r", encoding="utf-8") as f:
                lines = [json.loads(x) for x in f.read().splitlines() if x.strip()]
            check("usage satiri alanlari", bool(lines) and lines[-1].get("asama") == "test" and lines[-1].get("toplam_token") == 10)

        # 3) FIX-1: rate limit aracları + 429 davranisi (beklemeler mock'lanir).
        beklemeler = []

        def _fake_bekle(saniye, iptal=None):
            beklemeler.append(round(float(saniye), 1))
            return True

        globals()["_bekle"] = _fake_bekle

        # 3a) sure parser (Retry-After / govde metinleri icin).
        check("sure: 2m30s -> 150", _sure_saniye("2m30s") == 150)
        check("sure: 12m57.599s", abs(_sure_saniye("12m57.599s") - 777.599) < 0.01)
        check("sure: 45.5s -> 45.5", _sure_saniye("45.5s") == 45.5)
        check("sure: 7 -> 7", _sure_saniye("7") == 7)
        check("sure: bos -> None", _sure_saniye("") is None)

        # 3b) rate limit baslik parse.
        rl = _rate_limit({
            "x-ratelimit-remaining-tokens": "2952",
            "x-ratelimit-remaining-requests": "988",
            "x-ratelimit-reset-tokens": "37.86s",
        })
        check("rate_limit parse", rl["kalan_token"] == 2952 and rl["kalan_istek"] == 988 and abs(rl["sifirlanma_sn"] - 37.86) < 0.01)
        check("rate_limit bos", _rate_limit({})["kalan_token"] is None)

        # 3c) 429 + Retry-After=7 -> bekle + BIR yeniden deneme -> basari.
        seq429 = {"n": 0}

        def _429_once(u, b, k, t):
            seq429["n"] += 1
            if seq429["n"] == 1:
                return 429, "{}", {"Retry-After": "7"}
            return 200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {}

        globals()["_post"] = _429_once
        beklemeler.clear()
        r = chat([{"role": "user", "content": "hi"}])
        check("429 bekle + retry basari", r.get("success") and r.get("text") == "OK" and r.get("requests") == 2)
        check("429 bekle suresi (7+1)", beklemeler and beklemeler[0] == 8.0)

        # 3d) surekli 429 -> skipped + retry_after_sn + mesajda sure + govde parcasi.
        globals()["_post"] = lambda u, b, k, t: (429, "Please try again in 2m30s", {})
        beklemeler.clear()
        r = chat([{"role": "user", "content": "hi"}])
        check("surekli 429 -> skipped", (not r.get("success")) and r.get("skipped") and r.get("status") == 429)
        check("429 -> reason kota", r.get("reason") == "kota")
        check("429 govde metninden sure (150)", r.get("retry_after_sn") == 150.0)
        check("429 mesajda sure", "150" in (r.get("error") or ""))
        check("429 mesajda govde parca", "try again" in (r.get("error") or ""))

        # 3e) proaktif TPM throttle: az kalan token -> istek BEKLER.
        globals()["_post"] = lambda u, b, k, t: (200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {})
        _son_rate_limit["kalan_token"] = 100
        _son_rate_limit["sifirlanma_sn"] = 30.0
        beklemeler.clear()
        r = chat([{"role": "user", "content": "hi"}])
        check("proaktif throttle bekleme", beklemeler and beklemeler[0] == 31.0)
        check("throttle sonrasi pencere temiz", _son_rate_limit["kalan_token"] is None)
        _son_rate_limit["kalan_token"] = None
        _son_rate_limit["sifirlanma_sn"] = None
        globals()["_bekle"] = orig_bekle

        # 3f) govde disi retry-after: "try again in 45s".
        check("govde: 45s", _retry_after_saniye({}, "Please try again in 45s.") == 45.0)
        check("govde: sure yok -> None", _retry_after_saniye({}, "baska bir hata") is None)
        check("baslik oncelikli", _retry_after_saniye({"Retry-After": "3"}, "try again in 45s") == 3.0)

        # 4) 401 -> gecersiz anahtar (skipped=False) + isaretlenir.
        globals()["_post"] = lambda u, b, k, t: (401, "{}", {})
        r = chat([{"role": "user", "content": "hi"}])
        check("401 -> invalid", (not r.get("success")) and (not r.get("skipped")) and r.get("status") == 401)
        check("401 -> reason gecersiz_anahtar", r.get("reason") == "gecersiz_anahtar")
        check("401 sonrasi is_configured False", not is_configured())
        _set_key("gsk_baska_gecerli_gorunen_anahtar")
        check("yeni anahtar tekrar denenir", is_configured())
        _set_key("gsk_test_key_1234567890")
        globals()["_post"] = _ok
        chat([{"role": "user", "content": "hi"}])
        check("basarili cagri isareti temizler", is_configured())

        # 4c) 403 -> WAF/izin engeli (Cloudflare 1010): anahtar GECERSIZ SAYILMAZ.
        globals()["_post"] = lambda u, b, k, t: (403, "error code: 1010", {})
        r = chat([{"role": "user", "content": "hi"}])
        check("403 -> waf (skipped degil)", (not r.get("success")) and (not r.get("skipped")) and r.get("status") == 403)
        check("403 -> reason waf", r.get("reason") == "waf")
        check("403 anahtari gecersiz isaretlememeli", is_configured())
        check("403 hatasi govde parcasini icerir", "1010" in (r.get("error") or ""))

        # 5) 5xx -> sinirli retry (tam _MAX_ATTEMPTS kez denenir).
        seq = {"i": 0}

        def _500(url, body, key, timeout):
            seq["i"] += 1
            return 500, "{}", {}

        globals()["_post"] = _500
        r = chat([{"role": "user", "content": "hi"}])
        check("5xx retry", (not r.get("success")) and seq["i"] == _MAX_ATTEMPTS and r.get("requests") == _MAX_ATTEMPTS)

        # 6) Ag hatasi -> istisna yutulur.
        def _boom(url, body, key, timeout):
            raise urllib.error.URLError("no route to host")

        globals()["_post"] = _boom
        r = chat([{"role": "user", "content": "hi"}])
        check("ag hatasi yutuldu", (not r.get("success")) and "network" in (r.get("error") or "").lower())
        check("ag -> reason ag", r.get("reason") == "ag")

        # 7) Kalici bos content -> butce buyutulup 1 kez denenir; yine bos -> hata.
        calls = {"n": 0}

        def _always_empty(u, b, k, t):
            calls["n"] += 1
            return 200, json.dumps({"choices": []}), {}

        globals()["_post"] = _always_empty
        r = chat([{"role": "user", "content": "hi"}])
        check("bos yanit success olmamali", not r.get("success"))
        check("bos content butce buyutup 1 kez tekrar denemeli", calls["n"] == 2)
        check("bos -> reason bos", r.get("reason") == "bos")

        # 7b) Reasoning: ilk yanit bos, buyutulmus butcede dolu -> success.
        seq2 = {"n": 0}

        def _empty_then_ok(u, b, k, t):
            seq2["n"] += 1
            if seq2["n"] == 1:
                return 200, json.dumps({"choices": [{"message": {"content": ""}}]}), {}
            return 200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {}

        globals()["_post"] = _empty_then_ok
        r = chat([{"role": "user", "content": "hi"}], max_tokens=16)
        check("bos content sonrasi buyutulmus butce basarili", r.get("success") and r.get("text") == "OK")

        # 7c) reasoning_effort YALNIZCA reasoning destekli modele gonderilir.
        captured_bodies = []

        def _capture(u, b, k, t):
            captured_bodies.append(dict(b))
            return 200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {}

        globals()["_post"] = _capture
        chat([{"role": "user", "content": "hi"}], model="openai/gpt-oss-120b", reasoning_effort="low")
        chat([{"role": "user", "content": "hi"}], model="some-plain-model", reasoning_effort="low")
        check("reasoning modeline reasoning_effort gonderilmeli", captured_bodies[0].get("reasoning_effort") == "low")
        check("duz modele reasoning_effort gonderilmemeli", "reasoning_effort" not in captured_bodies[1])

        # 7d) FIX-2: finish_reason parse + KESIK yanit (length) -> butce x2 + 1 retry.
        check(
            "finish_reason parse",
            _extract_finish_reason(json.dumps({"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]})) == "stop",
        )
        govde_kesik = json.dumps({"choices": [{"message": {"content": "Yarim kalan belge..."}, "finish_reason": "length"}], "usage": {}})
        govde_tam = json.dumps({"choices": [{"message": {"content": "Tam belge"}, "finish_reason": "stop"}], "usage": {}})
        seq_kesik = {"n": 0, "bodies": []}

        def _kesik_once(u, b, k, t):
            seq_kesik["n"] += 1
            seq_kesik["bodies"].append(dict(b))
            return (200, govde_kesik, {}) if seq_kesik["n"] == 1 else (200, govde_tam, {})

        globals()["_post"] = _kesik_once
        r = chat([{"role": "user", "content": "hi"}], max_tokens=2000)
        check("kesik -> buyutulmus retry basari", r.get("success") and r.get("text") == "Tam belge" and r.get("requests") == 2)
        check("kesik -> butce x2", seq_kesik["bodies"][1].get("max_tokens") == 4000)

        # 7e) surekli kesik -> hata (en fazla 1 buyutme); mesaj aciklayici.
        globals()["_post"] = lambda u, b, k, t: (200, govde_kesik, {})
        r = chat([{"role": "user", "content": "hi"}], max_tokens=2000)
        check("surekli kesik -> hata", (not r.get("success")) and "sığmadı" in (r.get("error") or ""))
        check("kesik hata finish_reason", r.get("finish_reason") == "length")

        # 8) Anahtar hicbir zaman dondurulen veriye/loga konmaz.
        _set_key("gsk_gizli_anahtar_1234567890")
        globals()["_post"] = lambda u, b, k, t: (200, json.dumps({"choices": [{"message": {"content": "OK"}}]}), {})
        r = chat([{"role": "user", "content": "hi"}], stage="gizlilik")
        check("yanitta anahtar yok", "gsk_gizli" not in json.dumps(r))
        with open(os.path.join(tmp, "usage.jsonl"), "r", encoding="utf-8") as f:
            check("logda anahtar yok", "gsk_gizli" not in f.read())
        check("mask_key dondurmez", "gsk_gizli" not in evil_config.mask_key("gsk_gizli_anahtar_1234567890"))

        # 9) GERCEK _post: User-Agent basligi ZORUNLU (Cloudflare 403/1010 tuzagi).
        captured = {}

        class _FakeResp:
            status = 200
            headers = {}

            def read(self):
                return json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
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
        check("User-Agent gonderilmeli", _USER_AGENT in list(captured.get("headers", {}).values()))

        # 10) FIX-4 (Bug #10): usage.jsonl budama — son N satir tutulur, atomik.
        usage_path = os.path.join(tmp, "usage-budama.jsonl")
        with open(usage_path, "w", encoding="utf-8") as f:
            for i in range(30):
                f.write(json.dumps({"tarih": "2026-11-12T00:00:00", "asama": "S%d" % i}) + "\n")
        orig_budama = evil_config.get_evil_usage_budama_satir
        try:
            evil_config.get_evil_usage_budama_satir = lambda: 10
            check("budama yapildi", _usage_budama(usage_path) is True)
            with open(usage_path, "r", encoding="utf-8") as f:
                satirlar = [json.loads(s) for s in f.read().splitlines() if s.strip()]
            check("budama son N satir", len(satirlar) == 10 and satirlar[0]["asama"] == "S20" and satirlar[-1]["asama"] == "S29")
            check("budama tmp artmaz", not os.path.exists(usage_path + ".tmp"))
            check("budama tekrar gerekmez", _usage_budama(usage_path) is False)
        finally:
            evil_config.get_evil_usage_budama_satir = orig_budama
    finally:
        globals()["_post"] = orig_post
        globals()["_bekle"] = orig_bekle
        _invalid_key_marker = None
        _son_rate_limit["kalan_token"] = None
        _son_rate_limit["kalan_istek"] = None
        _son_rate_limit["sifirlanma_sn"] = None
        evil_config.get_evil_projects_root = orig_root
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        raise SystemExit("evil_groq_client self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] evil_groq_client self-test gecti.")


if __name__ == "__main__":
    _self_test()
