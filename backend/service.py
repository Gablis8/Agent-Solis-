import logging
import os

from backend import config_manager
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

def save_multi_api_keys(gemini_keys=None, groq_key=None, groq_routing=None):
    """Upsuz API modalindan gelen 6 Gemini + 1 Groq anahtarini kaydeder.

    - Gemini listesi VERILMEDIGI surece mevcut listeye dokunulmaz.
    - Groq alan BOS birakilirsa mevcut Groq anahtari korunur.
    - `groq_routing` verilirse "kucuk isleri Groq'a yonlendir" toggle'i guncellenir
      (None -> dokunulmaz).
    """
    gk = []
    for k in (gemini_keys or []):
        if not k:
            continue
        ks = str(k).strip()
        if len(ks) > 10:
            gk.append(ks)
    gq = (groq_key or "").strip()
    toggle = None if groq_routing is None else bool(groq_routing)

    if not gk and not gq and toggle is None:
        return {
            "success": False,
            "error": "En az bir Google Gemini API anahtarı girin.",
        }

    try:
        if gk:
            if not config_manager.save_gemini_api_keys(gk):
                return {"success": False, "error": "Ayarlar dosyasına yazılamadı."}
            config_manager.mark_gemini_configured()
        if gq:
            if not config_manager.save_groq_api_key(gq):
                return {"success": False, "error": "Ayarlar dosyasına yazılamadı."}
        if toggle is not None:
            if not config_manager.set_groq_routing_enabled(toggle):
                return {"success": False, "error": "Ayarlar dosyasına yazılamadı."}
    except Exception as e:
        logger.warning("save_multi_api_keys failed: %s", e)
        return {"success": False, "error": str(e)}

    parts = []
    if gk:
        parts.append("%d Gemini anahtarı" % len(gk))
    if gq:
        parts.append("1 Groq anahtarı")
    if toggle is not None:
        parts.append("Groq yönlendirmesi %s" % ("açık" if toggle else "kapalı"))
    return {
        "success": True,
        "message": "Kaydedildi: " + " + ".join(parts) + ".",
        "gemini_count": len(gk),
        "groq_saved": bool(gq),
        "groq_routing": toggle,
    }


def test_groq_connection(groq_key=None):
    """Groq baglanti testi (kucuk is). Anahtar verilmezse config'teki denenir."""
    from backend import groq_client

    key = (groq_key or "").strip() or (
        config_manager.get_groq_api_key() or ""
    ).strip()
    if not key:
        return {"success": False, "error": "Groq API anahtarı boş."}
    result = groq_client.test_connection(key)
    if result.get("success"):
        model = result.get("model") or config_manager.get_groq_model()
        return {"success": True, "message": "Groq bağlantısı başarılı (%s)." % model}
    return {
        "success": False,
        "error": result.get("error", "Groq bağlantısı başarısız."),
    }


# ---------------------------------------------------------------------------
# Self-test (offline; gerçek config'e/ağa dokunmaz): python -m backend.service
# ---------------------------------------------------------------------------


def _self_test():
    from backend import groq_client

    failures = 0
    orig = {
        "save_gemini_api_keys": config_manager.save_gemini_api_keys,
        "save_groq_api_key": config_manager.save_groq_api_key,
        "set_groq_routing_enabled": config_manager.set_groq_routing_enabled,
        "mark_gemini_configured": config_manager.mark_gemini_configured,
        "get_groq_api_key": config_manager.get_groq_api_key,
        "get_groq_model": config_manager.get_groq_model,
    }
    saved = {"gemini": None, "groq": None, "routing": "unchanged"}

    def _ok(*a, **k):
        return True

    try:
        config_manager.save_gemini_api_keys = lambda ks: saved.__setitem__("gemini", list(ks)) or True
        config_manager.save_groq_api_key = lambda k: saved.__setitem__("groq", k) or True
        config_manager.set_groq_routing_enabled = lambda f: saved.__setitem__("routing", bool(f)) or True
        config_manager.mark_gemini_configured = _ok

        # 1) Toggle + anahtarlar birlikte kaydedilir.
        saved["gemini"] = saved["groq"] = None
        saved["routing"] = "unchanged"
        r = save_multi_api_keys(
            ["AIzaSy_0000000000000000"], "gsk_1234567890", groq_routing=False
        )
        if not r.get("success") or saved["routing"] is not False:
            failures += 1
            print("[service] FAIL: toggle kaydedilmedi:", r, saved)
        if r.get("groq_routing") is not False:
            failures += 1
            print("[service] FAIL: sonuc toggle icermeli:", r)

        # 2) Toggle verilmezse (None) mevcut deger KORUNUR.
        saved["routing"] = "unchanged"
        r = save_multi_api_keys(["AIzaSy_0000000000000000"], "", None)
        if not r.get("success") or saved["routing"] != "unchanged":
            failures += 1
            print("[service] FAIL: toggle None iken dokunulmamali:", r, saved)

        # 3) Hicbir sey verilmezse hata.
        r = save_multi_api_keys([], "", None)
        if r.get("success"):
            failures += 1
            print("[service] FAIL: bos girdi hata olmali:", r)

        # 4) Sadece toggle (anahtarsiz) kaydedilebilir.
        saved["routing"] = "unchanged"
        r = save_multi_api_keys([], "", True)
        if not r.get("success") or saved["routing"] is not True:
            failures += 1
            print("[service] FAIL: sadece toggle kaydedilmeli:", r, saved)

        # 5) test_groq_connection: bos anahtar -> hata; basarili -> mesaj.
        config_manager.get_groq_api_key = lambda: ""
        r = test_groq_connection("")
        if r.get("success") or "boş" not in (r.get("error") or ""):
            failures += 1
            print("[service] FAIL: bos anahtar testi:", r)

        orig_test = groq_client.test_connection
        groq_client.test_connection = lambda key, model=None: {
            "success": True,
            "text": "OK",
            "model": "openai/gpt-oss-120b",
        }
        config_manager.get_groq_model = lambda: "openai/gpt-oss-120b"
        r = test_groq_connection("gsk_1234567890")
        if not r.get("success") or "başarılı" not in (r.get("message") or ""):
            failures += 1
            print("[service] FAIL: basarili Groq testi:", r)
        groq_client.test_connection = lambda key, model=None: {
            "success": False,
            "error": "Groq API key is invalid.",
        }
        r = test_groq_connection("gsk_1234567890")
        if r.get("success") or r.get("error") != "Groq API key is invalid.":
            failures += 1
            print("[service] FAIL: basarisiz Groq testi:", r)
        groq_client.test_connection = orig_test
    finally:
        config_manager.save_gemini_api_keys = orig["save_gemini_api_keys"]
        config_manager.save_groq_api_key = orig["save_groq_api_key"]
        config_manager.set_groq_routing_enabled = orig["set_groq_routing_enabled"]
        config_manager.mark_gemini_configured = orig["mark_gemini_configured"]
        config_manager.get_groq_api_key = orig["get_groq_api_key"]
        config_manager.get_groq_model = orig["get_groq_model"]

    if failures:
        raise SystemExit("service self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] service self-test (G3: toggle + Groq testi) gecti.")


if __name__ == "__main__":
    _self_test()

