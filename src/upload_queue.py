import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

from .config import QUEUE_DB_FILE, load_config, load_session
from .http_client import http as requests


class PersistentUploadQueue:
    """
    SQLite-backed persistent screenshot upload queue with ONE controlled upload worker.
    - Survives PC restarts and internet dropouts.
    - Admin remote captures use priority=1 and jump ahead of periodic captures (priority=0).
    - Every screenshot carries a unique screenshot_id (UUID) for server-side deduplication.
    """

    def __init__(self, machine_id: str):
        self.machine_id = machine_id
        self.db_path = str(QUEUE_DB_FILE)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._worker_thread = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS upload_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    screenshot_id TEXT UNIQUE NOT NULL,
                    file_path TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    priority INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'pending',
                    retry_count INTEGER DEFAULT 0,
                    next_retry_at REAL DEFAULT 0,
                    created_at REAL NOT NULL
                )
                """
            )
            # Reset any stale 'uploading' items left from an unexpected crash/reboot
            conn.execute("UPDATE upload_queue SET status = 'pending' WHERE status = 'uploading'")
            conn.commit()

    def enqueue(self, screenshot_id: str, file_path: str, metadata: dict, priority: int = 0) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO upload_queue
                (screenshot_id, file_path, metadata_json, priority, status, retry_count, next_retry_at, created_at)
                VALUES (?, ?, ?, ?, 'pending', 0, 0, ?)
                """,
                (screenshot_id, file_path, json.dumps(metadata), priority, time.time()),
            )
            conn.commit()
        self._wake_event.set()

    def get_counts(self) -> tuple[int, int]:
        with self._connect() as conn:
            pending = conn.execute("SELECT COUNT(*) FROM upload_queue WHERE status IN ('pending', 'uploading')").fetchone()[0]
            failed = conn.execute("SELECT COUNT(*) FROM upload_queue WHERE retry_count > 0").fetchone()[0]
            return int(pending), int(failed)

    def start_worker(self) -> None:
        if self._worker_thread and self._worker_thread.is_alive():
            return
        self._stop_event.clear()
        self._worker_thread = threading.Thread(target=self._run_worker, daemon=True, name="SQLiteUploadWorker")
        self._worker_thread.start()

    def stop_worker(self) -> None:
        self._stop_event.set()
        self._wake_event.set()

    def _pop_next(self):
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM upload_queue
                WHERE status = 'pending' AND next_retry_at <= ?
                ORDER BY priority DESC, id ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if row:
                conn.execute("UPDATE upload_queue SET status = 'uploading' WHERE id = ?", (row["id"],))
                conn.commit()
            return row

    def _mark_done(self, row_id: int, file_path: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM upload_queue WHERE id = ?", (row_id,))
            conn.commit()
        try:
            if file_path and os.path.exists(file_path):
                os.remove(file_path)
        except Exception:
            pass

    def _mark_retry(self, row_id: int, retry_count: int) -> None:
        backoff = min(300, 5 * (2 ** min(retry_count, 5)))
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE upload_queue SET status = 'pending', retry_count = ?, next_retry_at = ? WHERE id = ?",
                (retry_count + 1, time.time() + backoff, row_id),
            )
            conn.commit()

    def _run_worker(self) -> None:
        logging.info("[UploadQueue] Persistent SQLite upload worker started.")
        while not self._stop_event.is_set():
            row = self._pop_next()
            if not row:
                self._wake_event.wait(timeout=3.0)
                self._wake_event.clear()
                continue

            session = load_session()
            token = session.get("token")
            if not token:
                self._mark_retry(row["id"], row["retry_count"])
                time.sleep(2)
                continue

            file_path = row["file_path"]
            if not Path(file_path).exists():
                self._mark_done(row["id"], file_path)
                continue

            cfg = load_config()
            api_base = cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
            meta = json.loads(row["metadata_json"])
            pending_cnt, failed_cnt = self.get_counts()

            payload = {
                "screenshot_id": row["screenshot_id"],
                "machine_id": self.machine_id,
                "captured_at": meta.get("captured_at"),
                "capture_mode": meta.get("capture_mode", "combined"),
                "monitor": meta.get("monitor", 1),
                "app_name": meta.get("app_name", "Desktop"),
                "window_title": meta.get("window_title", ""),
                "url": meta.get("url") or "",
                "clicks": meta.get("clicks", 0),
                "keystrokes": meta.get("keystrokes", 0),
                "activity_pct": meta.get("activity_pct", 0),
                "queue_pending": max(0, pending_cnt - 1),
                "queue_failed": failed_cnt,
            }

            try:
                with open(file_path, "rb") as img_f:
                    resp = requests.post(
                        f"{api_base}/api/agent/screenshot",
                        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                        data=payload,
                        files={"screenshot": (f"{row['screenshot_id']}.webp", img_f, "image/webp")},
                        timeout=25,
                    )
                if resp.status_code in (200, 201):
                    logging.info(f"[UploadQueue] Uploaded {row['screenshot_id']} (priority={row['priority']})")
                    self._mark_done(row["id"], file_path)
                else:
                    logging.warning(f"[UploadQueue] Upload HTTP {resp.status_code}: {resp.text[:160]}")
                    self._mark_retry(row["id"], row["retry_count"])
            except Exception as e:
                logging.warning(f"[UploadQueue] Network error uploading {row['screenshot_id']}: {e}")
                self._mark_retry(row["id"], row["retry_count"])
