"""One probe path + one tenant stamp (PR 5 task 6)."""

from __future__ import annotations

from uuid import UUID

from minions.models.manifest import Manifest
from minions.scheduled.site_sentry import _tenant_id, probe_manifest
from minions.sentry import tenant as tenant_sentry
from minions.sentry.stamp import founder_tenant_id, normalize_tenant_id


def _manifest(url: str | None = "https://example.com") -> Manifest:
    return Manifest.model_validate(
        {
            "name": "p",
            "description": "test",
            "source": {"kind": "github", "path": "/tmp", "repo": "o/r", "default_branch": "main"},
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 4.0,
            "owner": "o@o",
            "deploy": {
                "target": "generic",
                "production_url": url,
                "health_checks": [{"path": "/"}],
            },
        }
    )


class _Resp:
    def __init__(self, status: int) -> None:
        self.status = status
        self.cert_not_after = None
        self.text = "ok"
        self.truncated = False
        self.latency_ms = 12


def _fetch_ok(url: str, timeout: float) -> _Resp:
    return _Resp(200)


def test_both_paths_share_the_probe_core(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The founder sweep and the tenant Sentry produce samples through
    the same probe_manifest core — one definition of a probe."""
    manifest = _manifest()
    founder_outcome = probe_manifest(manifest, fetch=_fetch_ok, read_cert=False)
    tenant_outcome = tenant_sentry.probe(manifest, "https://example.com", fetch=_fetch_ok)
    assert founder_outcome.status == tenant_outcome.status == "probed"
    assert [s.check_path for s in founder_outcome.samples] == [
        s.check_path for s in tenant_outcome.samples
    ]
    assert [s.ok for s in founder_outcome.samples] == [s.ok for s in tenant_outcome.samples]


def test_probe_skips_without_url() -> None:
    outcome = probe_manifest(_manifest(url=None))
    assert outcome.status == "skipped"


def test_tenant_stamp_is_one_helper(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    assert _tenant_id() == founder_tenant_id() == "founder"
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", " 22042CCC-806E-4A95-97D8-CC3339D23023 ")
    assert _tenant_id() == "22042ccc-806e-4a95-97d8-cc3339d23023"
    assert normalize_tenant_id(UUID("22042ccc-806e-4a95-97d8-cc3339d23023")) == (
        "22042ccc-806e-4a95-97d8-cc3339d23023"
    )
