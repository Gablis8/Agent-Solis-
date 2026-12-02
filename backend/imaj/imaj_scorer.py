# -*- coding: utf-8 -*-
"""İmaj Analizi — Gemini (flash-lite) puanlama servisi.

Ajanın frontend/UI anlatımını alır, `gemini_client.generate_chat_response`
üzerinden (MEVCUT kayıtlı Gemini anahtarı + anahtar havuzu + kota beklemesi ile)
7 kategoriye 10 üzerinden puanlatır ve normalize bir sonuç döndürür.

Tasarım:
  - `score()` normalize bir sözlük döner ve **ASLA istisna fırlatmaz**:
        başarılı + ayrıştırılmış : {"success": True, "parsed": True, "categories": [...], ...}
        başarılı + ham metin     : {"success": True, "parsed": False, "text": "...", ...}
        başarısız               : {"success": False, "error": "...", ...}
  - JSON ayrıştırma başarısız olsa bile Gemini'nin ham metni `text` alanında
    korunur (UI bunu her zaman gösterebilir — "flash lite çıktısı ekranda").
  - Puanlar 0..10 aralığına kıstırılır; 0.5'li ondalıklar korunur, tam sayılar
    tam sayı kalır.
  - API anahtarı asla loglanmaz / döndürülen veriye konmaz.

Offline self-test: python -m backend.imaj.imaj_scorer
"""

import json
import logging
import re

from backend import config_manager
from backend.gemini_client import generate_chat_response
from backend.imaj import imaj_prompt

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Sabitler / ayrıştırma eşlemeleri
# ---------------------------------------------------------------------------

_MIN_PUAN = 0
_MAX_PUAN = 10

# Türkçe karakter katlaması (etiket -> anahtar eşlemesi için).
_TR_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜıİ", "cgiosuCGIOSUii")

# JSON içindeki olası alan adları (modelin farklı adlandırmalarına tolerans).
_LABEL_KEYS = ("ad", "etiket", "label", "name", "kategori", "category", "key", "anahtar")
_PUAN_KEYS = ("puan", "score", "skor", "deger", "value")
_NOT_KEYS = ("not", "note", "aciklama", "gerekce", "neden", "yorum")
_LISTE_KEYS = ("kategoriler", "categories", "kategoriler")


def _norm(metin):
    """Türkçe karakter duyarsız, küçük harfli karşılaştırma metni."""
    return (metin or "").translate(_TR_FOLD).lower()


def _etiket_haritasi():
    """Katlanmış etiket/anahtar -> kanonik anahtar eşlemesi (kategori listesinden)."""
    harita = {}
    for k in imaj_prompt.KATEGORILER:
        harita[_norm(k["label"])] = k["key"]
        harita[_norm(k["key"])] = k["key"]
    return harita


def _kanonik_etiket(key):
    for k in imaj_prompt.KATEGORILER:
        if k["key"] == key:
            return k["label"]
    return key


def _puan_duzelt(puan):
    """Puanı sayıya çevirip 0..10 aralığına kıstırır; geçersizse None."""
    try:
        deger = float(puan)
    except (TypeError, ValueError):
        return None
    deger = max(_MIN_PUAN, min(_MAX_PUAN, deger))
    deger = round(deger, 1)
    return int(deger) if deger == int(deger) else deger


def _extract_json(text):
    """Gemini yanıtından ilk JSON nesnesini ayıklar (```json bloğu dahil)."""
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
        return json.loads(s[start : end + 1])
    except Exception:
        return None


def _liste_parse(liste):
    """[{"ad":.., "puan":.., "not":..}, ...] listesini kategori listesine çevirir."""
    harita = _etiket_haritasi()
    out = []
    seen = set()
    for item in liste:
        if not isinstance(item, dict):
            continue
        label = None
        for k in _LABEL_KEYS:
            v = item.get(k)
            if v is not None and str(v).strip():
                label = str(v).strip()
                break
        puan = None
        for k in _PUAN_KEYS:
            v = item.get(k)
            if v is None or v == "":
                continue
            puan = _puan_duzelt(v)
            if puan is not None:
                break
        key = harita.get(_norm(label)) if label else None
        if key is None or puan is None or key in seen:
            continue
        seen.add(key)
        note = ""
        for k in _NOT_KEYS:
            v = item.get(k)
            if v is not None and str(v).strip():
                note = str(v).strip()
                break
        out.append({"key": key, "label": _kanonik_etiket(key), "score": puan, "note": note})
    return out


def _flat_parse(data):
    """{"Güven": 7, "Modernlik": 8, ...} düz nesnesini kategori listesine çevirir."""
    harita = _etiket_haritasi()
    out = []
    seen = set()
    for k, v in data.items():
        key = harita.get(_norm(str(k)))
        if key is None or key in seen:
            continue
        puan = _puan_duzelt(v)
        if puan is None:
            continue
        seen.add(key)
        out.append({"key": key, "label": _kanonik_etiket(key), "score": puan, "note": ""})
    return out


def _parse_score_text(text):
    """Gemini metninden kategori puanlarını çıkarır; çıkarılamazsa boş liste."""
    data = _extract_json(text)
    if not isinstance(data, dict):
        return []
    for k in _LISTE_KEYS:
        v = data.get(k)
        if isinstance(v, list):
            return _liste_parse(v)
    return _flat_parse(data)


def _varsayilan_model():
    try:
        return config_manager.get_model()
    except Exception:
        return "gemini-3.5-flash-lite"


def _sonuc(ok, error, model, text=""):
    """Başarısız / boş durumlar için normalize dönüş şekli."""
    return {
        "success": bool(ok),
        "parsed": False,
        "categories": [],
        "scores": {},
        "average": None,
        "text": text,
        "model": model,
        "error": error,
    }


# ---------------------------------------------------------------------------
# Puanlama servisi
# ---------------------------------------------------------------------------


def score(agent_output, *, project_name="", model=None):
    """Ajanın frontend/UI anlatımını Gemini ile 7 kategoride puanlar.

    Args:
        agent_output: Ajanın ürettiği frontend/UI teknik anlatımı (zorunlu).
        project_name: Opsiyonel proje adı (bağlam için prompta eklenir).
        model: Opsiyonel model adı; verilmezse config'teki flash-lite kullanılır.

    Returns:
        Normalize sözlük (asla istisna fırlatmaz). `parsed=True` ise `categories`
        ve `scores` dolu; `parsed=False` ise ham `text` korunur.
    """
    cikti = (agent_output or "").strip()
    mdl = model or _varsayilan_model()

    if not cikti:
        return _sonuc(False, "Puanlanacak analiz çıktısı boş.", mdl)

    messages = [
        {"role": "system", "content": imaj_prompt.sistem_prompu()},
        {"role": "user", "content": imaj_prompt.kullanici_prompu(cikti, project_name)},
    ]

    try:
        resp = generate_chat_response(messages, model=model)
    except Exception as e:  # noqa: BLE001 - beklenmeyen; akış kırılmaz
        logger.warning("İmaj puanlama çağrısı hatası: %s", type(e).__name__)
        return _sonuc(False, "Gemini puanlama çağrısı başarısız: %s" % e, mdl)

    if not resp.get("success"):
        return _sonuc(False, resp.get("error") or "Gemini puanlama başarısız.", mdl)

    text = (resp.get("text") or "").strip()
    kategoriler = _parse_score_text(text)

    if not kategoriler:
        return {
            "success": True,
            "parsed": False,
            "categories": [],
            "scores": {},
            "average": None,
            "text": text,
            "model": mdl,
            "error": None,
        }

    scores = {k["key"]: k["score"] for k in kategoriler}
    average = round(sum(scores.values()) / len(scores), 1) if scores else None
    return {
        "success": True,
        "parsed": True,
        "categories": kategoriler,
        "scores": scores,
        "average": average,
        "text": text,
        "model": mdl,
        "error": None,
    }


# ---------------------------------------------------------------------------
# Offline self-test: python -m backend.imaj.imaj_scorer
# ---------------------------------------------------------------------------


def _self_test():
    failures = 0

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print("[imaj_scorer] FAIL: %s" % label)

    orig_gen = globals()["generate_chat_response"]
    orig_model = config_manager.get_model

    def set_gen(fn):
        globals()["generate_chat_response"] = fn

    def fake_success(text):
        set_gen(lambda messages, model=None, **kw: {"success": True, "text": text, "model": model or "m"})

    def fake_fail(err="boom"):
        set_gen(lambda messages, model=None, **kw: {"success": False, "error": err})

    try:
        config_manager.get_model = lambda: "gemini-3.5-flash-lite"

        # 1) Geçerli JSON -> 7 kategori + ortalama.
        txt = (
            '{"kategoriler":['
            '{"ad":"Güven","puan":7,"not":"güçlü"},'
            '{"ad":"Ulaşılmazlık","puan":8,"not":"prestij"},'
            '{"ad":"Erişilebilirlik","puan":6,"not":"iyi"},'
            '{"ad":"Kalite Algısı","puan":7,"not":"cilalı"},'
            '{"ad":"Modernlik","puan":8,"not":"taze"},'
            '{"ad":"Profesyonellik","puan":7,"not":"kurumsal"},'
            '{"ad":"Tutarlılık","puan":9,"not":"düzenli"}]}'
        )
        fake_success(txt)
        r = score("UI açıklaması")
        check("geçerli json -> success", r["success"] is True)
        check("geçerli json -> parsed", r["parsed"] is True)
        check("7 kategori ayrıştı", len(r["categories"]) == 7)
        check("puan eşlemesi", r["scores"]["guven"] == 7 and r["scores"]["tutarlilik"] == 9)
        check("ortalama", r["average"] == 7.4)
        check("model alanı", r["model"] == "gemini-3.5-flash-lite")

        # 2) ```json kodu içinde -> ayrışır.
        fake_success('```json\n{"kategoriler":[{"ad":"Güven","puan":10,"not":"tam"}]}\n```')
        r = score("x")
        check("code fence json", r["parsed"] is True and r["scores"]["guven"] == 10)

        # 3) Aralık dışı puanlar kıstırılır.
        fake_success('{"kategoriler":[{"ad":"Güven","puan":15},{"ad":"Tutarlılık","puan":-2}]}')
        r = score("x")
        check("üst sınır kıstırma", r["scores"]["guven"] == 10)
        check("alt sınır kıstırma", r["scores"]["tutarlilik"] == 0)

        # 4) Düz nesne biçimi {"Güven": 6, ...}.
        fake_success('{"Güven": 6, "Modernlik": 8}')
        r = score("x")
        check("düz nesne", r["parsed"] is True and r["scores"]["guven"] == 6 and r["scores"]["modernlik"] == 8)

        # 5) JSON yok -> success True, parsed False, ham metin korunur.
        fake_success("Güven bence 7/10 gibi görünüyor, tasarım fena değil.")
        r = score("x")
        check("json yok -> success", r["success"] is True)
        check("json yok -> parsed False", r["parsed"] is False and r["categories"] == [])
        check("ham metin korunur", "7/10" in r["text"])

        # 6) Gemini başarısız -> success False + hata.
        fake_fail("Gemini rate limit exceeded. Wait about a minute, then try again.")
        r = score("x")
        check("gemini başarısız", r["success"] is False)
        check("hata metni", "rate limit" in (r["error"] or ""))

        # 7) Boş çıktı -> hata (Gemini'ye gidilmez).
        r = score("   ")
        check("boş çıktı", r["success"] is False and "boş" in (r["error"] or ""))

        # 8) String sayı puan ("7.5") -> float korunur.
        fake_success('{"kategoriler":[{"ad":"Güven","puan":"7.5","not":"x"}]}')
        r = score("x")
        check("string puan float", r["parsed"] is True and r["scores"]["guven"] == 7.5)

        # 9) Bilinmeyen kategori yok sayılır; bilinenler kalır.
        fake_success('{"kategoriler":[{"ad":"Güven","puan":5},{"ad":"Bilinmeyen","puan":9}]}')
        r = score("x")
        check("bilinmeyen kategori elenir", r["parsed"] is True and len(r["categories"]) == 1 and "guven" in r["scores"])

        # 10) generate_chat_response istisna fırlatırsa -> zarif hata.
        def boom(messages, model=None, **kw):
            raise RuntimeError("kabaca çöktü")

        set_gen(boom)
        r = score("x")
        check("istisna yutulur", r["success"] is False and "başarısız" in (r["error"] or ""))
    finally:
        globals()["generate_chat_response"] = orig_gen
        config_manager.get_model = orig_model

    if failures:
        raise SystemExit("imaj_scorer self-test FAIL (hata sayısı=%d)" % failures)
    print("[OK] imaj_scorer self-test geçti.")


if __name__ == "__main__":
    _self_test()
