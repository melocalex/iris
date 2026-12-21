"""Read-only HTTP client with real SSRF protection and DNS-rebinding IP pinning."""
from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import urllib.parse

USER_AGENT = "iris-agent/0.1"
TIMEOUT_S = 15
MAX_BYTES = 2_000_000
MAX_REDIRECTS = 4
_SSL_CONTEXT = ssl.create_default_context()


class WebError(Exception):
    pass


def _is_forbidden_ip(ip: ipaddress._BaseAddress) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    )


def resolve_and_pin(host: str) -> str:
    """Resolve `host`, reject if ANY returned IP is non-global, and return the pinned IP to connect to."""
    if not host:
        raise WebError("URL has no hostname")
    try:
        ip = ipaddress.ip_address(host)
        if _is_forbidden_ip(ip):
            raise WebError(f"Refusing non-global IP literal: {host}")
        return host
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise WebError(f"Failed to resolve host {host}: {exc}") from exc
    ips = [info[4][0] for info in infos]
    if not ips:
        raise WebError(f"No DNS records returned for {host}")
    for raw in ips:
        if _is_forbidden_ip(ipaddress.ip_address(raw)):
            raise WebError(f"Host {host} resolves to non-global address {raw}; refused")
    return ips[0]


def validate_url(url: str) -> tuple[urllib.parse.SplitResult, str]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise WebError(f"Only http/https URLs are allowed (got {parsed.scheme!r})")
    return parsed, resolve_and_pin(parsed.hostname or "")


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host: str, ip: str, **kw) -> None:
        super().__init__(host, **kw)
        self._ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._ip, self.port), self.timeout, self.source_address)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host: str, ip: str, **kw) -> None:
        super().__init__(host, **kw)
        self._ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._ip, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host)


def fetch_url(url: str, *, timeout: int = TIMEOUT_S, max_bytes: int = MAX_BYTES) -> tuple[int, str, str]:
    """Fetch a public URL safely (pins resolved IP per hop to defeat DNS rebinding)."""
    current_url = url
    for _ in range(MAX_REDIRECTS + 1):
        parsed, ip = validate_url(current_url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += f"?{parsed.query}"
        conn: http.client.HTTPConnection = (
            _PinnedHTTPS(parsed.hostname or "", ip, port=port, timeout=timeout, context=_SSL_CONTEXT)
            if parsed.scheme == "https"
            else _PinnedHTTP(parsed.hostname or "", ip, port=port, timeout=timeout)
        )
        try:
            conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Host": parsed.netloc})
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc:
                    raise WebError(f"Redirect HTTP {resp.status} without Location header")
                current_url = urllib.parse.urljoin(current_url, loc)
                continue
            body = resp.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise WebError(f"Response exceeded {max_bytes} bytes")
            ctype = resp.getheader("Content-Type", "")
            return resp.status, ctype, body.decode("utf-8", errors="replace")
        finally:
            conn.close()
    raise WebError(f"Exceeded max redirects ({MAX_REDIRECTS})")
