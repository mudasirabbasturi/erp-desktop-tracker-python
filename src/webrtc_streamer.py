import asyncio
import json
import logging
import queue
import threading
import time
from fractions import Fraction

import mss
import numpy as np
from PIL import Image, ImageFilter

try:
    import av
    from aiortc import (
        MediaStreamTrack,
        RTCConfiguration,
        RTCIceServer,
        RTCPeerConnection,
        RTCSessionDescription,
        VideoStreamTrack,
    )
    WEBRTC_AVAILABLE = True
except Exception as _import_err:
    WEBRTC_AVAILABLE = False
    _WEBRTC_IMPORT_ERROR = str(_import_err)

try:
    import sounddevice as sd
    AUDIO_AVAILABLE = True
except Exception:
    sd = None
    AUDIO_AVAILABLE = False


DEFAULT_STUN_SERVERS = [
    "stun:stun.l.google.com:19302",
    "stun:stun1.l.google.com:19302",
    "stun:stun.cloudflare.com:3478",
]

AUDIO_SAMPLE_RATE = 48000
AUDIO_SAMPLES_PER_FRAME = 960  # 20ms @ 48kHz


if WEBRTC_AVAILABLE:
    class ScreenVideoTrack(VideoStreamTrack):
        """Real-time Windows desktop VideoStreamTrack for aiortc (15 FPS)."""

        kind = "video"

        def __init__(self, get_cfg_fn, get_active_window_fn, is_sensitive_fn, monitor="combined", fps: int = 15, max_width: int = 1280):
            super().__init__()
            self._get_cfg = get_cfg_fn
            self._get_active_window = get_active_window_fn
            self._is_sensitive = is_sensitive_fn
            self.monitor = monitor
            self.fps = max(5, min(25, int(fps)))
            self.max_width = max(640, min(1920, int(max_width)))
            self._start_time = time.monotonic()
            self._frame_idx = 0
            try:
                with mss.mss() as sct:
                    self.monitor_count = max(1, len(sct.monitors) - 1)
            except Exception:
                self.monitor_count = 1
            self._blocked_img = Image.new("RGB", (640, 360), (15, 23, 42))

        def _grab_pil_image(self) -> Image.Image:
            cfg = self._get_cfg() or {}
            app_name, title = self._get_active_window()
            if self._is_sensitive(app_name, title):
                return self._blocked_img

            with mss.mss() as sct:
                monitors = sct.monitors
                self.monitor_count = max(1, len(monitors) - 1)
                if self.monitor != "combined":
                    try:
                        idx = int(self.monitor)
                        rect = monitors[idx] if 1 <= idx < len(monitors) else monitors[0]
                    except (TypeError, ValueError):
                        rect = monitors[0]
                else:
                    rect = monitors[0]

                raw = sct.grab(rect)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

            if img.width > self.max_width:
                ratio = self.max_width / img.width
                new_w = self.max_width
                new_h = max(2, int(img.height * ratio))
            else:
                new_w, new_h = img.width, img.height

            new_w = max(2, new_w - (new_w % 2))
            new_h = max(2, new_h - (new_h % 2))
            if (new_w, new_h) != img.size:
                img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)

            if cfg.get("privacy_blur", False):
                img = img.filter(ImageFilter.GaussianBlur(radius=8))

            return img

        async def recv(self):
            self._frame_idx += 1
            target_t = self._start_time + (self._frame_idx / self.fps)
            sleep_sec = target_t - time.monotonic()
            if sleep_sec > 0:
                await asyncio.sleep(sleep_sec)

            try:
                img = await asyncio.to_thread(self._grab_pil_image)
            except Exception as e:
                logging.warning(f"[WebRTC] Screen capture error: {e}")
                img = self._blocked_img

            frame = av.VideoFrame.from_image(img)
            frame.pts = int(self._frame_idx * (90000 / self.fps))
            frame.time_base = Fraction(1, 90000)
            return frame

    class MicAudioTrack(MediaStreamTrack):
        """Real-time Employee Microphone AudioStreamTrack (48kHz mono s16)."""

        kind = "audio"

        def __init__(self):
            super().__init__()
            self.muted = False
            self._pts = 0
            self._start_time = time.monotonic()
            self._frame_idx = 0
            self._q: queue.Queue = queue.Queue(maxsize=20)
            self._stream = None
            self._silence = np.zeros((1, AUDIO_SAMPLES_PER_FRAME), dtype=np.int16)

            if AUDIO_AVAILABLE:
                try:
                    def _cb(indata, frames, _time_info, _status):
                        try:
                            self._q.put_nowait(bytes(indata))
                        except queue.Full:
                            pass

                    self._stream = sd.RawInputStream(
                        samplerate=AUDIO_SAMPLE_RATE,
                        blocksize=AUDIO_SAMPLES_PER_FRAME,
                        channels=1,
                        dtype="int16",
                        callback=_cb,
                    )
                    self._stream.start()
                except Exception as e:
                    logging.warning(f"[WebRTC] Microphone unavailable (sending silence): {e}")
                    self._stream = None

        async def recv(self):
            self._frame_idx += 1
            target_t = self._start_time + (self._frame_idx * (AUDIO_SAMPLES_PER_FRAME / AUDIO_SAMPLE_RATE))
            sleep_sec = target_t - time.monotonic()
            if sleep_sec > 0:
                await asyncio.sleep(sleep_sec)

            samples = self._silence
            if not self.muted and self._stream is not None:
                try:
                    raw = self._q.get_nowait()
                    arr = np.frombuffer(raw, dtype=np.int16)
                    if arr.size == AUDIO_SAMPLES_PER_FRAME:
                        samples = arr.reshape(1, -1)
                except queue.Empty:
                    pass

            frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
            frame.sample_rate = AUDIO_SAMPLE_RATE
            frame.pts = self._pts
            frame.time_base = Fraction(1, AUDIO_SAMPLE_RATE)
            self._pts += AUDIO_SAMPLES_PER_FRAME
            return frame

        def stop(self):
            super().stop()
            if self._stream:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None


class SpeakerAudioSink:
    """Plays incoming Admin WebRTC audio track directly to Windows speakers."""

    def __init__(self):
        self.muted = False
        self._stream = None
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=AUDIO_SAMPLE_RATE) if WEBRTC_AVAILABLE else None
        if AUDIO_AVAILABLE:
            try:
                self._stream = sd.RawOutputStream(
                    samplerate=AUDIO_SAMPLE_RATE,
                    blocksize=AUDIO_SAMPLES_PER_FRAME,
                    channels=1,
                    dtype="int16",
                )
                self._stream.start()
            except Exception as e:
                logging.warning(f"[WebRTC] Speaker output unavailable: {e}")
                self._stream = None

    def write_frame(self, frame) -> None:
        if self.muted or not self._stream or not self._resampler:
            return
        try:
            for resampled in self._resampler.resample(frame):
                arr = resampled.to_ndarray()
                self._stream.write(arr.astype(np.int16).tobytes())
        except Exception:
            pass

    def close(self) -> None:
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class WebRTCScreenStreamer:
    """
    Direct 1-to-1 WebRTC P2P Streamer supporting:
    - `screen`: Live desktop screen video only (15 FPS)
    - `voice`: Live desktop screen + 2-way voice talk
    - `audio_only`: Standalone 2-way direct voice talk (no screen capture!)
    Uses Ably ONLY for the 2-message handshake (`rtc-offer` + `rtc-answer`).
    """

    def __init__(
        self,
        get_cfg_fn,
        get_active_window_fn,
        is_sensitive_fn,
        on_call_state=None,
        on_call_prompt=None,
        on_screen_notify=None,
        on_screen_prompt=None,
    ):
        self._get_cfg = get_cfg_fn
        self._get_active_window = get_active_window_fn
        self._is_sensitive = is_sensitive_fn
        self._on_call_state = on_call_state
        self._on_call_prompt = on_call_prompt
        self._on_screen_notify = on_screen_notify
        self._on_screen_prompt = on_screen_prompt

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._pc = None
        self._screen_track = None
        self._mic_track = None
        self._speaker_sink: SpeakerAudioSink | None = None
        self._bg_tasks: list = []

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop and self._loop.is_running():
            return self._loop
        ready = threading.Event()

        def runner():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            loop.run_forever()

        self._thread = threading.Thread(target=runner, daemon=True, name="WebRTCLoopThread")
        self._thread.start()
        ready.wait(timeout=5)
        return self._loop

    def _build_ice_servers(self) -> list:
        cfg = self._get_cfg() or {}
        servers = [RTCIceServer(urls=DEFAULT_STUN_SERVERS)]
        turn_url = cfg.get("turn_url")
        if turn_url:
            servers.append(
                RTCIceServer(
                    urls=[turn_url] if isinstance(turn_url, str) else list(turn_url),
                    username=cfg.get("turn_username", ""),
                    credential=cfg.get("turn_credential", ""),
                )
            )
        return servers

    def handle_offer(self, data: dict, send_answer_cb) -> None:
        if not WEBRTC_AVAILABLE:
            logging.error(f"[WebRTC] aiortc not installed: {_WEBRTC_IMPORT_ERROR}")
            send_answer_cb({"error": "aiortc not installed on employee PC."})
            return

        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(self._start_peer(data, send_answer_cb), loop)

    def set_local_mic_muted(self, muted: bool) -> None:
        if self._mic_track:
            self._mic_track.muted = bool(muted)

    def stop(self) -> None:
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._close_peer(), self._loop)

    async def _close_peer(self) -> None:
        for t in self._bg_tasks:
            t.cancel()
        self._bg_tasks.clear()

        for tr in (self._screen_track, self._mic_track):
            if tr:
                try:
                    tr.stop()
                except Exception:
                    pass
        self._screen_track = None
        self._mic_track = None

        if self._speaker_sink:
            self._speaker_sink.close()
            self._speaker_sink = None

        if self._pc:
            try:
                await self._pc.close()
            except Exception:
                pass
            self._pc = None
            if self._on_call_state:
                self._on_call_state(False, "")
            logging.info("[WebRTC] Peer connection closed cleanly — 0% capture/call active.")

    async def _start_peer(self, data: dict, send_answer_cb) -> None:
        await self._close_peer()

        sdp = data.get("sdp")
        sdp_type = data.get("type", "offer")
        monitor = data.get("monitor", "combined")
        fps = int(data.get("fps", 15))
        session_id = data.get("session_id", "")
        mode = data.get("mode", "screen")  # 'screen' | 'voice' | 'audio_only' | 'listen_only'
        caller_name = data.get("caller_name", "Admin")

        if not sdp:
            send_answer_cb({"session_id": session_id, "error": "Missing SDP offer."})
            return

        is_listen_only = mode == "listen_only"
        has_voice = mode in ("voice", "audio_only", "listen_only")
        has_screen = mode in ("screen", "voice")

        cfg = self._get_cfg() or {}
        action_modes = cfg.get("action_modes") if isinstance(cfg.get("action_modes"), dict) else {}

        # 1. Per-action Live Screen mode ('silent' | 'notify' | 'ask')
        if has_screen:
            screen_mode = str(action_modes.get("live_screen", "silent")).lower()
            if screen_mode == "ask" and self._on_screen_prompt:
                allowed = await asyncio.to_thread(self._on_screen_prompt, caller_name)
                if not allowed:
                    send_answer_cb({"session_id": session_id, "error": f"{caller_name}'s live screen request was declined by employee."})
                    return
            elif screen_mode == "notify" and self._on_screen_notify:
                try:
                    self._on_screen_notify(caller_name)
                except Exception:
                    pass

        # 2. Per-action Voice Call / Remote Listen mode ('notify' | 'ask')
        if has_voice:
            voice_key = "remote_listen" if is_listen_only else "voice_call"
            voice_mode = str(action_modes.get(voice_key, "notify")).lower()
            legacy_ring = cfg.get("call_mode", "auto_connect") == "ring_to_accept"
            if (voice_mode == "ask" or (not is_listen_only and legacy_ring and "voice_call" not in action_modes)) and self._on_call_prompt:
                prompt_label = f"{caller_name} (Remote Listen)" if is_listen_only else caller_name
                accepted = await asyncio.to_thread(self._on_call_prompt, prompt_label)
                if not accepted:
                    send_answer_cb({"session_id": session_id, "error": f"{caller_name}'s audio session was declined by employee."})
                    return

        try:
            pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=self._build_ice_servers()))
            self._pc = pc

            await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=sdp_type))

            if has_screen:
                self._screen_track = ScreenVideoTrack(
                    get_cfg_fn=self._get_cfg,
                    get_active_window_fn=self._get_active_window,
                    is_sensitive_fn=self._is_sensitive,
                    monitor=monitor,
                    fps=fps,
                )

            for transceiver in pc.getTransceivers():
                if transceiver.kind == "video" and has_screen and self._screen_track:
                    transceiver.direction = "sendonly"
                    transceiver.sender.replaceTrack(self._screen_track)
                elif transceiver.kind == "audio" and has_voice:
                    transceiver.direction = "sendonly" if is_listen_only else "sendrecv"
                    self._mic_track = MicAudioTrack()
                    transceiver.sender.replaceTrack(self._mic_track)

            @pc.on("track")
            def on_incoming_track(track):
                logging.info(f"[WebRTC] Incoming Admin track: {track.kind}")
                if track.kind == "audio" and not is_listen_only:
                    self._speaker_sink = SpeakerAudioSink()

                    async def play_audio():
                        try:
                            while self._pc is pc:
                                frame = await track.recv()
                                if self._speaker_sink:
                                    await asyncio.to_thread(self._speaker_sink.write_frame, frame)
                        except Exception:
                            pass

                    self._bg_tasks.append(asyncio.ensure_future(play_audio()))

            @pc.on("datachannel")
            def on_datachannel(channel):
                logging.info(f"[WebRTC] DataChannel opened: {channel.label}")

                @channel.on("message")
                def on_message(raw_msg):
                    try:
                        cmd = json.loads(raw_msg) if isinstance(raw_msg, str) else {}
                        if cmd.get("type") == "monitor" and self._screen_track:
                            self._screen_track.monitor = cmd.get("monitor", "combined")
                        elif cmd.get("type") == "stop":
                            asyncio.ensure_future(self._close_peer())
                    except Exception:
                        pass

                async def push_meta():
                    while self._pc is pc and channel.readyState == "open":
                        try:
                            app_name, title = self._get_active_window()
                            blocked = self._is_sensitive(app_name, title)
                            channel.send(
                                json.dumps(
                                    {
                                        "type": "meta",
                                        "app_name": app_name,
                                        "window_title": "Sensitive app hidden" if blocked else title,
                                        "blocked": blocked,
                                        "monitors": self._screen_track.monitor_count if self._screen_track else 1,
                                    }
                                )
                            )
                        except Exception:
                            break
                        await asyncio.sleep(2.0)

                self._bg_tasks.append(asyncio.ensure_future(push_meta()))

            @pc.on("connectionstatechange")
            async def on_state_change():
                logging.info(f"[WebRTC] Connection state ({mode}): {pc.connectionState}")
                if pc.connectionState == "connected" and has_voice and self._on_call_state:
                    label = f"listen:{caller_name}" if is_listen_only else caller_name
                    self._on_call_state(True, label)
                elif pc.connectionState in ("failed", "closed"):
                    await self._close_peer()
                elif pc.connectionState == "disconnected":
                    await asyncio.sleep(4)
                    if self._pc is pc and pc.connectionState in ("disconnected", "failed", "closed"):
                        await self._close_peer()

            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)

            gather_start = time.monotonic()
            while pc.iceGatheringState != "complete" and (time.monotonic() - gather_start) < 3.0:
                await asyncio.sleep(0.05)

            send_answer_cb(
                {
                    "session_id": session_id,
                    "sdp": pc.localDescription.sdp,
                    "type": pc.localDescription.type,
                    "monitors": self._screen_track.monitor_count if self._screen_track else 1,
                    "mode": mode,
                }
            )
            logging.info(f"[WebRTC] Sent SDP answer (mode={mode})")
        except Exception as e:
            logging.error(f"[WebRTC] Failed to establish peer connection: {e}")
            await self._close_peer()
            send_answer_cb({"session_id": session_id, "error": str(e)})
