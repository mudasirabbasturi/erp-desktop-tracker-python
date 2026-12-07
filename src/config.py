import os
import sys
from pathlib import Path

from .secure_store import load_secure_json, save_secure_json, validate_api_domain

APP_NAME = "BidwinnersEnterpriseTracker"
APP_VERSION = "3.3.4"


def get_data_dir() -> Path:
    """Returns persistent AppData folder in production or local ./data in dev."""
    if getattr(sys, "frozen", False):
        base = Path(os.environ.get("APPDATA") or Path.home()) / APP_NAME
    else:
        base = Path(__file__).resolve().parent.parent / "data"
    base.mkdir(parents=True, exist_ok=True)
    return base


DATA_DIR = get_data_dir()
CONFIG_FILE = DATA_DIR / "config.json"
SESSION_FILE = DATA_DIR / "session.json"
QUEUE_DB_FILE = DATA_DIR / "upload_queue.db"
QUEUE_IMG_DIR = DATA_DIR / "queued_screenshots"
NOTIFICATIONS_FILE = DATA_DIR / "notifications.json"
LOG_FILE = DATA_DIR / "tracker.log"

QUEUE_IMG_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_CONFIG = {
    "api_base_url": "https://enterprise.bidwinners.net",
    "proxy_url": "",
    "license_key": "",
    "standby_poll_interval_sec": 30,
    "screenshot_interval": 120,
    "webp_quality": 75,
    "deduplication_enabled": True,
    "capture_mode": "combined",  # "combined" | "separate"
    "call_mode": "auto_connect",  # "auto_connect" | "ring_to_accept"
    "notification_retention_days": 7,
    "notification_sound_enabled": True,
    "notification_sound": "chime",  # "chime" | "subtle" | "urgent" | "muted" | custom .wav URL
    "ui_mode": "with_ui",
    "logout_protected": True,
    "admin_logout_password": "Admin@2026",
    "screenshot_consent": "silent",  # "silent" | "notify" | "ask"
    "action_modes": {
        "periodic_screenshot": "silent",  # "silent" | "notify" | "ask"
        "instant_screenshot": "silent",   # "silent" | "notify" | "ask"
        "live_screen": "silent",          # "silent" | "notify" | "ask"
        "voice_call": "notify",           # "notify" | "ask"
        "remote_listen": "notify",        # "notify" | "ask"
    },
    "privacy_blur": False,
    "sensitive_apps": ["1Password", "Bitwarden", "KeePass"],
    "global_allowed_ips": [],
    "user_ip_policy": {
        "mode": "office_only",
        "inherit_global_ips": True,
        "user_allowed_ips": [],
    },
}


def load_json(path: Path, default: dict) -> dict:
    return load_secure_json(path, default)


def save_json(path: Path, data: dict) -> None:
    save_secure_json(path, data)


def apply_remote_domain_if_valid(new_url: str | None) -> bool:
    """Safely migrates api_base_url only after verifying `/api/ping` succeeds."""
    if not new_url:
        return False
    cfg = load_config()
    current = (cfg.get("api_base_url") or "").strip().rstrip("/")
    candidate = str(new_url).strip().rstrip("/")
    if not candidate or candidate == current:
        return False
    ok, result = validate_api_domain(candidate)
    if ok:
        cfg["api_base_url"] = result
        save_config(cfg)
        return True
    return False


def load_config() -> dict:
    return load_json(CONFIG_FILE, DEFAULT_CONFIG)


def save_config(cfg: dict) -> None:
    save_json(CONFIG_FILE, cfg)


def load_session() -> dict:
    return load_json(SESSION_FILE, {})


def save_session(session: dict) -> None:
    save_json(SESSION_FILE, session)


def clear_session() -> None:
    if SESSION_FILE.exists():
        try:
            SESSION_FILE.unlink()
        except Exception:
            pass
