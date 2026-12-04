import logging
import subprocess
import sys
import time
from pathlib import Path
import requests

from .config import APP_VERSION, load_config, load_session, save_config, save_session
from .hardware_id import get_machine_profile


class TinyStandbyRunner:
    """
    Process 1: Tiny Always-On Background Runner (Installed & Auto-Started at Setup).
    - Immediately registers permanent Hardware Machine ID on installation.
    - When logged out: ZERO tracking, ZERO Ably sockets — only sends a tiny HTTPS
      standby ping every `standby_poll_interval_sec` (default 30s).
    - When Admin triggers Remote Login or Assign & Auto-Login, spawns Process 2 cleanly.
    """

    def __init__(self):
        self.profile = get_machine_profile()
        self.machine_id = self.profile["machine_id"]
        self.tracker_proc = None

    def register_machine(self) -> None:
        cfg = load_config()
        api_base = cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
        payload = {
            "license_key": cfg.get("license_key", ""),
            "machine_id": self.machine_id,
            "hostname": self.profile["hostname"],
            "os": self.profile["os"],
            "mac_address": self.profile["mac_address"],
            "app_version": APP_VERSION,
        }
        try:
            resp = requests.post(f"{api_base}/api/agent/register-machine", json=payload, timeout=10)
            if resp.status_code in (200, 201):
                data = resp.json()
                poll = data.get("standby_poll_interval_sec")
                if poll:
                    cfg["standby_poll_interval_sec"] = int(poll)
                    save_config(cfg)
                logging.info(f"[TinyRunner] Machine {self.machine_id} registered (poll={cfg['standby_poll_interval_sec']}s).")
            else:
                logging.warning(f"[TinyRunner] Register HTTP {resp.status_code}: {resp.text[:140]}")
        except Exception as e:
            logging.warning(f"[TinyRunner] Register deferred (server unreachable): {e}")

    def _is_tracker_running(self) -> bool:
        return self.tracker_proc is not None and self.tracker_proc.poll() is None

    def _launch_main_tracker(self) -> None:
        if self._is_tracker_running():
            return
        entry = Path(__file__).resolve().parent.parent / "main.py"
        cmd = [sys.executable, str(entry), "--mode", "ui"] if not getattr(sys, "frozen", False) else [sys.executable, "--mode", "ui"]
        self.tracker_proc = subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        logging.info(f"[TinyRunner] Spawned Main Tracker (PID={self.tracker_proc.pid})")

    def run_forever(self) -> None:
        logging.info(f"[TinyRunner] Starting always-on runner for {self.machine_id}")
        self.register_machine()

        while True:
            cfg = load_config()
            poll_sec = max(10, int(cfg.get("standby_poll_interval_sec", 30)))
            session = load_session()

            # If a valid session exists on disk, ensure Process 2 is running
            if session.get("token"):
                if not self._is_tracker_running():
                    self._launch_main_tracker()
                time.sleep(10)
                continue

            # Logged-out Standby: Zero sockets, tiny HTTPS poll
            api_base = cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
            try:
                resp = requests.post(
                    f"{api_base}/api/agent/standby-ping",
                    json={
                        "machine_id": self.machine_id,
                        "license_key": cfg.get("license_key", ""),
                        "hostname": self.profile.get("hostname"),
                        "os": self.profile.get("os"),
                        "mac_address": self.profile.get("mac_address"),
                        "app_version": APP_VERSION,
                    },
                    timeout=10,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("standby_poll_interval_sec"):
                        new_poll = int(data["standby_poll_interval_sec"])
                        if new_poll != cfg.get("standby_poll_interval_sec"):
                            cfg["standby_poll_interval_sec"] = new_poll
                            save_config(cfg)
                        poll_sec = max(10, new_poll)

                    cmd = data.get("command")
                    if isinstance(cmd, dict) and cmd.get("action") == "remote_login" and cmd.get("token"):
                        logging.info("[TinyRunner] Remote Login command received! Starting Main Tracker...")
                        save_session(
                            {
                                "token": cmd["token"],
                                "user_id": cmd.get("user_id"),
                                "user_name": cmd.get("user_name", "Employee"),
                                "subscriber_id": cmd.get("subscriber_id", 1),
                                "ui_mode": cmd.get("ui_mode", "with_ui"),
                            }
                        )
                        if cmd.get("ui_mode"):
                            cfg["ui_mode"] = cmd["ui_mode"]
                            save_config(cfg)
                        self._launch_main_tracker()
            except Exception as e:
                logging.debug(f"[TinyRunner] Standby ping failed: {e}")

            time.sleep(poll_sec)
