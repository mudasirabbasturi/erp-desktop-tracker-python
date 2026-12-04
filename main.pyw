import logging
from logging.handlers import RotatingFileHandler
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import LOG_FILE
from src.ui_app import TrackerUIApp


def main():
    handler = RotatingFileHandler(LOG_FILE, maxBytes=512 * 1024, backupCount=1, encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[handler],
    )
    app = TrackerUIApp()
    app.run()


if __name__ == "__main__":
    main()
