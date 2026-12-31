"""#262 chunk 3: a tenant Site Sentry tick.

Probes go through an injected fetch, so nothing touches the network.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest

from minions.github.client import GitHubClient
from minions.jobs import Job, JobKind
from minions.models.manifest import Manifest
from minions.scheduled.site_sentry import SiteSentryOutcome
from minions.scheduled.worker import JobFailedError, make_site_sentry_handler
from minions.sentry.safe_http import SafeResponse
from minions.sentry.tenant import (
    DeploymentsNotReadableError,
    FoundDeployment,
    monitored_url,
    run_tenant_site_sentry,
)

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
PAGES = "https://acme-labs.github.io/demo-site/"
CERT_END = datetime(2027, 2, 26, 23, 45, tzinfo=UTC)
NOW = datetime(2026, 12, 9, 21, 0, tzinfo=UTC)


def _manifest(deploy: dict[str, Any] | None = None) -> Manifest:
    return Manifest.model_validate(
        {
            "name": "demo-site",
            "description": "t",
            "source": {
                "kind": "github",
                "repo": "acme-labs/demo-site",
                "default_branch": "main",
            },
            "weekly_budget_usd": 25,
            "monthly_budget_usd": 100,
            "owner": "o@example.com",
            "tenant_id": str(A),
            "deploy": deploy or {},
        }
    )


MONITORED = {
    "target": "generic",
    "production_url": PAGES,
    "production_url_source": "deployment",
    "production_url_seen_at": "2026-12-09T20:00:00Z",
}


def _fetch(status: int | None, error: str | None = None) -> Any:
    seen: list[str] = []

    def fetch(url: str, timeout: float) -> SafeResponse:
        seen.append(url)
        return SafeResponse(
            url=url,
            final_url=url,
            status=status,
            body=b"<h1>hello</h1>",
            truncated=False,
            latency_ms=120,
            cert_not_after=CERT_END if status else None,
            error=error,
        )

    fetch.seen = seen  # type: ignore[attr-defined]
    return fetch


class Recorder:
    def __init__(self) -> None:
        self.persisted: list[tuple[str, list[SiteSentryOutcome]]] = []
        self.recorded: list[FoundDeployment] = []

    def persist(self, tenant_id: str, outcomes: list[SiteSentryOutcome], ts: datetime) -> None:
        self.persisted.append((tenant_id, outcomes))

    def record_url(self, tenant_id: UUID, project: str, found: FoundDeployment) -> bool:
        self.recorded.append(found)
        return True


def _run(manifest: Manifest | None, fetch: Any, rec: Recorder, find: Any = None) -> str:
    def no_find(_m: Manifest) -> FoundDeployment | None:
        raise AssertionError("must not look for a deployment when a URL is set")

    return run_tenant_site_sentry(
        A,
        "demo-site",
        load_manifest=lambda _t, _p: manifest,
        find_deployment=find or no_find,
        record_url=rec.record_url,
        fetch=fetch,
        persist=rec.persist,
        now=NOW,
    )


def test_a_monitored_site_is_probed_and_filed_under_the_tenant() -> None:
    rec, fetch = Recorder(), _fetch(200)
    outcome = _run(_manifest(MONITORED), fetch, rec)

    assert outcome == "1 checks ok"
    assert fetch.seen == [PAGES]
    [(tenant, [o])] = rec.persisted
    assert tenant == str(A)
    [sample] = o.samples
    assert sample.ok and sample.check_path == "/"
    assert sample.latency_ms == 120
    assert sample.cert_expires_at == CERT_END


def test_a_down_site_is_a_failing_sample_not_an_error() -> None:
    rec = Recorder()
    outcome = _run(_manifest(MONITORED), _fetch(None, "timed out after 10s"), rec)

    assert outcome == "1 of 1 checks failing (/: timed out after 10s)"
    [(_, [o])] = rec.persisted
    assert not o.samples[0].ok


def test_no_url_finds_the_pages_deployment_records_it_and_probes() -> None:
    rec, fetch = Recorder(), _fetch(200)
    found = FoundDeployment(url=PAGES, seen_at="2026-12-09T15:55:00Z", sha="abc1234")
    outcome = _run(_manifest(), fetch, rec, find=lambda _m: found)

    assert outcome == f"found {PAGES} from a deployment; 1 checks ok"
    assert rec.recorded == [found]
    assert fetch.seen == [PAGES]


def test_no_deployment_yet_probes_nothing() -> None:
    rec, fetch = Recorder(), _fetch(200)
    outcome = _run(_manifest(), fetch, rec, find=lambda _m: None)

    assert outcome == "no URL yet: no successful production deployment found"
    assert fetch.seen == [] and rec.persisted == [] and rec.recorded == []


def test_missing_app_permission_is_an_outcome_not_a_failure() -> None:
    def find(_m: Manifest) -> FoundDeployment | None:
        raise DeploymentsNotReadableError("waiting for the GitHub App's Deployments permission")

    rec = Recorder()
    outcome = _run(_manifest(), _fetch(200), rec, find=find)
    assert outcome == "no URL yet: waiting for the GitHub App's Deployments permission"
    assert rec.persisted == []


def test_an_unusable_deployment_url_is_never_recorded_or_fetched() -> None:
    rec, fetch = Recorder(), _fetch(200)
    found = FoundDeployment(url="http://acme-labs.github.io/", seen_at="x", sha=None)
    outcome = _run(_manifest(), fetch, rec, find=lambda _m: found)

    assert outcome.startswith("no URL yet: deployment URL not usable")
    assert rec.recorded == [] and fetch.seen == []


def test_a_manual_url_on_a_tenant_project_is_not_probed() -> None:
    assert monitored_url(_manifest({**MONITORED, "production_url_source": "manual"})) is None
    assert monitored_url(_manifest(MONITORED)) == PAGES


def test_unknown_project_is_skipped() -> None:
    assert _run(None, _fetch(200), Recorder()) == "skipped: no manifest for demo-site"


def test_handler_passes_tenant_and_project() -> None:
    seen: list[tuple[UUID, str]] = []
    handle = make_site_sentry_handler(run=lambda t, p: seen.append((t, p)) or "1 checks ok")
    job = Job(tenant_id=A, project="demo-site", kind=JobKind.SITE_SENTRY, run_at=NOW)

    assert handle(job) == "1 checks ok"
    assert seen == [(A, "demo-site")]
    with pytest.raises(JobFailedError):
        handle(job.model_copy(update={"project": None}))


# ---- reading deployments from GitHub ------------------------------------------------


def _github(routes: dict[str, Any]) -> GitHubClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body = routes.get(request.url.path)
        if body is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if isinstance(body, int):
            return httpx.Response(body, json={"message": "Resource not accessible"})
        return httpx.Response(200, json=body)

    return GitHubClient(
        token="t", repo="acme-labs/demo-site", transport=httpx.MockTransport(handler)
    )


BASE = "/repos/acme-labs/demo-site/deployments"


def test_latest_pages_deployment_is_found_even_when_marked_inactive() -> None:
    gh = _github(
        {
            BASE: [
                {"id": 3, "environment": "Preview", "sha": "ppp"},
                {"id": 2, "environment": "github-pages", "sha": "abc1234"},
            ],
            f"{BASE}/2/statuses": [
                {
                    "state": "inactive",
                    "environment_url": PAGES,
                    "created_at": "2026-12-09T16:00:00Z",
                },
                {
                    "state": "success",
                    "environment_url": PAGES,
                    "created_at": "2026-12-09T15:55:00Z",
                },
            ],
        }
    )
    assert gh.latest_production_deployment() == (PAGES, "2026-12-09T15:55:00Z", "abc1234")


def test_failed_deployments_are_skipped() -> None:
    gh = _github(
        {
            BASE: [{"id": 5, "environment": "production", "sha": "x"}],
            f"{BASE}/5/statuses": [{"state": "failure", "environment_url": PAGES}],
        }
    )
    assert gh.latest_production_deployment() is None


def test_no_permission_raises_with_the_status() -> None:
    from minions.github.client import GitHubError

    gh = _github({BASE: 403})
    with pytest.raises(GitHubError) as e:
        gh.latest_production_deployment()
    assert e.value.status_code == 403


def test_site_checks_succeed_quietly_but_failures_still_show() -> None:
    from minions.scheduled.worker import QUIET_SUCCESS_KINDS

    # A tick every 10 minutes must not write 144 "done" rows a day (#262).
    assert JobKind.SITE_SENTRY in QUIET_SUCCESS_KINDS
    assert JobKind.PR_SYNC not in QUIET_SUCCESS_KINDS


# ---- named checks with status sets (#309) -------------------------------------

AUTH_CHECKS = {
    **MONITORED,
    "health_checks": [
        {"path": "/", "expect_status": 200},
        {"path": "/api/me", "name": "Guest auth", "expect_status": [401, 403]},
    ],
}


def _fetch_by_fragment(statuses: dict[str, int | None]) -> Any:
    def fetch(url: str, timeout: float) -> SafeResponse:
        status = next((s for frag, s in statuses.items() if frag in url), None)
        return SafeResponse(
            url=url,
            final_url=url,
            status=status,
            body=b"<h1>hello</h1>",
            truncated=False,
            latency_ms=120,
            cert_not_after=CERT_END if status else None,
            error=None if status else "no response",
        )

    return fetch


def test_an_auth_check_accepts_a_rejection_status() -> None:
    rec = Recorder()
    fetch = _fetch_by_fragment({"api/me": 401, "": 200})
    outcome = _run(_manifest(AUTH_CHECKS), fetch, rec)

    assert outcome == "2 checks ok"
    [(_, [o])] = rec.persisted
    assert [(s.check_path, s.ok) for s in o.samples] == [("/", True), ("/api/me", True)]


def test_an_auth_check_fails_when_the_endpoint_answers_200() -> None:
    rec = Recorder()
    fetch = _fetch_by_fragment({"api/me": 200, "": 200})
    outcome = _run(_manifest(AUTH_CHECKS), fetch, rec)

    assert "1 of 2 checks failing" in outcome
    [(_, [o])] = rec.persisted
    auth = next(s for s in o.samples if s.check_path == "/api/me")
    assert not auth.ok
    assert auth.error is not None and "one of [401, 403]" in auth.error


def test_health_check_names_and_status_sets_validate() -> None:
    from minions.models.manifest import HealthCheck

    check = HealthCheck.model_validate(
        {"path": "/api/me", "name": "Guest auth", "expect_status": [401, 403]}
    )
    assert check.name == "Guest auth"
    assert check.expected_statuses() == [401, 403]
    assert HealthCheck(path="/").expected_statuses() == [200]
