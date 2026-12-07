import ctypes
import logging
import os
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog
import requests

from .config import APP_VERSION, LOG_FILE, clear_session, load_config, load_session, save_config, save_session
from .hardware_id import get_machine_profile
from .http_client import apply_proxy_config, friendly_http_error, friendly_response_error, http
from .secure_store import validate_api_domain
from .sound_manager import play_notification_sound
from .tracker_worker import MainTrackerWorker
from .updater import check_latest_release, is_newer_version, stage_and_launch_safe_update


PRIORITY_COLORS = {
    "urgent": ("#ef4444", "#7f1d1d", "#fecaca", "URGENT"),
    "warning": ("#f59e0b", "#78350f", "#fde68a", "WARNING"),
    "info": ("#38bdf8", "#0c4a6e", "#bae6fd", "INFO"),
}


def _draw_rounded_rect(canvas: tk.Canvas, x1, y1, x2, y2, r=8, fill="#1e293b", outline="#334155", width=1):
    """Draws a crisp smooth rounded rectangle on a Tkinter Canvas."""
    if x2 <= x1 or y2 <= y1:
        return None
    r = max(2, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, fill=fill, outline=outline, width=width)


class RoundedButton(tk.Canvas):
    """Ant-Design-inspired rounded button with hover transition and crisp typography."""

    def __init__(
        self,
        parent,
        text="",
        command=None,
        bg_parent="#0f172a",
        bg="#2563eb",
        hover_bg="#1d4ed8",
        fg="#ffffff",
        border="",
        radius=8,
        height=36,
        width=None,
        font=("Segoe UI", 10, "bold"),
        padx=18,
    ):
        self._text = text
        self._command = command
        self._bg = bg
        self._hover_bg = hover_bg
        self._fg = fg
        self._border = border or bg
        self._radius = radius
        self._font = font
        self._hovered = False

        calc_w = width or max(84, len(text) * 8 + padx * 2)
        super().__init__(parent, bg=bg_parent, width=calc_w, height=height, highlightthickness=0, bd=0, cursor="hand2")

        self.bind("<Configure>", self._redraw)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)

    def set_style(self, text=None, bg=None, hover_bg=None, fg=None, border=None):
        if text is not None:
            self._text = text
        if bg is not None:
            self._bg = bg
            self._border = border or bg
        if hover_bg is not None:
            self._hover_bg = hover_bg
        if fg is not None:
            self._fg = fg
        self._redraw()

    def _on_enter(self, _e=None):
        self._hovered = True
        self._redraw()

    def _on_leave(self, _e=None):
        self._hovered = False
        self._redraw()

    def _on_click(self, _e=None):
        if self._command:
            self._command()

    def _redraw(self, _e=None):
        w = max(20, self.winfo_width())
        h = max(20, self.winfo_height())
        self.delete("all")
        fill = self._hover_bg if self._hovered else self._bg
        _draw_rounded_rect(self, 1, 1, w - 2, h - 2, r=self._radius, fill=fill, outline=self._border, width=1)
        self.create_text(w / 2, h / 2, text=self._text, fill=self._fg, font=self._font)


class RoundedTag(tk.Canvas):
    """Ant-Design-inspired rounded pill tag."""

    def __init__(self, parent, text="", bg_parent="#0f172a", bg="#0c4a6e", fg="#38bdf8", border="", radius=6, height=24, font=("Segoe UI", 8, "bold"), padx=10):
        self._text = text
        self._bg = bg
        self._fg = fg
        self._border = border or bg
        self._radius = radius
        self._font = font
        self._padx = padx
        calc_w = max(56, len(text) * 7 + padx * 2)
        super().__init__(parent, bg=bg_parent, width=calc_w, height=height, highlightthickness=0, bd=0)
        self.bind("<Configure>", self._redraw)

    def set_tag(self, text=None, bg=None, fg=None, border=None):
        if text is not None:
            self._text = text
            self.configure(width=max(56, len(text) * 7 + self._padx * 2))
        if bg is not None:
            self._bg = bg
            self._border = border or bg
        if fg is not None:
            self._fg = fg
        self._redraw()

    def _redraw(self, _e=None):
        w = max(20, self.winfo_width())
        h = max(18, self.winfo_height())
        self.delete("all")
        _draw_rounded_rect(self, 1, 1, w - 2, h - 2, r=self._radius, fill=self._bg, outline=self._border, width=1)
        self.create_text(w / 2, h / 2, text=self._text, fill=self._fg, font=self._font)


class RoundedInput(tk.Canvas):
    """Ant-Design-inspired rounded input (~8px radius) with generous inner padding & focus glow."""

    def __init__(self, parent, textvariable, show="", bg_parent="#0f172a", fill="#1e293b", border="#334155", focus_border="#38bdf8", radius=8, height=44):
        super().__init__(parent, bg=bg_parent, height=height, highlightthickness=0, bd=0)
        self._fill = fill
        self._border = border
        self._focus_border = focus_border
        self._radius = radius
        self._focused = False

        self.entry = tk.Entry(
            self,
            textvariable=textvariable,
            show=show,
            font=("Segoe UI", 11),
            relief="flat",
            bd=0,
            highlightthickness=0,
            bg=fill,
            fg="#f8fafc",
            insertbackground="#38bdf8",
        )
        self._win_id = self.create_window(14, height // 2, window=self.entry, anchor="w")
        self.bind("<Configure>", self._redraw)
        self.entry.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.entry.bind("<FocusOut>", lambda _e: self._set_focus(False))

    def _set_focus(self, focused: bool):
        self._focused = focused
        self._redraw()

    def _redraw(self, _event=None):
        w = max(60, self.winfo_width())
        h = max(36, self.winfo_height())
        self.delete("bg_rect")
        rect = _draw_rounded_rect(
            self,
            1,
            1,
            w - 2,
            h - 2,
            r=self._radius,
            fill=self._fill,
            outline=self._focus_border if self._focused else self._border,
            width=1.5 if self._focused else 1,
        )
        if rect:
            self.itemconfig(rect, tags=("bg_rect",))
            self.tag_lower("bg_rect")
        self.coords(self._win_id, 14, h // 2)
        self.itemconfig(self._win_id, width=max(30, w - 28))


class RoundedCard(tk.Canvas):
    """Ant-Design-inspired rounded card container (`radius=10`) with auto-sizing height."""

    def __init__(
        self,
        parent,
        bg_parent="#0f172a",
        fill="#1e293b",
        border="#334155",
        radius=10,
        padx=14,
        pady=12,
        min_height=44,
        center_v=False,
        auto_width=False,
    ):
        super().__init__(parent, bg=bg_parent, highlightthickness=0, bd=0, height=min_height)
        self._fill = fill
        self._border = border
        self._radius = radius
        self._padx = padx
        self._pady = pady
        self._min_height = min_height
        self._center_v = center_v
        self._auto_width = auto_width

        self.body = tk.Frame(self, bg=fill)
        if self._center_v:
            self._win_id = self.create_window(padx, min_height // 2, window=self.body, anchor="w")
        else:
            self._win_id = self.create_window(padx, pady, window=self.body, anchor="nw")
        self.bind("<Configure>", self._on_canvas_resize)
        self.body.bind("<Configure>", self._on_body_resize)

    def _on_canvas_resize(self, e):
        if not self._auto_width:
            inner_w = max(40, e.width - self._padx * 2)
            self.itemconfig(self._win_id, width=inner_w)
        h = max(e.height, self._min_height, self.body.winfo_reqheight() + self._pady * 2)
        if self._center_v:
            self.coords(self._win_id, self._padx, h // 2)
        self._redraw(e.width, h)

    def _on_body_resize(self, _e=None):
        req_h = max(self._min_height, self.body.winfo_reqheight() + self._pady * 2)
        if abs(req_h - int(float(self.cget("height")))) > 1:
            self.configure(height=req_h)
        if self._auto_width:
            req_w = max(80, self.body.winfo_reqwidth() + self._padx * 2)
            if abs(req_w - int(float(self.cget("width")))) > 1:
                self.configure(width=req_w)
            w = req_w
        else:
            w = max(80, self.winfo_width())
        if self._center_v:
            self.coords(self._win_id, self._padx, req_h // 2)
        self._redraw(w, req_h)

    def _redraw(self, w, h):
        self.delete("card_bg")
        rect = _draw_rounded_rect(self, 1, 1, w - 2, h - 2, r=self._radius, fill=self._fill, outline=self._border, width=1)
        if rect:
            self.itemconfig(rect, tags=("card_bg",))
            self.tag_lower("card_bg")


class SimpleScrollArea(tk.Frame):
    """
    Windows 11 Settings / SimpleBar style Scrollable Container:
    - Scrollbar is COMPLETELY HIDDEN by default!
    - Appears as a sleek 6px rounded overlay pill ONLY when:
        (1) content height exceeds viewport height AND
        (2) mouse hovers inside this section.
    - Always pins items cleanly to the TOP (anchor='nw') — never centered!
    """

    def __init__(self, parent, bg="#0f172a", on_width_change=None):
        super().__init__(parent, bg=bg)
        self._bg = bg
        self._on_width_change = on_width_change
        self._hovered = False
        self._drag_y = None

        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)

        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")

        # Sleek 8px-wide overlay scrollbar canvas (placed on right edge only when hovered + overflowing)
        self._sb = tk.Canvas(self, bg=bg, width=8, highlightthickness=0, bd=0, cursor="hand2")
        self._sb_visible = False

        self.inner.bind("<Configure>", self._on_content_change)
        self.canvas.bind("<Configure>", self._on_viewport_resize)
        self.canvas.configure(yscrollcommand=self._on_scroll_update)

        # Hover enter/leave tracking
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self._sb.bind("<ButtonPress-1>", self._on_sb_press)
        self._sb.bind("<B1-Motion>", self._on_sb_drag)

    def scroll_to_top(self):
        self.canvas.yview_moveto(0.0)
        self._refresh_scrollbar()

    def _is_overflowing(self) -> bool:
        bbox = self.canvas.bbox("all")
        if not bbox:
            return False
        content_h = bbox[3] - bbox[1]
        view_h = self.canvas.winfo_height()
        return content_h > (view_h + 2)

    def _on_content_change(self, _e=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if not self._is_overflowing():
            self.canvas.yview_moveto(0.0)
        self._refresh_scrollbar()

    def _on_viewport_resize(self, e):
        # Leave 10px right breathing room so overlay thumb never covers text
        content_w = max(180, e.width - 10)
        self.canvas.itemconfig(self._win_id, width=content_w)
        if self._on_width_change:
            self._on_width_change(content_w)
        self._refresh_scrollbar()

    def _on_scroll_update(self, first, last):
        self._refresh_scrollbar(float(first), float(last))

    def _on_enter(self, _e=None):
        self._hovered = True
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        self._refresh_scrollbar()

    def _on_leave(self, e=None):
        # Only hide if pointer truly left the SimpleScrollArea bounding box
        x, y = self.winfo_pointerxy()
        rx, ry = self.winfo_rootx(), self.winfo_rooty()
        if rx <= x <= rx + self.winfo_width() and ry <= y <= ry + self.winfo_height():
            return
        self._hovered = False
        self.canvas.unbind_all("<MouseWheel>")
        self._refresh_scrollbar()

    def _on_mousewheel(self, e):
        if self._is_overflowing():
            self.canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")

    def _on_sb_press(self, e):
        self._drag_y = e.y

    def _on_sb_drag(self, e):
        if self._drag_y is None or not self._is_overflowing():
            return
        h = max(1, self._sb.winfo_height())
        dy = (e.y - self._drag_y) / h
        self._drag_y = e.y
        first, _last = self.canvas.yview()
        self.canvas.yview_moveto(max(0.0, min(1.0, first + dy)))

    def _refresh_scrollbar(self, first=None, last=None):
        if not self.winfo_exists():
            return
        overflow = self._is_overflowing()
        if not (self._hovered and overflow):
            if self._sb_visible:
                self._sb.place_forget()
                self._sb_visible = False
            return

        if not self._sb_visible:
            self._sb.place(relx=1.0, rely=0.0, relheight=1.0, anchor="ne")
            self._sb_visible = True

        if first is None or last is None:
            first, last = self.canvas.yview()
        h = max(20, self.winfo_height())
        y1 = max(2, int(first * h))
        y2 = min(h - 2, max(y1 + 28, int(last * h)))
        self._sb.delete("all")
        _draw_rounded_rect(self._sb, 1, y1, 7, y2, r=3, fill="#475569", outline="#475569", width=0)


class TrackerUIApp:
    """
    Modern Ant-Design-Styled Full-Window Desktop Tracker UI:
    - Rounded Login screen with padded bordered inputs & focus glow
    - Full-view maximized workspace with distinct logged-in user badge
    - Top moving marquee ticker for active company notifications (newest first)
    - Horizontally resizable Notification Center (drag left edge!) with SimpleBar auto-hide scroll
    - Manual Delete (✕) per notification + automatic server deletion sync
    - Outside-of-tracker floating Flash Notification popup (top-most over all apps)
    - Compact floating Voice Call pill (when Admin calls via Direct Talk)
    """

    def __init__(self):
        self.profile = get_machine_profile()
        self.machine_id = self.profile["machine_id"]
        self.cfg = load_config()
        apply_proxy_config(self.cfg.get("proxy_url"))
        self.worker: MainTrackerWorker | None = None

        self.root = tk.Tk()
        self.root.title(f"Bidwinners Tracker v{APP_VERSION}")
        self.root.configure(bg="#0b1120")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_click)
        self.root.bind("<Control-Shift-S>", lambda _e: self._open_admin_connection_settings())
        self.root.bind("<Control-Shift-s>", lambda _e: self._open_admin_connection_settings())
        self._update_in_progress = False
        self._update_btn: RoundedButton | None = None

        self._session_start_ts = time.time()
        self._timer_tag: RoundedTag | None = None
        self._timer_job = None

        # Notifications & Marquee state
        self._notifications: list[dict] = []
        self._ticker_bar: tk.Frame | None = None
        self._header_bar: tk.Frame | None = None
        self._marquee_canvas: tk.Canvas | None = None
        self._marquee_text_id = None
        self._marquee_job = None
        self._notif_scroll: SimpleScrollArea | None = None
        self._notif_count_tag: RoundedTag | None = None
        self._clear_all_btn: RoundedButton | None = None
        self._notif_msg_labels: list[tk.Label] = []
        self._notif_panel_width = 400
        self._resize_debounce_job = None
        self._refresh_btn: RoundedButton | None = None
        self._flash_win: tk.Toplevel | None = None

        # Voice Call overlay state
        self._call_win: tk.Toplevel | None = None
        self._call_mic_muted = False
        self._audio_active = False
        self._header_audio_btn: RoundedButton | None = None
        self._placeholder_canvases: list[tk.Canvas] = []
        self._placeholder_job = None
        self._placeholder_step = 0

        # Standby Remote-Login poll thread (runs ONLY while logged out / Ably disconnected)
        self._login_poll_stop = threading.Event()
        self._login_poll_thread: threading.Thread | None = None

        self.container = tk.Frame(self.root, bg="#0b1120")
        self.container.pack(fill="both", expand=True)

        session = load_session()
        if session.get("token"):
            self._start_active_session(session)
        else:
            self._render_login()

    def _clear_container(self):
        if self._marquee_job:
            try:
                self.root.after_cancel(self._marquee_job)
            except Exception:
                pass
            self._marquee_job = None
        if self._timer_job:
            try:
                self.root.after_cancel(self._timer_job)
            except Exception:
                pass
            self._timer_job = None
        if self._resize_debounce_job:
            try:
                self.root.after_cancel(self._resize_debounce_job)
            except Exception:
                pass
            self._resize_debounce_job = None
        if getattr(self, "_placeholder_job", None):
            try:
                self.root.after_cancel(self._placeholder_job)
            except Exception:
                pass
            self._placeholder_job = None
        self._placeholder_canvases = []
        self._header_audio_btn = None
        self._audio_active = False
        self._ticker_bar = None
        self._header_bar = None
        self._marquee_canvas = None
        self._notif_scroll = None
        self._notif_count_tag = None
        self._clear_all_btn = None
        self._refresh_btn = None
        self._update_btn = None
        self._notif_msg_labels = []
        self._timer_tag = None
        self._break_banner = None
        self._break_banner_lbl = None
        self._avail_banner = None
        self._avail_banner_lbl = None
        self._available_update = None
        self._update_banner = None
        self._update_banner_lbl = None
        self._update_bar_canvas = None
        self._paned_main = None
        self._status_tile_lbl = None
        self._break_time_tile_lbl = None
        self._queue_tile_lbl = None
        self._last_cap_tile_lbl = None
        self._footer_status_lbl = None
        self._mute_sound_btn = None
        self._local_sound_muted = False
        self._notif_filter = "all"
        self._notif_filter_btns = {}
        self._break_total_secs = 0
        for w in self.container.winfo_children():
            w.destroy()

    def _render_login(self):
        self._clear_container()
        try:
            self.root.state("normal")
        except Exception:
            pass
        self.root.resizable(False, False)
        w, h = 460, 555
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        card_canvas = tk.Canvas(self.container, bg="#0b1120", highlightthickness=0, bd=0)
        card_canvas.pack(fill="both", expand=True, padx=16, pady=16)

        card = tk.Frame(card_canvas, bg="#0f172a", padx=30, pady=24)
        card_win = card_canvas.create_window(0, 0, window=card, anchor="nw")

        def draw_card(_e=None):
            cw = max(200, card_canvas.winfo_width())
            ch = max(200, card_canvas.winfo_height())
            card_canvas.delete("card_bg")
            r = _draw_rounded_rect(card_canvas, 2, 2, cw - 2, ch - 2, r=14, fill="#0f172a", outline="#1e293b", width=1.5)
            if r:
                card_canvas.itemconfig(r, tags=("card_bg",))
                card_canvas.tag_lower("card_bg")
            card_canvas.coords(card_win, 6, 6)
            card_canvas.itemconfig(card_win, width=cw - 12, height=ch - 12)

        card_canvas.bind("<Configure>", draw_card)

        tk.Label(card, text="BIDWINNERS TRACKER", fg="#38bdf8", bg="#0f172a", font=("Segoe UI", 16, "bold")).pack(pady=(6, 2))
        tk.Label(card, text=f"Permanent PC ID: {self.machine_id}", fg="#94a3b8", bg="#0f172a", font=("Consolas", 9)).pack(pady=(0, 22))

        tk.Label(card, text="Work Email", fg="#cbd5e1", bg="#0f172a", font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x", pady=(0, 6))
        email_var = tk.StringVar()
        email_input = RoundedInput(card, email_var, bg_parent="#0f172a", radius=8, height=44)
        email_input.pack(fill="x", pady=(0, 16))

        tk.Label(card, text="Password", fg="#cbd5e1", bg="#0f172a", font=("Segoe UI", 10, "bold"), anchor="w").pack(fill="x", pady=(0, 6))
        pass_var = tk.StringVar()
        pass_input = RoundedInput(card, pass_var, show="*", bg_parent="#0f172a", radius=8, height=44)
        pass_input.pack(fill="x", pady=(0, 14))

        status_lbl = tk.Label(card, text="", fg="#f87171", bg="#0f172a", font=("Segoe UI", 9), wraplength=340)
        status_lbl.pack(pady=(0, 10))

        login_busy = {"active": False, "frame": 0}
        spinner_frames = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

        login_btn = RoundedButton(
            card,
            text="Sign In & Start Tracking",
            command=None,
            bg_parent="#0f172a",
            bg="#2563eb",
            hover_bg="#1d4ed8",
            fg="#ffffff",
            radius=8,
            height=44,
            font=("Segoe UI", 11, "bold"),
        )

        def _tick_login_spinner():
            if not login_busy["active"] or not login_btn.winfo_exists():
                return
            ch = spinner_frames[login_busy["frame"] % len(spinner_frames)]
            login_busy["frame"] += 1
            login_btn.set_style(text=f"{ch}  Connecting to server...", bg="#1e40af", hover_bg="#1e40af", fg="#dbeafe")
            self.root.after(110, _tick_login_spinner)

        def do_login(_event=None):
            if login_busy["active"]:
                return
            email_val = email_var.get().strip()
            pass_val = pass_var.get()
            if not email_val or not pass_val:
                status_lbl.config(text="Please enter both your work email and password.", fg="#f87171")
                return

            login_busy["active"] = True
            login_busy["frame"] = 0
            status_lbl.config(text="Connecting to server...", fg="#38bdf8")
            _tick_login_spinner()

            def _bg_login():
                cfg = load_config()
                api_base = cfg.get("api_base_url", "https://enterprise.bidwinners.net").rstrip("/")
                try:
                    resp = http.post(
                        f"{api_base}/api/agent/login",
                        json={
                            "email": email_val,
                            "password": pass_val,
                            "machine_id": self.machine_id,
                            "hostname": self.profile["hostname"],
                            "mac_address": self.profile["mac_address"],
                            "app_version": APP_VERSION,
                        },
                        timeout=(6, 14),
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        session = {
                            "token": data["token"],
                            "user_id": data["user"]["id"],
                            "user_name": data["user"]["name"],
                            "subscriber_id": data["user"]["subscriber_id"],
                        }
                        save_session(session)
                        if data.get("config"):
                            cfg.update(data["config"])
                            save_config(cfg)

                        def _ok():
                            login_busy["active"] = False
                            self._start_active_session(session)

                        self.root.after(0, _ok)
                    else:
                        try:
                            jdata = resp.json()
                        except Exception:
                            jdata = None
                        logging.warning(f"[Login] HTTP {resp.status_code} from {api_base}: {resp.text[:240]}")
                        err_msg = friendly_response_error(resp.status_code, resp.text, jdata)

                        def _fail(m=err_msg):
                            login_busy["active"] = False
                            if login_btn.winfo_exists():
                                login_btn.set_style(text="Sign In & Start Tracking", bg="#2563eb", hover_bg="#1d4ed8", fg="#ffffff")
                            if status_lbl.winfo_exists():
                                status_lbl.config(text=m, fg="#f87171")

                        self.root.after(0, _fail)
                except Exception as e:
                    logging.warning(f"[Login] Connection error to {api_base}: {e}")
                    err_msg = friendly_http_error(e)

                    def _err(m=err_msg):
                        login_busy["active"] = False
                        if login_btn.winfo_exists():
                            login_btn.set_style(text="Sign In & Start Tracking", bg="#2563eb", hover_bg="#1d4ed8", fg="#ffffff")
                        if status_lbl.winfo_exists():
                            status_lbl.config(text=m, fg="#f87171")

                    self.root.after(0, _err)

            threading.Thread(target=_bg_login, daemon=True, name="AsyncLogin").start()

        login_btn._command = do_login
        pass_input.entry.bind("<Return>", do_login)
        email_input.entry.focus_set()
        login_btn.pack(fill="x", pady=(6, 10))

        def test_conn():
            if login_busy["active"]:
                return
            cfg_now = load_config()
            api_base = cfg_now.get("api_base_url", "https://enterprise.bidwinners.net").rstrip("/")
            status_lbl.config(text=f"Testing connection to {api_base}...", fg="#38bdf8")

            def _bg_test():
                ok, msg = validate_api_domain(api_base, proxy_url=cfg_now.get("proxy_url", ""))

                def _done():
                    if not status_lbl.winfo_exists():
                        return
                    if ok:
                        status_lbl.config(text=f"Connected OK: {api_base}", fg="#22c55e")
                    else:
                        status_lbl.config(text=msg, fg="#f87171")

                self.root.after(0, _done)

            threading.Thread(target=_bg_test, daemon=True, name="AsyncTestConn").start()

        footer_row = tk.Frame(card, bg="#0f172a")
        footer_row.pack(fill="x", pady=(2, 0))
        tk.Button(
            footer_row,
            text="Test Connection",
            command=test_conn,
            bg="#0f172a",
            fg="#38bdf8",
            activebackground="#0f172a",
            activeforeground="#7dd3fc",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            footer_row,
            text="📋 Logs",
            command=self._open_logs_viewer,
            bg="#0f172a",
            fg="#a78bfa",
            activebackground="#0f172a",
            activeforeground="#c4b5fd",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            cursor="hand2",
        ).pack(side="left", padx=(10, 0))
        tk.Button(
            footer_row,
            text=f"⚙ Server & Proxy (v{APP_VERSION})",
            command=self._open_admin_connection_settings,
            bg="#0f172a",
            fg="#94a3b8",
            activebackground="#0f172a",
            activeforeground="#e2e8f0",
            relief="flat",
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="right")

        self._start_login_standby_poll()

    def _start_login_standby_poll(self):
        """Polls /api/agent/standby-ping ONLY while logged out / Ably disconnected."""
        self._login_poll_stop.clear()
        if self._login_poll_thread and self._login_poll_thread.is_alive():
            return

        def poll_loop():
            while not self._login_poll_stop.is_set():
                cfg = load_config()
                api_base = cfg.get("api_base_url", "http://127.0.0.1:8000").rstrip("/")
                poll_sec = max(5, min(15, int(cfg.get("standby_poll_interval_sec", 15))))
                try:
                    resp = http.post(
                        f"{api_base}/api/agent/standby-ping",
                        json={
                            "machine_id": self.machine_id,
                            "license_key": cfg.get("license_key", ""),
                            "hostname": self.profile.get("hostname"),
                            "os": self.profile.get("os"),
                            "mac_address": self.profile.get("mac_address"),
                            "app_version": APP_VERSION,
                        },
                        timeout=8,
                    )
                    if resp.status_code == 200:
                        cmd = resp.json().get("command")
                        if isinstance(cmd, dict) and cmd.get("action") == "remote_login" and cmd.get("token"):
                            logging.info("[UI] Remote Login command received from Admin — auto-signing in!")
                            session = {
                                "token": cmd["token"],
                                "user_id": cmd.get("user_id"),
                                "user_name": cmd.get("user_name", "Employee"),
                                "subscriber_id": cmd.get("subscriber_id", 1),
                            }
                            save_session(session)
                            if cmd.get("ui_mode"):
                                cfg["ui_mode"] = cmd["ui_mode"]
                                save_config(cfg)
                            self._login_poll_stop.set()
                            self.root.after(0, lambda s=session: self._start_active_session(s))
                            return
                        if isinstance(cmd, dict) and cmd.get("action") == "force_logout":
                            logging.info("[UI] Queued Force Logout / Unassign command received on standby poll — clearing local session.")
                            clear_session()
                            continue
                        if isinstance(cmd, dict) and cmd.get("action") == "update_tracker" and cmd.get("download_url"):
                            if cmd.get("mode") == "force" or cmd.get("is_mandatory"):
                                logging.info(f"[UI] Queued Force Update v{cmd.get('version')} received on standby poll!")
                                self._login_poll_stop.set()
                                self.root.after(0, lambda c=cmd: self._run_safe_update(c, auto=True))
                                return
                except Exception:
                    pass
                self._login_poll_stop.wait(poll_sec)

        self._login_poll_thread = threading.Thread(target=poll_loop, daemon=True, name="LoginStandbyPoll")
        self._login_poll_thread.start()

    def _start_active_session(self, session: dict):
        self._login_poll_stop.set()
        self.cfg = load_config()
        self._session_start_ts = time.time()
        self.worker = MainTrackerWorker(
            machine_id=self.machine_id,
            on_ui_mode_change=lambda mode: self.root.after(0, lambda: self._apply_ui_mode(mode)),
            on_force_logout=lambda: self.root.after(0, self._handle_remote_logout),
            on_consent_prompt=self._ask_consent_sync,
            on_screenshot_notify=lambda is_manual: self.root.after(0, lambda m=is_manual: self._show_screenshot_notify_toast(m)),
            on_call_state=lambda active, caller: self.root.after(0, lambda: self._set_call_overlay(active, caller)),
            on_call_prompt=self._ask_call_accept_sync,
            on_screen_notify=lambda caller: self.root.after(0, lambda c=caller: self._show_screen_notify_toast(c)),
            on_screen_prompt=self._ask_screen_accept_sync,
            on_notifications_change=lambda items: self.root.after(0, lambda: self._update_notifications(items)),
            on_flash_notification=lambda item: self.root.after(0, lambda: self._show_flash_notification(item)),
            on_update_requested=lambda rel: self.root.after(0, lambda r=rel: self._handle_update_signal(r)),
        )
        self._render_active_full_window(session)
        self.worker.start()
        self._apply_ui_mode(self.cfg.get("ui_mode", "with_ui"))
        # Auto-check for available updates in background on startup (shows glowing Install button if newer)
        self.root.after(2500, self._check_update_silently_on_start)

    def _maximize_window(self):
        """Reliably maximizes Tkinter window on Windows even right after switching from fixed Login dialog."""
        try:
            self.root.resizable(True, True)
            self.root.minsize(980, 620)
            self.root.deiconify()
            self.root.update_idletasks()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            self.root.geometry(f"{sw}x{sh}+0+0")
            try:
                self.root.state("zoomed")
            except Exception:
                pass

            def _ensure_zoomed():
                try:
                    if self.root.winfo_exists() and self.root.state() != "withdrawn":
                        self.root.state("zoomed")
                except Exception:
                    pass

            self.root.after(80, _ensure_zoomed)
        except Exception:
            pass

    def _set_desktop_shortcut_hidden(self, hidden: bool):
        """Hides or unhides the per-user Desktop shortcut (.lnk) cleanly on Windows."""
        try:
            if os.name != "nt":
                return
            user_profile = Path(os.environ.get("USERPROFILE") or Path.home())
            candidates = [
                user_profile / "Desktop" / "Bidwinners Tracker.lnk",
                user_profile / "OneDrive" / "Desktop" / "Bidwinners Tracker.lnk",
            ]
            attr = 0x02 if hidden else 0x80  # FILE_ATTRIBUTE_HIDDEN : FILE_ATTRIBUTE_NORMAL
            for p in candidates:
                if p.exists():
                    ctypes.windll.kernel32.SetFileAttributesW(str(p), attr)
        except Exception:
            pass

    def _apply_ui_mode(self, mode: str):
        # Tracker UI & Desktop shortcut always remain visible for full workplace transparency
        self._set_desktop_shortcut_hidden(False)
        self._maximize_window()
        logging.info("[UI] Visible Full-Window Mode active.")

    def _ask_consent_sync(self, is_manual: bool) -> bool:
        result = {"allowed": True}
        ev = threading.Event()

        def prompt():
            msg = "Your admin requested an instant screenshot. Allow capture?" if is_manual else "System wants to capture a periodic screenshot. Allow?"
            result["allowed"] = messagebox.askyesno("Screenshot Permission", msg, parent=self.root)
            ev.set()

        self.root.after(0, prompt)
        ev.wait(timeout=12)
        return result["allowed"]

    def _show_screenshot_notify_toast(self, is_manual: bool = False):
        """Non-blocking 3-second corner toast shown when Consent = Notify and UI is Visible."""
        cfg = self.worker.cfg if self.worker else load_config()
        if cfg.get("ui_mode", "with_ui") == "silent":
            return
        try:
            toast = tk.Toplevel(self.root)
            toast.overrideredirect(True)
            toast.attributes("-topmost", True)
            toast.configure(bg="#2563eb")
            w, h = 320, 62
            sw = toast.winfo_screenwidth()
            sh = toast.winfo_screenheight()
            toast.geometry(f"{w}x{h}+{sw - w - 20}+{sh - h - 60}")
            inner = tk.Frame(toast, bg="#0f172a", padx=12, pady=8)
            inner.pack(fill="both", expand=True, padx=2, pady=2)
            msg = "Admin requested a live screenshot." if is_manual else "Periodic screenshot captured."
            tk.Label(inner, text="Screenshot Captured", fg="#60a5fa", bg="#0f172a", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x")
            tk.Label(inner, text=msg, fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 8), anchor="w").pack(fill="x")
            toast.after(3000, lambda: toast.destroy() if toast.winfo_exists() else None)
        except Exception as e:
            logging.warning(f"[UI] Screenshot notify toast failed: {e}")

    def _show_screen_notify_toast(self, caller_name: str = "Admin"):
        """Non-blocking 3-second corner toast when Admin starts Live Screen in Notify mode."""
        try:
            toast = tk.Toplevel(self.root)
            toast.overrideredirect(True)
            toast.attributes("-topmost", True)
            toast.configure(bg="#7c3aed")
            w, h = 320, 62
            sw = toast.winfo_screenwidth()
            sh = toast.winfo_screenheight()
            toast.geometry(f"{w}x{h}+{sw - w - 20}+{sh - h - 60}")
            inner = tk.Frame(toast, bg="#0f172a", padx=12, pady=8)
            inner.pack(fill="both", expand=True, padx=2, pady=2)
            tk.Label(inner, text="Live Screen Active", fg="#c4b5fd", bg="#0f172a", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x")
            tk.Label(inner, text=f"{caller_name} is viewing your live screen.", fg="#e2e8f0", bg="#0f172a", font=("Segoe UI", 8), anchor="w").pack(fill="x")
            toast.after(3500, lambda: toast.destroy() if toast.winfo_exists() else None)
        except Exception as e:
            logging.warning(f"[UI] Live screen notify toast failed: {e}")

    def _ask_screen_accept_sync(self, caller_name: str) -> bool:
        result = {"accepted": False}
        ev = threading.Event()

        def prompt():
            result["accepted"] = messagebox.askyesno(
                "Live Screen Request",
                f"{caller_name} wants to view your live screen. Allow?",
                parent=self.root,
            )
            ev.set()

        self.root.after(0, prompt)
        ev.wait(timeout=20)
        return result["accepted"]

    def _ask_call_accept_sync(self, caller_name: str) -> bool:
        result = {"accepted": False}
        ev = threading.Event()

        def prompt():
            result["accepted"] = messagebox.askyesno(
                "Incoming Voice Call",
                f"{caller_name} is starting a direct voice call. Accept?",
                parent=self.root,
            )
            ev.set()

        self.root.after(0, prompt)
        ev.wait(timeout=20)
        return result["accepted"]

    def _sync_header_audio_btn(self):
        btn = getattr(self, "_header_audio_btn", None)
        if not btn or not btn.winfo_exists():
            return
        if not self._audio_active:
            btn.set_style(text="🎙", bg="#1e293b", hover_bg="#1e293b", fg="#475569", border="#334155")
            btn.config(cursor="arrow")
        elif self._call_mic_muted:
            btn.set_style(text="🔇", bg="#7f1d1d", hover_bg="#991b1b", fg="#fecaca", border="#ef4444")
            btn.config(cursor="hand2")
        else:
            btn.set_style(text="🎙", bg="#16a34a", hover_bg="#15803d", fg="#ffffff", border="#4ade80")
            btn.config(cursor="hand2")

    def _toggle_header_audio_mute(self):
        if not self._audio_active or not self.worker:
            return
        self._call_mic_muted = not self._call_mic_muted
        self.worker.set_call_mic_muted(self._call_mic_muted)
        self._sync_header_audio_btn()

    def _set_call_overlay(self, active: bool, caller_name: str):
        is_listen = isinstance(caller_name, str) and caller_name.startswith("listen:")
        clean_caller = caller_name.split(":", 1)[1] if is_listen else (caller_name or "Admin")

        self._audio_active = bool(active)
        if not active:
            self._call_mic_muted = False
        self._sync_header_audio_btn()

        if not active:
            if self._call_win:
                try:
                    self._call_win.destroy()
                except Exception:
                    pass
                self._call_win = None
            return

        # For one-way listen mode, the lit green 🎙 indicator in the top-right header clearly shows
        # audio is active and lets the employee mute/unmute without popping an extra modal window.
        if is_listen:
            self._call_mic_muted = False
            self._sync_header_audio_btn()
            return

        if self._call_win:
            try:
                self._call_win.destroy()
            except Exception:
                pass

        self._call_mic_muted = False
        win = tk.Toplevel(self.root)
        win.title(f"Live Voice Call — {clean_caller}")
        win.attributes("-topmost", True)
        win.configure(bg="#0f172a")
        win.resizable(False, False)

        w, h = 290, 102
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        win.geometry(f"{w}x{h}+{sw - w - 20}+{sh - h - 60}")

        header = tk.Frame(win, bg="#1e293b", padx=12, pady=8)
        header.pack(fill="x")
        tk.Label(header, text=f"● Live Voice Call — {caller_name or 'Admin'}", fg="#22c55e", bg="#1e293b", font=("Segoe UI", 9, "bold")).pack(side="left")

        controls = tk.Frame(win, bg="#0f172a", padx=12, pady=10)
        controls.pack(fill="x")

        mute_btn = RoundedButton(
            controls,
            text="Mute Mic",
            bg_parent="#0f172a",
            bg="#334155",
            hover_bg="#475569",
            fg="#ffffff",
            radius=8,
            height=34,
            font=("Segoe UI", 9, "bold"),
        )

        def toggle_mute():
            self._call_mic_muted = not self._call_mic_muted
            if self.worker:
                self.worker.webrtc.set_local_mic_muted(self._call_mic_muted)
            mute_btn.set_style(
                text="Unmute Mic" if self._call_mic_muted else "Mute Mic",
                bg="#dc2626" if self._call_mic_muted else "#334155",
                hover_bg="#b91c1c" if self._call_mic_muted else "#475569",
            )

        mute_btn._command = toggle_mute
        mute_btn.pack(fill="x")
        self._call_win = win

    def _show_flash_notification(self, item: dict):
        """Outside-of-tracker top-most Flash Notification popup in the TOP-RIGHT corner of Windows with sound."""
        cfg = self.worker.cfg if self.worker else load_config()
        if cfg.get("ui_mode", "with_ui") == "silent":
            logging.info("[UI] Silent mode active — suppressing flash notification & sound.")
            return

        if self._flash_win:
            try:
                self._flash_win.destroy()
            except Exception:
                pass

        # Play built-in or custom notification sound (respects local mute toggle & Dashboard mute/preset)
        if not getattr(self, "_local_sound_muted", False):
            play_notification_sound(item, cfg)

        accent, badge_bg, badge_fg, badge_label = PRIORITY_COLORS.get(item.get("priority", "info"), PRIORITY_COLORS["info"])

        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=accent)

        w, h = 390, 158
        sw = win.winfo_screenwidth()
        # Top-Right corner of Windows screen
        win.geometry(f"{w}x{h}+{sw - w - 22}+24")

        inner = tk.Frame(win, bg="#0f172a", padx=16, pady=12)
        inner.pack(fill="both", expand=True, padx=3, pady=3)

        top_row = tk.Frame(inner, bg="#0f172a")
        top_row.pack(fill="x")
        RoundedTag(top_row, text=badge_label, bg_parent="#0f172a", bg=badge_bg, fg=badge_fg, border=accent, radius=6, height=22).pack(side="left")
        tk.Label(top_row, text=f"  From {item.get('created_by', 'Admin')}", fg="#94a3b8", bg="#0f172a", font=("Segoe UI", 8)).pack(side="left")
        tk.Button(
            top_row,
            text="✕",
            command=win.destroy,
            bg="#0f172a",
            fg="#94a3b8",
            activebackground="#1e293b",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        ).pack(side="right")

        tk.Label(inner, text=item.get("title", "Company Notification"), fg="#f8fafc", bg="#0f172a", font=("Segoe UI", 11, "bold"), anchor="w").pack(fill="x", pady=(8, 4))
        tk.Label(inner, text=item.get("message", ""), fg="#cbd5e1", bg="#0f172a", font=("Segoe UI", 9), wraplength=350, justify="left", anchor="w").pack(fill="x")

        pulse_state = {"count": 0}

        def pulse():
            if not win.winfo_exists():
                return
            pulse_state["count"] += 1
            win.configure(bg="#ffffff" if pulse_state["count"] % 2 == 1 else accent)
            if pulse_state["count"] < 10:
                win.after(320, pulse)
            else:
                win.configure(bg=accent)

        pulse()
        win.after(14000, lambda: win.destroy() if win.winfo_exists() else None)
        self._flash_win = win

    def _render_active_full_window(self, session: dict):
        self._clear_container()
        self._maximize_window()

        user_name = session.get("user_name") or "Employee"
        initials = "".join(p[0].upper() for p in user_name.split()[:2]) or "EM"

        # 1. Top Moving Marquee Notification Ticker (only shown for notifications with show_on_top=True)
        ticker_bar = tk.Frame(self.container, bg="#1e293b", height=36)
        ticker_bar.pack_propagate(False)
        self._ticker_bar = ticker_bar

        tk.Label(ticker_bar, text="  ANNOUNCEMENTS  ", fg="#ffffff", bg="#2563eb", font=("Segoe UI", 9, "bold")).pack(side="left", fill="y")
        self._marquee_canvas = tk.Canvas(ticker_bar, bg="#1e293b", highlightthickness=0, bd=0, height=36)
        self._marquee_canvas.pack(side="left", fill="both", expand=True)
        self._marquee_text_id = self._marquee_canvas.create_text(
            800,
            18,
            text="",
            fill="#e2e8f0",
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        )
        self._start_marquee_loop()

        # 2. Top Header Bar with Distinct Rounded User Pill & Ant-Design Rounded Buttons
        header = tk.Frame(self.container, bg="#0f172a", padx=24, pady=12, highlightbackground="#1e293b", highlightthickness=1)
        header.pack(fill="x")
        self._header_bar = header

        left_h = tk.Frame(header, bg="#0f172a")
        left_h.pack(side="left")
        tk.Label(left_h, text="BIDWINNERS WORKSPACE", fg="#38bdf8", bg="#0f172a", font=("Segoe UI", 13, "bold")).pack(side="left")

        user_pill_card = RoundedCard(
            left_h,
            bg_parent="#0f172a",
            fill="#172554",
            border="#3b82f6",
            radius=10,
            padx=12,
            pady=6,
            min_height=36,
            center_v=True,
            auto_width=True,
        )
        user_pill_card.pack(side="left", padx=(18, 0))
        RoundedTag(user_pill_card.body, text=initials, bg_parent="#172554", bg="#2563eb", fg="#ffffff", radius=6, height=22, padx=6).pack(side="left", padx=(0, 8), anchor="center")
        tk.Label(user_pill_card.body, text=user_name, fg="#ffffff", bg="#172554", font=("Segoe UI", 10, "bold"), bd=0, pady=0).pack(side="left", anchor="center")
        pill_pc_lbl = tk.Label(
            user_pill_card.body,
            text=f"  ·  {self.machine_id}",
            fg="#93c5fd",
            bg="#172554",
            font=("Consolas", 9),
            bd=0,
            pady=0,
            cursor="hand2",
        )
        pill_pc_lbl.pack(side="left", anchor="center")
        pill_pc_lbl.bind("<Button-1>", lambda _e: self._copy_machine_id(pill_pc_lbl, f"  ·  {self.machine_id}", "#93c5fd"))

        right_h = tk.Frame(header, bg="#0f172a")
        right_h.pack(side="right")

        self._timer_tag = RoundedTag(
            right_h,
            text="● ACTIVE  00:00:00",
            bg_parent="#0f172a",
            bg="#052e16",
            fg="#22c55e",
            border="#166534",
            radius=8,
            height=36,
            font=("Consolas", 10, "bold"),
            padx=14,
        )
        self._timer_tag.pack(side="left", padx=(0, 12))
        self._tick_session_timer()

        break_btn = RoundedButton(
            right_h,
            text="Take Break",
            bg_parent="#0f172a",
            bg="#f59e0b",
            hover_bg="#d97706",
            fg="#0f172a",
            radius=8,
            height=36,
            width=124,
            font=("Segoe UI", 10, "bold"),
        )

        def toggle_break():
            if not self.worker:
                return
            self.worker.set_break(not self.worker.on_break)
            on_brk = bool(self.worker.on_break)
            break_btn.set_style(
                text="Resume Work" if on_brk else "Take Break",
                bg="#16a34a" if on_brk else "#f59e0b",
                hover_bg="#15803d" if on_brk else "#d97706",
                fg="#ffffff" if on_brk else "#0f172a",
            )
            self._sync_break_banner()

        break_btn._command = toggle_break
        break_btn.pack(side="left", padx=(0, 8))

        self._header_audio_btn = RoundedButton(
            right_h,
            text="🎙",
            command=self._toggle_header_audio_mute,
            bg_parent="#0f172a",
            bg="#1e293b",
            hover_bg="#1e293b",
            fg="#475569",
            border="#334155",
            radius=8,
            height=36,
            width=40,
            font=("Segoe UI", 11, "bold"),
            padx=6,
        )
        self._header_audio_btn.config(cursor="arrow")
        self._header_audio_btn.pack(side="left", padx=(0, 8))

        self._refresh_btn = RoundedButton(
            right_h,
            text="↻ Refresh",
            command=self._handle_manual_refresh,
            bg_parent="#0f172a",
            bg="#1e293b",
            hover_bg="#334155",
            fg="#38bdf8",
            radius=8,
            height=36,
            width=102,
            font=("Segoe UI", 9, "bold"),
        )
        self._refresh_btn.pack(side="left", padx=(0, 8))

        self._update_btn = RoundedButton(
            right_h,
            text="↑ Update",
            command=self._handle_manual_update_check,
            bg_parent="#0f172a",
            bg="#1e293b",
            hover_bg="#334155",
            fg="#a78bfa",
            radius=8,
            height=36,
            width=96,
            font=("Segoe UI", 9, "bold"),
        )
        self._update_btn.pack(side="left", padx=(0, 8))

        RoundedButton(
            right_h,
            text="📋",
            command=self._open_logs_viewer,
            bg_parent="#0f172a",
            bg="#1e293b",
            hover_bg="#334155",
            fg="#38bdf8",
            radius=8,
            height=36,
            width=38,
            font=("Segoe UI", 10, "bold"),
            padx=6,
        ).pack(side="left", padx=(0, 8))

        RoundedButton(
            right_h,
            text="⚙",
            command=self._open_admin_connection_settings,
            bg_parent="#0f172a",
            bg="#1e293b",
            hover_bg="#334155",
            fg="#94a3b8",
            radius=8,
            height=36,
            width=38,
            font=("Segoe UI", 11, "bold"),
            padx=6,
        ).pack(side="left", padx=(0, 8))

        RoundedButton(
            right_h,
            text="Logout",
            command=self._handle_manual_logout,
            bg_parent="#0f172a",
            bg="#dc2626",
            hover_bg="#b91c1c",
            fg="#ffffff",
            radius=8,
            height=36,
            width=96,
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left")

        # 2b. On-Break Visual Banner (hidden by default; shown automatically while on break)
        self._break_banner = tk.Frame(
            self.container,
            bg="#451a03",
            padx=24,
            pady=8,
            highlightbackground="#b45309",
            highlightthickness=1,
        )
        self._break_banner_lbl = tk.Label(
            self._break_banner,
            text="⏸  ON BREAK  ·  Screenshots & Activity Tracking Paused  (Break Time: 00:00:00)",
            fg="#fde68a",
            bg="#451a03",
            font=("Segoe UI", 10, "bold"),
        )
        self._break_banner_lbl.pack(side="left")
        RoundedButton(
            self._break_banner,
            text="▶ Resume Work",
            command=toggle_break,
            bg_parent="#451a03",
            bg="#16a34a",
            hover_bg="#15803d",
            fg="#ffffff",
            radius=6,
            height=28,
            width=120,
            font=("Segoe UI", 9, "bold"),
            padx=10,
        ).pack(side="right")

        # 2b2. Antigravity-style "New Update Available" Banner (shown on notify mode or startup check)
        self._avail_banner = tk.Frame(
            self.container,
            bg="#064e3b",
            padx=24,
            pady=8,
            highlightbackground="#10b981",
            highlightthickness=1,
        )
        self._avail_banner_lbl = tk.Label(
            self._avail_banner,
            text="✨  New Tracker Update Available",
            fg="#d1fae5",
            bg="#064e3b",
            font=("Segoe UI", 9, "bold"),
        )
        self._avail_banner_lbl.pack(side="left")
        RoundedButton(
            self._avail_banner,
            text="✕",
            command=lambda: self._avail_banner.pack_forget() if self._avail_banner and self._avail_banner.winfo_ismapped() else None,
            bg_parent="#064e3b",
            bg="#065f46",
            hover_bg="#047857",
            fg="#a7f3d0",
            radius=6,
            height=26,
            width=28,
            font=("Segoe UI", 8, "bold"),
            padx=4,
        ).pack(side="right", padx=(8, 0))
        RoundedButton(
            self._avail_banner,
            text="⬇ Install Update",
            command=lambda: self._run_safe_update(self._available_update, auto=False) if self._available_update else None,
            bg_parent="#064e3b",
            bg="#10b981",
            hover_bg="#059669",
            fg="#022c22",
            radius=6,
            height=26,
            width=126,
            font=("Segoe UI", 9, "bold"),
            padx=10,
        ).pack(side="right")

        # 2c. Live Update Progress Banner (hidden until an update is downloading/installing)
        self._update_banner = tk.Frame(
            self.container,
            bg="#2e1065",
            padx=24,
            pady=8,
            highlightbackground="#7c3aed",
            highlightthickness=1,
        )
        self._update_banner_lbl = tk.Label(
            self._update_banner,
            text="↑ Downloading update...",
            fg="#e9d5ff",
            bg="#2e1065",
            font=("Segoe UI", 9, "bold"),
        )
        self._update_banner_lbl.pack(side="left")
        self._update_bar_canvas = tk.Canvas(
            self._update_banner,
            bg="#4c1d95",
            width=220,
            height=10,
            highlightthickness=0,
            bd=0,
        )
        self._update_bar_canvas.pack(side="right", padx=(12, 0))

        # 3. Main Horizontally Resizable Workspace (opaqueresize=False prevents UI freeze & stuck cursor!)
        paned = tk.PanedWindow(
            self.container,
            orient="horizontal",
            bg="#0b1120",
            sashwidth=7,
            sashrelief="flat",
            sashcursor="sb_h_double_arrow",
            opaqueresize=False,
            bd=0,
        )
        paned.pack(fill="both", expand=True, padx=18, pady=(14, 10))
        self._paned_main = paned

        def _reset_cursor(_e=None):
            try:
                self.root.config(cursor="")
                paned.config(cursor="")
            except Exception:
                pass

        paned.bind("<ButtonRelease-1>", _reset_cursor)
        paned.bind("<Leave>", _reset_cursor)
        self.root.bind("<ButtonRelease-1>", _reset_cursor, add="+")

        # Left Pane: Workstation Overview (Rounded Ant-Design-Style Cards)
        left_wrap = tk.Frame(paned, bg="#0b1120", padx=4)
        left_shell = tk.Canvas(left_wrap, bg="#0b1120", highlightthickness=0, bd=0)
        left_shell.pack(fill="both", expand=True)
        left_card = tk.Frame(left_shell, bg="#0f172a", padx=22, pady=20)
        left_win = left_shell.create_window(0, 0, window=left_card, anchor="nw")

        def draw_left(_e=None):
            cw, ch = max(200, left_shell.winfo_width()), max(200, left_shell.winfo_height())
            left_shell.delete("bg")
            r = _draw_rounded_rect(left_shell, 1, 1, cw - 2, ch - 2, r=12, fill="#0f172a", outline="#1e293b", width=1)
            if r:
                left_shell.itemconfig(r, tags=("bg",))
                left_shell.tag_lower("bg")
            left_shell.coords(left_win, 4, 4)
            left_shell.itemconfig(left_win, width=cw - 8, height=ch - 8)

        left_shell.bind("<Configure>", draw_left)

        ov_title_row = tk.Frame(left_card, bg="#0f172a")
        ov_title_row.pack(fill="x", pady=(0, 14))
        tk.Label(ov_title_row, text="Workstation Overview", fg="#f8fafc", bg="#0f172a", font=("Segoe UI", 13, "bold"), anchor="w").pack(side="left")
        RoundedTag(ov_title_row, text=f"✓ v{APP_VERSION}", bg_parent="#0f172a", bg="#052e16", fg="#4ade80", border="#166534", radius=6, height=22, padx=8).pack(side="left", padx=(10, 0))

        # Only show Machine ID tile (one-click copy) + sleek animated placeholder cards for upcoming modules
        id_tile = RoundedCard(left_card, bg_parent="#0f172a", fill="#1e293b", border="#334155", radius=10, padx=16, pady=14)
        id_tile.pack(fill="x", pady=(0, 16))
        tk.Label(id_tile.body, text="Machine ID  (Click to Copy)", fg="#94a3b8", bg="#1e293b", font=("Segoe UI", 9), anchor="w").pack(fill="x")
        id_val_lbl = tk.Label(id_tile.body, text=self.machine_id, fg="#38bdf8", bg="#1e293b", font=("Consolas", 13, "bold"), anchor="w", cursor="hand2")
        id_val_lbl.pack(fill="x", pady=(4, 0))
        id_val_lbl.bind("<Button-1>", lambda _e, lbl=id_val_lbl, orig=self.machine_id: self._copy_machine_id(lbl, orig, "#38bdf8"))

        tk.Label(left_card, text="Workspace Modules", fg="#cbd5e1", bg="#0f172a", font=("Segoe UI", 11, "bold"), anchor="w").pack(fill="x", pady=(2, 10))

        self._placeholder_canvases = []
        modules_grid = tk.Frame(left_card, bg="#0f172a")
        modules_grid.pack(fill="x", pady=(0, 12))

        for idx, (m_title, m_badge) in enumerate(
            [
                ("Team Tools & Shortcuts", "LOCKED"),
                ("Attendance & Shifts", "COMING SOON"),
                ("Productivity Insights", "LOCKED"),
                ("Quick Resource Hub", "COMING SOON"),
            ]
        ):
            m_card = RoundedCard(modules_grid, bg_parent="#0f172a", fill="#111c33", border="#1e293b", radius=10, padx=14, pady=14)
            m_card.grid(row=idx // 2, column=idx % 2, sticky="nsew", padx=6, pady=6)
            modules_grid.grid_columnconfigure(idx % 2, weight=1)

            hdr = tk.Frame(m_card.body, bg="#111c33")
            hdr.pack(fill="x", pady=(0, 10))
            tk.Label(hdr, text=m_title, fg="#64748b", bg="#111c33", font=("Segoe UI", 9, "bold"), anchor="w").pack(side="left")
            RoundedTag(hdr, text=f"🔒 {m_badge}", bg_parent="#111c33", bg="#1e293b", fg="#64748b", border="#334155", radius=5, height=20, font=("Segoe UI", 7, "bold"), padx=6).pack(side="right")

            shimmer = tk.Canvas(m_card.body, bg="#111c33", height=32, highlightthickness=0, bd=0)
            shimmer.pack(fill="x")
            self._placeholder_canvases.append(shimmer)

        self._placeholder_step = 0
        self._animate_placeholders()

        tk.Label(
            left_card,
            text="Tip: Drag the divider on the right to resize Notification Center. Press Ctrl+Shift+S for Admin Settings.",
            fg="#64748b",
            bg="#0f172a",
            font=("Segoe UI", 9),
            wraplength=520,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=6, pady=(6, 0))

        # Right Pane: Modern Resizable Notification Center with SimpleBar Auto-Hide Scrollbar
        right_wrap = tk.Frame(paned, bg="#0b1120", padx=4)
        right_shell = tk.Canvas(right_wrap, bg="#0b1120", highlightthickness=0, bd=0)
        right_shell.pack(fill="both", expand=True)
        right_card = tk.Frame(right_shell, bg="#0f172a", padx=16, pady=16)
        right_win = right_shell.create_window(0, 0, window=right_card, anchor="nw")

        def draw_right(_e=None):
            cw, ch = max(200, right_shell.winfo_width()), max(200, right_shell.winfo_height())
            right_shell.delete("bg")
            r = _draw_rounded_rect(right_shell, 1, 1, cw - 2, ch - 2, r=12, fill="#0f172a", outline="#1e293b", width=1)
            if r:
                right_shell.itemconfig(r, tags=("bg",))
                right_shell.tag_lower("bg")
            right_shell.coords(right_win, 4, 4)
            right_shell.itemconfig(right_win, width=cw - 8, height=ch - 8)

        right_shell.bind("<Configure>", draw_right)

        nc_header = tk.Frame(right_card, bg="#0f172a")
        nc_header.pack(fill="x", pady=(0, 12))
        tk.Label(nc_header, text="Notification Center", fg="#f8fafc", bg="#0f172a", font=("Segoe UI", 13, "bold")).pack(side="left")

        nc_right = tk.Frame(nc_header, bg="#0f172a")
        nc_right.pack(side="right")

        self._clear_all_btn = RoundedButton(
            nc_right,
            text="Clear All",
            command=self._handle_clear_all_notifications,
            bg_parent="#0f172a",
            bg="#334155",
            hover_bg="#dc2626",
            fg="#f8fafc",
            radius=6,
            height=24,
            width=74,
            font=("Segoe UI", 8, "bold"),
            padx=8,
        )
        self._notif_count_tag = RoundedTag(nc_right, text="0 Active", bg_parent="#0f172a", bg="#0c4a6e", fg="#38bdf8", border="#0284c7", radius=6, height=24)
        self._notif_count_tag.pack(side="right")

        self._mute_sound_btn = RoundedButton(
            nc_right,
            text="🔊",
            command=self._toggle_local_sound_mute,
            bg_parent="#0f172a",
            bg="#1e293b",
            hover_bg="#334155",
            fg="#38bdf8",
            radius=6,
            height=24,
            width=30,
            font=("Segoe UI", 9, "bold"),
            padx=4,
        )
        self._mute_sound_btn.pack(side="right", padx=(0, 6))

        # Priority filter chips for Notification Center
        filter_bar = tk.Frame(right_card, bg="#0f172a")
        filter_bar.pack(fill="x", pady=(0, 10))
        self._notif_filter_btns = {}
        for key, lbl in [("all", "All"), ("urgent", "Urgent"), ("warning", "Warning"), ("info", "Info")]:
            is_sel = key == self._notif_filter
            btn = RoundedButton(
                filter_bar,
                text=lbl,
                command=lambda _k=key: self._set_notif_filter(_k),
                bg_parent="#0f172a",
                bg="#2563eb" if is_sel else "#1e293b",
                hover_bg="#1d4ed8" if is_sel else "#334155",
                fg="#ffffff" if is_sel else "#94a3b8",
                radius=6,
                height=24,
                width=64 if key != "all" else 48,
                font=("Segoe UI", 8, "bold"),
                padx=6,
            )
            btn.pack(side="left", padx=(0, 6))
            self._notif_filter_btns[key] = btn

        def _on_notif_width_change(w):
            new_w = max(220, w)
            if abs(new_w - self._notif_panel_width) < 4:
                return
            self._notif_panel_width = new_w
            if self._resize_debounce_job:
                try:
                    self.root.after_cancel(self._resize_debounce_job)
                except Exception:
                    pass

            def _apply_wrap():
                self._resize_debounce_job = None
                wrap_px = max(150, self._notif_panel_width - 52)
                for lbl in list(self._notif_msg_labels):
                    if lbl.winfo_exists():
                        lbl.config(wraplength=wrap_px)

            self._resize_debounce_job = self.root.after(45, _apply_wrap)

        self._notif_scroll = SimpleScrollArea(right_card, bg="#0f172a", on_width_change=_on_notif_width_change)
        self._notif_scroll.pack(fill="both", expand=True)

        paned.add(left_wrap, minsize=460, stretch="always")
        paned.add(right_wrap, minsize=300, width=440, stretch="never")

        # 4. Sleek Footer Status Bar (Live Connection + Server Domain + App Version)
        footer = tk.Frame(self.container, bg="#0f172a", padx=20, pady=6, highlightbackground="#1e293b", highlightthickness=1)
        footer.pack(fill="x", side="bottom")
        self._footer_status_lbl = tk.Label(
            footer,
            text=f"● Live Connected  ·  {self.cfg.get('api_base_url', '')}",
            fg="#22c55e",
            bg="#0f172a",
            font=("Segoe UI", 8, "bold"),
        )
        self._footer_status_lbl.pack(side="left")
        ver_lbl = tk.Label(
            footer,
            text=f"Bidwinners Enterprise Tracker  ·  v{APP_VERSION}  ⓘ",
            fg="#64748b",
            bg="#0f172a",
            font=("Consolas", 8),
            cursor="hand2",
        )
        ver_lbl.pack(side="right")
        ver_lbl.bind("<Button-1>", lambda _e: self._open_diagnostics_popup())

        self._sync_break_banner()
        self._render_notifications_list()

    def _copy_machine_id(self, lbl, orig_text: str, orig_fg: str):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.machine_id)
            lbl.config(text="  ✓ Copied!" if orig_text.startswith(" ") else "✓ Copied!", fg="#22c55e")
            self.root.after(1500, lambda: lbl.config(text=orig_text, fg=orig_fg) if lbl.winfo_exists() else None)
        except Exception:
            pass

    def _toggle_local_sound_mute(self):
        self._local_sound_muted = not getattr(self, "_local_sound_muted", False)
        if self._mute_sound_btn and self._mute_sound_btn.winfo_exists():
            if self._local_sound_muted:
                self._mute_sound_btn.set_style(text="🔇", bg="#451a03", hover_bg="#78350f", fg="#f59e0b")
            else:
                self._mute_sound_btn.set_style(text="🔊", bg="#1e293b", hover_bg="#334155", fg="#38bdf8")

    def _open_diagnostics_popup(self):
        """Compact read-only Diagnostics & Version Info popup (zero overhead)."""
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Tracker Diagnostics — v{APP_VERSION}")
        dlg.configure(bg="#0f172a")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()
        w, h = 470, 290
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        dlg.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        body = tk.Frame(dlg, bg="#0f172a", padx=20, pady=16)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=f"Bidwinners Enterprise Tracker  v{APP_VERSION}", fg="#38bdf8", bg="#0f172a", font=("Segoe UI", 12, "bold"), anchor="w").pack(fill="x", pady=(0, 10))

        try:
            q_p, q_f = self.worker.queue.counts() if self.worker else (0, 0)
            q_txt = f"{q_p} pending, {q_f} failed"
        except Exception:
            q_txt = "0 pending"
        try:
            ably_ok = bool(self.worker and getattr(self.worker, "ably", None) and getattr(self.worker.ably, "connected", True))
            ably_txt = "Connected (Live)" if ably_ok else "Reconnecting"
        except Exception:
            ably_txt = "Connected"

        rows = [
            ("Machine ID:", self.machine_id),
            ("Server URL:", self.cfg.get("api_base_url", "")),
            ("Ably Realtime:", ably_txt),
            ("Upload Queue:", q_txt),
            ("Install Path:", str(Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent)),
        ]
        for k, v in rows:
            r = tk.Frame(body, bg="#0f172a")
            r.pack(fill="x", pady=2)
            tk.Label(r, text=k, fg="#94a3b8", bg="#0f172a", font=("Segoe UI", 9, "bold"), width=14, anchor="w").pack(side="left")
            tk.Label(r, text=v, fg="#e2e8f0", bg="#0f172a", font=("Consolas", 9), anchor="w").pack(side="left", fill="x", expand=True)

        btn_row = tk.Frame(body, bg="#0f172a")
        btn_row.pack(fill="x", pady=(14, 0))

        def copy_log():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(str(LOG_FILE))
                messagebox.showinfo("Copied", f"Log path copied:\n{LOG_FILE}", parent=dlg)
            except Exception:
                pass

        RoundedButton(btn_row, text="Close", command=dlg.destroy, bg_parent="#0f172a", bg="#334155", hover_bg="#475569", fg="#f8fafc", radius=6, height=32, width=84, font=("Segoe UI", 9, "bold")).pack(side="right")
        RoundedButton(btn_row, text="Copy Log Path", command=copy_log, bg_parent="#0f172a", bg="#2563eb", hover_bg="#1d4ed8", fg="#ffffff", radius=6, height=32, width=124, font=("Segoe UI", 9, "bold")).pack(side="right", padx=(0, 8))

    def _open_logs_viewer(self):
        """Live in-app Tracker Logs viewer (accessible whether logged in or logged out; auto-cleaned every 7 days)."""
        dlg = tk.Toplevel(self.root)
        dlg.title(f"Tracker Logs — v{APP_VERSION}")
        dlg.configure(bg="#0f172a")
        dlg.transient(self.root)
        w, h = 760, 480
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        dlg.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        dlg.minsize(560, 340)

        top = tk.Frame(dlg, bg="#0f172a", padx=16, pady=12)
        top.pack(fill="x")
        tk.Label(top, text="Live Tracker Logs", fg="#38bdf8", bg="#0f172a", font=("Segoe UI", 12, "bold")).pack(side="left")
        RoundedTag(top, text="Auto-cleans every 7 days", bg_parent="#0f172a", bg="#1e293b", fg="#94a3b8", border="#334155", radius=6, height=22, padx=8).pack(side="left", padx=(10, 0))

        body = tk.Frame(dlg, bg="#020617", padx=2, pady=2, highlightbackground="#1e293b", highlightthickness=1)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        txt = tk.Text(
            body,
            bg="#020617",
            fg="#e2e8f0",
            font=("Consolas", 9),
            relief="flat",
            bd=0,
            wrap="word",
            insertbackground="#38bdf8",
            padx=10,
            pady=8,
        )
        sb = tk.Scrollbar(body, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)

        def load_logs():
            try:
                if LOG_FILE.exists():
                    lines = LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
                    tail = "\n".join(lines[-400:]) if lines else "No log entries yet."
                else:
                    tail = "Log file not created yet."
            except Exception as e:
                tail = f"Could not read log file: {e}"
            txt.configure(state="normal")
            txt.delete("1.0", "end")
            txt.insert("1.0", tail)
            txt.see("end")
            txt.configure(state="disabled")

        def copy_logs():
            try:
                content = txt.get("1.0", "end").strip()
                self.root.clipboard_clear()
                self.root.clipboard_append(content)
                messagebox.showinfo("Copied", "Latest logs copied to clipboard.", parent=dlg)
            except Exception:
                pass

        def clear_logs():
            try:
                LOG_FILE.write_text("", encoding="utf-8")
                logging.info("[UI] Logs cleared manually by user.")
                load_logs()
            except Exception as e:
                messagebox.showerror("Error", f"Could not clear logs: {e}", parent=dlg)

        load_logs()

        bar = tk.Frame(dlg, bg="#0f172a", padx=16, pady=10)
        bar.pack(fill="x")
        RoundedButton(bar, text="↻ Refresh", command=load_logs, bg_parent="#0f172a", bg="#1e293b", hover_bg="#334155", fg="#38bdf8", radius=6, height=32, width=96, font=("Segoe UI", 9, "bold")).pack(side="left")
        RoundedButton(bar, text="Copy Logs", command=copy_logs, bg_parent="#0f172a", bg="#2563eb", hover_bg="#1d4ed8", fg="#ffffff", radius=6, height=32, width=98, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(8, 0))
        RoundedButton(bar, text="Clear Logs", command=clear_logs, bg_parent="#0f172a", bg="#7f1d1d", hover_bg="#991b1b", fg="#fecaca", radius=6, height=32, width=98, font=("Segoe UI", 9, "bold")).pack(side="left", padx=(8, 0))
        RoundedButton(bar, text="Close", command=dlg.destroy, bg_parent="#0f172a", bg="#334155", hover_bg="#475569", fg="#f8fafc", radius=6, height=32, width=84, font=("Segoe UI", 9, "bold")).pack(side="right")

    def _animate_placeholders(self):
        """Lightweight shimmer pulse animation for locked/upcoming Workstation Overview module cards."""
        if not self._placeholder_canvases:
            return
        palette = ("#1e293b", "#26354d", "#334155", "#26354d")
        base_col = palette[self._placeholder_step % len(palette)]
        alt_col = palette[(self._placeholder_step + 2) % len(palette)]
        self._placeholder_step = (self._placeholder_step + 1) % 1000
        alive = False
        for c in self._placeholder_canvases:
            if not c.winfo_exists():
                continue
            alive = True
            cw = max(120, c.winfo_width())
            c.delete("all")
            _draw_rounded_rect(c, 0, 2, int(cw * 0.82), 12, r=4, fill=base_col, outline=base_col, width=0)
            _draw_rounded_rect(c, 0, 18, int(cw * 0.56), 28, r=4, fill=alt_col, outline=alt_col, width=0)
        if alive:
            self._placeholder_job = self.root.after(450, self._animate_placeholders)

    def _sync_break_banner(self):
        if not self._break_banner or not self._break_banner.winfo_exists():
            return
        on_brk = bool(self.worker and self.worker.on_break)
        if on_brk:
            if not self._break_banner.winfo_ismapped():
                if self._paned_main and self._paned_main.winfo_exists():
                    self._break_banner.pack(fill="x", before=self._paned_main)
                else:
                    self._break_banner.pack(fill="x")
        else:
            if self._break_banner.winfo_ismapped():
                self._break_banner.pack_forget()

    def _set_notif_filter(self, key: str):
        self._notif_filter = key
        for k, btn in self._notif_filter_btns.items():
            if btn and btn.winfo_exists():
                sel = k == key
                btn.set_style(
                    bg="#2563eb" if sel else "#1e293b",
                    hover_bg="#1d4ed8" if sel else "#334155",
                    fg="#ffffff" if sel else "#94a3b8",
                )
        self._render_notifications_list()

    def _tick_session_timer(self):
        if not self._timer_tag or not self._timer_tag.winfo_exists():
            return
        elapsed = int(time.time() - self._session_start_ts)
        hrs, rem = divmod(elapsed, 3600)
        mins, secs = divmod(rem, 60)
        on_brk = bool(self.worker and self.worker.on_break)
        if on_brk:
            self._break_total_secs += 1
            self._timer_tag.set_tag(text=f"● ON BREAK  {hrs:02d}:{mins:02d}:{secs:02d}", bg="#451a03", fg="#f59e0b", border="#b45309")
        else:
            self._timer_tag.set_tag(text=f"● ACTIVE  {hrs:02d}:{mins:02d}:{secs:02d}", bg="#052e16", fg="#22c55e", border="#166534")

        bh, brem = divmod(self._break_total_secs, 3600)
        bm, bs = divmod(brem, 60)
        brk_str = f"{bh:02d}:{bm:02d}:{bs:02d}"

        if self._break_banner_lbl and self._break_banner_lbl.winfo_exists():
            self._break_banner_lbl.config(text=f"⏸  ON BREAK  ·  Screenshots & Activity Tracking Paused  (Break Time: {brk_str})")
        if self._break_time_tile_lbl and self._break_time_tile_lbl.winfo_exists():
            self._break_time_tile_lbl.config(text=brk_str)
        if self._status_tile_lbl and self._status_tile_lbl.winfo_exists():
            if on_brk:
                self._status_tile_lbl.config(text="On Break (Paused)", fg="#f59e0b")
            else:
                self._status_tile_lbl.config(text="Active & Synced", fg="#22c55e")

        # Lightweight live queue, last capture & Ably footer status refresh (every 3 seconds)
        if elapsed % 3 == 0:
            if self._last_cap_tile_lbl and self._last_cap_tile_lbl.winfo_exists() and self.worker:
                try:
                    last_ts = float(getattr(self.worker, "last_screenshot_time", 0.0) or 0.0)
                    if last_ts > 0:
                        ago = max(0, int(time.time() - last_ts))
                        ago_str = f"{ago}s ago" if ago < 60 else f"{ago // 60}m ago"
                        t_str = time.strftime("%H:%M:%S", time.localtime(last_ts))
                        self._last_cap_tile_lbl.config(text=f"{t_str} ({ago_str})", fg="#38bdf8")
                    else:
                        self._last_cap_tile_lbl.config(text="Waiting...", fg="#94a3b8")
                except Exception:
                    pass
            if self._queue_tile_lbl and self._queue_tile_lbl.winfo_exists() and self.worker:
                try:
                    q_pending, q_failed = self.worker.queue.counts()
                    total_q = int(q_pending) + int(q_failed)
                    if total_q > 0:
                        self._queue_tile_lbl.config(text=f"{total_q} Pending", fg="#f59e0b")
                    else:
                        self._queue_tile_lbl.config(text="All Synced", fg="#22c55e")
                except Exception:
                    pass
            if self._footer_status_lbl and self._footer_status_lbl.winfo_exists():
                try:
                    srv_ok = bool(getattr(self.worker, "server_reachable", True)) if self.worker else True
                    connected = bool(self.worker and getattr(self.worker, "ably", None) and getattr(self.worker.ably, "connected", True))
                except Exception:
                    srv_ok = True
                    connected = True
                base_url = self.cfg.get("api_base_url", "")
                if not srv_ok:
                    self._footer_status_lbl.config(text=f"● Server Unreachable — Retrying...  ·  {base_url}", fg="#f59e0b")
                elif connected:
                    self._footer_status_lbl.config(text=f"● Live Connected  ·  {base_url}", fg="#22c55e")
                else:
                    self._footer_status_lbl.config(text=f"● Reconnecting...  ·  {base_url}", fg="#f59e0b")

        self._timer_job = self.root.after(1000, self._tick_session_timer)

    def _start_marquee_loop(self):
        if not self._marquee_canvas or not self._marquee_canvas.winfo_exists():
            return
        self._marquee_canvas.move(self._marquee_text_id, -2, 0)
        bbox = self._marquee_canvas.bbox(self._marquee_text_id)
        cw = self._marquee_canvas.winfo_width() or 1000
        if bbox and bbox[2] < 0:
            self._marquee_canvas.coords(self._marquee_text_id, cw + 30, 18)
        self._marquee_job = self.root.after(30, self._start_marquee_loop)

    def _open_admin_connection_settings(self):
        """Admin-password-protected dialog to safely update API Domain URL or License Key on-site."""
        cfg = load_config()
        pwd = simpledialog.askstring(
            "Admin Verification",
            "Enter Admin Logout Password to edit secure connection settings:",
            show="*",
            parent=self.root,
        )
        if pwd is None:
            return
        if pwd != cfg.get("admin_logout_password"):
            messagebox.showerror("Access Denied", "Incorrect Admin Password.", parent=self.root)
            return

        dlg = tk.Toplevel(self.root)
        dlg.title("Secure Connection Settings (DPAPI Encrypted)")
        dlg.configure(bg="#0f172a")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        w, h = 470, 385
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        dlg.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        body = tk.Frame(dlg, bg="#0f172a", padx=22, pady=18)
        body.pack(fill="both", expand=True)

        tk.Label(body, text="Secure Tracker Connection", fg="#38bdf8", bg="#0f172a", font=("Segoe UI", 13, "bold"), anchor="w").pack(fill="x")
        tk.Label(
            body,
            text="Encrypted with Windows DPAPI. Domain & optional Proxy are verified via /api/ping before saving.",
            fg="#94a3b8",
            bg="#0f172a",
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill="x", pady=(2, 14))

        tk.Label(body, text="API Domain URL", fg="#cbd5e1", bg="#0f172a", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", pady=(0, 4))
        domain_var = tk.StringVar(value=cfg.get("api_base_url", "https://enterprise.bidwinners.net"))
        RoundedInput(body, domain_var, bg_parent="#0f172a", radius=8, height=38).pack(fill="x", pady=(0, 10))

        tk.Label(body, text="Proxy URL (Optional — e.g. http://127.0.0.1:7890)", fg="#cbd5e1", bg="#0f172a", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", pady=(0, 4))
        proxy_var = tk.StringVar(value=cfg.get("proxy_url", ""))
        RoundedInput(body, proxy_var, bg_parent="#0f172a", radius=8, height=38).pack(fill="x", pady=(0, 10))

        tk.Label(body, text="Company License Key (Optional)", fg="#cbd5e1", bg="#0f172a", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", pady=(0, 4))
        lic_var = tk.StringVar(value=cfg.get("license_key", ""))
        RoundedInput(body, lic_var, bg_parent="#0f172a", radius=8, height=38).pack(fill="x", pady=(0, 10))

        msg_lbl = tk.Label(body, text="", fg="#38bdf8", bg="#0f172a", font=("Segoe UI", 8), anchor="w")
        msg_lbl.pack(fill="x", pady=(0, 8))

        def do_save():
            new_url = domain_var.get().strip().rstrip("/")
            new_proxy = proxy_var.get().strip()
            new_lic = lic_var.get().strip()
            msg_lbl.config(text="Verifying domain via /api/ping...", fg="#38bdf8")
            dlg.update_idletasks()
            ok, result = validate_api_domain(new_url, proxy_url=new_proxy)
            if not ok:
                msg_lbl.config(text=f"Blocked (unsafe URL): {result}", fg="#f87171")
                return
            latest_cfg = load_config()
            latest_cfg["api_base_url"] = result
            latest_cfg["proxy_url"] = new_proxy
            latest_cfg["license_key"] = new_lic
            save_config(latest_cfg)
            apply_proxy_config(new_proxy)
            self.cfg = latest_cfg
            if self.worker:
                self.worker.cfg.update(latest_cfg)
            messagebox.showinfo("Saved Securely", f"Verified & encrypted new connection:\n{result}", parent=dlg)
            dlg.destroy()

        btn_row = tk.Frame(body, bg="#0f172a")
        btn_row.pack(fill="x", pady=(4, 0))
        RoundedButton(btn_row, text="Verify & Save", command=do_save, bg_parent="#0f172a", bg="#2563eb", hover_bg="#1d4ed8", fg="#ffffff", radius=8, height=36, width=140, font=("Segoe UI", 9, "bold")).pack(side="right")
        RoundedButton(btn_row, text="Cancel", command=dlg.destroy, bg_parent="#0f172a", bg="#334155", hover_bg="#475569", fg="#e2e8f0", radius=8, height=36, width=90, font=("Segoe UI", 9, "bold")).pack(side="right", padx=(0, 8))

    def _handle_update_signal(self, release: dict):
        """Handles incoming Ably/poll update_tracker signal: notify (show Install button) vs force (auto-install)."""
        if not isinstance(release, dict):
            return
        ver = str(release.get("version") or "").strip()
        if ver and not is_newer_version(ver, APP_VERSION):
            return
        mode = str(release.get("mode") or "notify").strip().lower()
        if mode == "force" or bool(release.get("is_mandatory")):
            self._run_safe_update(release, auto=True)
        else:
            self._show_update_available(release)

    def _show_update_available(self, release: dict):
        """Transforms the Update button into a glowing 'Install vX.Y.Z' button & shows the Update Available banner."""
        if not isinstance(release, dict) or self._update_in_progress:
            return
        ver = str(release.get("version") or "").strip()
        if not ver or not is_newer_version(ver, APP_VERSION):
            return
        self._available_update = release
        if self._update_btn and self._update_btn.winfo_exists():
            self._update_btn.configure(width=120)
            self._update_btn.set_style(
                text=f"⬇ Install v{ver}",
                bg="#10b981",
                hover_bg="#059669",
                fg="#022c22",
                border="#34d399",
            )
        if self._avail_banner and self._avail_banner.winfo_exists():
            notes = str(release.get("release_notes") or "").strip()
            suffix = f"  —  {notes[:80]}" if notes else ""
            if self._avail_banner_lbl and self._avail_banner_lbl.winfo_exists():
                self._avail_banner_lbl.config(text=f"✨  New Tracker v{ver} is ready to install (current: v{APP_VERSION}){suffix}")
            if not self._avail_banner.winfo_ismapped():
                if self._paned_main and self._paned_main.winfo_exists():
                    self._avail_banner.pack(fill="x", before=self._paned_main)
                else:
                    self._avail_banner.pack(fill="x")

    def _check_update_silently_on_start(self):
        """Checks /api/agent/latest-release in background on startup so offline PCs see the Install Update button."""
        if self._update_in_progress or not self.worker:
            return

        def _bg():
            try:
                cfg = load_config()
                res = check_latest_release(cfg.get("api_base_url", "https://enterprise.bidwinners.net"), cfg.get("license_key", ""))
                if res.get("ok") and res.get("update_available") and res.get("release"):
                    rel = res["release"]
                    self.root.after(0, lambda r=rel: self._show_update_available(r))
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True, name="StartupUpdateCheck").start()

    def _handle_manual_update_check(self):
        if self._update_in_progress:
            return
        # If an update was already detected (glowing Install button), install immediately!
        if self._available_update and is_newer_version(str(self._available_update.get("version") or ""), APP_VERSION):
            self._run_safe_update(self._available_update, auto=False)
            return
        if self._update_btn and self._update_btn.winfo_exists():
            self._update_btn.set_style(text="Checking...", bg="#312e81", hover_bg="#312e81", fg="#c4b5fd")

        def _bg():
            cfg = load_config()
            res = check_latest_release(cfg.get("api_base_url", "https://enterprise.bidwinners.net"), cfg.get("license_key", ""))

            def _done():
                if self._update_btn and self._update_btn.winfo_exists():
                    self._update_btn.set_style(text="↑ Update", bg="#1e293b", hover_bg="#334155", fg="#a78bfa")
                if not res.get("ok"):
                    messagebox.showerror("Update Check Failed", f"Could not check for updates:\n{res.get('error')}", parent=self.root)
                    return
                if not res.get("update_available") or not res.get("release"):
                    messagebox.showinfo("Up to Date", f"You are running the latest version (v{APP_VERSION}).", parent=self.root)
                    return
                rel = res["release"]
                self._show_update_available(rel)
                notes = f"\n\nRelease Notes:\n{rel.get('release_notes')}" if rel.get("release_notes") else ""
                if messagebox.askyesno(
                    f"Update Available (v{rel['version']})",
                    f"A newer version v{rel['version']} is available (current: v{APP_VERSION}).{notes}\n\nInstall safely now?",
                    parent=self.root,
                ):
                    self._run_safe_update(rel, auto=False)

            self.root.after(0, _done)

        threading.Thread(target=_bg, daemon=True, name="ManualUpdateCheck").start()

    def _show_update_progress(self, pct: int, msg: str):
        pct = max(0, min(100, int(pct)))
        if self._avail_banner and self._avail_banner.winfo_exists() and self._avail_banner.winfo_ismapped():
            self._avail_banner.pack_forget()
        if self._update_btn and self._update_btn.winfo_exists():
            label = f"↓ {pct}%" if pct < 95 else ("Verifying..." if pct < 98 else "Installing...")
            self._update_btn.set_style(text=label, bg="#7c3aed", hover_bg="#7c3aed", fg="#ffffff")
        if self._update_banner and self._update_banner.winfo_exists():
            if not self._update_banner.winfo_ismapped():
                if self._paned_main and self._paned_main.winfo_exists():
                    self._update_banner.pack(fill="x", before=self._paned_main)
                else:
                    self._update_banner.pack(fill="x")
            if self._update_banner_lbl and self._update_banner_lbl.winfo_exists():
                self._update_banner_lbl.config(text=f"↑  {msg}")
            if self._update_bar_canvas and self._update_bar_canvas.winfo_exists():
                self._update_bar_canvas.delete("all")
                fill_w = max(4, int((220 * pct) / 100))
                self._update_bar_canvas.create_rectangle(0, 0, fill_w, 10, fill="#a78bfa", outline="")

    def _hide_update_progress(self):
        if self._update_banner and self._update_banner.winfo_exists() and self._update_banner.winfo_ismapped():
            self._update_banner.pack_forget()

    def _run_safe_update(self, release: dict, auto: bool = False):
        if self._update_in_progress or not isinstance(release, dict):
            return
        target_ver = str(release.get("version") or "").strip()
        if target_ver and not is_newer_version(target_ver, APP_VERSION):
            logging.info(f"[SafeUpdater] Already at v{APP_VERSION} (>= v{target_ver}); skipping update.")
            return

        self._update_in_progress = True
        self._show_update_progress(2, f"Starting update to v{target_ver}...")

        def _on_progress(pct: int, msg: str):
            try:
                self.root.after(0, lambda p=pct, m=msg: self._show_update_progress(p, m))
            except Exception:
                pass

        def _bg_install():
            ok, msg = stage_and_launch_safe_update(release, on_progress=_on_progress)

            def _finish():
                self._update_in_progress = False
                if ok:
                    logging.info(f"[SafeUpdater] {msg}")
                    self._show_update_progress(100, f"Installing v{target_ver} — tracker will restart automatically in 2s...")

                    def _do_swap():
                        if self.worker:
                            self.worker.stop(clear_saved_session=False)
                        self.root.destroy()

                    self.root.after(800, _do_swap)
                else:
                    self._hide_update_progress()
                    if self._update_btn and self._update_btn.winfo_exists():
                        self._update_btn.set_style(text="↑ Update", bg="#1e293b", hover_bg="#334155", fg="#a78bfa")
                    logging.error(f"[SafeUpdater] Aborted safely: {msg}")
                    if not auto:
                        messagebox.showerror("Safe Update Aborted", f"Your current v{APP_VERSION} was not modified.\n\nReason: {msg}", parent=self.root)

            self.root.after(0, _finish)

        threading.Thread(target=_bg_install, daemon=True, name="SafeUpdateInstall").start()

    def _handle_manual_refresh(self):
        """Resets cursor/UI state and syncs latest config + notifications off the UI thread."""
        try:
            self.root.config(cursor="")
        except Exception:
            pass
        if self._refresh_btn and self._refresh_btn.winfo_exists():
            self._refresh_btn.set_style(text="Syncing...", bg="#0c4a6e", hover_bg="#0c4a6e", fg="#7dd3fc")

        def _bg_sync():
            try:
                if self.worker:
                    self.worker.refresh_config_from_server()
                    self.worker.sync_notifications_from_server()
            except Exception as e:
                logging.warning(f"[UI] Manual refresh error: {e}")
            finally:
                def _done():
                    try:
                        self.root.config(cursor="")
                    except Exception:
                        pass
                    if self._refresh_btn and self._refresh_btn.winfo_exists():
                        self._refresh_btn.set_style(text="↻ Refresh", bg="#1e293b", hover_bg="#334155", fg="#38bdf8")
                    self._render_notifications_list()
                    self.root.update_idletasks()
                self.root.after(0, _done)

        threading.Thread(target=_bg_sync, daemon=True, name="ManualUIRefresh").start()

    def _handle_clear_all_notifications(self):
        if self.worker and self._notifications:
            self.worker.dismiss_all_notifications()

    def _update_notifications(self, items: list[dict]):
        # Always keep newest notification strictly at the TOP (id DESC)
        self._notifications = sorted(items or [], key=lambda x: int(x.get("id", 0)), reverse=True)
        # Only show notifications explicitly marked `show_on_top` in the top horizontal marquee
        top_items = [n for n in self._notifications if n.get("show_on_top")]
        if self._ticker_bar and self._ticker_bar.winfo_exists() and self._marquee_canvas and self._marquee_text_id:
            if top_items:
                joined = "     ★     ".join(
                    f"[{n.get('priority', 'info').upper()}] {n.get('title', '')}: {n.get('message', '')}"
                    for n in top_items[:8]
                )
                self._marquee_canvas.itemconfig(self._marquee_text_id, text=joined)
                if not self._ticker_bar.winfo_ismapped():
                    if self._header_bar and self._header_bar.winfo_exists():
                        self._ticker_bar.pack(fill="x", side="top", before=self._header_bar)
                    else:
                        self._ticker_bar.pack(fill="x", side="top")
            else:
                if self._ticker_bar.winfo_ismapped():
                    self._ticker_bar.pack_forget()
        self._render_notifications_list()

    def _render_notifications_list(self):
        if not self._notif_scroll or not self._notif_scroll.winfo_exists():
            return
        parent = self._notif_scroll.inner
        for w in parent.winfo_children():
            w.destroy()
        self._notif_msg_labels = []

        if self._notif_count_tag and self._notif_count_tag.winfo_exists():
            self._notif_count_tag.set_tag(text=f"{len(self._notifications)} Active")
        if self._clear_all_btn and self._clear_all_btn.winfo_exists():
            if self._notifications:
                if not self._clear_all_btn.winfo_ismapped():
                    self._clear_all_btn.pack(side="right", padx=(0, 8))
            else:
                if self._clear_all_btn.winfo_ismapped():
                    self._clear_all_btn.pack_forget()

        filtered_notifs = (
            self._notifications
            if self._notif_filter == "all"
            else [n for n in self._notifications if str(n.get("priority", "info")).lower() == self._notif_filter]
        )

        if not filtered_notifs:
            empty_msg = (
                "All caught up — no active notifications on this PC."
                if not self._notifications
                else f"No {self._notif_filter} notifications right now."
            )
            tk.Label(
                parent,
                text=empty_msg,
                fg="#64748b",
                bg="#0f172a",
                font=("Segoe UI", 10),
                anchor="nw",
                pady=12,
            ).pack(fill="x", anchor="nw")
            self._notif_scroll.scroll_to_top()
            return

        wrap_px = max(150, self._notif_panel_width - 52)

        for n in filtered_notifs:
            nid = n.get("id")
            accent, badge_bg, badge_fg, badge_label = PRIORITY_COLORS.get(n.get("priority", "info"), PRIORITY_COLORS["info"])

            card = RoundedCard(parent, bg_parent="#0f172a", fill="#1e293b", border=accent, radius=10, padx=14, pady=12)
            card.pack(fill="x", anchor="nw", pady=(0, 10))

            top = tk.Frame(card.body, bg="#1e293b")
            top.pack(fill="x")
            RoundedTag(top, text=badge_label, bg_parent="#1e293b", bg=badge_bg, fg=badge_fg, border=accent, radius=6, height=22).pack(side="left")
            tk.Label(top, text=f"  {n.get('created_by', 'Admin')}", fg="#94a3b8", bg="#1e293b", font=("Segoe UI", 8)).pack(side="left")

            RoundedButton(
                top,
                text="✕",
                command=lambda _id=nid: self.worker.dismiss_notification(_id) if self.worker and _id is not None else None,
                bg_parent="#1e293b",
                bg="#334155",
                hover_bg="#dc2626",
                fg="#e2e8f0",
                radius=6,
                height=24,
                width=26,
                font=("Segoe UI", 8, "bold"),
                padx=4,
            ).pack(side="right")

            title_lbl = tk.Label(
                card.body,
                text=n.get("title", ""),
                fg="#f8fafc",
                bg="#1e293b",
                font=("Segoe UI", 10, "bold"),
                wraplength=wrap_px,
                justify="left",
                anchor="w",
            )
            title_lbl.pack(fill="x", pady=(8, 3))
            self._notif_msg_labels.append(title_lbl)

            msg_lbl = tk.Label(
                card.body,
                text=n.get("message", ""),
                fg="#cbd5e1",
                bg="#1e293b",
                font=("Segoe UI", 9),
                wraplength=wrap_px,
                justify="left",
                anchor="w",
            )
            msg_lbl.pack(fill="x")
            self._notif_msg_labels.append(msg_lbl)

            footer_parts = []
            if n.get("created_at"):
                footer_parts.append(f"Sent {str(n['created_at'])[:10]}")
            if n.get("expires_at"):
                footer_parts.append(f"Auto-delete {str(n['expires_at'])[:10]}")
            if footer_parts:
                tk.Label(
                    card.body,
                    text="  ·  ".join(footer_parts),
                    fg="#64748b",
                    bg="#1e293b",
                    font=("Segoe UI", 8),
                    anchor="w",
                ).pack(fill="x", pady=(7, 0))

        self._notif_scroll.scroll_to_top()

    def _handle_manual_logout(self):
        cfg = load_config()
        if cfg.get("logout_protected", True):
            pwd = simpledialog.askstring("Admin Password Required", "Enter Admin Logout Password:", show="*", parent=self.root)
            if pwd != cfg.get("admin_logout_password"):
                messagebox.showerror("Denied", "Incorrect Admin Logout Password.", parent=self.root)
                return
        if self.worker:
            self.worker.stop(clear_saved_session=True)
            self.worker = None
        clear_session()
        self._render_login()

    def _handle_remote_logout(self):
        self.worker = None
        clear_session()
        self.root.deiconify()
        self._render_login()

    def _on_close_click(self):
        # Always minimize to taskbar instead of closing while an active tracker session is running
        if self.worker:
            self.root.iconify()
            return
        self._login_poll_stop.set()
        self.root.destroy()

    def run(self):
        self.root.mainloop()
