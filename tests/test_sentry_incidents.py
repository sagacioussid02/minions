"""Site Sentry incident tests (#532).

A failing health check used to be displayed and forgotten. These tests
pin the incident lifecycle: a single flap opens nothing, a sustained
failure files exactly one auto-approved Decision + Task and emails the
owner once, further failures only update the record, a sustained
recovery resolves it (and cancels the unshipped fix), and an incident
still open after 24h hands its Task to the blocker-aging sweep (#519).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.approval.store import DecisionStore
from minions.models.decision import DecisionStatus, DecisionType
from minions.questions.store import QuestionStore
from minions.scheduled.blocker_escalation import run_blocker_escalation
from minions.scheduled.site_sentry import ProbeSample, SiteSentryOutcome
from minions.sentry.incident_store import SiteIncidentStore
from minions.sentry.incidents import (
    BLOCKED_REASON_PREFIX,
    KIND,
    IncidentDeps,
    sync_site_incident,
)
from minions.tasks.store import TaskStore

T0 = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
TENANT = "11111111-2222-3333-4444-555555555555"
URL = "https://twin.example.com"


def _outcome(*samples: ProbeSample, project: str = "twin") -> SiteSentryOutcome:
    return SiteSentryOutcome(project=project, status="probed", samples=list(samples))


def _fail(check_path: str = "/health") -> ProbeSample:
    return ProbeSample(
        check_path=check_path, ok=False, status_code=404, error="expected 200, got 404"
    )


def _ok(check_path: str = "/health") -> ProbeSample:
    return ProbeSample(check_path=check_path, ok=True, status_code=200, latency_ms=42)


class _Harness:
    def __init__(self, tmp_path: Path, *, tenant_id: str | None = TENANT) -> None:
        self.incidents = SiteIncidentStore(tmp_path / "site_incidents.json")
        self.decisions = DecisionStore(tmp_path / "decisions.json")
        self.tasks = TaskStore(tmp_path / "tasks.json")
        self.questions = QuestionStore(tmp_path / "questions.json")
        self.emails: list[tuple[str, str]] = []
        self.activity: list = []
        self.deps = IncidentDeps(
            store=self.incidents,
            decision_store=self.decisions,
            task_store=self.tasks,
            send=lambda s, b: self.emails.append((s, b)),
            record=lambda e: self.activity.append(e),
            decision_tenant_id=tenant_id,
        )

    def sync(
        self, outcome: SiteSentryOutcome, now: datetime, *, tenant: str = TENANT
    ) -> str | None:
        return sync_site_incident(tenant, "twin", URL, outcome, now, deps=self.deps)

    def state(self, check_path: str = "/health", tenant: str = TENANT):
        return self.incidents.get(tenant, "twin", check_path)


def _open_incident(h: _Harness) -> None:
    h.sync(_outcome(_fail()), T0)
    h.sync(_outcome(_fail()), T0 + timedelta(minutes=10))


def test_single_failure_opens_nothing(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    note = h.sync(_outcome(_fail()), T0)
    assert note is None
    state = h.state()
    assert state is not None and state.status == "tracking"
    assert state.consecutive_failures == 1
    assert h.decisions.list_all() == []
    assert h.tasks.list_all() == []
    assert h.emails == []


def test_sustained_failure_opens_incident_and_files_work(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    _open_incident(h)

    state = h.state()
    assert state is not None and state.status == "open"
    assert state.failure_count == 2
    assert state.first_failed_at == T0
    assert state.opened_at == T0 + timedelta(minutes=10)
    assert state.actual == "expected 200, got 404"

    (decision,) = h.decisions.list_all()
    assert decision.status is DecisionStatus.APPROVED
    assert decision.type is DecisionType.BUG
    assert decision.priority == "p1"
    assert decision.expedited is True
    assert decision.tenant_id == TENANT
    assert decision.proposer_role == "ui_healthchecker"
    extras = decision.model_extra or {}
    assert extras.get("kind") == KIND
    assert extras.get("check_path") == "/health"
    assert str(decision.id) == state.decision_id

    (task,) = h.tasks.list_all()
    assert str(task.decision_id) == str(decision.id)
    assert task.category == "bug"
    assert task.status in ("queued", "unassigned")
    assert task.payload.get("site_incident_id") == str(state.incident_id)
    assert str(task.id) == state.task_id

    (subject, _body) = h.emails[0]
    assert len(h.emails) == 1
    assert "twin" in subject and "/health" in subject
    assert [e.event for e in h.activity] == ["site_incident_opened"]


def test_founder_incident_decision_has_no_tenant(tmp_path: Path) -> None:
    h = _Harness(tmp_path, tenant_id=None)
    h.sync(_outcome(_fail()), T0, tenant="founder")
    h.sync(_outcome(_fail()), T0 + timedelta(minutes=10), tenant="founder")
    (decision,) = h.decisions.list_all()
    assert decision.tenant_id is None


def test_failures_while_open_update_never_duplicate(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    _open_incident(h)
    h.sync(_outcome(_fail()), T0 + timedelta(minutes=20))
    note = h.sync(_outcome(_fail()), T0 + timedelta(minutes=30))

    state = h.state()
    assert state is not None and state.status == "open"
    assert state.failure_count == 4
    assert state.last_failed_at == T0 + timedelta(minutes=30)
    assert note is None  # quiet updates: no new note, no new anything
    assert len(h.decisions.list_all()) == 1
    assert len(h.tasks.list_all()) == 1
    assert len(h.emails) == 1
    assert [e.event for e in h.activity] == ["site_incident_opened"]


def test_flapping_never_opens(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    for i, sample in enumerate([_fail(), _ok(), _fail(), _ok(), _fail()]):
        h.sync(_outcome(sample), T0 + timedelta(minutes=10 * i))
    state = h.state()
    assert state is not None and state.status == "tracking"
    assert h.decisions.list_all() == []


def test_sustained_recovery_resolves_and_cancels_fix(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    _open_incident(h)
    task_id = h.state().task_id

    h.sync(_outcome(_ok()), T0 + timedelta(minutes=20))
    assert h.state().status == "open"  # one pass is not a recovery

    note = h.sync(_outcome(_ok()), T0 + timedelta(minutes=30))
    state = h.state()
    assert state is not None and state.status == "resolved"
    assert state.resolved_at == T0 + timedelta(minutes=30)
    assert state.resolution is not None and "passed 2 probes" in state.resolution
    assert note is not None and "resolved" in note

    task = h.tasks.get(task_id)
    assert task is not None and task.status == "cancelled"
    assert [e.event for e in h.activity] == ["site_incident_opened", "site_incident_resolved"]


def test_new_cycle_after_resolution_files_new_work(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    _open_incident(h)
    first_incident = h.state().incident_id
    h.sync(_outcome(_ok()), T0 + timedelta(minutes=20))
    h.sync(_outcome(_ok()), T0 + timedelta(minutes=30))

    h.sync(_outcome(_fail()), T0 + timedelta(hours=2))
    h.sync(_outcome(_fail()), T0 + timedelta(hours=2, minutes=10))

    state = h.state()
    assert state is not None and state.status == "open"
    assert state.incident_id != first_incident
    assert len(h.decisions.list_all()) == 2
    assert len(h.emails) == 2


def test_checks_are_independent(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    both = _outcome(_fail("/health"), _ok("/"))
    h.sync(both, T0)
    h.sync(both, T0 + timedelta(minutes=10))

    assert h.state("/health").status == "open"
    root = h.state("/")
    assert root is None or root.status == "tracking"
    assert len(h.decisions.list_all()) == 1


def test_no_escalation_before_a_day(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    _open_incident(h)
    task_id = h.state().task_id
    h.sync(_outcome(_fail()), T0 + timedelta(hours=23))
    task = h.tasks.get(task_id)
    assert task is not None and task.status != "blocked"


def test_aged_incident_escalates_through_blocker_sweep(tmp_path: Path) -> None:
    h = _Harness(tmp_path)
    _open_incident(h)
    opened_at = h.state().opened_at
    task_id = h.state().task_id

    note = h.sync(_outcome(_fail()), T0 + timedelta(hours=25))
    assert note is not None and "#519" in note

    task = h.tasks.get(task_id)
    assert task is not None and task.status == "blocked"
    assert str(task.payload.get("blocked_reason", "")).startswith(BLOCKED_REASON_PREFIX)
    # blocked_since is the incident's open time: #519 sees the full age.
    assert task.payload.get("blocked_since") == opened_at.isoformat()
    assert h.state().escalated_at is not None

    # The blocker-aging sweep now owns it: exactly one owner question.
    report = run_blocker_escalation(
        task_store=h.tasks,
        questions_store=h.questions,
        now=T0 + timedelta(hours=25, minutes=5),
    )
    assert report.escalated == 1
    (q,) = h.questions.list_all()
    assert q.project == "twin"

    # A later probe does not re-stamp or duplicate anything.
    h.sync(_outcome(_fail()), T0 + timedelta(hours=26))
    assert len(h.decisions.list_all()) == 1
    assert len(h.questions.list_all()) == 1


def test_store_roundtrip_and_key_isolation(tmp_path: Path) -> None:
    store = SiteIncidentStore(tmp_path / "incidents.json")
    assert store.get(TENANT, "twin", "/health") is None
    h = _Harness(tmp_path)
    h.deps = IncidentDeps(
        store=store,
        decision_store=h.decisions,
        task_store=h.tasks,
        send=h.deps.send,
        record=h.deps.record,
        decision_tenant_id=TENANT,
    )
    _open_incident(h)
    got = store.get(TENANT, "twin", "/health")
    assert got is not None and got.status == "open"
    assert store.get(TENANT, "twin", "/other") is None
    assert store.get("other-tenant", "twin", "/health") is None
    assert len(store.list_all()) == 1
