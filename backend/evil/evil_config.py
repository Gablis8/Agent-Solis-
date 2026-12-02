# -*- coding: utf-8 -*-
"""Evil Mode yapilandirmasi.

Evil Mode ayarlari Agent Solis `config.json` dosyasinda **`evil_`** onekiyle
tutulur (`%LOCALAPPDATA%\\AgentSpace\\config.json` — bkz. config_manager).

NEDEN `evil_` ONEKI? `config_manager._migrate_legacy_config()` her acilista
`groq_` ile baslayan TUM anahtarlari siler (tek API gecisinin artigi).
Evil Mode anahtarlari `evil_` isim alaninda oldugu icin bu migrasyondan sag
cikar (bkz. self-test madde 4). Dikkat: `groq_api_key` gibi isimler KULLANMA.

Bu modul yalnizca `config_manager.load_config/save_config` temelini kullanir;
mevcut Gemini yapilandirmasina ve migrasyona HIC dokunmaz.
"""

import os

from backend import config_manager

# --- Varsayilanlar -----------------------------------------------------------

GROQ_MODEL_DEFAULT = "openai/gpt-oss-120b"
EVIL_ENABLED_DEFAULT = False
AUTO_LAUNCH_OPENCODE_DEFAULT = True
DAILY_PROJECT_LIMIT_DEFAULT = 3
CYCLE_COOLDOWN_SN_DEFAULT = 30
# FIX-2: aşama bazlı cevap bütçesi. S4 (16 bölümlük ürün tanımı) ve S5 (başlangıç
# promptu) 2000 tokene sığmaz; kesik çıktı doğrulamayı düşürür + retry storm
# yaratırdı (bkz. plan/evil-mode/hata-duzeltme/fix-faz-2-butce-reasoning.md).
STAGE_MAX_TOKENS_DEFAULT = 4096
_STAGE_CARPAN = {"S4": 2, "S5": 2}
_STAGE_MAX_CEILING = 16384
RESEARCH_MIN_INTERVAL_SN_DEFAULT = 2

_DAILY_PROJECT_LIMIT_MAX = 20
_CYCLE_COOLDOWN_SN_MAX = 3600
_STAGE_MAX_TOKENS_MAX = 64000


def _default_projects_root():
    """Evil Mode proje kokunun varsayilan yeri (Documents icinde)."""
    return os.path.join(os.path.expanduser("~"), "Documents", "AgentSpace-Evil")


# --- Temel okuma/yazma -------------------------------------------------------

def _get(key, default):
    config = config_manager.load_config()
    value = config.get(key, default)
    return default if value is None else value


def _set(key, value):
    config = config_manager.load_config()
    config[key] = value
    return config_manager.save_config(config)


def _get_bool(key, default):
    value = _get(key, default)
    return bool(value)


def _get_int(key, default, low, high):
    value = _get(key, default)
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


# --- Anahtarlar / ayarlar ----------------------------------------------------

def get_evil_enabled():
    """Evil Mode otonom dongusu acik mi? (varsayilan: kapali)"""
    return _get_bool("evil_enabled", EVIL_ENABLED_DEFAULT)


def set_evil_enabled(flag):
    return _set("evil_enabled", bool(flag))


def get_evil_groq_api_key():
    """Evil Mode Groq API anahtari (bos = tanimsiz)."""
    return str(_get("evil_groq_api_key", "") or "").strip()


def set_evil_groq_api_key(key):
    """Groq anahtarini kaydeder. Bos deger anahtari TEMIZLER.

    Gorunur sekilde kisa (<=10 karakter) anahtar reddedilir -> False.
    """
    ks = str(key or "").strip()
    if ks and len(ks) <= 10:
        return False
    return _set("evil_groq_api_key", ks)


def get_evil_groq_model():
    """Kullanilacak Groq modeli (varsayilan: GPT-OSS-120B)."""
    model = str(_get("evil_groq_model", GROQ_MODEL_DEFAULT) or "").strip()
    return model or GROQ_MODEL_DEFAULT


def set_evil_groq_model(model):
    ms = str(model or "").strip()
    if not ms:
        return False
    return _set("evil_groq_model", ms)


def get_evil_projects_root():
    """Evil Mode proje klasorlerinin koku (varsayilan: Documents\\AgentSpace-Evil)."""
    root = str(_get("evil_projects_root", "") or "").strip()
    return root or _default_projects_root()


def set_evil_projects_root(path):
    ps = str(path or "").strip()
    if not ps:
        return False
    return _set("evil_projects_root", ps)


def get_evil_auto_launch_opencode():
    """Teslimde `opencode` komutu terminale otomatik yazilsin mi? (varsayilan: evet)"""
    return _get_bool("evil_auto_launch_opencode", AUTO_LAUNCH_OPENCODE_DEFAULT)


def set_evil_auto_launch_opencode(flag):
    return _set("evil_auto_launch_opencode", bool(flag))


def get_evil_daily_project_limit():
    """Gunluk yeni proje limiti (1-20; varsayilan 3) — kontrolsuz uretimi sinirlar."""
    return _get_int("evil_daily_project_limit", DAILY_PROJECT_LIMIT_DEFAULT, 1, _DAILY_PROJECT_LIMIT_MAX)


def set_evil_daily_project_limit(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return False
    return _set("evil_daily_project_limit", max(1, min(_DAILY_PROJECT_LIMIT_MAX, value)))


def get_evil_cycle_cooldown_sn():
    """Proje bitisi ile yeni dongu arasi bekleme (0-3600 sn; varsayilan 30)."""
    return _get_int("evil_cycle_cooldown_sn", CYCLE_COOLDOWN_SN_DEFAULT, 0, _CYCLE_COOLDOWN_SN_MAX)


def set_evil_cycle_cooldown_sn(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return False
    return _set("evil_cycle_cooldown_sn", max(0, min(_CYCLE_COOLDOWN_SN_MAX, value)))


def get_evil_stage_max_tokens(asama=None):
    """Asama bazli cevap token butcesi.

    Taban `evil_stage_max_tokens` (varsayilan 4096); S4/S5 gibi uzun cikti
    ureten asamalar 2x alir (ust sinir 16.384). `asama` verilmezse taban doner.
    """
    base = _get_int("evil_stage_max_tokens", STAGE_MAX_TOKENS_DEFAULT, 1, _STAGE_MAX_TOKENS_MAX)
    carpan = _STAGE_CARPAN.get(str(asama or "").upper(), 1)
    return min(base * carpan, _STAGE_MAX_CEILING)


# --- FIX-2: reasoning eforu (gpt-oss-120b thinking butcesi) ------------------

REASONING_EFFORT_DEFAULT = "low"
_REASONING_EFFORTS = ("low", "medium", "high")


def get_evil_reasoning_effort():
    """Asama cagrilari icin reasoning eforu (low/medium/high; varsayilan low)."""
    value = str(_get("evil_reasoning_effort", REASONING_EFFORT_DEFAULT) or "").strip().lower()
    return value if value in _REASONING_EFFORTS else REASONING_EFFORT_DEFAULT


def set_evil_reasoning_effort(value):
    """Reasoning eforunu kaydeder. Bos -> varsayilana doner; gecersiz -> False."""
    vs = str(value or "").strip().lower()
    if not vs:
        return _set("evil_reasoning_effort", REASONING_EFFORT_DEFAULT)
    if vs not in _REASONING_EFFORTS:
        return False
    return _set("evil_reasoning_effort", vs)


def set_evil_stage_max_tokens(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return False
    return _set("evil_stage_max_tokens", max(1, min(_STAGE_MAX_TOKENS_MAX, value)))


def get_evil_research_min_interval_sn():
    """Arama istekleri arasi azami bekleme (sn; tek host icin nazik olma)."""
    return _get_int("evil_research_min_interval_sn", RESEARCH_MIN_INTERVAL_SN_DEFAULT, 0, 60)


def set_evil_research_min_interval_sn(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return False
    return _set("evil_research_min_interval_sn", max(0, min(60, int(value))))


# --- FIX-1: rate limit (Groq çağrı nefes aralığı) ----------------------------

CAGRI_ARALIGI_SN_DEFAULT = 3


def get_evil_cagri_araligi_sn():
    """Groq çağrıları arasındaki minimum nefes aralığı (sn; burst kırar)."""
    return _get_int("evil_cagri_araligi_sn", CAGRI_ARALIGI_SN_DEFAULT, 0, 60)


def set_evil_cagri_araligi_sn(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return False
    return _set("evil_cagri_araligi_sn", max(0, min(60, value)))


# --- FIX-4: usage.jsonl budama -----------------------------------------------

USAGE_BUDAMA_SATIR_DEFAULT = 10000


def get_evil_usage_budama_satir():
    """usage.jsonl'de tutulacak azami satir (eski satirlar budanir; FIX-4/Bug #10)."""
    return _get_int("evil_usage_budama_satir", USAGE_BUDAMA_SATIR_DEFAULT, 100, 1000000)


def set_evil_usage_budama_satir(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return False
    return _set("evil_usage_budama_satir", max(100, min(1000000, value)))


# --- Yardimcilar -------------------------------------------------------------

def mask_key(key):
    """API anahtarini loglamak guvenli hale getirir (asla tam anahtar donmez)."""
    ks = str(key or "")
    if not ks:
        return ""
    if len(ks) <= 8:
        return ks[:2] + "***"
    return ks[:4] + "..." + ks[-4:]


def usage_log_path():
    """Groq kullanim kaydinin yazildigi JSONL dosyasi (proje kokunde)."""
    return os.path.join(get_evil_projects_root(), "usage.jsonl")


# ---------------------------------------------------------------------------
# Offline self-test (gercek config'e DOKUNMAZ; gecici dizine patch'ler):
#   python -m backend.evil.evil_config
# ---------------------------------------------------------------------------


def _self_test():
    import shutil
    import tempfile

    global _default_projects_root
    orig_dir, orig_file = config_manager.APP_DATA_DIR, config_manager.CONFIG_FILE
    orig_root = _default_projects_root
    tmp = tempfile.mkdtemp(prefix="evil_cfg_test_")
    failures = 0

    def check(label, got, expected):
        nonlocal failures
        if got != expected:
            failures += 1
            print(f"[evil_cfg] FAIL: {label} -> {got!r} (beklenen {expected!r})")

    try:
        config_manager.APP_DATA_DIR = tmp
        config_manager.CONFIG_FILE = os.path.join(tmp, "config.json")
        _default_projects_root = lambda: os.path.join(tmp, "evil-root")

        # 1) Bos config -> varsayilanlar.
        check("enabled varsayilan (kapali)", get_evil_enabled(), False)
        check("groq anahtar varsayilan (bos)", get_evil_groq_api_key(), "")
        check("groq model varsayilan", get_evil_groq_model(), GROQ_MODEL_DEFAULT)
        check("proje koku varsayilan", get_evil_projects_root(), os.path.join(tmp, "evil-root"))
        check("auto_launch varsayilan (evet)", get_evil_auto_launch_opencode(), True)
        check("gunluk limit varsayilan", get_evil_daily_project_limit(), 3)
        check("cooldown varsayilan", get_evil_cycle_cooldown_sn(), 30)
        check("asama token varsayilan", get_evil_stage_max_tokens(), 4096)
        check("S1 butce taban", get_evil_stage_max_tokens("S1"), 4096)
        check("S4 butce 2x", get_evil_stage_max_tokens("S4"), 8192)
        check("S5 butce 2x", get_evil_stage_max_tokens("S5"), 8192)
        check("reasoning eforu varsayilan", get_evil_reasoning_effort(), "low")
        check("arastirma araligi varsayilan", get_evil_research_min_interval_sn(), 2)

        # 2) Yaz/oku round-trip.
        assert set_evil_enabled(True), "set_evil_enabled yazamadi"
        check("enabled round-trip", get_evil_enabled(), True)
        assert set_evil_groq_api_key("gsk_test_key_1234567890"), "set_evil_groq_api_key yazamadi"
        check("groq anahtar round-trip", get_evil_groq_api_key(), "gsk_test_key_1234567890")
        assert set_evil_groq_model("openai/gpt-oss-120b-x"), "set_evil_groq_model yazamadi"
        check("groq model round-trip", get_evil_groq_model(), "openai/gpt-oss-120b-x")
        assert set_evil_projects_root("D:\\evil"), "set_evil_projects_root yazamadi"
        check("proje koku round-trip", get_evil_projects_root(), "D:\\evil")
        assert set_evil_auto_launch_opencode(False), "set_evil_auto_launch_opencode yazamadi"
        check("auto_launch round-trip", get_evil_auto_launch_opencode(), False)
        assert set_evil_daily_project_limit(5), "set_evil_daily_project_limit yazamadi"
        check("gunluk limit round-trip", get_evil_daily_project_limit(), 5)
        assert set_evil_cycle_cooldown_sn(120), "set_evil_cycle_cooldown_sn yazamadi"
        check("cooldown round-trip", get_evil_cycle_cooldown_sn(), 120)
        assert set_evil_stage_max_tokens(4000), "set_evil_stage_max_tokens yazamadi"
        check("asama token round-trip", get_evil_stage_max_tokens(), 4000)
        check("S4 round-trip 2x", get_evil_stage_max_tokens("S4"), 8000)
        assert set_evil_stage_max_tokens(10000), "buyuk taban yazilabilmeli"
        check("S4 ust sinir 16384", get_evil_stage_max_tokens("S4"), 16384)
        assert set_evil_reasoning_effort("medium"), "reasoning eforu yazilabilmeli"
        check("reasoning eforu round-trip", get_evil_reasoning_effort(), "medium")
        check("gecersiz reasoning eforu", set_evil_reasoning_effort("super"), False)
        assert set_evil_reasoning_effort(""), "bos varsayilana donebilmeli"
        check("bos efor -> low", get_evil_reasoning_effort(), "low")
        assert set_evil_research_min_interval_sn(5), "set_evil_research_min_interval_sn yazamadi"
        check("arastirma araligi round-trip", get_evil_research_min_interval_sn(), 5)
        check("cagri araligi varsayilan", get_evil_cagri_araligi_sn(), 3)
        assert set_evil_cagri_araligi_sn(7), "set_evil_cagri_araligi_sn yazamadi"
        check("cagri araligi round-trip", get_evil_cagri_araligi_sn(), 7)
        assert set_evil_cagri_araligi_sn(999), "sinir yazilabilmeli"
        check("cagri araligi ust sinir 60", get_evil_cagri_araligi_sn(), 60)
        check("usage budama varsayilan", get_evil_usage_budama_satir(), 10000)
        assert set_evil_usage_budama_satir(500), "usage budama yazilabilmeli"
        check("usage budama round-trip", get_evil_usage_budama_satir(), 500)
        assert set_evil_usage_budama_satir(1), "sinir yazilabilmeli"
        check("usage budama alt sinir 100", get_evil_usage_budama_satir(), 100)

        # 3) Gecersiz degerler sinirlara/varsayilana duser.
        check("kisa anahtar reddedildi", set_evil_groq_api_key("gsk_short"), False)
        check("kisa anahtar kayitli degil", get_evil_groq_api_key(), "gsk_test_key_1234567890")
        assert set_evil_daily_project_limit(0), "limit 0 yazilabilmeli (sinirlanir)"
        check("gunluk limit alt sinir 1", get_evil_daily_project_limit(), 1)
        assert set_evil_daily_project_limit(999), "limit 999 yazilabilmeli (sinirlanir)"
        check("gunluk limit ust sinir 20", get_evil_daily_project_limit(), 20)
        assert set_evil_cycle_cooldown_sn(-5), "cooldown -5 yazilabilmeli (sinirlanir)"
        check("cooldown alt sinir 0", get_evil_cycle_cooldown_sn(), 0)
        c = config_manager.load_config()
        c["evil_stage_max_tokens"] = "abc"
        config_manager.save_config(c)
        check("bozuk asama token -> varsayilan", get_evil_stage_max_tokens(), 4096)

        # 4) MIGRASYON TUZAGI: groq_* silinir, evil_* SAG KALIR (KRITIK).
        config_manager.save_config(
            {
                "evil_groq_api_key": "gsk_evil_keep_1234567890",
                "evil_groq_model": "openai/gpt-oss-120b",
                "groq_api_key": "gsk_legacy",
                "groq_model": "openai/gpt-oss-120b",
                "groq_routing_enabled": True,
            }
        )
        c = config_manager.load_config()
        check("migration: groq_api_key silindi", "groq_api_key" in c, False)
        check("migration: groq_model silindi", "groq_model" in c, False)
        check("migration: groq_routing silindi", "groq_routing_enabled" in c, False)
        check("migration: evil_groq_api_key SAG KALDI", get_evil_groq_api_key(), "gsk_evil_keep_1234567890")
        check("migration: evil_groq_model SAG KALDI", get_evil_groq_model(), "openai/gpt-oss-120b")

        # 5) Anahtar temizleme + maskeleme + kullanim yolu.
        assert set_evil_groq_api_key(""), "bos anahtar temizleyebilmeli"
        check("anahtar temizlendi", get_evil_groq_api_key(), "")
        check("maskeleme bos", mask_key(""), "")
        masked = mask_key("gsk_test_key_1234567890")
        check("maskeleme tam anahtar dondurmez", masked == "gsk_test_key_1234567890", False)
        assert set_evil_projects_root(os.path.join(tmp, "evil-root"))
        check("kullanim yolu", usage_log_path(), os.path.join(tmp, "evil-root", "usage.jsonl"))
    finally:
        config_manager.APP_DATA_DIR, config_manager.CONFIG_FILE = orig_dir, orig_file
        _default_projects_root = orig_root
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print(f"[FAIL] evil_config self-test: {failures} hata")
        raise SystemExit(1)
    print("[OK] evil_config self-test gecti.")


if __name__ == "__main__":
    _self_test()
