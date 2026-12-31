"""The one HTTP client Site Sentry may use on a tenant's URL (design D4).

Sentry fetches URLs that come from outside: a tenant repo's deployment
event. Run from our workers, a plain client would follow that URL, or a
redirect from it, to our own network: cloud metadata at 169.254.169.254,
localhost, a private range. This client refuses all of that:

* ``https`` on port 443 only.
* The host is resolved once, and every address it returns must be globally
  routable. The connection then goes to that checked address, with SNI and
  ``Host`` set to the hostname, so a second DNS answer (rebinding) is never
  used.
* Redirects are followed by hand, at most ``max_redirects``, and each
  target goes through the same checks.
* At most ``max_bytes`` of body are read, within ``timeout`` seconds in all.
* No cookies or credentials are ever sent.

The certificate expiry is read from the same TLS handshake, so it needs no
second, unchecked connection (review of #263).
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import urljoin, urlsplit

USER_AGENT = "minions-sentry/1"
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class RefusedURLError(Exception):
    """The URL or an address it resolves to is not allowed."""


@dataclass(frozen=True)
class SafeResponse:
    """What one ``safe_get`` saw. ``error`` is set when no response came back."""

    url: str
    final_url: str
    status: int | None
    body: bytes
    truncated: bool
    latency_ms: int
    cert_not_after: datetime | None
    error: str | None = None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class _Response(Protocol):
    status: int

    def getheader(self, name: str) -> str | None: ...

    def read(self, amt: int) -> bytes: ...


class Connection(Protocol):
    """The slice of ``http.client.HTTPSConnection`` this module uses."""

    def request(self, method: str, url: str, headers: dict[str, str]) -> None: ...

    def getresponse(self) -> _Response: ...

    def peer_cert_not_after(self) -> datetime | None: ...

    def set_timeout(self, seconds: float) -> None: ...

    def close(self) -> None: ...


Resolver = Callable[[str], list[str]]
Connector = Callable[[str, str, float], Connection]


def is_public_address(raw: str) -> bool:
    """True only for globally routable unicast addresses.

    Rejects private, loopback, link-local (incl. the metadata endpoint),
    multicast, reserved, unspecified, shared CGNAT ``100.64/10``, IPv6
    unique-local and site-local, and IPv4 addresses embedded in IPv6
    (mapped, 6to4, Teredo, NAT64) that would be any of these.
    """
    try:
        ip = ipaddress.ip_address(raw.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        embedded: ipaddress.IPv4Address | None = ip.ipv4_mapped or ip.sixtofour
        if embedded is None and ip.teredo is not None:
            embedded = ip.teredo[1]
        if embedded is None and ip in _NAT64:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public_address(str(embedded))
        if ip.is_site_local:
            return False
    return bool(ip.is_global) and not ip.is_multicast


def check_url(url: str) -> tuple[str, str]:
    """Return ``(host, path_and_query)`` for an allowed URL, or raise."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise RefusedURLError(f"refused: only https URLs are probed, not {parts.scheme or 'none'}")
    if parts.username or parts.password:
        raise RefusedURLError("refused: URLs with credentials are not probed")
    host = parts.hostname
    if not host:
        raise RefusedURLError("refused: URL has no host")
    try:
        port = parts.port
    except ValueError as e:
        raise RefusedURLError("refused: invalid port") from e
    if port not in (None, 443):
        raise RefusedURLError(f"refused: only port 443 is probed, not {port}")
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return host, path


def resolve_public(host: str, resolve: Resolver) -> str:
    """Resolve ``host`` and return one address, if *every* address is public.

    Requiring all of them, not just the first, means a name that also points
    at an internal address is refused outright.
    """
    try:
        addresses = resolve(host)
    except OSError as e:
        raise RefusedURLError(f"could not resolve {host}: {e}") from e
    if not addresses:
        raise RefusedURLError(f"could not resolve {host}")
    bad = [a for a in addresses if not is_public_address(a)]
    if bad:
        raise RefusedURLError(f"refused: {host} resolves to a non-public address")
    return addresses[0]


def _system_resolve(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in seen:
            seen.append(addr)
    return seen


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to a fixed, already-checked IP, verified against ``host``."""

    def __init__(self, host: str, ip: str, timeout: float) -> None:
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._pinned_ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # type: ignore[attr-defined]

    def peer_cert_not_after(self) -> datetime | None:
        sock = self.sock
        if not isinstance(sock, ssl.SSLSocket):
            return None
        cert = sock.getpeercert()
        raw = cert.get("notAfter") if cert else None
        if not isinstance(raw, str):
            return None
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(raw), tz=UTC)

    def set_timeout(self, seconds: float) -> None:
        self.timeout = seconds
        if self.sock is not None:
            self.sock.settimeout(seconds)


def _system_connect(host: str, ip: str, timeout: float) -> Connection:
    return _PinnedHTTPSConnection(host, ip, timeout)  # type: ignore[return-value]


def safe_get(
    url: str,
    *,
    timeout: float = 10.0,
    max_bytes: int = 1_000_000,
    max_redirects: int = 3,
    resolve: Resolver = _system_resolve,
    connect: Connector = _system_connect,
) -> SafeResponse:
    """GET ``url`` under the rules in the module docstring. Never raises.

    A refusal, timeout or network error comes back as ``status=None`` with
    ``error`` set, so the caller records it as a failed sample.
    """
    started = time.monotonic()
    deadline = started + timeout
    current = url
    cert_not_after: datetime | None = None

    def elapsed_ms() -> int:
        return int((time.monotonic() - started) * 1000)

    def failed(error: str) -> SafeResponse:
        return SafeResponse(
            url=url,
            final_url=current,
            status=None,
            body=b"",
            truncated=False,
            latency_ms=elapsed_ms(),
            cert_not_after=cert_not_after,
            error=error,
        )

    for hop in range(max_redirects + 1):
        try:
            host, path = check_url(current)
            ip = resolve_public(host, resolve)
        except RefusedURLError as e:
            return failed(str(e))

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return failed(f"timed out after {timeout:g}s")
        conn = connect(host, ip, remaining)
        try:
            conn.request(
                "GET",
                path,
                headers={"Host": host, "User-Agent": USER_AGENT, "Accept": "*/*"},
            )
            resp = conn.getresponse()
            # The page's own host: the last hop's certificate wins.
            cert_not_after = conn.peer_cert_not_after()
            location = resp.getheader("Location")
            if resp.status in REDIRECT_STATUSES and location:
                if hop == max_redirects:
                    return failed(f"too many redirects (more than {max_redirects})")
                current = urljoin(current, location)
                continue
            body, truncated, timed_out = _read_capped(conn, resp, max_bytes, deadline)
            if timed_out:
                return failed(f"timed out after {timeout:g}s")
            return SafeResponse(
                url=url,
                final_url=current,
                status=resp.status,
                body=body,
                truncated=truncated,
                latency_ms=elapsed_ms(),
                cert_not_after=cert_not_after,
            )
        except TimeoutError:
            return failed(f"timed out after {timeout:g}s")
        except ssl.SSLCertVerificationError as e:
            return failed(f"TLS certificate invalid: {e.verify_message or e}")
        except (OSError, http.client.HTTPException) as e:
            return failed(f"{type(e).__name__}: {e}")
        finally:
            conn.close()

    return failed(f"too many redirects (more than {max_redirects})")


def _read_capped(
    conn: Connection, resp: _Response, max_bytes: int, deadline: float
) -> tuple[bytes, bool, bool]:
    """Read up to ``max_bytes``. Returns (body, truncated, timed_out)."""
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return b"".join(chunks), False, True
        conn.set_timeout(remaining)
        chunk = resp.read(min(65536, max_bytes + 1 - total))
        if not chunk:
            return b"".join(chunks), False, False
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)[:max_bytes], True, False
