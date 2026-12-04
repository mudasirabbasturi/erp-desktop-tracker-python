import base64
import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import sys
from pathlib import Path

from .http_client import apply_proxy_config, friendly_http_error, http


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wt.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _dpapi_encrypt(raw_bytes: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
        blob_in = _DATA_BLOB(len(raw_bytes), buf)
        blob_out = _DATA_BLOB()
        if crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        ):
            try:
                return ctypes.string_at(blob_out.pbData, blob_out.cbData)
            finally:
                kernel32.LocalFree(blob_out.pbData)
    except Exception as e:
        logging.warning(f"[SecureStore] DPAPI encrypt fallback: {e}")
    return None


def _dpapi_decrypt(enc_bytes: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
        blob_in = _DATA_BLOB(len(enc_bytes), buf)
        blob_out = _DATA_BLOB()
        if crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        ):
            try:
                return ctypes.string_at(blob_out.pbData, blob_out.cbData)
            finally:
                kernel32.LocalFree(blob_out.pbData)
    except Exception as e:
        logging.warning(f"[SecureStore] DPAPI decrypt failed: {e}")
    return None


def save_secure_json(path: Path, data: dict) -> None:
    """Saves JSON encrypted with Windows DPAPI (machine/user bound) atomically."""
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    enc = _dpapi_encrypt(raw)
    if enc is not None:
        envelope = {
            "_enc": "dpapi",
            "v": 1,
            "data": base64.b64encode(enc).decode("ascii"),
        }
    else:
        envelope = data

    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(envelope, f, indent=2)
    os.replace(tmp, path)


def load_secure_json(path: Path, default: dict) -> dict:
    """Reads DPAPI-encrypted JSON or seamlessly migrates legacy plain JSON."""
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                parsed = json.load(f)
            if isinstance(parsed, dict) and parsed.get("_enc") == "dpapi" and "data" in parsed:
                dec = _dpapi_decrypt(base64.b64decode(parsed["data"]))
                if dec:
                    inner = json.loads(dec.decode("utf-8"))
                    if isinstance(inner, dict):
                        merged = dict(default)
                        merged.update(inner)
                        return merged
            elif isinstance(parsed, dict):
                # Legacy plain JSON: load and immediately protect with DPAPI
                merged = dict(default)
                merged.update(parsed)
                try:
                    save_secure_json(path, merged)
                except Exception:
                    pass
                return merged
        except Exception as e:
            logging.warning(f"[SecureStore] Could not read {path.name}: {e}")
    return dict(default)


def validate_api_domain(new_url: str, proxy_url: str | None = None) -> tuple[bool, str]:
    """Pings `{new_url}/api/ping` before switching domains so a bad URL can never brick a PC."""
    cleaned = (new_url or "").strip().rstrip("/")
    if not cleaned.startswith(("http://", "https://")):
        return False, "Domain URL must start with http:// or https://"
    if proxy_url is not None:
        apply_proxy_config(proxy_url)
    try:
        r = http.get(f"{cleaned}/api/ping", timeout=10)
        if r.status_code == 200 and r.json().get("status") == "ok":
            return True, cleaned
        return False, f"Ping returned HTTP {r.status_code}"
    except Exception as e:
        return False, friendly_http_error(e)
