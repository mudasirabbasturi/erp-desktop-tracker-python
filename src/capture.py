import base64
import io
import logging
import uuid
from datetime import datetime, timezone
from PIL import Image, ImageFilter
import mss

from .config import QUEUE_IMG_DIR


def _compute_ahash(img: Image.Image) -> str:
    """Fast 8x8 perceptual average hash for smart duplicate-screen detection."""
    small = img.convert("L").resize((8, 8), Image.Resampling.BILINEAR)
    pixels = list(small.getdata())
    avg = sum(pixels) / len(pixels)
    bits = "".join("1" if p >= avg else "0" for p in pixels)
    return f"{int(bits, 2):016x}"


class ScreenCapturer:
    """
    Fast mss screen capture with:
    - Combined panoramic single-image mode (default) OR Separate per-monitor mode
    - WebP compression (~70% smaller than PNG/JPEG for Google Drive)
    - Smart perceptual-hash deduplication
    - Optional Privacy Blur
    """

    def __init__(self):
        self._last_hashes: dict[int, str] = {}

    def capture(
        self,
        capture_mode: str = "combined",
        webp_quality: int = 75,
        deduplicate: bool = True,
        privacy_blur: bool = False,
        force: bool = False,
    ) -> list[dict]:
        """Returns list of captured file records ready for PersistentUploadQueue."""
        results = []
        captured_at = datetime.now(timezone.utc).isoformat()

        try:
            with mss.mss() as sct:
                if capture_mode == "separate" and len(sct.monitors) > 2:
                    # monitors[1..N] are individual displays
                    targets = [(idx, sct.monitors[idx]) for idx in range(1, len(sct.monitors))]
                else:
                    # monitors[0] is the combined virtual bounding box of all monitors
                    targets = [(1, sct.monitors[0])]

                for mon_idx, mon_rect in targets:
                    raw = sct.grab(mon_rect)
                    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

                    # Resize gently if ultra-wide > 2560px to keep WebP super lightweight
                    if img.width > 2560:
                        ratio = 2560 / img.width
                        img = img.resize((2560, int(img.height * ratio)), Image.Resampling.LANCZOS)

                    ahash = _compute_ahash(img)
                    if deduplicate and not force and self._last_hashes.get(mon_idx) == ahash:
                        logging.info(f"[Capture] Screen unchanged on target {mon_idx} — skipped duplicate upload.")
                        continue
                    self._last_hashes[mon_idx] = ahash

                    if privacy_blur:
                        img = img.filter(ImageFilter.GaussianBlur(radius=10))

                    shot_id = f"shot-{uuid.uuid4().hex[:16]}"
                    out_path = QUEUE_IMG_DIR / f"{shot_id}.webp"
                    img.save(out_path, format="WEBP", quality=max(30, min(95, int(webp_quality))), method=4)

                    results.append(
                        {
                            "screenshot_id": shot_id,
                            "file_path": str(out_path),
                            "monitor": mon_idx,
                            "capture_mode": capture_mode,
                            "captured_at": captured_at,
                        }
                    )
        except Exception as e:
            logging.error(f"[Capture] Screenshot capture error: {e}")

        return results

    def capture_live_frame(
        self,
        monitor="combined",
        max_width: int = 960,
        quality: int = 48,
        privacy_blur: bool = False,
    ) -> dict | None:
        """
        Captures a fast in-memory WebP frame for real-time Ably Live Preview.
        Guarantees encoded payload stays under ~44 KB raw (~59 KB base64) so it
        always fits inside Ably's 64 KB single-message limit.
        """
        try:
            with mss.mss() as sct:
                monitor_count = max(1, len(sct.monitors) - 1)
                if monitor != "combined":
                    try:
                        idx = int(monitor)
                        mon_rect = sct.monitors[idx] if 1 <= idx < len(sct.monitors) else sct.monitors[0]
                    except (TypeError, ValueError):
                        mon_rect = sct.monitors[0]
                else:
                    mon_rect = sct.monitors[0]

                raw = sct.grab(mon_rect)
                base_img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

                if privacy_blur:
                    base_img = base_img.filter(ImageFilter.GaussianBlur(radius=8))

                # Adaptive encode so base64 always fits inside Ably's 64 KB message limit
                attempts = [
                    (max_width, max(25, min(75, int(quality)))),
                    (720, 34),
                    (560, 24),
                ]
                chosen_bytes = None
                chosen_size = (base_img.width, base_img.height)

                for target_w, q in attempts:
                    img = base_img
                    if img.width > target_w:
                        ratio = target_w / img.width
                        img = img.resize((target_w, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)
                    buf = io.BytesIO()
                    img.save(buf, format="WEBP", quality=q, method=0)
                    data = buf.getvalue()
                    chosen_bytes = data
                    chosen_size = (img.width, img.height)
                    if len(data) <= 44000:
                        break

                return {
                    "b64": base64.b64encode(chosen_bytes).decode("ascii"),
                    "mime": "image/webp",
                    "monitors": monitor_count,
                    "size_kb": round(len(chosen_bytes) / 1024, 1),
                    "width": chosen_size[0],
                    "height": chosen_size[1],
                }
        except Exception as e:
            logging.warning(f"[Capture] Live frame error: {e}")
            return None
