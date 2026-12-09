"""#262 chunk 2: deployment-sourced URLs on tenant manifests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.models.manifest import Manifest
from minions.scheduled import post_deploy_verify, site_sentry


def _manifest(name: str, tenant_id: str | None, url: str) -> Manifest:
    data: dict[str, Any] = {
        "name": name,
        "description": "t",
        "source": {"kind": "github", "repo": f"o/{name}", "default_branch": "main"},
        "weekly_budget_usd": 1,
        "monthly_budget_usd": 4,
        "owner": "o@example.com",
        "deploy": {
            "target": "generic",
            "production_url": url,
            "production_url_source": "deployment" if tenant_id else None,
            "production_url_seen_at": "2026-12-09T21:00:00Z" if tenant_id else None,
        },
    }
    if tenant_id:
        data["tenant_id"] = tenant_id
    return Manifest.model_validate(data)


def test_webhook_written_deploy_fields_parse() -> None:
    m = _manifest("hello-minions", "tenant-a", "https://minionsy.github.io/hello-minions/")
    assert m.deploy.production_url_source == "deployment"
    assert m.deploy.production_url_seen_at == datetime(2026, 12, 9, 21, 0, tzinfo=UTC)


def test_old_manifests_still_parse() -> None:
    m = Manifest.model_validate(
        {
            "name": "x",
            "description": "t",
            "source": {"kind": "local", "path": "/tmp", "default_branch": "main"},
            "weekly_budget_usd": 1,
            "monthly_budget_usd": 4,
            "owner": "o@example.com",
        }
    )
    assert m.deploy.production_url_source is None


@pytest.fixture
def mixed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    manifests = {
        "founder-app": _manifest("founder-app", None, "https://founder.example/"),
        "tenant-a:hello-minions": _manifest(
            "hello-minions", "tenant-a", "https://minionsy.github.io/hello-minions/"
        ),
    }
    probed: list[str] = []
    for mod in (site_sentry, post_deploy_verify):
        monkeypatch.setattr(mod, "load_active_manifests", lambda _dir: dict(manifests))
    return probed


def test_founder_site_sentry_never_probes_a_tenant_url(
    mixed: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def probe(manifest: Manifest) -> site_sentry.SiteSentryOutcome:
        mixed.append(manifest.name)
        return site_sentry.SiteSentryOutcome(project=manifest.name, status="skipped")

    monkeypatch.setattr(site_sentry, "_probe_project", probe)
    site_sentry.run_site_sentry(projects_dir=tmp_path, dry_run=True, scope="health")
    assert mixed == ["founder-app"]


def test_founder_post_deploy_verify_never_checks_a_tenant_deploy(
    mixed: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def run_one(*, manifest: Manifest, **_: Any) -> post_deploy_verify.DeploymentOutcome:
        mixed.append(manifest.name)
        return post_deploy_verify.DeploymentOutcome(project=manifest.name, status="skipped")

    monkeypatch.setattr(post_deploy_verify, "_run_one", run_one)
    post_deploy_verify.run_post_deploy_verify(
        projects_dir=tmp_path,
        deployment_store=None,  # type: ignore[arg-type]
        decision_store=None,  # type: ignore[arg-type]
        notifier=None,  # type: ignore[arg-type]
        open_github_client=lambda _m: None,
        dry_run=True,
    )
    assert mixed == ["founder-app"]
