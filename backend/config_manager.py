import os
import json
import logging

logger = logging.getLogger(__name__)

GEMINI_MODEL = "gemini-3.8-flash"

PROVIDER_GEMINI = "gemini"
DEFAULT_PROVIDER = PROVIDER_GEMINI

AUTONOMOUS_MODE_FULL = "full"
AUTONOMOUS_MODE_SEMI = "semi"
_DEFAULT_AUTONOMOUS_MODE = AUTONOMOUS_MODE_FULL
_VALID_AUTONOMOUS_MODES = {AUTONOMOUS_MODE_FULL, AUTONOMOUS_MODE_SEMI}

APP_DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "AgentSpace")
CONFIG_FILE = os.path.join(APP_DATA_DIR, "config.json")

SETUP_FIRST_RUN = "FIRST_RUN"
SETUP_GEMINI_CONFIGURED = "GEMINI_CONFIGURED"
SETUP_READY = "READY"


def ensure_app_data_dir():
    os.makedirs(APP_DATA_DIR, exist_ok=True)


def load_config():
    if not os.path.exists(CONFIG_FILE):
        return {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning("config.json is not a dict, resetting")
            return {}
        return data
    except (json.JSONDecodeError, IOError) as e:
        logger.warning("Failed to read config.json: %s", e)
        return {}


def save_config(data):
    ensure_app_data_dir()
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return True
    except IOError as e:
        logger.error("Failed to write config.json: %s", e)
        return False


def save_api_key(api_key):
    config = load_config()
    config["gemini_api_key"] = api_key
    config["gemini_model"] = GEMINI_MODEL
    config["provider"] = PROVIDER_GEMINI
    config.pop("groq_api_key", None)
    config.pop("groq_model", None)
    return save_config(config)


def get_api_key():
    config = load_config()
    return config.get("gemini_api_key", "")


def get_gemini_api_key():
    config = load_config()
    return config.get("gemini_api_key", "")


def get_model():
    config = load_config()
    return config.get("gemini_model", GEMINI_MODEL)


def get_provider():
    config = load_config()
    return config.get("provider", DEFAULT_PROVIDER)


def is_gemini_configured():
    key = get_gemini_api_key()
    return bool(key and len(key) > 10)


def is_configured():
    key = get_api_key()
    return bool(key and len(key) > 10)


def get_setup_state():
    if not is_configured():
        return SETUP_FIRST_RUN
    if not get_project_folder():
        return SETUP_GEMINI_CONFIGURED
    return SETUP_READY


def set_project_folder(path):
    config = load_config()
    config["project_folder"] = path
    return save_config(config)


def get_project_folder():
    config = load_config()
    return config.get("project_folder", "")


def mark_gemini_configured():
    config = load_config()
    config["setup_state"] = SETUP_GEMINI_CONFIGURED
    return save_config(config)


def mark_ready():
    config = load_config()
    config["setup_state"] = SETUP_READY
    return save_config(config)


def save_approved_commit(data):
    config = load_config()
    config["approved_commit"] = data
    return save_config(config)


def get_approved_commit():
    config = load_config()
    return config.get("approved_commit") or {}


def clear_approved_commit():
    config = load_config()
    config.pop("approved_commit", None)
    return save_config(config)


def reset_config():
    if os.path.exists(CONFIG_FILE):
        try:
            os.remove(CONFIG_FILE)
        except OSError as e:
            logger.error("Failed to remove config.json: %s", e)


def get_autonomous_mode():
    config = load_config()
    mode = config.get("autonomous_mode", _DEFAULT_AUTONOMOUS_MODE)
    if mode not in _VALID_AUTONOMOUS_MODES:
        return _DEFAULT_AUTONOMOUS_MODE
    return mode


def set_autonomous_mode(mode):
    if mode not in _VALID_AUTONOMOUS_MODES:
        logger.warning("Invalid autonomous_mode %r, ignoring", mode)
        return False
    config = load_config()
    config["autonomous_mode"] = mode
    return save_config(config)
GROQ_MODEL_DEFAULT = 'openai/gpt-oss-120b'
def save_gemini_api_keys(keys):
    c=load_config(); cl=[]
    for k in (keys or []):
        if not k: continue
        ks=str(k).strip()
        if ks and len(ks)>10: cl.append(ks)
    seen=set(); uq=[]
    for k in cl:
        if k not in seen: seen.add(k); uq.append(k)
    c['gemini_api_keys']=uq
    if uq: c['gemini_api_key']=uq[0]
    return save_config(c)
def get_gemini_api_keys():
    c=load_config(); ks=c.get('gemini_api_keys')
    if isinstance(ks,list) and ks:
        cl=[]
        for k in ks:
            k=str(k).strip()
            if k: cl.append(k)
        if cl: return cl
    sg=get_gemini_api_key(); return [sg] if sg else []
def save_groq_api_key(api_key):
    c=load_config(); kk=(api_key or '').strip()
    if kk: c['groq_api_key']=kk
    else: c.pop('groq_api_key',None)
    if 'groq_model' not in c: c['groq_model']=GROQ_MODEL_DEFAULT
    return save_config(c)
def get_groq_api_key():
    c=load_config(); return str(c.get('groq_api_key','')).strip()
def get_groq_model():
    c=load_config(); m=c.get('groq_model',GROQ_MODEL_DEFAULT)
    if not m: m=GROQ_MODEL_DEFAULT
    return str(m)
def set_groq_model(model):
    c=load_config(); m=(model or '').strip()
    if not m: return False
    c['groq_model']=m
    return save_config(c)


# --- Groq yonlendirme (kucuk isler Groq, kritik prompt Gemini) ---------------

def groq_routing_enabled():
    """Kucuk/arka plan isteklerini Groq'a yonlendirme acik mi? (varsayilan: acik).

    Etkin olmasi icin ayrica bir Groq anahtari gerekir (bkz. llm_router.available).
    Kapaliysa / anahtar yoksa sistem eskisi gibi yalnizca Gemini kullanir.
    """
    config = load_config()
    return bool(config.get("groq_routing_enabled", True))


def set_groq_routing_enabled(flag):
    config = load_config()
    config["groq_routing_enabled"] = bool(flag)
    return save_config(config)


def groq_distill_enabled():
    """Adim damitmasi (yapisal JSON) Groq'a gitsin mi? (varsayilan: acik)."""
    config = load_config()
    return bool(config.get("groq_distill_enabled", True))


def set_groq_distill_enabled(flag):
    config = load_config()
    config["groq_distill_enabled"] = bool(flag)
    return save_config(config)


def groq_triage_enabled():
    """Sohbet triyajı (casual mesajlar Groq'a) acik mi? (varsayilan: acik)."""
    config = load_config()
    return bool(config.get("groq_triage_enabled", True))


def set_groq_triage_enabled(flag):
    config = load_config()
    config["groq_triage_enabled"] = bool(flag)
    return save_config(config)


# --- Kalıcı hafıza (MEMORY FAZ 1) -------------------------------------------

MEMORY_DB_FILE = "memory.db"


def get_memory_db_path():
    """Kalıcı hafıza veritabanı yolu (uygulama verisi klasöründe)."""
    return os.path.join(APP_DATA_DIR, MEMORY_DB_FILE)


def memory_enabled():
    """Kalıcı hafıza açık mı? (varsayılan: açık)"""
    config = load_config()
    return bool(config.get("memory_enabled", True))


def set_memory_enabled(flag):
    config = load_config()
    config["memory_enabled"] = bool(flag)
    return save_config(config)


# --- Anlamsal arama + bakım (MEMORY FAZ 3) -----------------------------------

EMBEDDING_MODEL = "gemini-embedding-001"


def get_embedding_model():
    """Gemini embedding modeli (anlamsal arama). Değişirse vektörler yeniden üretilir."""
    config = load_config()
    return str(config.get("embedding_model") or EMBEDDING_MODEL)


def memory_semantic_enabled():
    """Anlamsal (embedding) arama açık mı? (VARSAYILAN: KAPALI — kota tasarrufu).

    Kapatıksa yalnızca FTS5/BM25 kullanılır; anılar vektörsüz kalır ve
    `vec_model` sütunu boş olur. Kullanıcı \"Hatırladıklarım\" panelinden açabilir.
    """
    config = load_config()
    return bool(config.get("memory_semantic_enabled", False))


def set_memory_semantic_enabled(flag):
    config = load_config()
    config["memory_semantic_enabled"] = bool(flag)
    return save_config(config)


def memory_prune_enabled():
    """Eski/az kullanılan ham anıları budama etkinliği (VARSAYILAN: KAPALI)."""
    config = load_config()
    return bool(config.get("memory_prune_enabled", False))


def memory_prune_days():
    """Budama eşiği: `pinned=0`, `use_count=0` ve bu günden eski anılar silinebilir."""
    config = load_config()
    try:
        days = int(config.get("memory_prune_days", 30))
    except (TypeError, ValueError):
        days = 30
    return max(1, days)


# --- Gemini çıktı / düşünme / yedek model (BOŞ YANIT düzeltmesi — F1) ---------

# Büyük isteklerde çıktının kesilmemesi için yüksek tavan.
MAX_OUTPUT_TOKENS_DEFAULT = 65536
# Düşünme (thinking) token bütçesi. 0 = KAPALI (boş yanıt riskini bitirir).
GEMINI_THINKING_BUDGET_DEFAULT = 0
# Birincil model yetmezse sırayla denenecek yedek modeller.
FALLBACK_MODELS_DEFAULT = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash"]
# Boş yanıt / geçici hata için azami yeniden deneme sayısı.
GEMINI_RETRY_MAX_DEFAULT = 2


def get_max_output_tokens():
    """Gemini çıktı token tavanı (BOŞ YANIT düzeltmesi; varsayılan: yüksek tavan)."""
    config = load_config()
    try:
        value = int(config.get("gemini_max_output_tokens", MAX_OUTPUT_TOKENS_DEFAULT))
    except (TypeError, ValueError):
        value = MAX_OUTPUT_TOKENS_DEFAULT
    return value if value > 0 else MAX_OUTPUT_TOKENS_DEFAULT


def set_max_output_tokens(value):
    config = load_config()
    try:
        config["gemini_max_output_tokens"] = max(1, int(value))
    except (TypeError, ValueError):
        return False
    return save_config(config)


def gemini_thinking_budget():
    """Düşünme token bütçesi. 0 = KAPALI (varsayılan; boş yanıt riskini azaltır)."""
    config = load_config()
    try:
        value = int(config.get("gemini_thinking_budget", GEMINI_THINKING_BUDGET_DEFAULT))
    except (TypeError, ValueError):
        value = GEMINI_THINKING_BUDGET_DEFAULT
    return max(0, value)


def set_gemini_thinking_budget(value):
    config = load_config()
    try:
        config["gemini_thinking_budget"] = max(0, int(value))
    except (TypeError, ValueError):
        return False
    return save_config(config)


def get_fallback_models():
    """Birincil model başarısız/boş dönerse sırayla denenecek yedek model listesi."""
    config = load_config()
    models = config.get("gemini_fallback_models")
    if isinstance(models, list):
        cleaned = []
        for m in models:
            ms = str(m or "").strip()
            if ms and ms not in cleaned:
                cleaned.append(ms)
        if cleaned:
            return cleaned
    return list(FALLBACK_MODELS_DEFAULT)


def set_fallback_models(models):
    config = load_config()
    cleaned = []
    for m in models or []:
        ms = str(m or "").strip()
        if ms and ms not in cleaned:
            cleaned.append(ms)
    config["gemini_fallback_models"] = cleaned
    return save_config(config)


def get_gemini_retry_max():
    """Boş yanıt / geçici hata için azami yeniden deneme sayısı (en az 1)."""
    config = load_config()
    try:
        value = int(config.get("gemini_retry_max", GEMINI_RETRY_MAX_DEFAULT))
    except (TypeError, ValueError):
        value = GEMINI_RETRY_MAX_DEFAULT
    return max(1, value)


def set_gemini_retry_max(value):
    config = load_config()
    try:
        config["gemini_retry_max"] = max(1, int(value))
    except (TypeError, ValueError):
        return False
    return save_config(config)


# ---------------------------------------------------------------------------
# Offline test (gerçek config'e DOKUNMAZ; geçici dizine patch'ler)
# ---------------------------------------------------------------------------

def _self_test():
    import shutil
    import tempfile

    global APP_DATA_DIR, CONFIG_FILE
    orig_dir, orig_file = APP_DATA_DIR, CONFIG_FILE
    tmp = tempfile.mkdtemp(prefix="agentspace_cfg_test_")
    failures = 0

    def check(label, got, expected):
        nonlocal failures
        if got != expected:
            failures += 1
            print(f"[cfg] FAIL: {label} -> {got!r} (beklenen {expected!r})")

    try:
        APP_DATA_DIR = tmp
        CONFIG_FILE = os.path.join(tmp, "config.json")

        # 1) Config boşken varsayılanlar.
        check("max_output_tokens varsayılan", get_max_output_tokens(), MAX_OUTPUT_TOKENS_DEFAULT)
        check("thinking_budget varsayılan", gemini_thinking_budget(), GEMINI_THINKING_BUDGET_DEFAULT)
        check("fallback_models varsayılan", get_fallback_models(), list(FALLBACK_MODELS_DEFAULT))
        check("retry_max varsayılan", get_gemini_retry_max(), GEMINI_RETRY_MAX_DEFAULT)
        check("thinking_budget 0 (kapalı)", gemini_thinking_budget(), 0)

        # 2) Yaz/oku round-trip.
        assert set_max_output_tokens(12345), "set_max_output_tokens yazamadı"
        check("max_output_tokens round-trip", get_max_output_tokens(), 12345)
        assert set_gemini_thinking_budget(512), "set_gemini_thinking_budget yazamadı"
        check("thinking_budget round-trip", gemini_thinking_budget(), 512)
        assert set_fallback_models(["gemini-x", "gemini-x", " gemini-y "]), "set_fallback_models yazamadı"
        check("fallback_models temizle+tekilleştir", get_fallback_models(), ["gemini-x", "gemini-y"])
        assert set_gemini_retry_max(3), "set_gemini_retry_max yazamadı"
        check("retry_max round-trip", get_gemini_retry_max(), 3)

        # 3) Bozuk/geçersiz değerler güvenle varsayılana/sınıra düşer.
        c = load_config()
        c["gemini_max_output_tokens"] = "abc"
        save_config(c)
        check("bozuk max_output_tokens", get_max_output_tokens(), MAX_OUTPUT_TOKENS_DEFAULT)

        c = load_config()
        c["gemini_thinking_budget"] = -5
        save_config(c)
        check("negatif thinking_budget -> 0", gemini_thinking_budget(), 0)

        c = load_config()
        c["gemini_fallback_models"] = "not-a-list"
        save_config(c)
        check("bozuk fallback_models", get_fallback_models(), list(FALLBACK_MODELS_DEFAULT))

        c = load_config()
        c["gemini_retry_max"] = 0
        save_config(c)
        check("retry_max alt sınır 1", get_gemini_retry_max(), 1)

        # 4) Boş liste yazılırsa varsayılana düşer (yedek model daima var).
        assert set_fallback_models([]), "set_fallback_models([]) yazamadı"
        check("boş fallback_models -> varsayılan", get_fallback_models(), list(FALLBACK_MODELS_DEFAULT))
    finally:
        APP_DATA_DIR, CONFIG_FILE = orig_dir, orig_file
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print(f"[FAIL] config_manager self-test: {failures} hata")
        raise SystemExit(1)
    print("[OK] config_manager self-test geçti.")


if __name__ == "__main__":
    _self_test()
