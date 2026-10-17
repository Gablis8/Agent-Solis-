"""LLM saglayici yonlendiricisi: kucuk isler Groq'a, kritik isler Gemini'ye.

Amac: Gemini'yi yalnizca **kritik** islerde kullanmak (OpenCode kodlama promptu
uretimi + embedding); **kucuk/arka plan isteklerini** Groq'a kaydirmak ve boylece
Gemini kotasini kritik prompt uretimine saklamak.

Kapsam:
  - G1: `available()` + `distill()` (MEMORY FAZ 2 damitmasi).
  - G2: `classify()` + `answer_casual()` (sohbet triyajı) — hibrit: yerel sezgi +
       Groq siniflandiricisi; belirsiz = Gemini (guvenli).

Zarif bozulma (KRITIK): Groq kapali / anahtar yok / hata -> bu modul basarisiz
doner ve cagiran **Gemini fallback**'ini uygular. Ozellik kullanilamazsa sistem
aynen eskisi gibi (yalnizca Gemini) calisir; akis asla kirilmaz.
"""

import json
import logging
import re

from backend import config_manager, groq_client

logger = logging.getLogger(__name__)

# Net casual kucuk sohbet seti (hedef fiili yokken)
_CASUAL_SET = {
    "merhaba",
    "selam",
    "günaydın",
    "gunaydin",
    "iyi günler",
    "iyi gunler",
    "iyi akşamlar",
    "iyi aksamlar",
    "iyi geceler",
    "teşekkürler",
    "tesekkurler",
    "sağol",
    "sagol",
    "sağolun",
    "tamam",
    "ok",
    "eyvallah",
    "görüşürüz",
    "gorusuruz",
    "teşekkür ederim",
    "teşekkürler ederim",
}

_GOAL_VERBS = (
    "yap",
    "oluştur",
    "olustur",
    "kur",
    "kodla",
    "geliştir",
    "gelistir",
    "taşarla",
    "tasarla",
    "inşa",
    "insa",
    "yaz",
    "hazırla",
    "hazirla",
    "başlat",
    "baslat",
    "create",
    "build",
    "make",
    "code",
    "develop",
    "write",
    "design",
    "implement",
)

_QUESTION_PREFIXES = (
    "nasıl",
    "nasil",
    "hangi",
    "hangisi",
    "neden",
    "niye",
    "niçin",
    "nicin",
    "kaç",
    "kac",
    "kim",
    "nerede",
    "nereden",
    "nereye",
    "ne zaman",
    "ne",
    "what",
    "how",
    "why",
    "where",
    "when",
    "which",
)

_QUESTION_SUFFIXES = (" mı", " mi", " mu", " mü")
_CONTINUATION_PHRASES = (
    "devam",
    "devam et",
    "beğendim",
    "begendim",
    "sıradaki",
    "siradaki",
    "next",
    "accept",
    "more",
)
_RESET_PHRASES = (
    "yeni proje",
    "yeni hedef",
    "baştan başla",
    "bastan basla",
    "sıfırdan başla",
    "sifirdan basla",
    "sıfırla",
    "sifirla",
    "reset",
    "clear",
    "new project",
    "start over",
    "new goal",
)


def distill(messages):
    """Damitma (yapisal JSON) cagrisini Groq ile dener.

    Returns normalize dict + "provider": "groq". Cagiran, `success` False ise
    Gemini fallback'ini uygular (bkz. `chat_service.distill_step`). Bu fonksiyon
    istisna firlatmaz.
    """
    if not available():
        return {
            "success": False,
            "provider": "groq",
            "available": False,
            "error": "groq-routing-off",
        }
    if not config_manager.groq_distill_enabled():
        return {
            "success": False,
            "provider": "groq",
            "available": True,
            "error": "groq-distill-off",
        }
    try:
        result = dict(
            groq_client.chat(messages, json_mode=True, temperature=0.1, max_tokens=900)
        )
    except Exception as e:
        logger.debug("Groq damitma cagrisi basarisiz: %s", type(e).__name__)
        return {
            "success": False,
            "provider": "groq",
            "available": True,
            "error": "groq-error",
        }
    result["provider"] = "groq"
    return result


def routing_enabled():
    """Ana yonlendirme kapisi (config toggle; varsayilan acik)."""
    try:
        return bool(config_manager.groq_routing_enabled())
    except Exception:
        logger.debug("groq_routing_enabled okunamadi", exc_info=True)
        return False


def available():
    """Groq yonlendirmesi SU AN kullanilabilir mi? (kapi acik + anahtar var)."""
    try:
        return routing_enabled() and groq_client.is_configured()
    except Exception:
        logger.debug("llm_router.available kontrolu basarisiz", exc_info=True)
        return False


def _norm(s):
    return re.sub(r"[^a-zçğıöşü0-9 ]", "", (s or "").lower())


def _is_continuation(text):
    s = _norm(text)
    if not s:
        return False
    for p in _CONTINUATION_PHRASES:
        if s == p or s.startswith(p + " "):
            return True
    return False


def _is_reset(text):
    s = _norm(text)
    if not s:
        return False
    for p in _RESET_PHRASES:
        if s == p or s.startswith(p + " "):
            return True
    return False


def _looks_like_new_goal(text):
    s = _norm(text)
    if not s:
        return False
    tokens = s.split()
    if not tokens:
        return False
    if tokens[0] in ("nasıl", "nasil", "hangi", "neden", "niye", "ne", "what", "how", "why", "kim"):
        return False
    # ONEMLI: alt-dize degil TAM KELIME eslesmesi. Aksi halde "tesekkurler"
    # icindeki "kur" gibi parcalar yanlislikla "gorev" sayilir.
    for v in _GOAL_VERBS:
        if v in tokens:
            return True
    return False


def _is_question(text):
    s = (text or "").strip().lower()
    if "?" in s or "？" in s:
        return True
    for suf in _QUESTION_SUFFIXES:
        if s.endswith(suf):
            return True
    for pre in _QUESTION_PREFIXES:
        if s.startswith(pre + " "):
            return True
    return False


def _is_casual_small(text):
    s = (text or "").strip().lower()
    if not s:
        return True
    if len(s.split()) <= 5 and s in _CASUAL_SET:
        return True
    if len(s.split()) <= 4 and s.rstrip(".!?") in _CASUAL_SET:
        return True
    if s in ("tamam", "ok", "sağol", "eyvallah"):
        return True
    return False


def _extract_json(text):
    """Yanittan ilk JSON nesnesini ayiklar (```json blok dahil)."""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL | re.IGNORECASE)
    if m:
        s = m.group(1).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(s[start : end + 1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


_TRIAGE_SYSTEM = (
    "Sen AgentSpace'in sohbet mesaj siniflandiricisisin. Kullanici mesaji icin "
    "TEK bir karar ver: bu mesaj OpenCode'a verilecek bir kodlama GOREV PROMPTU "
    "uretilmesini mi gerektiriyor, yoksa sadece sohbet mi?\n"
    'Yalnizca JSON dondur: {"route":"task"} veya {"route":"chat"}\n'
    "- task: kod yazma, ozellik ekleme, duzeltme, kurulum, 'devam et', "
    "'siradaki adimi uret', degisiklik istegi, teknik is talebi.\n"
    "- chat: selam, tesekkur, sade soru, kisa sohbet.\n"
    "- Emin degilsen DAIMA task sec (task isin guvenli tarafi)."
)


def _groq_classify(text):
    """Belirsiz mesaj icin tek kucuk Groq cagrisi; task/chat/None doner."""
    messages = [
        {"role": "system", "content": _TRIAGE_SYSTEM},
        {"role": "user", "content": "Mesaj:\n%s" % (text or "")},
    ]
    try:
        res = groq_client.chat(
            messages,
            json_mode=True,
            temperature=0.0,
            max_tokens=128,
            reasoning_effort="low",
            timeout=20,
        )
    except Exception as e:
        logger.debug("Groq siniflandirma cagrisi basarisiz: %s", type(e).__name__)
        return None
    if not res.get("success"):
        return None
    data = _extract_json(res.get("text", ""))
    if not data:
        return None
    route = str(data.get("route", "")).strip().lower()
    return route if route in ("task", "chat") else None


def classify(text, *, has_anchor=False, has_step_results=False):
    """Sohbet mesaji icin yonlendirme karari verir (HIBRIT: yerel sezgi + Groq).

    1) Kesin yerel kurallar: devam/sifirlama/yeni hedef -> "task" (Gitmene gerek yok).
    2) Net casual (selam/tesekkur/kisa) -> "chat".
    3) Belirsiz mesaj -> tek kucuk Groq siniflandirma cagrisi.
       (Groq yok/kapali/hata) -> "task" (GUVENLI VARSAYILAN: Gemini).
    """
    if not text or not str(text).strip():
        return "task"
    if _is_continuation(text) or _is_reset(text):
        return "task"
    if _looks_like_new_goal(text) and not has_step_results:
        return "task"
    if _is_casual_small(text):
        return "chat"
    # Belirsiz: Groq yoksa veya triyaj kapaliysa GUVENLI tarafta kal (Gemini).
    if not available() or not config_manager.groq_triage_enabled():
        return "task"
    return _groq_classify(text) or "task"


def answer_casual(messages):
    """Casual (sohbet) yanitini Groq ile uretir. Normalize dict + provider.

    Basarisizlikta (Groq yok/kapali/kota/hata/etiket emniyeti) cagiran
    **Gemini fallback**'ini uygular. Asla istisna firlatmaz.
    """
    if not available():
        return {
            "success": False,
            "provider": "groq",
            "available": False,
            "error": "groq-routing-off",
        }
    if not config_manager.groq_triage_enabled():
        return {
            "success": False,
            "provider": "groq",
            "available": True,
            "error": "groq-triage-off",
        }
    if not messages:
        return {
            "success": False,
            "provider": "groq",
            "available": True,
            "error": "No messages to send.",
        }
    try:
        result = dict(groq_client.chat(messages, temperature=0.7, max_tokens=600))
    except Exception as e:
        logger.debug("Groq casual cagrisi basarisiz: %s", type(e).__name__)
        return {
            "success": False,
            "provider": "groq",
            "available": True,
            "error": "groq-error",
        }
    if not result.get("success"):
        result["provider"] = "groq"
        result["available"] = True
        return result

    # EMNISET AGI: casual yolu asla aciklamali bir GOREV PROMPTU üretmemeli.
    # Eger Groq prompt urettiyse bu istek Gemini'nin isi -> geri yonlendir.
    if "AGENTSPACE_PROMPT" in (result.get("text") or ""):
        return {
            "success": False,
            "provider": "groq",
            "available": True,
            "error": "groq-produced-task",
        }
    result["provider"] = "groq"
    return result


# ---------------------------------------------------------------------------
# Self-test (offline, API gerektirmez): python -m backend.llm_router
# ---------------------------------------------------------------------------


def _self_test():
    failures = 0

    orig_available = groq_client.is_configured
    orig_chat = groq_client.chat
    orig_routing = config_manager.groq_routing_enabled
    orig_distill_flag = config_manager.groq_distill_enabled
    orig_triage_flag = config_manager.groq_triage_enabled

    try:
        # 1) Anahtar yok -> available False; distill basarisiz (Gemini'ye duser).
        groq_client.is_configured = lambda: False
        config_manager.groq_routing_enabled = lambda: True
        config_manager.groq_distill_enabled = lambda: True
        if available():
            failures += 1
            print("[router] FAIL: anahtar yok -> available False olmali")
        r = distill([{"role": "user", "content": "x"}])
        if r.get("success") or r.get("provider") != "groq":
            failures += 1
            print("[router] FAIL: anahtar yok -> basarisiz beklenir:", r)

        # 2) Yonlendirme kapali -> available False.
        groq_client.is_configured = lambda: True
        config_manager.groq_routing_enabled = lambda: False
        if available():
            failures += 1
            print("[router] FAIL: kapi kapali -> available False olmali")

        # 3) Damitma kapali -> distill basarisiz (groq-distill-off).
        config_manager.groq_routing_enabled = lambda: True
        config_manager.groq_distill_enabled = lambda: False
        r = distill([{"role": "user", "content": "x"}])
        if r.get("success") or r.get("error") != "groq-distill-off":
            failures += 1
            print("[router] FAIL: damitma kapali beklenen hata:", r)

        # 4) Basarili damitma -> provider="groq".
        config_manager.groq_distill_enabled = lambda: True
        groq_client.chat = lambda messages, **kw: {
            "success": True,
            "text": "{}",
            "model": "test",
            "status": 200,
        }
        r = distill([{"role": "user", "content": "x"}])
        if not r.get("success") or r.get("provider") != "groq":
            failures += 1
            print("[router] FAIL: basarili damitma beklenir:", r)

        # 5) Groq istisna firlatirsa yutulur (akis kirilmaz).
        def _boom(messages, **kw):
            raise RuntimeError("boom")

        groq_client.chat = _boom
        r = distill([{"role": "user", "content": "x"}])
        if r.get("success") or r.get("error") != "groq-error":
            failures += 1
            print("[router] FAIL: istisna yutulmadi:", r)

        # ---------------------------------------------------------------
        # G2: HIBRIT TRIYAJ (yerel sezgi + Groq siniflandiricisi)
        # ---------------------------------------------------------------
        config_manager.groq_triage_enabled = lambda: True

        # 6) Yerel kesin kurallar Groq'a gitmeden karar verir (anahtar olmasa bile).
        groq_client.is_configured = lambda: False
        for t, expect in (
            ("Devam et, sıradaki adımı üret.", "task"),
            ("Yeni proje, sıfırdan başla.", "task"),
            ("Bana bir oyun sitesi yap.", "task"),
            ("merhaba", "chat"),
            ("teşekkürler", "chat"),
        ):
            got = classify(t)
            if got != expect:
                failures += 1
                print("[router] FAIL: yerel kural %r -> %s (beklenen %s)" % (t, got, expect))

        # 7) Belirsiz + Groq yok -> GUVENLI varsayilan "task" (Gemini).
        if classify("hangi klasöre koyalım?") != "task":
            failures += 1
            print("[router] FAIL: belirsiz + Groq yok -> task olmali")

        # 7b) Alt-dize tuzagi: "tesekkurler" icindeki "kur" gorev SAYILMAMALI.
        #     Yerel kurallar (Groq kapali) bunu net casual -> "chat" yapmali.
        for t in ("Tesekkurler!", "tesekkurler", "Teşekkürler!"):
            if classify(t) != "chat":
                failures += 1
                print("[router] FAIL: casual alt-dize tuzagi -> chat olmali: %r" % t)

        # 8) Belirsiz + Groq var -> Groq siniflandiricisi devrede.
        groq_client.is_configured = lambda: True
        groq_client.chat = lambda messages, **kw: {
            "success": True,
            "text": '{"route":"chat"}',
            "status": 200,
        }
        if classify("hangi klasöre koyalım?") != "chat":
            failures += 1
            print("[router] FAIL: belirsiz + Groq var -> Groq karari uygulanmali")

        # 9) Groq karari yavas/bozuksa -> "task" (Gemini'ye duser).
        groq_client.chat = lambda messages, **kw: {
            "success": False,
            "error": "429",
            "skipped": True,
        }
        if classify("hangi klasöre koyalım?") != "task":
            failures += 1
            print("[router] FAIL: Groq siniflandirma hatasi -> task olmali")
        groq_client.chat = lambda messages, **kw: {
            "success": True,
            "text": "sadece sohbet derim ki",
            "status": 200,
        }
        if classify("hangi klasöre koyalım?") != "task":
            failures += 1
            print("[router] FAIL: gecersiz JSON -> task olmali")

        # 10) Triyaj kapali -> tamamen lokal + guvenli varsayilan (Groq'a gitmez).
        config_manager.groq_triage_enabled = lambda: False
        if classify("hangi klasöre koyalım?") != "task":
            failures += 1
            print("[router] FAIL: triyaj kapali -> task olmali")

        # 11) answer_casual: Groq yokken asla cagrilmamali ama yine de zarif.
        config_manager.groq_triage_enabled = lambda: True
        groq_client.is_configured = lambda: False
        r = answer_casual([{"role": "user", "content": "merhaba"}])
        if r.get("success") or r.get("provider") != "groq":
            failures += 1
            print("[router] FAIL: anahtar yokken casual basarisiz olmali:", r)

        # 12) answer_casual basarili -> provider="groq".
        groq_client.is_configured = lambda: True
        groq_client.chat = lambda messages, **kw: {
            "success": True,
            "text": "Merhaba! Nasıl yardımcı olabilirim?",
            "status": 200,
        }
        r = answer_casual([{"role": "user", "content": "merhaba"}])
        if not r.get("success") or r.get("provider") != "groq":
            failures += 1
            print("[router] FAIL: basarili casual beklenir:", r)

        # 13) EMNISET AGI: casual yolu GOREV PROMPTU uretirse -> at, Gemini'ye yonlendir.
        groq_client.chat = lambda messages, **kw: {
            "success": True,
            "text": "[AGENTSPACE_PROMPT] yapay zeka sitesi [/AGENTSPACE_PROMPT]",
            "status": 200,
        }
        r = answer_casual([{"role": "user", "content": "bana site yap"}])
        if r.get("success") or r.get("error") != "groq-produced-task":
            failures += 1
            print("[router] FAIL: emnietagi devreye girmedi:", r)

        # 14) Groq istisna firlatirsa casual de yutulur (akis kirilmaz).
        groq_client.chat = _boom
        r = answer_casual([{"role": "user", "content": "merhaba"}])
        if r.get("success") or r.get("error") != "groq-error":
            failures += 1
            print("[router] FAIL: casual istisna yutulmadi:", r)
    finally:
        groq_client.is_configured = orig_available
        groq_client.chat = orig_chat
        config_manager.groq_routing_enabled = orig_routing
        config_manager.groq_distill_enabled = orig_distill_flag
        config_manager.groq_triage_enabled = orig_triage_flag

    if failures:
        raise SystemExit("llm_router self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] llm_router self-test gecti.")


if __name__ == "__main__":
    _self_test()
