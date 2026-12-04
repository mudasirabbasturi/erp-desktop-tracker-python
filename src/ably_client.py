import json
import logging
import threading
import urllib.parse
import websocket

from .config import load_config, load_session
from .http_client import http as requests


class AblyRealtimeClient:
    """
    Lightweight Ably Realtime WebSocket client (Protocol v3) using Token Auth.
    - Subscribes to tenant:{sub_id}:device:{machine_id}, tenant:{sub_id}:config,
      and tenant:{sub_id}:monitor.
    - Enters Ably Presence on tenant:{sub_id}:monitor so the Subscriber Dashboard
      knows live Online / Idle / Break / Offline state 100% from Ably (never MySQL).
    - Validates channel name on every message so global broadcasts can never accidentally
      trigger device-only commands.
    """

    ACTION_HEARTBEAT = 0
    ACTION_ACK = 1
    ACTION_NACK = 2
    ACTION_CONNECTED = 4
    ACTION_DISCONNECTED = 6
    ACTION_CLOSED = 8
    ACTION_ERROR = 9
    ACTION_ATTACH = 10
    ACTION_ATTACHED = 11
    ACTION_PRESENCE = 14
    ACTION_MESSAGE = 15

    PRESENCE_ENTER = 2
    PRESENCE_LEAVE = 3
    PRESENCE_UPDATE = 4

    def __init__(self, subscriber_id: int, machine_id: str, user_id: int | None = None, on_event=None, on_connected=None):
        self.subscriber_id = subscriber_id
        self.machine_id = machine_id
        self.user_id = user_id
        self.device_channel = f"tenant:{subscriber_id}:device:{machine_id}"
        self.config_channel = f"tenant:{subscriber_id}:config"
        self.monitor_channel = f"tenant:{subscriber_id}:monitor"
        self.on_event = on_event
        self.on_connected = on_connected

        self._ws = None
        self._thread = None
        self._stop_event = threading.Event()
        self._send_lock = threading.Lock()
        self._msg_serial = 0
        self._monitor_attached = False
        self._presence_state = "online"

    @property
    def is_connected(self) -> bool:
        return bool(self._ws and self._monitor_attached)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="AblyRealtimeThread")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        # Send graceful Presence LEAVE so dashboard marks user offline instantly
        if self._ws and self._monitor_attached:
            self._send_presence(self.PRESENCE_LEAVE, "offline")
        if self._ws:
            try:
                self._ws.close()
            except Exception:
                pass
        self._monitor_attached = False

    def update_presence(self, state: str) -> None:
        """Update live Ably Presence state ('online', 'idle', or 'break')."""
        if state == self._presence_state:
            return
        self._presence_state = state
        if self._ws and self._monitor_attached:
            self._send_presence(self.PRESENCE_UPDATE, state)

    def publish(self, channel: str, event_name: str, data: dict) -> bool:
        """Publish a realtime message over the already-open Ably v3 WebSocket."""
        ws = self._ws
        if not ws:
            return False
        try:
            with self._send_lock:
                ws.send(
                    json.dumps(
                        {
                            "action": self.ACTION_MESSAGE,
                            "channel": channel,
                            "msgSerial": self._next_serial(),
                            "messages": [
                                {
                                    "name": event_name,
                                    "data": json.dumps(data),
                                }
                            ],
                        }
                    )
                )
            return True
        except Exception as e:
            logging.warning(f"[Ably] Publish failed on {channel} ({event_name}): {e}")
            return False

    def _next_serial(self) -> int:
        serial = self._msg_serial
        self._msg_serial += 1
        return serial

    def _send_presence(self, presence_action: int, state: str) -> None:
        ws = self._ws
        if not ws:
            return
        payload = {
            "user_id": self.user_id,
            "machine_id": self.machine_id,
            "state": state,
        }
        try:
            with self._send_lock:
                ws.send(
                    json.dumps(
                        {
                            "action": self.ACTION_PRESENCE,
                            "channel": self.monitor_channel,
                            "msgSerial": self._next_serial(),
                            "presence": [
                                {
                                    "action": presence_action,
                                    "data": json.dumps(payload),
                                }
                            ],
                        }
                    )
                )
            logging.info(f"[Ably] Presence action={presence_action} state={state} on {self.monitor_channel}")
        except Exception as e:
            logging.warning(f"[Ably] Presence send failed: {e}")
            self._monitor_attached = False
            try:
                ws.close()
            except Exception:
                pass

    def _fetch_ably_access_token(self) -> str | None:
        cfg = load_config()
        session = load_session()
        api_base = cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
        bearer = session.get("token")
        if not bearer:
            return None

        try:
            resp = requests.get(
                f"{api_base}/api/agent/ably-token",
                params={"machine_id": self.machine_id},
                headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json"},
                timeout=10,
            )
            if resp.status_code != 200:
                logging.warning(f"[Ably] Backend token endpoint returned {resp.status_code}")
                return None
            token_req = resp.json()
            if not token_req.get("configured"):
                logging.info("[Ably] Backend ABLY_API_KEY not configured yet — running in HTTP-only mode.")
                return None

            # Exchange signed TokenRequest for an Ably access token
            key_name = token_req["keyName"]
            ex = requests.post(
                f"https://rest.ably.io/keys/{urllib.parse.quote(key_name, safe='')}/requestToken",
                json={
                    "keyName": key_name,
                    "ttl": token_req["ttl"],
                    "timestamp": token_req["timestamp"],
                    "capability": token_req["capability"],
                    "clientId": token_req["clientId"],
                    "nonce": token_req["nonce"],
                    "mac": token_req["mac"],
                },
                timeout=10,
            )
            if ex.status_code in (200, 201):
                return ex.json().get("token")
            logging.warning(f"[Ably] Ably requestToken failed ({ex.status_code}): {ex.text[:200]}")
        except Exception as e:
            logging.warning(f"[Ably] Token exchange failed: {e}")
        return None

    def _attach(self, ws, channel: str) -> None:
        with self._send_lock:
            ws.send(json.dumps({"action": self.ACTION_ATTACH, "channel": channel}))
        logging.info(f"[Ably] Attaching to channel: {channel}")

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            access_token = self._fetch_ably_access_token()
            if not access_token:
                self._stop_event.wait(15)
                continue

            self._msg_serial = 0
            self._monitor_attached = False
            # Ably Realtime Protocol v3 (v=1.2 is deprecated with code 80024)
            ws_url = f"wss://realtime.ably.io/?accessToken={urllib.parse.quote(access_token, safe='')}&format=json&v=3"
            try:
                self._ws = websocket.WebSocketApp(
                    ws_url,
                    on_message=self._on_message,
                    on_error=lambda ws, err: logging.warning(f"[Ably] WS error: {err}"),
                    on_close=lambda ws, code, msg: logging.info(f"[Ably] WS closed: {code} {msg}"),
                )
                self._ws.run_forever(ping_interval=15, ping_timeout=8)
            except Exception as e:
                logging.warning(f"[Ably] Connection exception: {e}")
            finally:
                self._monitor_attached = False

            if not self._stop_event.is_set():
                self._stop_event.wait(5)

    def _on_message(self, ws, raw_message: str) -> None:
        try:
            packet = json.loads(raw_message)
            action = packet.get("action")

            if action == self.ACTION_HEARTBEAT:
                # Echo Ably heartbeat so connection never goes stale on Windows
                try:
                    with self._send_lock:
                        ws.send(json.dumps({"action": self.ACTION_HEARTBEAT}))
                except Exception:
                    pass
                return

            if action == self.ACTION_CONNECTED:
                logging.info(f"[Ably] Realtime connected (v3, conn={packet.get('connectionId')}).")
                self._attach(ws, self.device_channel)
                self._attach(ws, self.config_channel)
                self._attach(ws, self.monitor_channel)
                if self.on_connected:
                    threading.Thread(target=self.on_connected, daemon=True).start()
                return

            if action == self.ACTION_ATTACHED:
                ch = packet.get("channel")
                logging.info(f"[Ably] Attached: {ch}")
                if ch == self.monitor_channel:
                    self._monitor_attached = True
                    self._send_presence(self.PRESENCE_ENTER, self._presence_state)
                return

            if action in (self.ACTION_ERROR, self.ACTION_DISCONNECTED, self.ACTION_CLOSED):
                logging.error(f"[Ably] Protocol error/disconnect (action={action}): {packet.get('error') or packet}")
                return

            if action == self.ACTION_MESSAGE:
                channel = packet.get("channel")
                if channel not in (self.device_channel, self.config_channel):
                    return  # Strict channel guard!

                for msg in packet.get("messages", []):
                    event_name = msg.get("name")
                    data = msg.get("data")
                    if isinstance(data, str):
                        try:
                            data = json.loads(data)
                        except Exception:
                            pass
                    if self.on_event:
                        # Run callback off the WS thread so HTTP calls never block heartbeats
                        threading.Thread(
                            target=self.on_event,
                            args=(channel, event_name, data or {}),
                            daemon=True,
                        ).start()
        except Exception as e:
            logging.error(f"[Ably] Message parse error: {e}")
