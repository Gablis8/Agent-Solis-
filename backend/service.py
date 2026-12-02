import logging
import os

from backend import config_manager
from backend.evil import evil_config, evil_groq_client
from backend.gemini_client import test_connection

logger = logging.getLogger(__name__)


def get_state():
    return {
        "state": config_manager.get_setup_state(),
        "model": config_manager.get_model(),
        "autonomous_mode": config_manager.get_autonomous_mode(),
    }


def save_api_key(api_key):
    api_key = (api_key or "").strip()
    if not api_key:
        return {"success": False, "error": "API key cannot be empty."}

    result = test_connection(api_key)
    if not result["success"]:
        reason = result.get("error", "unknown error")
        return {
            "success": False,
            "error": f"Could not connect to the Google Gemini API. {reason}",
        }

    if not config_manager.save_api_key(api_key):
        return {"success": False, "error": "Failed to save configuration locally."}

    config_manager.mark_gemini_configured()
    return {
        "success": True,
        "message": "Google Gemini API connected successfully.",
        "state": config_manager.get_setup_state(),
    }


def set_project_folder(path):
    path = (path or "").strip()
    if not path or not os.path.isdir(path):
        return {"success": False, "error": "Selected path is not a valid folder."}
    if not config_manager.set_project_folder(path):
        return {"success": False, "error": "Failed to save folder to configuration."}
    return {
        "success": True,
        "folder": path,
        "name": os.path.basename(os.path.normpath(path)) or path,
    }


def get_workspace_status():
    folder = config_manager.get_project_folder()
    folder_exists = bool(folder and os.path.isdir(folder))
    if folder and not folder_exists:
        config_manager.set_project_folder("")
    return {"folder": folder if folder_exists else "", "configured": folder_exists}


def review_approve():
    """Create an approved Git checkpoint for the current project folder."""
    from backend.review_service import create_checkpoint

    folder = config_manager.get_project_folder()
    if not folder or not os.path.isdir(folder):
        return {"success": False, "error": "Project Folder seÃ§ilmemiÅŸ."}
    return create_checkpoint(folder)


def review_reject_feedback(feedback):
    """Rollback to checkpoint, then turn rejected feedback into an OpenCode fix prompt."""
    from backend.review_service import generate_fix_prompt, rollback_to_checkpoint

    feedback = (feedback or "").strip()
    if not feedback:
        return {"success": False, "error": "Feedback boÅŸ olamaz."}

    folder = config_manager.get_project_folder()
    if not folder or not os.path.isdir(folder):
        return {"success": False, "error": "Project Folder seÃ§ilmemiÅŸ."}

    rollback_result = rollback_to_checkpoint(folder)
    if not rollback_result["success"]:
        logger.warning("Rollback failed before fix prompt: %s", rollback_result.get("error"))
        return {"success": False, "error": "Geri alma baÅŸarÄ±sÄ±z: " + rollback_result.get("error", "Bilinmeyen hata")}

    return generate_fix_prompt(feedback)


def get_review_status():
    approved = config_manager.get_approved_commit()
    return {
        "approved": approved if approved.get("hash") else None,
    }

def save_gemini_key(key):
    """UST BAR API MODALI: tek Gemini API anahtarini kaydeder.

    Liste de verilebilir (eski coklu-API cagrilari icin uyum); yalnizca ilk
    gecerli anahtar yazilir. Groq tamamen kaldirildi.
    """
    keys = key if isinstance(key, (list, tuple)) else [key]
    gk = []
    for k in keys:
        if not k:
            continue
        ks = str(k).strip()
        if len(ks) > 10:
            gk.append(ks)
    if not gk:
        return {
            "success": False,
            "error": "En az bir Google Gemini API anahtarı girin.",
        }

    try:
        if not config_manager.save_gemini_api_keys(gk[:1]):
            return {"success": False, "error": "Ayarlar dosyasına yazılamadı."}
        config_manager.mark_gemini_configured()
    except Exception as e:
        logger.warning("save_gemini_key failed: %s", e)
        return {"success": False, "error": str(e)}

    return {
        "success": True,
        "message": "Kaydedildi: 1 Gemini anahtarı (gemini-3.5-flash-lite).",
        "gemini_count": 1,
    }


def save_evil_groq_key(key):
    """API MODALI: Evil Mode Groq anahtarini kaydeder (config: `evil_groq_api_key`).

    - Bos birakilirsa anahtar TEMIZLENIR (gorunen = kayitli).
    - Gorunur sekilde kisa anahtar kaydedilmez.
    - Baglanti testi yapilir: acik yetki hatasi (401/403) -> KAYDEDILMEZ;
      ag/kota gibi diger sorunlar -> kaydedilir ama uyari doner.
    """
    ks = str(key or "").strip()
    if not ks:
        if not evil_config.set_evil_groq_api_key(""):
            return {"success": False, "error": "Ayarlar dosyasına yazılamadı."}
        return {"success": True, "message": "Groq anahtarı temizlendi."}
    if len(ks) <= 10:
        return {"success": False, "error": "Groq API anahtarı çok kısa görünüyor."}

    try:
        test = evil_groq_client.test_connection(api_key=ks)
    except Exception as e:  # asla beklenmez; yine de kaydi kirma
        logger.warning("Groq baglanti testi hatasi: %s", e)
        test = {"success": False, "error": str(e), "status": None}

    if not test.get("success"):
        status = test.get("status")
        if status == 401:
            # Yalnizca 401 anahtari gecersiz kilar. 403 = WAF/izin engeli
            # (orn. Cloudflare 403/error 1010) — anahtar gecersiz DEGILDIR;
            # asagidaki yolla kaydedilir ve yalnizca uyari donulur.
            return {
                "success": False,
                "error": "Groq API anahtarı geçersiz (HTTP 401). Kaydedilmedi.",
            }
        if not evil_config.set_evil_groq_api_key(ks):
            return {"success": False, "error": "Ayarlar dosyasına yazılamadı."}
        return {
            "success": True,
            "message": "Groq anahtarı kaydedildi ancak doğrulanamadı: "
            + str(test.get("error", "bilinmeyen hata")),
        }

    if not evil_config.set_evil_groq_api_key(ks):
        return {"success": False, "error": "Ayarlar dosyasına yazılamadı."}
    return {
        "success": True,
        "message": "Groq anahtarı kaydedildi ve doğrulandı (%s)."
        % (test.get("model") or evil_config.get_evil_groq_model()),
    }


def save_modal_api_keys(gemini_key, groq_key=None):
    """API MODALI: Gemini + (opsiyonel) Groq anahtarlarini tek islemde kaydeder.

    `groq_key=None` verilirse Groq ayarina DOKUNULMAZ (eski tek-API cagrilari).
    """
    gem = save_gemini_key(gemini_key)
    if not gem.get("success"):
        return gem
    message = gem.get("message", "")
    if groq_key is not None:
        groq = save_evil_groq_key(groq_key)
        if not groq.get("success"):
            return {
                "success": False,
                "error": "Gemini kaydedildi; Groq: " + groq.get("error", "kaydedilemedi."),
            }
        message = (message + " " + groq.get("message", "")).strip()
    return {"success": True, "message": message, "gemini_count": gem.get("gemini_count", 1)}


# ---------------------------------------------------------------------------
# Self-test (offline; gerçek config'e/ağa dokunmaz): python -m backend.service
# ---------------------------------------------------------------------------


def _self_test():
    failures = 0
    orig = {
        "save_gemini_api_keys": config_manager.save_gemini_api_keys,
        "mark_gemini_configured": config_manager.mark_gemini_configured,
        "get_gemini_api_key": config_manager.get_gemini_api_key,
        "set_evil_groq_api_key": evil_config.set_evil_groq_api_key,
        "test_connection": evil_groq_client.test_connection,
    }
    saved = {"gemini": None}

    def _ok(*a, **k):
        return True

    try:
        config_manager.save_gemini_api_keys = lambda ks: saved.__setitem__("gemini", list(ks)) or True
        config_manager.mark_gemini_configured = _ok

        # 1) Tek anahtar kaydedilir (tek API gecisi).
        saved["gemini"] = None
        r = save_gemini_key("AIzaSy_0000000000000000")
        if not r.get("success") or saved["gemini"] != ["AIzaSy_0000000000000000"]:
            failures += 1
            print("[service] FAIL: tek anahtar kaydedilmedi:", r, saved)
        if r.get("gemini_count") != 1:
            failures += 1
            print("[service] FAIL: sonuc gemini_count=1 icermeli:", r)

        # 2) Liste verilirse yalnizca ILK anahtar yazilir (coklu API kaldirildi).
        saved["gemini"] = None
        r = save_gemini_key(["AIzaSy_0000000000000000", "AIzaSy_1111111111111111"])
        if not r.get("success") or saved["gemini"] != ["AIzaSy_0000000000000000"]:
            failures += 1
            print("[service] FAIL: coklu listede tek anahtar beklenirdi:", r, saved)

        # 3) Gecersiz/kisa anahtar -> hata.
        r = save_gemini_key("kisa")
        if r.get("success"):
            failures += 1
            print("[service] FAIL: gecersiz anahtar hata olmali:", r)

        # 4) Bos giris -> hata.
        r = save_gemini_key("")
        if r.get("success"):
            failures += 1
            print("[service] FAIL: bos anahtar hata olmali:", r)

        # 5) Groq kaldirildi: test_groq_connection artik yok.
        if hasattr(__import__("backend.service", fromlist=["x"]), "test_groq_connection"):
            failures += 1
            print("[service] FAIL: test_groq_connection silinmemis")

        # --- Evil Mode: Groq anahtar kaydi (Faz 1) ---
        saved["groq"] = None
        evil_config.set_evil_groq_api_key = lambda k: saved.__setitem__("groq", k) or True

        # 6) Gecerli anahtar + test basarili -> kaydedilir ve dogrulanir.
        evil_groq_client.test_connection = lambda api_key=None, model=None: {
            "success": True,
            "text": "OK",
            "model": "openai/gpt-oss-120b",
            "status": 200,
        }
        saved["groq"] = None
        r = save_evil_groq_key("gsk_test_key_1234567890")
        if not r.get("success") or saved["groq"] != "gsk_test_key_1234567890":
            failures += 1
            print("[service] FAIL: groq anahtar kaydedilmedi:", r, saved)

        # 7) Yetki hatasi (401) -> KAYDEDILMEZ.
        evil_groq_client.test_connection = lambda api_key=None, model=None: {
            "success": False,
            "error": "Groq API key is invalid.",
            "status": 401,
        }
        saved["groq"] = None
        r = save_evil_groq_key("gsk_gecersiz_anahtar_123456")
        if r.get("success") or saved["groq"] is not None:
            failures += 1
            print("[service] FAIL: 401 anahtar kaydedilmemeli:", r, saved)

        # 8) Ag hatasi -> kaydedilir ama uyari doner.
        evil_groq_client.test_connection = lambda api_key=None, model=None: {
            "success": False,
            "error": "Groq network error",
            "status": None,
        }
        saved["groq"] = None
        r = save_evil_groq_key("gsk_ag_hatasi_anahtar_1234")
        if not r.get("success") or saved["groq"] != "gsk_ag_hatasi_anahtar_1234" or "doğrulanamadı" not in (r.get("message") or ""):
            failures += 1
            print("[service] FAIL: ag hatasinda kayit + uyari beklenirdi:", r, saved)

        # 8b) 403 (WAF/Cloudflare engeli) -> anahtar GECERSIZ sayilmaz; kayit + uyari.
        evil_groq_client.test_connection = lambda api_key=None, model=None: {
            "success": False,
            "error": "Groq WAF/izin engeli (HTTP 403) — Yanıt: error code: 1010",
            "status": 403,
        }
        saved["groq"] = None
        r = save_evil_groq_key("gsk_waf_engeli_anahtar_1234")
        if not r.get("success") or saved["groq"] != "gsk_waf_engeli_anahtar_1234" or "doğrulanamadı" not in (r.get("message") or ""):
            failures += 1
            print("[service] FAIL: 403 WAF'ta kayit + uyari beklenirdi:", r, saved)

        # 9) Bos groq -> anahtar temizlenir; kisa anahtar -> hata.
        saved["groq"] = None
        r = save_evil_groq_key("")
        if not r.get("success") or saved["groq"] != "":
            failures += 1
            print("[service] FAIL: bos groq anahtar temizlemeli:", r, saved)
        r = save_evil_groq_key("kisa")
        if r.get("success"):
            failures += 1
            print("[service] FAIL: kisa groq anahtar hata olmali:", r)

        # 10) Modal kaydi: Gemini + Groq birlikte.
        evil_groq_client.test_connection = lambda api_key=None, model=None: {
            "success": True,
            "text": "OK",
            "model": "openai/gpt-oss-120b",
            "status": 200,
        }
        saved["gemini"] = None
        saved["groq"] = None
        r = save_modal_api_keys("AIzaSy_0000000000000000", "gsk_test_key_1234567890")
        if (
            not r.get("success")
            or saved["gemini"] != ["AIzaSy_0000000000000000"]
            or saved["groq"] != "gsk_test_key_1234567890"
        ):
            failures += 1
            print("[service] FAIL: modal kaydi ikisini de yazmali:", r, saved)

        # 11) Modal kaydi groq=None -> Groq'a dokunulmaz (eski cagri uyumu).
        saved["groq"] = "eskisi_kalmali"
        r = save_modal_api_keys("AIzaSy_0000000000000000", None)
        if not r.get("success") or saved["groq"] != "eskisi_kalmali":
            failures += 1
            print("[service] FAIL: groq=None dokunmamali:", r, saved)
    finally:
        config_manager.save_gemini_api_keys = orig["save_gemini_api_keys"]
        config_manager.mark_gemini_configured = orig["mark_gemini_configured"]
        config_manager.get_gemini_api_key = orig["get_gemini_api_key"]
        evil_config.set_evil_groq_api_key = orig["set_evil_groq_api_key"]
        evil_groq_client.test_connection = orig["test_connection"]

    if failures:
        raise SystemExit("service self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] service self-test (tek API) gecti.")


if __name__ == "__main__":
    _self_test()

