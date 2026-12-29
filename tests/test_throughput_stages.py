"""#751 T-1a: the read-only stage read (openspec throughput-value)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from minions.throughput.load import read_snapshot
from minions.throughput.stages import (
    CLASSES,
    Deploy,
    Order,
    PassClaim,
    Plan,
    Run,
    build_chains,
    render,
)

T, T2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
P = "go-tally"
A = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
NOW = A + timedelta(days=1)


def h(n: float) -> datetime:
    return A + timedelta(hours=n)


def plan(d: str = "d1", status: str = "approved", at: datetime | None = A, **kw: Any) -> Plan:
    return Plan(d, kw.get("tenant", T), kw.get("project", P), status, at)


def order(task: str, d: str = "d1", **kw: Any) -> Order:
    return Order(task, d, kw.get("tenant", T), kw.get("project", P))


def run(task: str | None, d: str = "d1", **kw: Any) -> Run:
    base: dict[str, Any] = {"tenant_id": T, "project": P, "completed_at": h(1)}
    base.update(kw)
    return Run(decision_id=d, task_id=task, **base)


def report(**kw: Any) -> Any:
    args: dict[str, Any] = {
        "plans": [plan()], "orders": [order("o1")], "runs": [], "claims": [], "deploys": [],
        "release_by_project": {(T, P): "required"}, "as_of": NOW, "scope": "test",
    }  # fmt: skip
    args.update(kw)
    return build_chains(**args)


def stage(rep: Any, name: str, i: int = 0) -> Any:
    return rep.chains[i].stages[name]


def test_a_merged_order_measures_each_authoritative_span() -> None:
    rep = report(
        runs=[run("o1", pr_number=7, pr_state="merged", merged_at=h(3))],
        claims=[PassClaim(T, P, h(0.5))],
    )
    assert stage(rep, "queue").seconds == 1800
    assert stage(rep, "to_crew_ready").seconds == 3600
    assert stage(rep, "crew_ready_to_merge").seconds == 2 * 3600
    assert stage(rep, "approval_to_merge").seconds == 3 * 3600
    assert rep.chains[0].merge_proof == "time_only"
    # No merge SHA, so no deploy can be joined: release is unknown, never zero.
    assert stage(rep, "release").state == "unknown"
    assert rep.stats("release")["n"] == 0


def test_a_sibling_pr_that_never_merged_does_not_lend_its_time() -> None:
    rep = report(
        runs=[
            run("o1", pr_number=5, pr_state="closed", completed_at=h(1)),
            run("o1", pr_number=6, pr_state="merged", completed_at=h(4), merged_at=h(5)),
        ]
    )
    ch = rep.chains[0]
    assert ch.pr_number == 6
    assert stage(rep, "crew_ready_to_merge").seconds == 3600


def test_two_orders_sharing_one_pr_count_one_merge() -> None:
    rep = report(
        orders=[order("o1"), order("o2")],
        runs=[
            run("o1", pr_number=7, pr_state="merged", merged_at=h(3)),
            run("o2", pr_number=7, pr_state="merged", merged_at=h(3)),
        ],
    )
    assert len(rep.chains) == 2 and rep.merges() == 1 and rep.shared_prs == 1


def test_impossible_chronology_is_invalid_and_left_out() -> None:
    rep = report(
        orders=[order("o1"), order("o2")],
        runs=[
            run("o1", pr_number=7, pr_state="merged", completed_at=h(2), merged_at=h(1)),
            run("o2", pr_number=8, pr_state="merged", completed_at=h(-2), merged_at=h(-1)),
        ],
    )
    assert {ch.invalid for ch in rep.chains} == {
        "merged before the attempt that opened it completed",
        "crew-ready before approval",
    }
    assert rep.counts("approval_to_merge")["invalid"] == 2
    assert rep.stats("approval_to_merge")["n"] == 0


def test_runs_join_only_on_tenant_project_decision_and_order() -> None:
    rep = report(
        runs=[
            run("o1", tenant_id=T2, pr_number=7, pr_state="merged", merged_at=h(3)),
            run("o1", project="other", pr_number=8, pr_state="merged", merged_at=h(3)),
            run(None, pr_number=9, pr_state="merged", merged_at=h(3)),
            run("o1", dry_run=True, pr_number=10, pr_state="merged", merged_at=h(3)),
        ]
    )
    assert rep.chains[0].pr_number is None
    assert stage(rep, "to_crew_ready").state == "censored"


def test_a_plan_from_another_tenant_or_project_never_joins() -> None:
    rep = report(
        plans=[plan(), plan("d2", tenant=T2)],
        orders=[order("o1"), order("o9", "d2", tenant=T), order("o8", "d1", project="x")],
    )
    assert [c.task_id for c in rep.chains] == ["o1"]


def test_unmerged_and_unfinished_are_censored_not_zero() -> None:
    rep = report(runs=[run("o1", pr_number=7, pr_state="open")])
    assert stage(rep, "crew_ready_to_merge").state == "censored"
    assert stage(rep, "release").state == "censored"
    assert rep.chains[0].intervals["pending"] > 0


def test_queue_uses_the_first_pass_after_approval_that_came_before_the_work() -> None:
    before, after_work = PassClaim(T, P, h(-1)), PassClaim(T, P, h(2))
    rep = report(runs=[run("o1", pr_number=7)], claims=[before, after_work])
    assert stage(rep, "queue").state == "censored"
    other_project = PassClaim(T, "other", h(0.25))
    rep2 = report(runs=[run("o1", pr_number=7)], claims=[other_project])
    assert stage(rep2, "queue").state == "censored"


def test_release_needs_a_healthy_production_deploy_of_the_exact_merge_sha() -> None:
    merged = run("o1", pr_number=7, pr_state="merged", merged_at=h(3), merge_sha="m7")
    ok = Deploy(T, P, "m7", "healthy", "production", h(4))
    assert stage(report(runs=[merged], deploys=[ok]), "release").seconds == 3600
    for bad in (
        Deploy(T, P, "m7", "failed", "production", h(4)),
        Deploy(T, P, "m7", "unhealthy", "production", h(4)),
        Deploy(T, P, "m7", "abandoned", "production", h(4)),
        Deploy(T, P, "m7", "healthy", "preview", h(4)),
        Deploy(T, P, "head-sha", "healthy", "production", h(4)),
        Deploy(T2, P, "m7", "healthy", "production", h(4)),
        Deploy(T, P, "m7", "healthy", "production", None),
    ):
        assert stage(report(runs=[merged], deploys=[bad]), "release").state == "unknown"


def test_release_is_not_applicable_for_a_project_that_does_not_deploy() -> None:
    rep = report(
        runs=[run("o1", pr_number=7, pr_state="merged", merged_at=h(3))],
        release_by_project={(T, P): "not_applicable"},
    )
    assert stage(rep, "release").state == "not_applicable"
    assert stage(rep, "approval_to_merge").state == "measured"


def test_taskless_and_ended_plans_are_their_own_categories() -> None:
    rep = report(
        plans=[plan(), plan("d2"), plan("d3", status="timed_out", at=None)],
        orders=[order("o1")],
    )
    assert rep.taskless_plans == 1 and rep.ended_without_running == 1
    assert len(rep.chains) == 1


def test_the_disjoint_split_sums_to_the_span_and_never_invents_a_class() -> None:
    rep = report(
        runs=[run("o1", pr_number=7, pr_state="merged", merged_at=h(3))],
        claims=[PassClaim(T, P, h(0.5))],
    )
    iv = rep.chains[0].intervals
    assert set(iv) == set(CLASSES)
    assert iv["waiting"] == 1800 and iv["unknown"] == 2.5 * 3600
    assert sum(iv.values()) == stage(rep, "approval_to_merge").seconds
    assert iv["active"] == iv["attempt_failed"] == iv["retry_wait"] == iv["owner_held"] == 0


def test_render_states_its_cohort_and_counts() -> None:
    lines = render(report(runs=[run("o1", pr_number=7, pr_state="merged", merged_at=h(3))]))
    assert lines[0].startswith("Stage read for test")
    assert any(ln.startswith("release:") and "unknown 1" in ln for ln in lines)
    assert "not delivery proof" in lines[-1]


class _Cur:
    """Records every statement and returns empty rows."""

    def __init__(self) -> None:
        self.sql: list[tuple[str, tuple[Any, ...]]] = []
        self._rows: list[Any] = []

    def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        self.sql.append((sql, tuple(args)))
        self._rows = [(NOW,)] if sql == "SELECT now()" else []

    def fetchone(self) -> Any:
        return self._rows[0]

    def fetchall(self) -> list[Any]:
        return self._rows


def test_the_read_is_one_snapshot_scoped_to_tenant_and_project_everywhere() -> None:
    cur = _Cur()
    rep = read_snapshot(cur, tenant=T, project=P, days=7)
    assert cur.sql[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
    reads = [(s, a) for s, a in cur.sql[2:]]
    assert len(reads) == 6
    for sql, args in reads:
        assert "tenant_id = %s" in sql and "project = %s" in sql
        assert args[:2] == (T, P)
        assert not sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    assert rep.as_of == NOW and "tenant" in rep.scope


def test_the_operator_read_is_explicitly_cross_tenant() -> None:
    cur = _Cur()
    rep = read_snapshot(cur, tenant=None, project=None, days=7)
    assert "all tenants (operator)" in rep.scope
    assert all("tenant_id = %s" not in s for s, _ in cur.sql)


def test_the_cli_needs_a_tenant_or_the_explicit_operator_flag() -> None:
    from typer.testing import CliRunner

    from minions.__main__ import app

    runner = CliRunner()
    assert runner.invoke(app, ["throughput", "stages"]).exit_code == 2
    both = runner.invoke(app, ["throughput", "stages", "--tenant", T, "--all-tenants"])
    assert both.exit_code == 2
