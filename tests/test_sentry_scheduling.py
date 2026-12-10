"""#262 chunk 3: one Site Sentry job per tenant GitHub project.

With a deployment-sourced URL it probes every 10 minutes; without one it
looks for a deployment every 6 hours (the review of #263: a project that
deployed before the webhook could fire must still get found).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from minions.jobs import Job, JobKind
from minions.jobs.fake import FakeJobStore
from minions.jobs.models import site_sentry_key
from minions.scheduled.scheduler import (
    ProjectInput,
    SchedulerInputs,
    materialize_jobs,
    sentry_repo,
    sentry_url,
)

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
CREATED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 9, 21, 0, tzinfo=UTC)
PAGES = "https://minionsy.github.io/hello-minions/"


def _project(**overrides: Any) -> ProjectInput:
    base: dict[str, Any] = {
        "tenant_id": A,
        "project": "hello-minions",
        "created_at": CREATED,
        "sentry_repo": "minionsy/hello-minions",
    }
    base.update(overrides)
    return ProjectInput(**base)


def _sentry(store: FakeJobStore) -> list[Job]:
    return [j for j in store.all() if j.kind == JobKind.SITE_SENTRY and j.is_active]


def _finish(store: FakeJobStore, at: datetime) -> None:
    (job,) = _sentry(store)
    store.reschedule(job.id, at)
    for claimed in store.claim_due(worker_id="w", now=at, limit=50):
        if claimed.id == job.id:
            store.complete(claimed.id, now=at)
        else:
            store.defer(claimed.id, claimed.run_at, reason="test")


def test_a_github_project_without_a_url_gets_a_discovery_run_at_once() -> None:
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(projects=[_project()]), NOW)

    (job,) = _sentry(store)
    assert job.run_at == NOW
    assert job.project == "hello-minions"
    assert job.max_attempts == 1
    assert job.dedupe_key == site_sentry_key(A, "hello-minions")


def test_without_a_url_it_looks_again_in_six_hours() -> None:
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(projects=[_project()]), NOW)
    _finish(store, NOW)
    materialize_jobs(store, SchedulerInputs(projects=[_project()]), NOW + timedelta(minutes=1))

    (job,) = _sentry(store)
    assert job.run_at == NOW + timedelta(hours=6)


def test_with_a_url_it_probes_every_ten_minutes() -> None:
    store = FakeJobStore()
    p = _project(sentry_url=PAGES)
    materialize_jobs(store, SchedulerInputs(projects=[p]), NOW)
    _finish(store, NOW)
    materialize_jobs(store, SchedulerInputs(projects=[p]), NOW + timedelta(minutes=1))

    (job,) = _sentry(store)
    assert job.run_at == NOW + timedelta(minutes=10)


def test_finding_a_url_pulls_the_six_hour_job_forward() -> None:
    store = FakeJobStore()
    materialize_jobs(store, SchedulerInputs(projects=[_project()]), NOW)
    _finish(store, NOW)  # the discovery run found and recorded the URL
    materialize_jobs(
        store, SchedulerInputs(projects=[_project(sentry_url=PAGES)]), NOW + timedelta(minutes=1)
    )

    (job,) = _sentry(store)
    assert job.run_at == NOW + timedelta(minutes=10)


def test_no_repo_no_sentry_job_and_reruns_are_idempotent() -> None:
    store = FakeJobStore()
    inputs = SchedulerInputs(projects=[_project(sentry_repo=None), _project(project="other")])
    materialize_jobs(store, inputs, NOW)
    materialize_jobs(store, inputs, NOW)

    assert [j.project for j in _sentry(store)] == ["other"]


def test_repo_and_url_read_from_the_stored_manifest() -> None:
    gh = {"source": {"kind": "github", "repo": "minionsy/hello-minions"}}
    assert sentry_repo(gh) == "minionsy/hello-minions"
    assert sentry_repo({"source": {"kind": "local", "path": "/x"}}) is None
    assert sentry_repo({"source": {"kind": "github", "repo": "TBD"}}) is None
    assert sentry_repo({}) is None

    dep = {"production_url": PAGES, "production_url_source": "deployment"}
    assert sentry_url({"deploy": dep}) == PAGES
    # A typed-in (manual) URL, a plain-http one, or none: never probed.
    assert sentry_url({"deploy": {**dep, "production_url_source": "manual"}}) is None
    assert sentry_url({"deploy": {**dep, "production_url": "http://x.example/"}}) is None
    assert sentry_url({"deploy": None}) is None
