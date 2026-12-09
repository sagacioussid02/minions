"""Safe HTTP client for tenant Site Sentry (openspec tenant-site-sentry D4).

The network is faked throughout: no test here opens a socket.
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from minions.deployments.verifier import run_health_checks
from minions.models.deployment import DeploymentRecord
from minions.models.manifest import DeployConfig, HealthCheck
from minions.sentry import safe_http
from minions.sentry.safe_http import is_public_address, safe_get

PUBLIC = "185.199.108.153"  # a GitHub Pages address
CERT_END = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


@dataclass
class FakeResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b"ok"

    def getheader(self, name: str) -> str | None:
        return self.headers.get(name)

    def read(self, amt: int) -> bytes:
        chunk, self.body = self.body[:amt], self.body[amt:]
        return chunk


@dataclass
class Net:
    """Scripted DNS + connections. Records every connection attempt."""

    dns: dict[str, list[str]]
    pages: dict[str, FakeResponse]
    connects: list[tuple[str, str]] = field(default_factory=list)
    requests: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    lookups: list[str] = field(default_factory=list)

    def resolve(self, host: str) -> list[str]:
        self.lookups.append(host)
        return self.dns.get(host, [])

    def connect(self, host: str, ip: str, timeout: float) -> Any:
        self.connects.append((host, ip))
        net = self

        class Conn:
            def request(self, method: str, path: str, headers: dict[str, str]) -> None:
                net.requests.append((host, path, headers))
                self._key = f"{host}{path}"

            def getresponse(self) -> FakeResponse:
                return net.pages[self._key]

            def peer_cert_not_after(self) -> datetime | None:
                return CERT_END

            def set_timeout(self, seconds: float) -> None:
                pass

            def close(self) -> None:
                pass

        return Conn()

    def get(self, url: str, **kw: Any) -> safe_http.SafeResponse:
        return safe_get(url, resolve=self.resolve, connect=self.connect, **kw)


# ---- address rules ---------------------------------------------------------


@pytest.mark.parametrize(
    "addr",
    [
        "169.254.169.254",  # cloud metadata
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "100.64.0.1",  # CGNAT
        "0.0.0.0",
        "224.0.0.1",  # multicast
        "255.255.255.255",
        "::1",
        "fe80::1",
        "fc00::1",  # unique local
        "fec0::1",  # site local
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:169.254.169.254",
        "2002:7f00:1::",  # 6to4 wrapping 127.0.0.1
        "64:ff9b::a00:1",  # NAT64 wrapping 10.0.0.1
        "not-an-ip",
    ],
)
def test_non_public_addresses_are_refused(addr: str) -> None:
    assert not is_public_address(addr)


@pytest.mark.parametrize("addr", [PUBLIC, "8.8.8.8", "2606:50c0:8000::153", "::ffff:8.8.8.8"])
def test_public_addresses_are_allowed(addr: str) -> None:
    assert is_public_address(addr)


# ---- refusals never open a connection --------------------------------------


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://minionsy.github.io/", "only https"),
        ("https://minionsy.github.io:8443/", "only port 443"),
        ("https://user:pw@minionsy.github.io/", "credentials"),
        ("file:///etc/passwd", "only https"),
    ],
)
def test_bad_urls_are_refused_before_any_lookup(url: str, reason: str) -> None:
    net = Net(dns={"minionsy.github.io": [PUBLIC]}, pages={})
    r = net.get(url)
    assert r.status is None
    assert reason in (r.error or "")
    assert net.lookups == []
    assert net.connects == []


def test_metadata_endpoint_is_refused() -> None:
    net = Net(dns={"169.254.169.254": ["169.254.169.254"]}, pages={})
    r = net.get("https://169.254.169.254/latest/meta-data/")
    assert r.status is None
    assert "non-public address" in (r.error or "")
    assert net.connects == []


def test_a_name_with_any_internal_address_is_refused() -> None:
    net = Net(dns={"mixed.example": [PUBLIC, "10.0.0.5"]}, pages={})
    r = net.get("https://mixed.example/")
    assert "non-public address" in (r.error or "")
    assert net.connects == []


def test_unresolvable_host_is_a_failed_sample() -> None:
    net = Net(dns={}, pages={})
    r = net.get("https://nowhere.example/")
    assert r.status is None
    assert "could not resolve" in (r.error or "")


# ---- the happy path, pinning and redirects ---------------------------------


def test_ok_page_connects_to_the_checked_address_with_the_hostname() -> None:
    net = Net(
        dns={"minionsy.github.io": [PUBLIC]},
        pages={"minionsy.github.io/hello-minions/": FakeResponse(200, body=b"<h1>hi</h1>")},
    )
    r = net.get("https://minionsy.github.io/hello-minions/")
    assert r.status == 200
    assert r.text == "<h1>hi</h1>"
    assert r.cert_not_after == CERT_END
    assert net.connects == [("minionsy.github.io", PUBLIC)]
    host, path, headers = net.requests[0]
    assert headers["Host"] == "minionsy.github.io"
    assert headers["User-Agent"] == "minions-sentry/1"
    assert "Cookie" not in headers and "Authorization" not in headers
    # One lookup, one connection: the cert came from the probe's own handshake.
    assert net.lookups == ["minionsy.github.io"]


def test_pages_trailing_slash_redirect_is_followed_and_rechecked() -> None:
    net = Net(
        dns={"minionsy.github.io": [PUBLIC]},
        pages={
            "minionsy.github.io/hello-minions": FakeResponse(
                301, {"Location": "https://minionsy.github.io/hello-minions/"}
            ),
            "minionsy.github.io/hello-minions/": FakeResponse(200),
        },
    )
    r = net.get("https://minionsy.github.io/hello-minions")
    assert r.status == 200
    assert r.final_url == "https://minionsy.github.io/hello-minions/"
    assert net.lookups == ["minionsy.github.io", "minionsy.github.io"]


def test_redirect_into_a_private_network_is_not_followed() -> None:
    net = Net(
        dns={"evil.example": [PUBLIC], "internal.example": ["10.0.0.5"]},
        pages={"evil.example/": FakeResponse(302, {"Location": "https://internal.example/admin"})},
    )
    r = net.get("https://evil.example/")
    assert r.status is None
    assert "non-public address" in (r.error or "")
    assert net.connects == [("evil.example", PUBLIC)]


def test_redirect_to_plain_http_is_refused() -> None:
    net = Net(
        dns={"a.example": [PUBLIC]},
        pages={"a.example/": FakeResponse(301, {"Location": "http://a.example/"})},
    )
    assert "only https" in (net.get("https://a.example/").error or "")


def test_redirect_loop_stops_at_the_limit() -> None:
    net = Net(
        dns={"loop.example": [PUBLIC]},
        pages={"loop.example/": FakeResponse(302, {"Location": "https://loop.example/"})},
    )
    r = net.get("https://loop.example/", max_redirects=3)
    assert "too many redirects" in (r.error or "")
    assert len(net.connects) == 4  # the request plus 3 redirects, no more


def test_rebinding_never_reaches_a_second_lookup() -> None:
    # A rebinding server answers public first, then private. Each hop
    # resolves once and connects to exactly the address it checked.
    answers = iter([[PUBLIC], ["127.0.0.1"]])
    net = Net(dns={}, pages={"rebind.example/": FakeResponse(200)})
    net.resolve = lambda host: next(answers)  # type: ignore[method-assign]
    r = net.get("https://rebind.example/")
    assert r.status == 200
    assert net.connects == [("rebind.example", PUBLIC)]


# ---- limits ------------------------------------------------------------------


def test_body_is_capped() -> None:
    net = Net(
        dns={"big.example": [PUBLIC]},
        pages={"big.example/": FakeResponse(200, body=b"x" * 3_000_000)},
    )
    r = net.get("https://big.example/", max_bytes=1_000_000)
    assert r.status == 200
    assert r.truncated
    assert len(r.body) == 1_000_000


def test_timeout_is_a_failed_sample() -> None:
    net = Net(dns={"slow.example": [PUBLIC]}, pages={})

    def connect(host: str, ip: str, timeout: float) -> Any:
        class Conn:
            def request(self, *a: Any, **k: Any) -> None:
                raise TimeoutError("timed out")

            def close(self) -> None:
                pass

        return Conn()

    r = safe_get("https://slow.example/", resolve=net.resolve, connect=connect, timeout=2)
    assert r.status is None
    assert r.error == "timed out after 2s"


def test_bad_certificate_is_a_failed_sample() -> None:
    net = Net(dns={"self-signed.example": [PUBLIC]}, pages={})

    def connect(host: str, ip: str, timeout: float) -> Any:
        class Conn:
            def request(self, *a: Any, **k: Any) -> None:
                err = ssl.SSLCertVerificationError("certificate verify failed")
                err.verify_message = "self-signed certificate"
                raise err

            def close(self) -> None:
                pass

        return Conn()

    r = safe_get("https://self-signed.example/", resolve=net.resolve, connect=connect)
    assert r.error == "TLS certificate invalid: self-signed certificate"


def test_real_connection_dials_the_pinned_ip_with_sni(monkeypatch: pytest.MonkeyPatch) -> None:
    dialed: list[tuple[str, int]] = []
    wrapped: list[str | None] = []

    def fake_create_connection(addr: tuple[str, int], timeout: float | None = None) -> object:
        dialed.append(addr)
        return object()

    monkeypatch.setattr(safe_http.socket, "create_connection", fake_create_connection)
    conn = safe_http._PinnedHTTPSConnection("minionsy.github.io", PUBLIC, 5.0)
    monkeypatch.setattr(
        conn._context,  # type: ignore[attr-defined]
        "wrap_socket",
        lambda sock, server_hostname=None: wrapped.append(server_hostname) or sock,
    )
    conn.connect()
    assert dialed == [(PUBLIC, 443)]
    assert wrapped == ["minionsy.github.io"]


# ---- verifier hook -----------------------------------------------------------


def test_verifier_uses_the_safe_fetch_and_never_scrapes_images() -> None:
    seen: list[str] = []

    def fetch(url: str, timeout: float) -> safe_http.SafeResponse:
        seen.append(url)
        return safe_http.SafeResponse(
            url=url,
            final_url=url,
            status=200,
            body=b'<img src="https://10.0.0.5/x.png"> welcome',
            truncated=False,
            latency_ms=42,
            cert_not_after=CERT_END,
        )

    cfg = DeployConfig(
        target="generic",
        production_url="https://minionsy.github.io/hello-minions/",
        health_checks=[HealthCheck(path="/", expect_body_contains="welcome")],
        check_image_assets=True,
    )
    record = DeploymentRecord(
        project="hello-minions",
        merge_sha="synthetic",
        deploy_target="generic",
        production_url=cfg.production_url,
    )
    run_health_checks(config=cfg, record=record, fetch=fetch)

    assert seen == ["https://minionsy.github.io/hello-minions/"]
    [result] = record.health_check_results
    assert result.ok
    assert result.latency_ms == 42
    assert result.cert_not_after == CERT_END


def test_verifier_reports_a_refusal_as_a_failed_check() -> None:
    def fetch(url: str, timeout: float) -> safe_http.SafeResponse:
        return safe_http.SafeResponse(
            url=url,
            final_url=url,
            status=None,
            body=b"",
            truncated=False,
            latency_ms=1,
            cert_not_after=None,
            error="refused: x resolves to a non-public address",
        )

    cfg = DeployConfig(target="generic", production_url="https://x.example/")
    record = DeploymentRecord(
        project="p", merge_sha="s", deploy_target="generic", production_url=cfg.production_url
    )
    run_health_checks(config=cfg, record=record, fetch=fetch)
    [result] = record.health_check_results
    assert not result.ok
    assert result.error == "refused: x resolves to a non-public address"
