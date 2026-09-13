import os
import json
import logging

logger = logging.getLogger(__name__)

GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"

GEMINI_MODEL = "gemini-3.8-flash"

PROVIDER_GROQ = "groq"
PROVIDER_GEMINI = "gemini"
DEFAULT_PROVIDER = PROVIDER_GROQ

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
    config["groq_api_key"] = api_key
    config["groq_model"] = GROQ_MODEL
    config["provider"] = PROVIDER_GROQ
    return save_config(config)


def get_api_key():
    config = load_config()
    return config.get("groq_api_key", "")


def get_gemini_api_key():
    config = load_config()
    return config.get("gemini_api_key", "")


def get_model():
    config = load_config()
    if config.get("provider") == PROVIDER_GEMINI:
        return config.get("gemini_model", GEMINI_MODEL)
    return config.get("groq_model", GROQ_MODEL)


def get_provider():
    config = load_config()
    return config.get("provider", DEFAULT_PROVIDER)


def get_groq_model():
    config = load_config()
    return config.get("groq_model", GROQ_MODEL)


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