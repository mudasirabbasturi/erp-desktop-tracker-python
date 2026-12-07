import socket
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import urllib3.util.connection as urllib3_cn


def _enable_ipv4_preference() -> None:
    """
    Prefer IPv4 (AF_INET) on Windows networks where IPv6 routes drop packets to GoDaddy/Cloudflare
    (prevents Python requests from hanging for the full connect timeout like Chrome's Happy Eyeballs avoids).
    """
    try:
        urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
    except Exception:
        pass


_enable_ipv4_preference()


def create_http_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    retry = Retry(
        total=2,
        connect=2,
        read=1,
        backoff_factor=0.4,
        status_forcelist=[502, 503, 504],
        allowed_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=16)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s


http = create_http_session()


def apply_proxy_config(proxy_url: str | None) -> None:
    """Applies an optional HTTP/HTTPS/SOCKS proxy URL to the shared HTTP session."""
    p = (proxy_url or "").strip()
    if p:
        http.proxies = {"http": p, "https": p}
    else:
        http.proxies = {}


def friendly_http_error(exc: Exception) -> str:
    """Converts verbose urllib3/requests tracebacks into a crisp 1-line user-friendly message."""
    name = type(exc).__name__
    msg = str(exc)
    low = msg.lower()
    if "nameresolutionerror" in low or "getaddrinfo" in low or "failed to resolve" in low:
        return "No internet connection or server domain could not be reached."
    if "connecttimeout" in name.lower() or "connecttimeout" in low or "10060" in msg:
        return "Server unreachable (timed out). Check your internet, VPN/firewall, or Server URL (⚙)."
    if "readtimeout" in name.lower() or "readtimeout" in low:
        return "Server took too long to respond. Please retry or check Server URL (⚙)."
    if "sslerror" in name.lower() or "certificate_verify_failed" in low:
        return "SSL security verification failed for this server."
    if "10061" in msg or "10054" in msg or "connection refused" in low or "actively refused" in low:
        return "Cannot reach server (connection refused). Server may be offline or your IP may be blocked."
    if "connectionerror" in name.lower() or "newconnectionerror" in low or "maxretryerror" in low:
        return "Network issue: unable to connect to server. Check internet or Server URL (⚙)."
    return "Network error while contacting server. Check Logs (📋) for details."


def friendly_response_error(status_code: int, text: str = "", json_data: dict | None = None) -> str:
    """Converts raw HTTP / Laravel / MySQL errors into clean user-friendly messages (never leaks SQLSTATE)."""
    raw_msg = ""
    if isinstance(json_data, dict):
        raw_msg = str(json_data.get("message") or json_data.get("error") or "").strip()
    combined = f"{raw_msg} {text[:400]}".lower()

    db_markers = (
        "sqlstate",
        "pdoexception",
        "target machine actively refused",
        "connection refused",
        "access denied for user",
        "unknown database",
        "base table or view not found",
        "hy000",
        "2002",
        "mysql",
    )
    if any(m in combined for m in db_markers):
        return "Server database is temporarily unavailable. Please try again shortly or contact Admin."

    if status_code in (502, 503, 504):
        return "Server is temporarily unreachable (gateway/maintenance). Please try again in a moment."
    if status_code >= 500:
        return "Server encountered an internal error. Please try again shortly or contact Admin."
    if status_code == 403 and not raw_msg:
        return "Access blocked by server firewall or IP policy. Contact Admin."
    if status_code == 404:
        return "Tracker API endpoint not found. Check your Server URL in settings (⚙)."
    if status_code == 429:
        return "Too many attempts. Please wait a moment and try again."

    # Keep clean validation/auth messages (401/422) like "Invalid credentials"
    if raw_msg and "<html" not in raw_msg.lower() and len(raw_msg) <= 160:
        return raw_msg
    return f"Request failed (HTTP {status_code}). Check Logs (📋) for details."
