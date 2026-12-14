import ipaddress
import re
import socket
import threading
import time
from collections import deque
from pathlib import Path
from typing import Deque, Dict, Optional, Tuple
from urllib.parse import urlparse

ALLOWED_HOST_RE = re.compile(r"^(127\.0\.0\.1|localhost)(:\d{1,5})?$")

ALLOWED_ORIGIN_RE = re.compile(
    r"^(http://(127\.0\.0\.1|localhost)(:\d{1,5})?|chrome-extension://[a-z]{32}|moz-extension://[0-9a-fA-F-]+)$"
)

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

MAX_HTML_BYTES = 8 * 1024 * 1024       # 8 MB max HTML size
MAX_IMAGE_BYTES = 35 * 1024 * 1024     # 35 MB max single image size
MAX_API_BODY_BYTES = 30 * 1024 * 1024  # 30 MB max JSON body (for base64 tab bridge)
MAX_IMAGES_PER_CHAPTER = 500
MAX_JOBS_PER_BATCH = 200
MAX_REDIRECTS = 5


class SecurityError(PermissionError):
    """Raised when a security policy blocks a request or URL."""


def is_ip_public(ip_str: str) -> bool:
    """Return True strictly for global/public unicast IP addresses."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        ip_obj = ip_obj.ipv4_mapped

    if (
        ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False

    return ip_obj.is_global


def validate_public_http_url(url: str) -> str:
    """
    Validate that a URL uses http/https and resolves strictly to public IP addresses.
    Blocks SSRF to localhost (127.0.0.1, ::1), LAN (192.168.x.x, 10.x.x.x, 172.16-31.x.x),
    cloud metadata (169.254.169.254), and non-HTTP schemes (file://, ftp://, etc.).
    """
    if not url or not isinstance(url, str):
        raise SecurityError("URL kosong atau tidak valid.")

    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        raise SecurityError(f"Skema URL '{parsed.scheme}' ditolak demi keamanan (hanya http/https).")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SecurityError("Hostname URL tidak valid.")

    if hostname in ("localhost", "0.0.0.0") or hostname.endswith((".local", ".internal", ".localhost")):
        raise SecurityError("Akses ke alamat jaringan lokal/internal diblokir (proteksi SSRF).")

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        addr_info = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"Domain '{hostname}' tidak dapat ditemukan: {exc}") from exc

    if not addr_info:
        raise ValueError(f"Domain '{hostname}' tidak memiliki alamat IP.")

    for entry in addr_info:
        sockaddr = entry[4]
        ip_str = sockaddr[0]
        if not is_ip_public(ip_str):
            raise SecurityError(
                f"Akses ke alamat IP internal/privat ({ip_str}) diblokir demi keamanan (proteksi SSRF)."
            )

    return cleaned


def safe_filename(name: str, fallback: str = "Untitled") -> str:
    """Sanitize Windows filename, blocking path traversal and reserved device names."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", (name or "")).strip()
    cleaned = cleaned.replace("..", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = fallback

    stem = cleaned.split(".")[0].upper()
    if stem in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    return cleaned[:110]


def ensure_path_within(target: Path, allowed_root: Path) -> Path:
    """Ensure resolved target path stays strictly inside allowed_root (prevents path traversal & symlink escape)."""
    root_resolved = allowed_root.resolve()
    target_resolved = target.resolve()
    if not target_resolved.is_relative_to(root_resolved):
        raise SecurityError("Akses keluar dari folder aplikasi ditolak (proteksi Path Traversal).")
    return target_resolved


class SlidingWindowRateLimiter:
    """Thread-safe sliding window rate limiter per client IP and bucket."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: Dict[Tuple[str, str], Deque[float]] = {}

    def allow(self, client_ip: str, bucket: str, max_requests: int, window_seconds: float) -> bool:
        now = time.monotonic()
        key = (client_ip, bucket)
        cutoff = now - window_seconds

        with self._lock:
            q = self._hits.get(key)
            if q is None:
                q = deque()
                self._hits[key] = q
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= max_requests:
                return False
            q.append(now)
            return True


rate_limiter = SlidingWindowRateLimiter()


def verify_request_security(
    host_header: str,
    origin_header: Optional[str],
    sec_fetch_site: Optional[str],
    method: str,
    path: str,
) -> Optional[str]:
    """
    Validate incoming HTTP request against DNS Rebinding and Cross-Site Localhost CSRFs.
    Returns an error reason string if blocked, or None if safe.
    """
    host_clean = (host_header or "").strip().lower()
    if not ALLOWED_HOST_RE.match(host_clean):
        return "Host header tidak diizinkan (proteksi DNS Rebinding)."

    if origin_header:
        origin_clean = origin_header.strip()
        if not ALLOWED_ORIGIN_RE.match(origin_clean):
            return f"Origin '{origin_clean}' diblokir. Hanya Dashboard lokal & Ekstensi Browser resmi yang diizinkan."

    # Block cross-site browser requests that omit or spoof headers (e.g. <form> POST or cross-site fetch)
    sfs = (sec_fetch_site or "").strip().lower()
    if sfs == "cross-site":
        if not (origin_header and origin_header.startswith(("chrome-extension://", "moz-extension://"))):
            return "Permintaan lintas-situs (cross-site) dari website luar diblokir."

    if method.upper() in ("POST", "DELETE", "PUT", "PATCH") and path.startswith("/api/"):
        # Browser requests to POST/DELETE always include Origin or Sec-Fetch-Site; verify non-external
        if sfs and sfs not in ("same-origin", "none") and not (
            origin_header and ALLOWED_ORIGIN_RE.match(origin_header.strip())
        ):
            return "Aksi perubahan data ditolak oleh proteksi CSRF lokal."

    return None
