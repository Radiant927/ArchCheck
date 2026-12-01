"""SSRF and session-id hardening for the runtime."""
import hashlib
import ipaddress
import re
import socket
import uuid
from urllib.parse import urlparse

from . import config

SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

# Docs/presentations often carry typographic dashes (U+2011 etc.). They look
# identical to "-" but change the signed string and make OBS return 403.
_DASHES = {ord(c): "-" for c in "‐‑‒–—―−﹘﹣－"}


class UrlRejected(ValueError):
    """Raised when an IFC URL fails the allow-list / network checks."""


def normalize_session_id(session_id: str | None) -> str:
    """Return a filesystem-safe session id.

    Header-provided ids are usually well-formed; anything else is replaced by a
    stable hash so a hostile value can never escape the session root.
    """
    sid = (session_id or "").strip()
    if SESSION_RE.match(sid):
        return sid
    if sid:
        return "s-" + hashlib.sha256(sid.encode("utf-8")).hexdigest()[:24]
    return "s-" + uuid.uuid4().hex[:24]


def session_dir_name(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


def _host_allowed(host: str, patterns: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for pattern in patterns:
        p = pattern.lower().rstrip(".")
        if p.startswith("*."):
            suffix = p[1:]  # ".myhuaweicloud.com"
            if host.endswith(suffix) and host != p[2:]:
                return True
        elif host == p:
            return True
    return False


def _resolve_public_addresses(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UrlRejected(f"cannot resolve host: {host}") from exc
    addresses = []
    for info in infos:
        addr = info[4][0]
        ip = ipaddress.ip_address(addr)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or not ip.is_global
        ):
            raise UrlRejected(f"host resolves to a non-public address: {addr}")
        addresses.append(addr)
    if not addresses:
        raise UrlRejected(f"host did not resolve: {host}")
    return addresses


def validate_ifc_url(url: str) -> str:
    """Validate an OBS (or other allow-listed) https URL and return it normalised."""
    url = (url or "").strip().translate(_DASHES)
    if not url:
        raise UrlRejected("missing ifc_url")
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme != "https" and not (config.ALLOW_INSECURE_URL and scheme == "http"):
        raise UrlRejected("only https URLs are accepted")
    if parsed.username or parsed.password:
        raise UrlRejected("credentials in the URL are not allowed")
    host = parsed.hostname
    if not host:
        raise UrlRejected("URL has no host")
    port = parsed.port or (443 if scheme == "https" else 80)
    if port not in (80, 443):
        raise UrlRejected("non-standard ports are not allowed")
    if not _host_allowed(host, config.OBS_ALLOWED_HOSTS):
        raise UrlRejected(
            f"host '{host}' is not in OBS_ALLOWED_HOSTS"
        )
    _resolve_public_addresses(host, port)
    return url


def validate_local_path(path: str) -> str:
    if not config.ALLOW_LOCAL_PATH:
        raise UrlRejected("local file paths are disabled (set IFC_LOCAL_PATH=1)")
    return path
