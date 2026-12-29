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

TID = UUID(T1)


def _ref(pid: str = P1, name: str = "demo") -> ProjectRef:
    return ProjectRef(tenant_id=T1, project_id=pid, name=name)


def _pid(n: int) -> str:
    return f"{n:08d}-2222-4222-8222-222222222222"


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


# ---- the due rule, end to end on a real store -----------------------------------------


def _env(*pids: str) -> dict[str, str]:
    from minions.intelligence.cohort import COHORT

    return {COHORT: ",".join(f"{T1}:{p}" for p in pids)}


class _World:
    """A real JSON store, real refreshes through the K-2 core, a clock, and
    a source per project whose head, roster, direction and access can move."""

    def __init__(self, tmp: Path, checkout: tuple[Path, str], n: int = 1) -> None:
        self.store = IntelligenceStore(tmp / "i.json")
        self.root, self.sha = checkout
        self.t = T0
        self.pids = [_pid(i) for i in range(1, n + 1)]
        self.env = _env(*self.pids)
        self.heads = dict.fromkeys(self.pids, self.sha)
        self.roster = dict.fromkeys(self.pids, "engineer")
        self.direction = dict.fromkeys(self.pids, "d1:v1")
        self.denied: set[str] = set()
        self.off: set[str] = set()
        self.probes: list[str] = []
        self.refreshes: list[str] = []
        self.probe_cost = 0.0
        self.refresh_cost = 0.0

    def now(self) -> datetime:
        return self.t

    def project(self, pid: str) -> Project:
        return Project(_ref(pid, f"p{pid[:8]}"))

    def projects(self) -> list[Project]:
        return [self.project(p) for p in self.pids]

    def source(self, pid: str) -> Any:
        from minions.intelligence.refresh import NoAccess

        if pid in self.denied:
            raise NoAccess("the installation does not include the repository")
        return _Source(self.root, self.heads[pid], roster={"engineer": self.roster[pid]},
                       direction=self.direction[pid])  # fmt: skip

    def probe(self, p: Project, _fence: Any) -> Probe:
        from minions.intelligence.fingerprint import roster_hash

        self.probes.append(p.ref.project_id)
        self.t += timedelta(seconds=self.probe_cost)
        pid = p.ref.project_id
        if pid in self.denied:
            return Probe(None, None, None)
        return Probe(self.heads[pid], roster_hash({"engineer": self.roster[pid]}),
                     self.direction[pid])  # fmt: skip

    def refresh(self, p: Project, due: Due, end: datetime) -> RefreshResult:
        from minions.intelligence.refresh import refresh

        self.refreshes.append(p.ref.project_id)
        self.t += timedelta(seconds=self.refresh_cost)
        return refresh(
            p.ref, reason="catch_up", store=self.store,
            source_for=lambda _r, _f: self.source(p.ref.project_id),
            recheck=lambda _c: None, now=self.now, env=self.env, due_at=due.due_at,
            deadline_seconds=max(1.0, min(300.0, (end - self.t).total_seconds())),
        )  # fmt: skip

    def eligible(self, p: Project) -> bool:
        return p.ref.project_id not in self.off

    def visit(self, **kw: Any) -> Any:
        self.probes, self.refreshes = [], []
        return run_visit(
            self.projects(), store=self.store, probe_for=self.probe, refresh_for=self.refresh,
            eligible=self.eligible, now=self.now, **kw,
        )  # fmt: skip

    def receipts(self, pid: str) -> list[RefreshReceipt]:
        return self.store.refresh_receipts(T1, pid, 1)


def _commit(root: Path) -> str:
    from tests.test_knowledge_refresh_core import _git

    (root / "more.py").write_text("x = 1\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "more")
    return _git(root, "rev-parse", "HEAD")


def test_a_fresh_project_is_not_refreshed_until_it_changes_or_a_day_passes(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo)
    first = w.visit()
    assert [r.outcome for _p, r in first.results] == ["written"]
    w.t += timedelta(hours=1)
    quiet = w.visit()
    assert quiet.results == [] and w.probes == [w.pids[0]]  # probed, not refreshed
    w.t += timedelta(hours=24)
    daily = w.visit()
    assert [r.outcome for _p, r in daily.results] == ["unchanged"]


@pytest.mark.parametrize("change", ["head", "roster", "direction"])
def test_a_change_is_refreshed_at_the_next_visit(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
    change: str,
) -> None:
    w = _World(tmp_path, repo)
    assert w.visit().results
    w.t += timedelta(hours=6)
    pid = w.pids[0]
    if change == "head":
        w.heads[pid] = _commit(w.root)
    elif change == "roster":
        w.roster[pid] = "Alice"
    else:
        w.direction[pid] = "d1:v2"
    out = w.visit()
    assert [r.outcome for _p, r in out.results] == ["written"]


def test_a_current_whose_baseline_does_not_check_out_is_unverified(tmp_path: Path) -> None:
    from minions.intelligence.catchup import local_state

    store = IntelligenceStore(tmp_path / "i.json")
    store.current = lambda *_a: SimpleNamespace(baseline_id="missing")  # type: ignore[method-assign]
    local = local_state(Project(_ref()), store)
    assert local.has_current and not local.verified and local.current_sha is None
    due = due_state(local, None, T0)
    assert isinstance(due, Due) and due.reasons == ("current_unverified",)


def test_turning_a_project_off_mid_visit_stops_its_reads_and_receipts(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo, n=5)
    original = w.probe

    def probe_then_switch_off(p: Project, fence: Any) -> Probe:
        got = original(p, fence)
        w.off.update(w.pids[1:4])  # the owner turns three off after the first probe
        return got

    for pid in w.pids:  # every project fresh and probe-only
        w.heads[pid] = w.sha
    w.visit()
    w.t += timedelta(hours=1)
    w.heads = dict.fromkeys(w.pids, _commit(w.root))  # all moved: all due if probed
    w.probe = probe_then_switch_off  # type: ignore[method-assign]
    out = w.visit()
    turned_off = set(w.pids[1:4])
    assert not turned_off & set(w.probes) - {w.probes[0]}
    assert not turned_off & {pid for pid, _r in out.results}
    for pid in turned_off:
        assert all(r.started_at < w.t - timedelta(minutes=1) or r.reason_code != DEFERRED
                   for r in w.receipts(pid))  # fmt: skip
        assert not [r for r in w.receipts(pid) if r.started_at >= T0 + timedelta(hours=1)]
    assert {pid for pid, _r in out.results} >= {w.pids[4]}  # others keep progressing


def test_denied_access_backs_off_without_probes_or_refresh_slots(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo, n=5)
    w.denied = set(w.pids[:4])
    visits = [w.visit()]
    for _ in range(5):
        w.t += timedelta(hours=6)
        visits.append(w.visit())
    assert all(len(v.results) <= 3 for v in visits)
    healthy = w.pids[4]
    # The failing projects never hold the front: the healthy one is written
    # at the first visit with room, although four denied projects retry.
    assert dict(visits[1].results)[healthy].outcome == "written"
    for pid in w.denied:  # each retry waits out its 1, 2, 4, 8, 24 hour backoff
        tries = [r for r in w.receipts(pid) if r.reason_code == "no_access"]
        assert tries and all(r.outcome == "skipped" for r in tries)
        for n, (a, b) in enumerate(zip(tries, tries[1:], strict=False), start=1):
            assert b.started_at - (a.finished_at or a.started_at) >= backoff_after(n)
    assert visits[-1].backing_off >= 1


def test_a_backing_off_project_is_not_probed(tmp_path: Path, repo: tuple[Path, str]) -> None:  # noqa: F811
    w = _World(tmp_path, repo)
    w.denied = {w.pids[0]}
    w.visit()
    w.t += timedelta(minutes=30)
    out = w.visit()
    assert out.backing_off == 1 and w.probes == [] and w.refreshes == []


def test_a_large_slow_cohort_progresses_and_is_observed_across_visits(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo, n=25)
    w.probe_cost, w.refresh_cost = 30.0, 60.0
    seen: set[str] = set()
    for _ in range(9):  # every project gets written, three at a time
        start = w.t
        out = w.visit()
        assert len(out.results) <= 3 and (w.t - start) <= timedelta(minutes=10)
        w.t += timedelta(hours=6) - (w.t - start)
    assert all(any(r.outcome == "written" for r in w.receipts(p)) for p in w.pids)
    for _ in range(5):  # probes rotate, so every project is observed in turn
        start = w.t
        w.visit()
        seen.update(w.probes, w.refreshes)
        assert (w.t - start) <= timedelta(minutes=10)
        w.t = start + timedelta(hours=6)
    assert seen == set(w.pids)


def test_projects_left_waiting_get_a_durable_owed_time(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo, n=5)
    out = w.visit()
    assert len(out.results) == 3 and len(out.deferred) == 2
    for pid in out.deferred:
        (row,) = w.receipts(pid)
        assert (row.outcome, row.reason_code, row.due_at) == ("skipped", DEFERRED, T0)


def test_overdue_survives_failed_attempts(tmp_path: Path) -> None:
    from minions.intelligence.catchup import local_state

    store = IntelligenceStore(tmp_path / "i.json")
    claim = store.claim_refresh(tenant_id=T1, project_id=P1, generation=1, reason="catch_up",
                                lease_seconds=60, now=T0 - timedelta(hours=6),
                                due_at=T0 - timedelta(hours=30))  # fmt: skip
    assert claim is not None
    store.finish_refresh(claim, outcome="failed", reason_code="unverified",
                         finished_at=T0 - timedelta(hours=6))  # fmt: skip
    local = local_state(Project(_ref()), store)
    due = due_state(local, None, T0)
    assert isinstance(due, Due) and "retry" in due.reasons
    assert due.due_at == T0 - timedelta(hours=30) and due.overdue


def test_backoff_sequence_and_ordering() -> None:
    assert [backoff_after(n) for n in range(1, 8)] == [*BACKOFF, BACKOFF[-1], BACKOFF[-1]]

    def d(pid: str, last: datetime | None) -> Due:
        return Due(Project(_ref(pid)), T0, ("x",), last, False)

    order = oldest_due_first(
        [d(_pid(1), T0 - timedelta(hours=2)), d(_pid(2), None), d(_pid(3), T0 - timedelta(hours=9))]
    )
    assert [x.project.ref.project_id for x in order] == [_pid(2), _pid(3), _pid(1)]


def test_errors_are_results_not_raises(tmp_path: Path) -> None:
    store = IntelligenceStore(tmp_path / "i.json")

    def boom(*_a: Any) -> RefreshResult:
        raise ValueError("token://u:p@x")

    report = run_visit(
        [Project(_ref())], store=store, probe_for=lambda *_a: pytest.fail("no probe"),
        refresh_for=boom, eligible=lambda _p: True, now=lambda: T0,
    )  # fmt: skip
    ((_pid1, result),) = report.results
    assert (result.outcome, result.reason_code) == ("failed", "internal")
    assert "u:p@" not in result.message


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


def test_the_refresh_adapter_gets_only_the_time_the_visit_has_left(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    from datetime import UTC

    from minions.intelligence.live import Canonical, refresh_project

    canonical = Canonical(_ref(), "o/r")
    manifest = SimpleNamespace(tenant_id=T1, name="demo", source=SimpleNamespace(repo="o/r"))
    store = IntelligenceStore(tmp_path / "i.json")
    out = refresh_project(
        manifest, reason="catch_up", dry_run=False, store=store,
        resolve=lambda _m: (canonical, ""),
        source_for=lambda _r, _f: pytest.fail("no source after the visit's end"),
        deadline_at=datetime.now(tz=UTC) - timedelta(seconds=1),
    )  # fmt: skip
    assert (out.outcome, out.reason_code) == ("skipped", "deadline")
    assert store.refresh_receipts(T1, P1, 1) == []


# ---- round 2 (Dot's hold at 26725e8) ------------------------------------------------


def test_a_recorded_owed_time_keeps_a_fresh_project_due(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    from minions.intelligence.catchup import _defer, local_state

    w = _World(tmp_path, repo)
    assert w.visit().results
    w.t += timedelta(hours=1)
    p = w.project(w.pids[0])
    assert due_state(local_state(p, w.store, w.t), None, w.t) is None  # fresh, nothing owed
    owed = Due(p, w.t, ("head_moved",), None, False)
    assert _defer(w.store, owed, w.t)
    w.t += timedelta(hours=6)
    due = due_state(local_state(p, w.store, w.t), None, w.t)
    assert isinstance(due, Due) and "owed" in due.reasons and due.due_at == owed.due_at
    out = w.visit()
    assert [r.outcome for _p, r in out.results] == ["unchanged"]
    w.t += timedelta(hours=1)
    assert due_state(local_state(p, w.store, w.t), None, w.t) is None  # the success cleared it


def test_projects_another_refresh_holds_take_no_slot(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo, n=4)
    for pid in w.pids[:3]:
        assert w.store.claim_refresh(tenant_id=T1, project_id=pid, generation=1, reason="manual",
                                     lease_seconds=900, now=w.t)  # fmt: skip
    out = w.visit()
    assert out.in_flight == 3 and [pid for pid, _r in out.results] == [w.pids[3]]
    assert [r.outcome for _p, r in out.results] == ["written"]
    w.t += timedelta(hours=1)  # the manual claims expire: those projects are due again
    again = w.visit()
    assert {pid for pid, _r in again.results} == set(w.pids[:3]) and again.in_flight == 0


def test_a_claim_race_uses_no_slot(tmp_path: Path, repo: tuple[Path, str]) -> None:  # noqa: F811
    w = _World(tmp_path, repo, n=5)
    original = w.refresh
    raced = w.pids[0]

    def refresh(p: Project, due: Due, end: datetime) -> RefreshResult:
        if p.ref.project_id == raced:
            w.refreshes.append(raced)
            return RefreshResult("skipped", "in_flight", "another refresh holds this project")
        return original(p, due, end)

    w.refresh = refresh  # type: ignore[method-assign]
    out = w.visit()
    written = [pid for pid, r in out.results if r.outcome == "written"]
    assert len(written) == 3 and raced not in written


def test_slow_deferral_receipts_never_take_the_refresh_slots(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo, n=25)
    w.refresh_cost = 60.0
    finish = w.store.finish_refresh

    def slow_finish(*a: Any, **k: Any) -> Any:
        if k.get("reason_code") == DEFERRED:
            w.t += timedelta(seconds=30)
        return finish(*a, **k)

    w.store.finish_refresh = slow_finish  # type: ignore[method-assign]
    for _ in range(2):
        start = w.t
        out = w.visit()
        assert sum(r.outcome == "written" for _p, r in out.results) == 3
        assert out.unrecorded > 0 and (w.t - start) <= timedelta(minutes=10)
        w.t = start + timedelta(hours=6)


def test_a_slow_store_still_leaves_time_to_probe_and_refresh(
    tmp_path: Path,
    repo: tuple[Path, str],  # noqa: F811
) -> None:
    w = _World(tmp_path, repo, n=25)
    w.refresh_cost = 60.0
    while not all(any(r.outcome == "written" for r in w.receipts(p)) for p in w.pids):
        start = w.t
        w.visit()
        w.t = start + timedelta(hours=6)
    current = w.store.current

    def slow_current(*a: Any) -> Any:
        w.t += timedelta(seconds=9)
        return current(*a)

    w.store.current = slow_current  # type: ignore[method-assign]
    changed = w.pids[-1]
    w.roster[changed] = "Alice"
    observed = False
    for _ in range(4):
        start = w.t
        out = w.visit()
        # Every visit still probes and refreshes, inside its ten minutes.
        assert out.probed > 0 and len(out.results) == 3
        assert (w.t - start) <= timedelta(minutes=10)
        observed = observed or changed in w.probes
        w.t = start + timedelta(hours=6)
    assert observed
    # Once seen, the change is owed: refreshed or recorded with its due time.
    rows = [r for r in w.receipts(changed) if r.reason_code == DEFERRED or r.outcome == "written"]
    assert rows and rows[-1].started_at > T0 + timedelta(hours=60)
