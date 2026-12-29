"""company-knowledge K-2 task 2: the reachable catch-up on the proposal_check tick."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from minions.intelligence.catchup import (
    BACKOFF,
    DEFERRED,
    Due,
    Probe,
    Project,
    backoff_after,
    due_state,
    oldest_due_first,
    run_visit,
)
from minions.intelligence.model import RefreshReceipt
from minions.intelligence.refresh import RefreshResult
from minions.intelligence.store import IntelligenceStore
from minions.jobs import Job, JobKind, JobStatus
from minions.jobs.fake import FakeJobStore
from minions.scheduled.scheduler import (
    ProjectInput,
    SchedulerInputs,
    TenantInput,
    materialize_jobs,
)
from minions.scheduled.worker import make_proposal_check_handler
from minions.startup.identity import ProjectRef
from tests.test_knowledge_refresh_core import (  # noqa: F401 - fixtures
    ON,
    T0,
    _Source,
    both,
    repo,
)
from tests.test_knowledge_refresh_core import P as P1
from tests.test_knowledge_refresh_core import T as T1

SHA = "a" * 40
TID = UUID(T1)


def _ref(pid: str = P1, name: str = "demo") -> ProjectRef:
    return ProjectRef(tenant_id=T1, project_id=pid, name=name)


def _pid(n: int) -> str:
    return f"{n:08d}-2222-4222-8222-222222222222"


def _receipt(outcome: str, at: datetime, epoch: int, **kw: Any) -> RefreshReceipt:
    return RefreshReceipt(
        tenant_id=T1, project_id=P1, generation=1, reason="t", epoch=epoch, outcome=outcome,
        started_at=at, lease_expires_at=at, finished_at=at, **kw,
    )  # fmt: skip


def _ok(at: datetime, epoch: int = 1) -> RefreshReceipt:
    return _receipt("written", at, epoch, roster_hash="r", direction_revision="d")


PROBE = Probe(SHA, "r", "d")


# ---- the scheduler branch --------------------------------------------------------------


def _materialize(store: FakeJobStore, *, pending: int | None, knowledge: int, now: datetime) -> Any:
    inputs = SchedulerInputs(
        projects=[
            ProjectInput(
                tenant_id=TID, project="p", created_at=now, pending_proposal_sprint=pending
            )
        ],
        tenants=[TenantInput(tenant_id=TID, knowledge_projects=knowledge)],
    )
    return materialize_jobs(store, inputs, now)


def _checks(store: FakeJobStore) -> list[Job]:
    return [j for j in store.all() if j.kind == JobKind.PROPOSAL_CHECK]


def test_an_idle_cohort_tenant_gets_a_refresh_only_visit() -> None:
    store = FakeJobStore()
    _materialize(store, pending=None, knowledge=1, now=T0)
    (job,) = _checks(store)
    assert job.payload.get("knowledge_refresh") is True
    _materialize(store, pending=None, knowledge=1, now=T0)
    assert len(_checks(store)) == 1  # idempotent, same dedupe key


def test_tenants_outside_the_cohort_are_unchanged() -> None:
    idle = FakeJobStore()
    _materialize(idle, pending=None, knowledge=0, now=T0)
    assert _checks(idle) == []
    waiting = FakeJobStore()
    _materialize(waiting, pending=3, knowledge=0, now=T0)
    (job,) = _checks(waiting)
    assert "knowledge_refresh" not in job.payload


def test_a_pending_proposal_and_the_cohort_share_one_visit() -> None:
    store = FakeJobStore()
    _materialize(store, pending=3, knowledge=1, now=T0)
    (job,) = _checks(store)
    assert job.payload.get("knowledge_refresh") is True


def test_a_visit_queued_before_the_cohort_gets_the_flag_and_keeps_its_time() -> None:
    store = FakeJobStore()
    later = T0 + timedelta(hours=1)  # already due when the scheduler looks: kept
    store.enqueue(
        Job(tenant_id=TID, project=None, kind=JobKind.PROPOSAL_CHECK, run_at=later,
            dedupe_key=f"{TID}:proposal_check", payload={"source": "scheduler"}, created_at=T0)
    )  # fmt: skip
    _materialize(store, pending=3, knowledge=1, now=T0 + timedelta(hours=1))
    (job,) = _checks(store)
    assert job.payload.get("knowledge_refresh") is True and job.run_at == later


def test_the_visit_recurs_every_six_hours() -> None:
    store = FakeJobStore()
    _materialize(store, pending=None, knowledge=1, now=T0)
    (claimed,) = store.claim_due(worker_id="w", now=T0)
    store.complete(claimed.id, worker_id="w", outcome="ok", now=T0)
    _materialize(store, pending=None, knowledge=1, now=T0 + timedelta(minutes=5))
    pending = [j for j in _checks(store) if j.status == JobStatus.PENDING]
    assert len(pending) == 1 and pending[0].run_at == claimed.run_at + timedelta(hours=6)
    assert pending[0].payload.get("knowledge_refresh") is True


# ---- the handler's two branches --------------------------------------------------------


def _job(**payload: Any) -> Job:
    return Job(tenant_id=TID, project=None, kind=JobKind.PROPOSAL_CHECK, run_at=T0,
               dedupe_key="k", payload={"source": "scheduler", **payload}, created_at=T0)  # fmt: skip


def _handler(calls: list[str], *, pending: bool, check_raises: bool = False,
             catch_up_raises: bool = False) -> Any:  # fmt: skip
    def check(_t: UUID) -> str:
        calls.append("check")
        if check_raises:
            raise RuntimeError("proposal")
        return "proposals: 1 re-checked"

    def has_pending(_t: UUID) -> bool:
        calls.append("has_pending")
        return pending

    def catch_up(_t: UUID) -> str:
        calls.append("catch_up")
        if catch_up_raises:
            raise RuntimeError("refresh")
        return "knowledge refresh: 1 due"

    return make_proposal_check_handler(check=check, has_pending=has_pending, catch_up=catch_up)


def test_an_unflagged_visit_is_handled_exactly_as_before() -> None:
    calls: list[str] = []
    assert _handler(calls, pending=False)(_job()) == "proposals: 1 re-checked"
    assert calls == ["check"]


def test_a_refresh_only_visit_does_no_proposal_work() -> None:
    calls: list[str] = []
    assert _handler(calls, pending=False)(_job(knowledge_refresh=True)) == (
        "knowledge refresh: 1 due"
    )
    assert calls == ["has_pending", "catch_up"]


def test_both_branches_run_proposal_first() -> None:
    calls: list[str] = []
    out = _handler(calls, pending=True)(_job(knowledge_refresh=True))
    assert calls == ["has_pending", "check", "catch_up"]
    assert out == "proposals: 1 re-checked; knowledge refresh: 1 due"


def test_a_refresh_failure_never_changes_the_proposal_outcome() -> None:
    calls: list[str] = []
    out = _handler(calls, pending=True, catch_up_raises=True)(_job(knowledge_refresh=True))
    assert out is not None and out.startswith("proposals: 1 re-checked")
    assert "knowledge refresh failed (RuntimeError)" in out


def test_a_proposal_failure_still_runs_the_refresh_and_keeps_its_failure() -> None:
    calls: list[str] = []
    with pytest.raises(RuntimeError, match="proposal"):
        _handler(calls, pending=True, check_raises=True)(_job(knowledge_refresh=True))
    assert calls[-1] == "catch_up"


def test_a_handler_without_the_refresh_branch_ignores_the_flag() -> None:
    seen: list[UUID] = []
    handler = make_proposal_check_handler(check=lambda t: seen.append(t) or "x")  # type: ignore[func-returns-value]
    handler(_job(knowledge_refresh=True))
    assert seen == [TID]


# ---- the due rule ----------------------------------------------------------------------


def _due(receipts: list[RefreshReceipt], *, current: str | None = SHA, probe: Probe = PROBE,
         now: datetime = T0) -> Due | None:  # fmt: skip
    return due_state(Project(_ref()), receipts, current, current is not None, probe, now)


def test_no_baseline_is_due() -> None:
    got = _due([], current=None)
    assert got is not None and got.reasons == ("no_baseline",) and got.last_success is None


def test_a_fresh_unchanged_project_is_not_due() -> None:
    assert _due([_ok(T0 - timedelta(hours=1))]) is None


@pytest.mark.parametrize(
    ("probe", "reason"),
    [
        (Probe("b" * 40, "r", "d"), "head_moved"),
        (Probe(None, "r", "d"), "head_unknown"),
        (Probe(SHA, "r2", "d"), "roster_changed"),
        (Probe(SHA, "r", "d2"), "direction_changed"),
    ],
)
def test_a_change_makes_the_project_due(probe: Probe, reason: str) -> None:
    got = _due([_ok(T0 - timedelta(hours=1))], probe=probe)
    assert got is not None and got.reasons == (reason,) and not got.overdue


def test_a_day_old_success_is_due_from_its_daily_time() -> None:
    got = _due([_ok(T0 - timedelta(hours=31))])
    assert got is not None and got.reasons == ("daily",)
    assert got.due_at == T0 - timedelta(hours=7) and got.overdue


def test_a_failure_backs_off_one_two_four_eight_then_a_day() -> None:
    assert [backoff_after(n) for n in range(1, 8)] == [*BACKOFF, BACKOFF[-1], BACKOFF[-1]]
    base = [_ok(T0 - timedelta(hours=40))]
    fails = [_receipt("failed", T0 - timedelta(minutes=30), 2)]
    assert _due(base + fails) is None  # 1 hour has not passed
    fails = [_receipt("failed", T0 - timedelta(hours=1, minutes=1), 2)]
    got = _due(base + fails)
    assert got is not None and "retry" in got.reasons
    three = [_receipt("failed", T0 - timedelta(hours=h), e) for e, h in ((2, 9), (3, 6), (4, 3))]
    assert _due(base + three) is None  # the third failure waits 4 hours


def test_a_success_resets_the_backoff() -> None:
    rows = [
        _receipt("failed", T0 - timedelta(hours=3), 1),
        _ok(T0 - timedelta(hours=2), 2),
    ]
    assert _due(rows) is None


def test_a_deferral_carries_its_earlier_due_time_and_overdue() -> None:
    deferred = _receipt(
        "skipped", T0 - timedelta(hours=7), 2, reason_code=DEFERRED,
        due_at=T0 - timedelta(hours=7),
    )  # fmt: skip
    got = _due([_ok(T0 - timedelta(hours=8)), deferred], probe=Probe("b" * 40, "r", "d"))
    assert got is not None and got.due_at == T0 - timedelta(hours=7) and got.overdue


def test_never_refreshed_first_then_the_oldest_success() -> None:
    def d(pid: str, last: datetime | None) -> Due:
        return Due(Project(_ref(pid)), T0, ("x",), last, False)

    order = oldest_due_first(
        [d(_pid(1), T0 - timedelta(hours=2)), d(_pid(2), None), d(_pid(3), T0 - timedelta(hours=9))]
    )
    assert [x.project.ref.project_id for x in order] == [_pid(2), _pid(3), _pid(1)]


# ---- one visit -------------------------------------------------------------------------


class _Clock:
    def __init__(self, step: float = 0.0) -> None:
        self.t, self.step = T0, step

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=self.step)
        return self.t


def _projects(n: int) -> list[Project]:
    return [Project(_ref(_pid(i), f"p{i}")) for i in range(1, n + 1)]


def test_a_visit_takes_three_oldest_due_and_records_the_rest(tmp_path: Path) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    seen: list[str] = []

    def refresh_for(p: Project, due: Due, seconds: float) -> RefreshResult:
        seen.append(p.ref.project_id)
        assert seconds <= 300
        return RefreshResult("written", None)

    report = run_visit(
        _projects(5), store=store, probe_for=lambda _p, _f: PROBE, refresh_for=refresh_for,
        now=_Clock(),
    )  # fmt: skip
    assert len(seen) == 3 and report.due == 5
    assert len(report.deferred) == 2
    for pid in report.deferred:
        (row,) = store.refresh_receipts(T1, pid, 1)
        assert (row.outcome, row.reason_code, row.due_at) == ("skipped", DEFERRED, T0)
    assert "deferred 2" in report.summary()


def test_the_visit_deadline_stops_new_refreshes(tmp_path: Path) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    clock = _Clock()
    seen: list[float] = []

    def refresh_for(p: Project, due: Due, seconds: float) -> RefreshResult:
        seen.append(seconds)
        clock.t += timedelta(seconds=290)
        return RefreshResult("written", None)

    report = run_visit(
        _projects(3), store=store, probe_for=lambda _p, _f: PROBE, refresh_for=refresh_for,
        now=clock,
    )  # fmt: skip
    assert seen == [300.0, 300.0] and len(report.deferred) == 1


def test_no_due_project_means_no_refresh_and_no_write(tmp_path: Path) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    report = run_visit(
        [], store=store, probe_for=lambda _p, _f: PROBE,
        refresh_for=lambda *_a: pytest.fail("no refresh"),
    )  # fmt: skip
    assert report.due == 0 and report.results == []


def test_probe_and_refresh_errors_are_results_not_raises(tmp_path: Path) -> None:
    store = IntelligenceStore(tmp_path / "i.json")

    def probe(_p: Project, _f: Any) -> Probe:
        raise OSError("token://u:p@x")

    def boom(*_a: Any) -> RefreshResult:
        raise ValueError("bad")

    report = run_visit(_projects(1), store=store, probe_for=probe, refresh_for=boom, now=_Clock())
    ((_pid1, result),) = report.results
    assert (result.outcome, result.reason_code) == ("failed", "internal")
    assert all("u:p@" not in p for p in report.problems)


def test_a_backing_off_project_is_counted_and_left_alone(tmp_path: Path) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    claim = store.claim_refresh(tenant_id=T1, project_id=_pid(1), generation=1, reason="t",
                                lease_seconds=60, now=T0 - timedelta(minutes=10))  # fmt: skip
    assert claim is not None
    store.finish_refresh(claim, outcome="failed", reason_code="no_access",
                         finished_at=T0 - timedelta(minutes=9))  # fmt: skip
    report = run_visit(
        _projects(1), store=store, probe_for=lambda _p, _f: PROBE,
        refresh_for=lambda *_a: pytest.fail("backing off"), now=_Clock(),
    )  # fmt: skip
    assert report.backing_off == 1 and report.due == 0


# ---- the receipt records due time and overdue -----------------------------------------


def test_the_refresh_receipt_records_due_at_and_overdue(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    from minions.intelligence.refresh import refresh

    store = IntelligenceStore(tmp_path / "i.json")
    out = refresh(
        _ref(), reason="catch_up", store=store, source_for=lambda _r, _f: _Source(*repo),
        recheck=lambda _c: None, now=lambda: T0, env=ON, due_at=T0 - timedelta(hours=7),
    )  # fmt: skip
    assert out.outcome == "written"
    (row,) = store.refresh_receipts(T1, P1, 1)
    assert row.due_at == T0 - timedelta(hours=7) and row.overdue is True


def test_both_backends_store_due_at_and_overdue(both: Any) -> None:  # noqa: F811
    store = both
    due = T0 - timedelta(hours=1)
    claim = store.claim_refresh(tenant_id=T1, project_id=P1, generation=1, reason="catch_up",
                                lease_seconds=60, now=T0, due_at=due, overdue=False)  # fmt: skip
    assert claim is not None
    store.finish_refresh(claim, outcome="skipped", reason_code=DEFERRED, finished_at=T0)
    (row,) = store.refresh_receipts(T1, P1, 1)
    assert (row.due_at, row.overdue, row.reason_code) == (due, False, DEFERRED)


# ---- the tenant's enabled projects -----------------------------------------------------


def test_only_this_tenants_cohort_projects_are_visited() -> None:
    from minions.intelligence.cohort import COHORT
    from minions.intelligence.live import Canonical, enabled_tenant_projects

    other_tenant = "33333333-3333-4333-8333-333333333333"
    manifests = {
        "a": SimpleNamespace(tenant_id=T1, name="in"),
        "b": SimpleNamespace(tenant_id=T1, name="out"),
        "c": SimpleNamespace(tenant_id=other_tenant, name="in"),
    }
    ids = {"in": _pid(1), "out": _pid(2)}

    def resolve(m: Any) -> tuple[Canonical | None, str]:
        return Canonical(ProjectRef(tenant_id=m.tenant_id, project_id=ids[m.name], name=m.name),
                         "o/r"), ""  # fmt: skip

    env = {COHORT: f"{T1}:{_pid(1)},{T1}:{_pid(9)}"}
    found, missing = enabled_tenant_projects(T1, manifests=manifests, resolve=resolve, env=env)
    assert [p.ref.project_id for p in found] == [_pid(1)] and missing == [_pid(9)]
    assert enabled_tenant_projects(T1, manifests=manifests, resolve=resolve, env={}) == ([], [])
