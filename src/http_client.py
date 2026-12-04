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
    """Converts verbose urllib3 tracebacks into a crisp 1-line user-friendly message."""
    name = type(exc).__name__
    msg = str(exc)
    if "ConnectTimeout" in name or "ConnectTimeout" in msg:
        return "Server connection timed out. Check your internet or Server URL (⚙)."
    if "ReadTimeout" in name or "ReadTimeout" in msg:
        return "Server took too long to respond. Please retry or check Server URL (⚙)."
    if "SSLError" in name or "CERTIFICATE_VERIFY_FAILED" in msg:
        return "SSL certificate verification failed for this server."
    if "ConnectionError" in name or "NewConnectionError" in msg or "10061" in msg:
        return "Cannot reach server. Make sure the server is running & URL is correct (⚙)."
    return msg[:140]
