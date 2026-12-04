import hashlib
import logging
import threading
import time
from pathlib import Path
import requests

try:
    import winsound
    WINSOUND_AVAILABLE = True
except Exception:
    winsound = None
    WINSOUND_AVAILABLE = False

from .config import DATA_DIR

SOUNDS_DIR = DATA_DIR / "sounds"
SOUNDS_DIR.mkdir(parents=True, exist_ok=True)


def _resolve_custom_wav(sound_spec: str) -> Path | None:
    """Extensible custom .wav loader: supports local path or HTTP(S) .wav cached in data/sounds/."""
    if not sound_spec:
        return None
    if sound_spec.startswith(("http://", "https://")):
        digest = hashlib.sha256(sound_spec.encode("utf-8")).hexdigest()[:16]
        cached = SOUNDS_DIR / f"custom_{digest}.wav"
        if cached.exists() and cached.stat().st_size > 44:
            return cached
        try:
            r = requests.get(sound_spec, timeout=8)
            if r.status_code == 200 and len(r.content) > 44:
                cached.write_bytes(r.content)
                return cached
        except Exception as e:
            logging.warning(f"[Sound] Could not cache custom sound: {e}")
        return None

    local_path = Path(sound_spec)
    if local_path.exists() and local_path.suffix.lower() == ".wav":
        return local_path
    return None


def _play_sync(preset: str, priority: str) -> None:
    if not WINSOUND_AVAILABLE:
        return
    try:
        # Check custom .wav file or URL first
        if preset not in ("chime", "subtle", "urgent", "muted", "default"):
            wav_path = _resolve_custom_wav(preset)
            if wav_path:
                winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_ASYNC)
                return

        if preset == "urgent" or (preset == "chime" and priority == "urgent"):
            winsound.Beep(880, 140)
            time.sleep(0.06)
            winsound.Beep(1175, 200)
        elif preset == "subtle":
            winsound.Beep(660, 110)
        else:
            # Default pleasant 2-note chime (fallback to Windows system asterisk beep)
            try:
                winsound.Beep(784, 110)
                time.sleep(0.04)
                winsound.Beep(1046, 160)
            except Exception:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception as e:
        logging.debug(f"[Sound] Playback skipped: {e}")


def play_notification_sound(notification: dict, cfg: dict | None = None) -> None:
    """
    Non-blocking notification sound player.
    - Respects global `notification_sound_enabled` (default True) & `notification_sound` (default 'chime').
    - Respects per-notification `sound` override ('default', 'chime', 'subtle', 'urgent', 'muted', or custom .wav URL).
    """
    cfg = cfg or {}
    item_sound = (notification or {}).get("sound") or "default"
    priority = (notification or {}).get("priority") or "info"

    if item_sound == "muted":
        return

    if item_sound == "default":
        if not cfg.get("notification_sound_enabled", True):
            return
        preset = cfg.get("notification_sound") or "chime"
    else:
        preset = item_sound

    if preset == "muted":
        return

    threading.Thread(target=_play_sync, args=(preset, priority), daemon=True, name="NotificationSound").start()
