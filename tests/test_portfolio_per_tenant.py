"""load_tenant_manifests() — reads tenant_projects into tagged Manifests."""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any

import pytest

from minions.config.portfolio_per_tenant import load_tenant_manifests

VALID_MANIFEST = {
    "name": "Acme",
    "description": "A tenant project",
    "source": {"kind": "github", "repo": "acme/app", "default_branch": "main"},
    "weekly_budget_usd": 25.0,
    "monthly_budget_usd": 100.0,
    "owner": "acme@example.com",
}


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None


class _FakeConn:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._rows)

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None


def _patch_connect(monkeypatch: pytest.MonkeyPatch, rows: list[tuple[Any, ...]]) -> None:
    @contextmanager
    def _fake_connect():
        yield _FakeConn(rows)

    import minions.config.portfolio_per_tenant as mod

    monkeypatch.setattr(mod, "connect", _fake_connect)


def test_load_tenant_manifests_tags_tenant_id(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_connect(
        monkeypatch,
        [("11111111-1111-1111-1111-111111111111", "acme-app", json.dumps(VALID_MANIFEST))],
    )
    manifests = load_tenant_manifests()
    key = "11111111-1111-1111-1111-111111111111:acme-app"
    assert key in manifests
    assert manifests[key].tenant_id == "11111111-1111-1111-1111-111111111111"
    assert manifests[key].name == "Acme"


def test_load_tenant_manifests_keys_avoid_collisions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two tenants with a same-named project don't clobber each other."""
    _patch_connect(
        monkeypatch,
        [
            ("11111111-1111-1111-1111-111111111111", "app", json.dumps(VALID_MANIFEST)),
            ("22222222-2222-2222-2222-222222222222", "app", json.dumps(VALID_MANIFEST)),
        ],
    )
    manifests = load_tenant_manifests()
    assert len(manifests) == 2
    assert "11111111-1111-1111-1111-111111111111:app" in manifests
    assert "22222222-2222-2222-2222-222222222222:app" in manifests


def test_load_tenant_manifests_backfills_legacy_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    legacy = {key: value for key, value in VALID_MANIFEST.items() if key != "owner"}
    _patch_connect(
        monkeypatch,
        [("11111111-1111-1111-1111-111111111111", "legacy", json.dumps(legacy))],
    )

    manifests = load_tenant_manifests()

    manifest = manifests["11111111-1111-1111-1111-111111111111:legacy"]
    assert manifest.owner == "unknown"
    assert manifest.tenant_id == "11111111-1111-1111-1111-111111111111"


def test_load_tenant_manifests_still_skips_other_invalid_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One invalid tenant manifest doesn't take down the whole sweep."""
    broken = {**VALID_MANIFEST}
    broken["weekly_budget_usd"] = "not-a-number"
    _patch_connect(
        monkeypatch,
        [
            ("11111111-1111-1111-1111-111111111111", "broken", json.dumps(broken)),
            ("22222222-2222-2222-2222-222222222222", "ok", json.dumps(VALID_MANIFEST)),
        ],
    )
    manifests = load_tenant_manifests()
    assert "11111111-1111-1111-1111-111111111111:broken" not in manifests
    assert "22222222-2222-2222-2222-222222222222:ok" in manifests


def test_load_tenant_manifests_skips_malformed_json_string(monkeypatch: pytest.MonkeyPatch) -> None:
    """A manifest_json value that isn't even valid JSON (not just an invalid
    Manifest) is skipped too, rather than raising and aborting the sweep."""
    _patch_connect(
        monkeypatch,
        [
            ("11111111-1111-1111-1111-111111111111", "corrupt", "{not valid json"),
            ("22222222-2222-2222-2222-222222222222", "ok", json.dumps(VALID_MANIFEST)),
        ],
    )
    manifests = load_tenant_manifests()
    assert "11111111-1111-1111-1111-111111111111:corrupt" not in manifests
    assert "22222222-2222-2222-2222-222222222222:ok" in manifests


# ---- #269: a deploy timestamp in Postgres text form hid the whole manifest ----

PAGES_DEPLOY = {
    "target": "generic",
    "production_url": "https://minionsy.github.io/hello-minions/",
    "production_url_source": "deployment",
    "production_url_seen_at": "2026-12-09 21:17:23+00",  # as stored in production
}


def test_a_postgres_text_timestamp_still_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    _patch_connect(monkeypatch, [("t1", "acme", {**VALID_MANIFEST, "deploy": PAGES_DEPLOY})])
    m = load_tenant_manifests()["t1:acme"]
    assert m.deploy is not None
    assert m.deploy.production_url_seen_at == datetime(2026, 12, 9, 21, 17, 23, tzinfo=UTC)


def test_a_row_that_fails_to_load_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.config.portfolio_per_tenant import manifest_load_error

    bad = {**VALID_MANIFEST, "deploy": {**PAGES_DEPLOY, "production_url_seen_at": "yesterday"}}
    _patch_connect(monkeypatch, [("t1", "acme", bad), ("t1", "ok", VALID_MANIFEST)])
    loaded = load_tenant_manifests()
    assert "t1:acme" not in loaded
    assert "t1:ok" in loaded
    reason = manifest_load_error("t1", "acme")
    assert reason is not None
    assert "production_url_seen_at" in reason
    assert manifest_load_error("t1", "ok") is None
    assert manifest_load_error(None, "acme") is None

    # The next clean load forgets the old failure.
    _patch_connect(monkeypatch, [("t1", "acme", VALID_MANIFEST)])
    load_tenant_manifests()
    assert manifest_load_error("t1", "acme") is None


def test_jobs_and_pr_sync_name_the_load_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import minions.config.portfolio_per_tenant as mod
    from minions.scheduled.worker import _manifest_missing
    from minions.sync import _manifest_missing as sync_missing

    tenant = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
    monkeypatch.setattr(
        mod, "_LOAD_ERRORS", {f"{tenant}:hello-minions": "deploy.production_url_seen_at; bad"}
    )
    assert sync_missing(tenant, "hello-minions", {}) == (
        "tenant manifest for project 'hello-minions' failed to load: "
        "deploy.production_url_seen_at; bad"
    )

    from uuid import UUID

    from minions.jobs import Job, JobKind

    job = Job(tenant_id=UUID(tenant), project="hello-minions", kind=JobKind.SCRUM, run_at=_now())
    assert "failed to load: deploy.production_url_seen_at" in _manifest_missing(job)
    other = Job(tenant_id=UUID(tenant), project="other", kind=JobKind.SCRUM, run_at=_now())
    assert _manifest_missing(other) == "project 'other' not found in tenant manifests"


def _now() -> Any:
    from datetime import UTC, datetime

    return datetime.now(tz=UTC)


def test_a_site_check_fails_loudly_when_the_manifest_does_not_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import minions.config.portfolio_per_tenant as mod
    from minions.sentry.tenant import ManifestNotLoadedError, run_tenant_site_sentry

    tenant = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
    monkeypatch.setattr(mod, "_LOAD_ERRORS", {f"{tenant}:hello-minions": "deploy.x; bad"})

    from uuid import UUID

    with pytest.raises(ManifestNotLoadedError, match="failed to load: deploy.x; bad"):
        run_tenant_site_sentry(
            UUID(tenant),
            "hello-minions",
            load_manifest=lambda _t, _p: None,
            find_deployment=lambda _m: None,
            record_url=lambda *_: False,
        )
