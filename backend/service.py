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

def save_multi_api_keys(gemini_keys=None, groq_key=None):
    try:
        from backend import config_manager
        config_manager.save_gemini_api_keys(gemini_keys or [])
        config_manager.save_groq_api_key(groq_key or "")
        return {"success": True}
    except Exception as e:
        logger.warning("save_multi_api_keys failed: %s", e)
        return {"success": False, "error": str(e)}
