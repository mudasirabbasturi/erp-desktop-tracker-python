import json
import os
import threading
from datetime import datetime, timedelta, timezone

from .config import NOTIFICATIONS_FILE


def _parse_iso(dt_str: str | None) -> datetime | None:
    if not dt_str:
        return None
    try:
        s = str(dt_str).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


class NotificationStore:
    """
    Local persistent storage (`data/notifications.json`) on each employee PC.
    - `sync_from_server()` mirrors the server's active list (immediately removes any notification deleted by Admin).
    - `dismiss_by_id()` lets the logged-in user manually delete/hide a notification locally.
    - Tracks `flashed` so each new announcement pops up an outside flash toast ONLY once.
    - Auto-purges expired notifications (past `expires_at` or older than Admin's retention days).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._items: list[dict] = self._load()

    def _load(self) -> list[dict]:
        if NOTIFICATIONS_FILE.exists():
            try:
                with open(NOTIFICATIONS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data
            except Exception:
                pass
        return []

    def _save(self) -> None:
        tmp = NOTIFICATIONS_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._items, f, indent=2)
        os.replace(tmp, NOTIFICATIONS_FILE)

    def _is_expired(self, item: dict, retention_days: int, older_than: datetime | None = None) -> bool:
        now = datetime.now(timezone.utc)
        exp = _parse_iso(item.get("expires_at"))
        if exp and exp < now:
            return True
        created = _parse_iso(item.get("created_at"))
        if created:
            if older_than and created < older_than:
                return True
            if created < (now - timedelta(days=max(1, int(retention_days)))):
                return True
        return False

    def purge_expired(self, retention_days: int = 7, older_than_iso: str | None = None) -> bool:
        older_than = _parse_iso(older_than_iso)
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if not self._is_expired(it, retention_days, older_than)]
            changed = len(self._items) != before
            if changed:
                self._save()
            return changed

    def sync_from_server(self, server_items: list[dict], retention_days: int = 7) -> list[dict]:
        """
        Authoritative sync with MySQL:
        - Removes any local notification deleted on the server.
        - Preserves local `flashed`, `read`, and `dismissed` flags.
        - Returns brand-new unflashed (and not dismissed) notifications.
        """
        new_unflashed = []
        with self._lock:
            prev_by_id = {int(it["id"]): it for it in self._items if "id" in it}
            next_items = []
            for raw in server_items or []:
                if "id" not in raw:
                    continue
                nid = int(raw["id"])
                if self._is_expired(raw, retention_days):
                    continue
                prev = prev_by_id.get(nid)
                merged = {
                    "id": nid,
                    "title": raw.get("title", "Announcement"),
                    "message": raw.get("message", ""),
                    "priority": raw.get("priority", "info"),
                    "sound": raw.get("sound", "default"),
                    "show_on_top": bool(raw.get("show_on_top", False)),
                    "created_by": raw.get("created_by", "Admin"),
                    "created_at": raw.get("created_at"),
                    "expires_at": raw.get("expires_at"),
                    "flashed": bool(prev.get("flashed", False)) if prev else False,
                    "read": bool(prev.get("read", False)) if prev else False,
                    "dismissed": bool(prev.get("dismissed", False)) if prev else False,
                }
                next_items.append(merged)
                if not merged["flashed"] and not merged["dismissed"]:
                    new_unflashed.append(merged)

            self._items = sorted(next_items, key=lambda x: int(x.get("id", 0)), reverse=True)
            self._save()
        return new_unflashed

    def upsert_one(self, raw: dict, retention_days: int = 7) -> dict | None:
        if not isinstance(raw, dict) or "id" not in raw:
            return None
        nid = int(raw["id"])
        if self._is_expired(raw, retention_days):
            return None
        with self._lock:
            existing_by_id = {int(it["id"]): it for it in self._items if "id" in it}
            prev = existing_by_id.get(nid)
            merged = {
                "id": nid,
                "title": raw.get("title", "Announcement"),
                "message": raw.get("message", ""),
                "priority": raw.get("priority", "info"),
                "sound": raw.get("sound", "default"),
                "show_on_top": bool(raw.get("show_on_top", False)),
                "created_by": raw.get("created_by", "Admin"),
                "created_at": raw.get("created_at"),
                "expires_at": raw.get("expires_at"),
                "flashed": bool(prev.get("flashed", False)) if prev else False,
                "read": bool(prev.get("read", False)) if prev else False,
                "dismissed": bool(prev.get("dismissed", False)) if prev else False,
            }
            existing_by_id[nid] = merged
            self._items = sorted(
                [it for it in existing_by_id.values() if not self._is_expired(it, retention_days)],
                key=lambda x: int(x.get("id", 0)),
                reverse=True,
            )
            self._save()
            return merged if (not merged["flashed"] and not merged["dismissed"]) else None

    def mark_flashed(self, notif_id: int) -> None:
        with self._lock:
            for it in self._items:
                if int(it.get("id", -1)) == int(notif_id):
                    it["flashed"] = True
                    self._save()
                    return

    def dismiss_by_id(self, notif_id: int) -> bool:
        """Manually deletes/dismisses a notification for the logged-in user on this PC."""
        with self._lock:
            for it in self._items:
                if int(it.get("id", -1)) == int(notif_id):
                    it["dismissed"] = True
                    it["flashed"] = True
                    it["read"] = True
                    self._save()
                    return True
            return False

    def dismiss_all(self) -> int:
        """Manually deletes/dismisses ALL active notifications at once for the logged-in user."""
        with self._lock:
            count = 0
            for it in self._items:
                if not it.get("dismissed", False):
                    it["dismissed"] = True
                    it["flashed"] = True
                    it["read"] = True
                    count += 1
            if count > 0:
                self._save()
            return count

    def delete_by_id(self, notif_id: int) -> bool:
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if int(it.get("id", -1)) != int(notif_id)]
            changed = len(self._items) != before
            if changed:
                self._save()
            return changed

    def get_active(self, retention_days: int = 7) -> list[dict]:
        self.purge_expired(retention_days)
        with self._lock:
            return [dict(it) for it in self._items if not it.get("dismissed", False)]
