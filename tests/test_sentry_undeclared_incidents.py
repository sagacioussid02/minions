"""Site Sentry incidents for checks removed from the manifest.

An open incident steps only when its check is probed. A check dropped
from the manifest's declared ``health_checks`` is never probed again, so
its incident could neither pass nor fail its way closed — twin's
``/health`` incident sat open (and HQ kept rendering the project
"Failing" from its last sample) after the manifest removed the check.

These tests pin the repair: when a sync carries the manifest's declared
set, open incidents for checks outside it resolve themselves (and their
unshipped fix Task is cancelled, exactly as on a passing resolution);
incidents for declared checks are untouched; and a sync without a
declared set (``None`` — no manifest in hand) resolves nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.approval.store import DecisionStore
from minions.scheduled.site_sentry import ProbeSample, SiteSentryOutcome
from minions.sentry.incident_store import SiteIncidentStore
from minions.sentry.incidents import IncidentDeps, sync_site_incident
from minions.tasks.store import TaskStore

T0 = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
TENANT = "11111111-2222-3333-4444-555555555555"
URL = "https://twin.example.com"


def _outcome(*samples: ProbeSample, project: str = "twin") -> SiteSentryOutcome:
    return SiteSentryOutcome(project=project, status="probed", samples=list(samples))


def _fail(check_path: str) -> ProbeSample:
    return ProbeSample(
        check_path=check_path, ok=False, status_code=404, error="expected 200, got 404"
    )


def _ok(check_path: str) -> ProbeSample:
    return ProbeSample(check_path=check_path, ok=True, status_code=200, latency_ms=42)


class _Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.incidents = SiteIncidentStore(tmp_path / "site_incidents.json")
        self.decisions = DecisionStore(tmp_path / "decisions.json")
        self.tasks = TaskStore(tmp_path / "tasks.json")
        self.emails: list[tuple[str, str]] = []
        self.activity: list = []
        self.deps = IncidentDeps(
            store=self.incidents,
            decision_store=self.decisions,
            task_store=self.tasks,
            send=lambda s, b: self.emails.append((s, b)),
            record=lambda e: self.activity.append(e),
            decision_tenant_id=TENANT,
        )

    def sync(
        self,
        outcome: SiteSentryOutcome,
        now: datetime,
        *,
        project: str = "twin",
        tenant: str = TENANT,
        declared: list[str] | None = None,
    ) -> str | None:
        return sync_site_incident(
            tenant, project, URL, outcome, now, deps=self.deps, declared_paths=declared
        )

    def state(self, check_path: str, *, project: str = "twin", tenant: str = TENANT):
        return self.incidents.get(tenant, project, check_path)

    def open_incident(self, check_path: str, *, project: str = "twin") -> None:
        out = _outcome(_fail(check_path), project=project)
        self.sync(out, T0, project=project)
        self.sync(out, T0 + timedelta(minutes=10), project=project)
        state = self.state(check_path, project=project)
        assert state is not None and state.status == "open"


def test_removed_check_incident_resolves_on_sync(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    h.open_incident("/health")
    task_id = h.state("/health").task_id

    # The manifest now declares only "/"; the sync probes it (passing) and
    # carries the declared set. /health produces no sample this tick.
    note = h.sync(_outcome(_ok("/")), T0 + timedelta(minutes=20), declared=["/"])

    state = h.state("/health")
    assert state is not None and state.status == "resolved"
    assert state.resolved_at == T0 + timedelta(minutes=20)
    assert state.resolution is not None and "no longer probed" in state.resolution
    assert note is not None and "no longer declared" in note

    # The unshipped fix is moot — cancelled, as on a passing resolution.
    task = h.tasks.get(task_id)
    assert task is not None and task.status == "cancelled"

    resolved = [e for e in h.activity if e.event == "site_incident_resolved"]
    assert len(resolved) == 1
    assert resolved[0].extra.get("check_path") == "/health"
    assert resolved[0].extra.get("undeclared") is True
    # No new work, no new email: the incident closed itself.
    assert len(h.decisions.list_all()) == 1
    assert len(h.emails) == 1


def test_declared_check_incident_is_untouched(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    h.open_incident("/health")
    h.open_incident("/api")

    note = h.sync(
        _outcome(_fail("/api")),
        T0 + timedelta(minutes=20),
        declared=["/", "/api"],
    )

    # /api is still declared and still failing: its incident stays open
    # and keeps counting failures.
    api = h.state("/api")
    assert api is not None and api.status == "open"
    assert api.failure_count == 3
    # /health is gone from the manifest: resolved by the same sync.
    health = h.state("/health")
    assert health is not None and health.status == "resolved"
    assert note is not None and "/health" in note and "/api" not in note
    assert len(h.decisions.list_all()) == 2  # nothing new filed


def test_no_declared_set_resolves_nothing(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    h.open_incident("/health")

    # A sync without a manifest in hand (declared_paths=None) must not
    # treat an unsampled check as removed.
    note = h.sync(_outcome(_ok("/")), T0 + timedelta(minutes=20))

    state = h.state("/health")
    assert state is not None and state.status == "open"
    assert note is None
    assert [e.event for e in h.activity] == ["site_incident_opened"]


def test_other_projects_and_tenants_are_untouched(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    h.open_incident("/health", project="other")
    other_tenant = "99999999-8888-7777-6666-555555555555"
    out = _outcome(_fail("/health"))
    h.sync(out, T0, tenant=other_tenant)
    h.sync(out, T0 + timedelta(minutes=10), tenant=other_tenant)

    # twin's sync carries a declared set without /health, but neither the
    # other project's nor the other tenant's incident is twin's to close.
    h.sync(_outcome(_ok("/")), T0 + timedelta(minutes=20), declared=["/"])

    assert h.state("/health", project="other").status == "open"
    assert h.state("/health", tenant=other_tenant).status == "open"
