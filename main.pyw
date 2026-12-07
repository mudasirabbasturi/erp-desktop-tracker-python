import logging
from logging.handlers import RotatingFileHandler
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import DATA_DIR, LOG_FILE
from src.ui_app import TrackerUIApp


def prune_old_logs(max_age_days: int = 7) -> None:
    """Automatically deletes rotated log files and trims tracker.log lines older than `max_age_days` (weekly cleanup)."""
    cutoff_ts = time.time() - (max_age_days * 86400)
    cutoff_dt = datetime.now() - timedelta(days=max_age_days)

    # 1. Remove rotated backups & old updater logs older than 7 days
    for pattern in ("tracker.log.*", "updates/*.log"):
        for p in DATA_DIR.glob(pattern):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff_ts:
                    p.unlink(missing_ok=True)
            except Exception:
                pass

    # 2. Trim lines older than 7 days from main tracker.log
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 0:
            lines = LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
            kept: list[str] = []
            keep_current = True
            for line in lines:
                # Standard format: '2026-12-07 11:55:01,123 [INFO] ...'
                if len(line) >= 19 and line[4:5] == "-" and line[7:8] == "-" and line[10:11] == " ":
                    try:
                        ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S")
                        keep_current = ts >= cutoff_dt
                    except Exception:
                        pass
                if keep_current:
                    kept.append(line)
            if len(kept) < len(lines):
                LOG_FILE.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    except Exception:
        pass


def main():
    prune_old_logs(max_age_days=7)
    handler = RotatingFileHandler(LOG_FILE, maxBytes=1024 * 1024, backupCount=2, encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[handler],
    )
    app = TrackerUIApp()
    app.run()


if __name__ == "__main__":
    main()
