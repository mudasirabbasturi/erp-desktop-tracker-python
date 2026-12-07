import ctypes
from ctypes import wintypes
import logging
import threading
import time
import psutil
from pynput import keyboard, mouse

from .ably_client import AblyRealtimeClient
from .capture import ScreenCapturer
from .config import apply_remote_domain_if_valid, clear_session, load_config, load_session, save_config
from .http_client import http as requests
from .notifications_store import NotificationStore
from .upload_queue import PersistentUploadQueue
from .webrtc_streamer import WebRTCScreenStreamer


def get_active_window_windows() -> tuple[str, str]:
    """Fast Win32 active process + window title lookup."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "Desktop", "Windows Desktop"

        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip() or "Windows Desktop"

        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app_name = "Desktop"
        if pid.value:
            proc_name = psutil.Process(pid.value).name()
            app_name = proc_name[:-4].capitalize() if proc_name.lower().endswith(".exe") else proc_name
        return app_name, title
    except Exception:
        return "Desktop", "Windows Desktop"


class MainTrackerWorker:
    """
    Process 2: Active Main Tracker (runs ONLY while logged in).
    - Tracks clicks, keystrokes, active window, idle/break state
    - Captures Combined/Separate WebP screenshots into PersistentUploadQueue
    - Listens on Ably device channel for capture_now (priority=1), config-updated,
      Show/Hide UI, and force-logout.
    - On logout: terminates 100% of tracking & closes Ably socket cleanly.
    """

    def __init__(
        self,
        machine_id: str,
        on_ui_mode_change=None,
        on_force_logout=None,
        on_consent_prompt=None,
        on_screenshot_notify=None,
        on_call_state=None,
        on_call_prompt=None,
        on_screen_notify=None,
        on_screen_prompt=None,
        on_notifications_change=None,
        on_flash_notification=None,
        on_update_requested=None,
    ):
        self.machine_id = machine_id
        self.on_ui_mode_change = on_ui_mode_change
        self.on_force_logout = on_force_logout
        self.on_consent_prompt = on_consent_prompt
        self.on_screenshot_notify = on_screenshot_notify
        self.on_call_state = on_call_state
        self.on_call_prompt = on_call_prompt
        self.on_screen_notify = on_screen_notify
        self.on_screen_prompt = on_screen_prompt
        self.on_notifications_change = on_notifications_change
        self.on_flash_notification = on_flash_notification
        self.on_update_requested = on_update_requested

        self.cfg = load_config()
        self.session = load_session()
        self.capturer = ScreenCapturer()
        self.queue = PersistentUploadQueue(machine_id)
        self.notifications = NotificationStore()
        self.ably = None

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread = None

        self.on_break = False
        self.clicks = 0
        self.keystrokes = 0
        self.last_input_time = time.time()
        self.last_screenshot_time = 0.0
        self.last_activity_sync = time.time()
        self.last_notif_sync = time.time()
        self.activity_segments: list[dict] = []

        self._mouse_listener = None
        self._key_listener = None

        # Direct 1-to-1 WebRTC P2P Live Screen + Standalone Voice Talk Streamer
        self.webrtc = WebRTCScreenStreamer(
            get_cfg_fn=lambda: self.cfg,
            get_active_window_fn=get_active_window_windows,
            is_sensitive_fn=self._is_sensitive_active,
            on_call_state=self.on_call_state,
            on_call_prompt=self.on_call_prompt,
            on_screen_notify=self.on_screen_notify,
            on_screen_prompt=self.on_screen_prompt,
        )

    def start(self) -> None:
        self.session = load_session()
        if not self.session.get("token"):
            logging.warning("[MainTracker] Cannot start without active session token.")
            return

        self._stop_event.clear()
        self.server_reachable = True
        # Run initial config & notification sync off the UI thread so blocked IPs/offline servers never freeze startup!
        threading.Thread(target=self.refresh_config_from_server, daemon=True, name="InitialConfigSync").start()
        threading.Thread(target=self.sync_notifications_from_server, daemon=True, name="InitialNotifSync").start()

        # Start persistent SQLite upload worker
        self.queue.start_worker()

        # Start input listeners
        self._mouse_listener = mouse.Listener(on_click=self._on_click)
        self._key_listener = keyboard.Listener(on_press=self._on_press)
        self._mouse_listener.start()
        self._key_listener.start()

        # Start Ably Realtime on device, config, and monitor (Presence) channels
        sub_id = self.session.get("subscriber_id") or 1
        user_id = self.session.get("user_id")
        self.ably = AblyRealtimeClient(
            sub_id,
            self.machine_id,
            user_id=user_id,
            on_event=self._handle_ably_event,
            on_connected=self._on_network_reconnected,
        )
        self.ably.start()

        self._thread = threading.Thread(target=self._monitor_loop, daemon=True, name="MainTrackerLoop")
        self._thread.start()
        logging.info(f"[MainTracker] Started for machine {self.machine_id} (ui_mode={self.cfg.get('ui_mode')})")

    def stop(self, clear_saved_session: bool = False) -> None:
        self.webrtc.stop()
        self._stop_event.set()
        if self.ably:
            self.ably.stop()
        if self._mouse_listener:
            try:
                self._mouse_listener.stop()
            except Exception:
                pass
        if self._key_listener:
            try:
                self._key_listener.stop()
            except Exception:
                pass
        self.queue.stop_worker()
        if clear_saved_session:
            clear_session()
        logging.info("[MainTracker] Stopped cleanly — 0% tracking active.")

    def set_break(self, on_break: bool) -> None:
        self.on_break = bool(on_break)
        if self.ably:
            self.ably.update_presence("break" if self.on_break else "online")
        action = "start" if self.on_break else "end"
        threading.Thread(target=self._send_break_event, args=(action,), daemon=True).start()

    def _send_break_event(self, action: str) -> None:
        token = self.session.get("token")
        if not token:
            return
        api_base = self.cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
        try:
            requests.post(
                f"{api_base}/api/agent/break",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                json={"action": action},
                timeout=8,
            )
        except Exception as e:
            logging.warning(f"[MainTracker] Break sync ({action}) failed: {e}")

    def dismiss_notification(self, notif_id: int) -> None:
        retention_days = int(self.cfg.get("notification_retention_days", 7))
        self.notifications.dismiss_by_id(int(notif_id))
        if self.on_notifications_change:
            self.on_notifications_change(self.notifications.get_active(retention_days))

    def dismiss_all_notifications(self) -> None:
        retention_days = int(self.cfg.get("notification_retention_days", 7))
        self.notifications.dismiss_all()
        if self.on_notifications_change:
            self.on_notifications_change(self.notifications.get_active(retention_days))

    def _on_click(self, x, y, button, pressed):
        if pressed:
            with self._lock:
                self.clicks += 1
                self.last_input_time = time.time()

    def _on_press(self, key):
        with self._lock:
            self.keystrokes += 1
            self.last_input_time = time.time()

    def refresh_config_from_server(self) -> None:
        token = self.session.get("token")
        api_base = self.cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
        if not token:
            return
        try:
            resp = requests.get(
                f"{api_base}/api/agent/config",
                params={"machine_id": self.machine_id},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=10,
            )
            if resp.status_code == 200:
                remote_cfg = resp.json()
                if remote_cfg.pop("force_logout", False):
                    logging.info("[MainTracker] Offline-queued force_logout received on sync — logging out.")
                    self.stop(clear_saved_session=True)
                    if self.on_force_logout:
                        self.on_force_logout()
                    return
                update_cmd = remote_cfg.pop("update_tracker", None)
                remote_domain = remote_cfg.pop("remote_api_base_url", None)
                self.cfg.update(remote_cfg)
                save_config(self.cfg)
                if remote_domain:
                    if apply_remote_domain_if_valid(remote_domain):
                        self.cfg["api_base_url"] = remote_domain.strip().rstrip("/")
                        logging.info(f"[MainTracker] Safely migrated API domain to {self.cfg['api_base_url']}")
                self.server_reachable = True
                logging.info("[MainTracker] Config synced from server and saved to config.json.")
                if self.on_ui_mode_change:
                    self.on_ui_mode_change(self.cfg.get("ui_mode", "with_ui"))
                if update_cmd and self.on_update_requested:
                    self.on_update_requested(update_cmd)
            else:
                if resp.status_code >= 500:
                    self.server_reachable = False
                logging.warning(f"[MainTracker] Config sync returned HTTP {resp.status_code}")
        except Exception as e:
            self.server_reachable = False
            logging.warning(f"[MainTracker] Config sync failed (using cached config.json): {e}")

    def _on_network_reconnected(self) -> None:
        """Runs whenever Ably connects/reconnects — drains offline screenshots, syncs config & missed notifications."""
        if self._stop_event.is_set():
            return
        self.queue._wake_event.set()
        self.refresh_config_from_server()
        if not self._stop_event.is_set():
            self.sync_notifications_from_server()

    def _apply_inline_config(self, data: dict) -> None:
        if not isinstance(data, dict) or not data:
            return
        field_map = {
            "screenshot_interval": "screenshot_interval",
            "standby_poll_interval_sec": "standby_poll_interval_sec",
            "idle_threshold_mins": "idle_threshold_mins",
            "webp_quality": "webp_quality",
            "deduplication_enabled": "deduplication_enabled",
            "admin_logout_password": "admin_logout_password",
            "global_allowed_ips": "global_allowed_ips",
            "sensitive_apps": "sensitive_apps",
            "ui_mode": "ui_mode",
            "capture_mode": "capture_mode",
            "default_capture_mode": "capture_mode",
            "call_mode": "call_mode",
            "notification_retention_days": "notification_retention_days",
            "notification_sound_enabled": "notification_sound_enabled",
            "notification_sound": "notification_sound",
            "logout_protected": "logout_protected",
            "screenshot_consent": "screenshot_consent",
            "action_modes": "action_modes",
            "privacy_blur": "privacy_blur",
            "ip_policy": "user_ip_policy",
        }
        changed = False
        for src_key, dst_key in field_map.items():
            if src_key in data and data[src_key] is not None:
                self.cfg[dst_key] = data[src_key]
                changed = True
        if changed:
            save_config(self.cfg)
            logging.info("[MainTracker] Applied live Ably config update to config.json.")
            if "ui_mode" in data and self.on_ui_mode_change:
                self.on_ui_mode_change(self.cfg.get("ui_mode", "with_ui"))
        if data.get("remote_api_base_url"):
            new_dom = str(data["remote_api_base_url"]).strip().rstrip("/")
            def _try_migrate():
                if apply_remote_domain_if_valid(new_dom):
                    self.cfg["api_base_url"] = new_dom
                    logging.info(f"[MainTracker] Live domain migration verified -> {new_dom}")
            threading.Thread(target=_try_migrate, daemon=True, name="DomainMigrate").start()

    def sync_notifications_from_server(self) -> None:
        token = self.session.get("token")
        api_base = self.cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
        retention_days = int(self.cfg.get("notification_retention_days", 7))
        if not token:
            if self.on_notifications_change:
                self.on_notifications_change(self.notifications.get_active(retention_days))
            return
        try:
            resp = requests.get(
                f"{api_base}/api/agent/notifications",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=10,
            )
            if resp.status_code == 200:
                body = resp.json()
                retention_days = int(body.get("retention_days", retention_days))
                new_unflashed = self.notifications.sync_from_server(body.get("notifications", []), retention_days=retention_days)
                active = self.notifications.get_active(retention_days)
                if self.on_notifications_change:
                    self.on_notifications_change(active)
                for item in new_unflashed[:3]:
                    if self.cfg.get("ui_mode", "with_ui") != "silent" and self.on_flash_notification:
                        self.on_flash_notification(item)
                    self.notifications.mark_flashed(item["id"])
                return
        except Exception as e:
            logging.warning(f"[MainTracker] Notification sync failed (using local storage): {e}")

        if self.on_notifications_change:
            self.on_notifications_change(self.notifications.get_active(retention_days))

    def _handle_ably_event(self, channel: str, event_name: str, data: dict) -> None:
        logging.info(f"[MainTracker] Ably event '{event_name}' on {channel}")

        if event_name == "notification-created":
            retention_days = int(self.cfg.get("notification_retention_days", 7))
            new_item = self.notifications.upsert_one(data, retention_days=retention_days)
            if self.on_notifications_change:
                self.on_notifications_change(self.notifications.get_active(retention_days))
            if new_item:
                if self.cfg.get("ui_mode", "with_ui") != "silent" and self.on_flash_notification:
                    self.on_flash_notification(new_item)
                self.notifications.mark_flashed(new_item["id"])
            return

        if event_name == "notification-deleted":
            nid = data.get("id") if isinstance(data, dict) else None
            if nid is not None:
                self.notifications.delete_by_id(int(nid))
                retention_days = int(self.cfg.get("notification_retention_days", 7))
                if self.on_notifications_change:
                    self.on_notifications_change(self.notifications.get_active(retention_days))
            return

        if event_name == "notifications-purged":
            retention_days = int(self.cfg.get("notification_retention_days", 7))
            older_than = data.get("older_than") if isinstance(data, dict) else None
            self.notifications.purge_expired(retention_days=retention_days, older_than_iso=older_than)
            if self.on_notifications_change:
                self.on_notifications_change(self.notifications.get_active(retention_days))
            return

        if event_name in ("update-tracker", "update_tracker"):
            if self.on_update_requested and isinstance(data, dict):
                self.on_update_requested(data)
            return

        if event_name == "capture_now" and channel.endswith(f":device:{self.machine_id}"):
            threading.Thread(target=self.capture_and_enqueue, kwargs={"priority": 1, "force": True}, daemon=True).start()
            return

        if event_name in ("config-updated", "global-settings-updated"):
            # Apply payload immediately, then also do a full server sync after 0.4s
            self._apply_inline_config(data)
            time.sleep(0.4)
            self.refresh_config_from_server()
            return

        if event_name in ("force-logout", "force_logout") and channel.endswith(f":device:{self.machine_id}"):
            logging.info("[MainTracker] Force logout received from Admin — shutting down tracker.")
            self.stop(clear_saved_session=True)
            if self.on_force_logout:
                self.on_force_logout()
            return

        if event_name == "rtc-offer" and channel.endswith(f":device:{self.machine_id}"):
            logging.info("[MainTracker] Received WebRTC offer — establishing direct P2P live video.")
            self.webrtc.handle_offer(
                data,
                send_answer_cb=lambda ans: self.ably.publish(self.ably.device_channel, "rtc-answer", ans)
                if self.ably
                else None,
            )
            return

        if event_name == "rtc-stop" and channel.endswith(f":device:{self.machine_id}"):
            self.webrtc.stop()
            return

    def _is_sensitive_active(self, app_name: str, title: str) -> bool:
        haystack = f"{app_name} {title}".lower()
        for keyword in self.cfg.get("sensitive_apps", []):
            if keyword and keyword.lower() in haystack:
                return True
        return False

    def capture_and_enqueue(self, priority: int = 0, force: bool = False) -> None:
        if self.on_break and not force:
            return

        app_name, title = get_active_window_windows()
        if self._is_sensitive_active(app_name, title):
            logging.info(f"[MainTracker] Sensitive app '{app_name}' active — skipping screenshot.")
            return

        # Respect standalone Periodic vs Instant Screenshot Action Modes (both default to 'silent')
        action_modes = self.cfg.get("action_modes") if isinstance(self.cfg.get("action_modes"), dict) else {}
        shot_key = "instant_screenshot" if priority == 1 else "periodic_screenshot"
        consent = action_modes.get(shot_key) or action_modes.get("screenshot") or self.cfg.get("screenshot_consent", "silent")
        if consent == "ask" and self.on_consent_prompt:
            allowed = self.on_consent_prompt(priority == 1)
            if not allowed:
                logging.info("[MainTracker] Employee declined screenshot consent.")
                return
        elif consent == "notify" and self.on_screenshot_notify:
            self.on_screenshot_notify(priority == 1)

        with self._lock:
            c_clicks = self.clicks
            c_keys = self.keystrokes

        shots = self.capturer.capture(
            capture_mode=self.cfg.get("capture_mode", "combined"),
            webp_quality=int(self.cfg.get("webp_quality", 75)),
            deduplicate=bool(self.cfg.get("deduplication_enabled", True)),
            privacy_blur=bool(self.cfg.get("privacy_blur", False)),
            force=force,
        )

        for shot in shots:
            self.queue.enqueue(
                screenshot_id=shot["screenshot_id"],
                file_path=shot["file_path"],
                metadata={
                    "captured_at": shot["captured_at"],
                    "capture_mode": shot["capture_mode"],
                    "monitor": shot["monitor"],
                    "app_name": app_name,
                    "window_title": title,
                    "clicks": c_clicks,
                    "keystrokes": c_keys,
                    "activity_pct": min(100, int((c_clicks + c_keys / 3) * 2)),
                },
                priority=priority,
            )

    def _sync_activity(self) -> None:
        if not self.activity_segments:
            return
        token = self.session.get("token")
        if not token:
            return
        api_base = self.cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
        batch = list(self.activity_segments)
        self.activity_segments.clear()

        try:
            requests.post(
                f"{api_base}/api/agent/activity",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                json={"machine_id": self.machine_id, "segments": batch},
                timeout=12,
            )
        except Exception as e:
            logging.warning(f"[MainTracker] Activity sync deferred: {e}")
            self.activity_segments = batch + self.activity_segments

    def _monitor_loop(self) -> None:
        while not self._stop_event.is_set():
            now = time.time()
            interval = max(15, int(self.cfg.get("screenshot_interval", 120)))
            idle_threshold_sec = max(60, int(self.cfg.get("idle_threshold_mins", 5)) * 60)

            # Update live Ably Presence state (break / idle / online)
            if self.ably:
                if self.on_break:
                    self.ably.update_presence("break")
                else:
                    with self._lock:
                        idle_for = now - self.last_input_time
                    self.ably.update_presence("idle" if idle_for >= idle_threshold_sec else "online")

            if not self.on_break and (now - self.last_screenshot_time) >= interval:
                self.last_screenshot_time = now
                self.capture_and_enqueue(priority=0, force=False)

            if (now - self.last_activity_sync) >= 60:
                self.last_activity_sync = now
                app_name, title = get_active_window_windows()
                with self._lock:
                    clicks = self.clicks
                    keys = self.keystrokes
                    idle_sec = now - self.last_input_time
                    self.clicks = 0
                    self.keystrokes = 0

                idle_mins = 1 if idle_sec >= 60 else 0
                self.activity_segments.append(
                    {
                        "app_name": app_name,
                        "window_title": title,
                        "duration_mins": 1,
                        "idle_mins": idle_mins,
                        "clicks": clicks,
                        "keystrokes": keys,
                    }
                )
                self._sync_activity()

                # Periodically purge expired local notifications on this PC
                retention_days = int(self.cfg.get("notification_retention_days", 7))
                if self.notifications.purge_expired(retention_days=retention_days) and self.on_notifications_change:
                    self.on_notifications_change(self.notifications.get_active(retention_days))

            # Zero-loss fallback notification catch-up:
            # - Every 30s if Ably is disconnected
            # - Every 180s (3 min) lightweight safety sync while Ably is connected (catches server-side Ably hiccups)
            ably_up = bool(self.ably and self.ably.is_connected)
            notif_sync_interval = 180 if ably_up else 30
            if (now - self.last_notif_sync) >= notif_sync_interval:
                self.last_notif_sync = now
                threading.Thread(target=self.sync_notifications_from_server, daemon=True).start()

            self._stop_event.wait(2.0)
