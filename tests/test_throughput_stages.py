"""#751 T-1a: the read-only stage read (openspec throughput-value)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from minions.throughput.load import read_snapshot
from minions.throughput.stages import (
    CLASSES,
    STAGES,
    Deploy,
    Order,
    PassClaim,
    Plan,
    Run,
    build_chains,
    render,
    to_json,
)

T, T2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
P = "go-tally"
REPO = "acme/go-tally"
A = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
NOW = A + timedelta(days=1)
TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")


def h(n: float) -> datetime:
    return A + timedelta(hours=n)


def plan(d: str = "d1", status: str = "approved", at: datetime | None = A, **kw: Any) -> Plan:
    return Plan(d, kw.get("tenant", T), kw.get("project", P), status, at)


def order(task: str, d: str = "d1", **kw: Any) -> Order:
    return Order(task, d, kw.get("tenant", T), kw.get("project", P), kw.get("status", "review"))


def run(task: str | None, d: str = "d1", **kw: Any) -> Run:
    n = kw.get("pr_number")
    repo = kw.pop("repo", REPO)
    base: dict[str, Any] = {
        "tenant_id": T, "project": P, "completed_at": h(1), "task_key": task or "",
    }  # fmt: skip
    if n is not None and "pr_url" not in kw:
        base["pr_url"] = f"https://github.com/{repo}/pull/{n}"
    base.update(kw)
    return Run(decision_id=d, task_id=task, **base)


def merged(task: str | None = "o1", n: int = 7, at: float = 3, **kw: Any) -> Run:
    return run(task, pr_number=n, pr_state="merged", merged_at=h(at), **kw)


def report(**kw: Any) -> Any:
    args: dict[str, Any] = {
        "plans": [plan()], "orders": [order("o1")], "runs": [], "claims": [], "deploys": [],
        "release_by_project": {(T, P): "vercel"}, "as_of": NOW, "scope": "test",
    }  # fmt: skip
    args.update(kw)
    return build_chains(**args)


def stage(rep: Any, name: str, i: int = 0) -> Any:
    return rep.chains[i].stages[name]


# ---- identity: a merge is measured only on a proven PR ---------------------------


def test_a_proven_merge_measures_approval_to_merge_only() -> None:
    rep = report(runs=[merged(bound_repo=REPO)], claims=[PassClaim(T, P, h(0.5))])
    assert stage(rep, "approval_to_merge").seconds == 3 * 3600
    assert rep.merges() == 1 and rep.observed_merges() == {}
    # No record proves which order a pass picked, or when the PR was review-ready.
    for s in ("queue", "to_crew_ready", "crew_ready_to_merge"):
        assert stage(rep, s).state == "unknown"
    # No merge SHA, so no deploy can be joined: release is unknown, never zero.
    assert stage(rep, "release").state == "unknown"
    assert rep.interval_totals()["unknown"] == 3 * 3600


def test_with_no_bound_repository_recorded_a_merge_is_only_observed() -> None:
    rep = report(runs=[merged()])
    assert rep.chains[0].identity == "unproven"
    assert stage(rep, "approval_to_merge").state == "unknown"
    assert rep.merges() == 0 and rep.observed_merges() == {"unproven": 1}
    assert rep.stats("approval_to_merge")["n"] == 0
    assert rep.interval_totals() == dict.fromkeys(CLASSES, 0.0)


@pytest.mark.parametrize(
    "kw",
    [
        {"pr_url": "https://github.com/other/wrong/pull/7", "pr_url_unverified": "foreign repo"},
        {"pr_url_unverified": "pr_url points at other/wrong"},
        {"pr_url": "https://github.com/acme/go-tally/pull/8"},  # number disagrees
        {"pr_url": "not a url"},
        {"pr_url": None},
    ],
)
def test_a_flagged_or_non_canonical_pr_is_unverified_even_if_bound(kw: dict[str, Any]) -> None:
    rep = report(runs=[merged(bound_repo=REPO, **kw)])
    assert rep.chains[0].identity == "unverified"
    assert stage(rep, "approval_to_merge").state == "unknown"
    assert stage(rep, "release").state == "unknown"
    assert rep.merges() == 0 and rep.observed_merges() == {"unverified": 1}


def test_a_bound_repository_that_differs_from_the_url_is_not_proof() -> None:
    rep = report(runs=[merged(bound_repo="acme/renamed")])
    assert rep.chains[0].identity == "unproven" and rep.merges() == 0


def test_the_same_pr_number_on_two_repositories_is_two_prs() -> None:
    rep = report(
        orders=[order("o1"), order("o2")],
        runs=[
            merged("o1", bound_repo=REPO),
            merged("o2", repo="acme/next", bound_repo="acme/next"),
        ],
    )
    assert rep.merges() == 2 and rep.shared_prs == 0


def test_two_orders_sharing_one_pr_count_one_merge() -> None:
    rep = report(
        orders=[order("o1"), order("o2")],
        runs=[merged("o1", bound_repo=REPO), merged("o2", bound_repo=REPO)],
    )
    assert len(rep.chains) == 2 and rep.merges() == 1 and rep.shared_prs == 1


@pytest.mark.parametrize("key", ["o9", ""])
def test_a_run_whose_key_and_task_disagree_is_counted_and_never_joined(key: str) -> None:
    """An empty key marks a taskless row (migration 0012), never a match."""
    rep = report(runs=[merged(task_key=key, bound_repo=REPO)])
    ch = rep.chains[0]
    assert rep.inconsistent_runs == 1 and ch.pr_number is None and ch.run_identity_unknown
    assert stage(rep, "approval_to_merge").state == "unknown"
    assert stage(rep, "release").state == "unknown"
    assert rep.interval_totals() == dict.fromkeys(CLASSES, 0.0)  # no invented pending


def test_unresolved_identities_are_never_deduplicated_or_shared() -> None:
    rep = report(
        orders=[order("o1"), order("o2")],
        runs=[merged("o1", pr_url=None), merged("o2", pr_url=None)],
    )
    assert rep.shared_prs == 0 and rep.observed_merges() == {"unverified": 2}
    flagged = report(
        orders=[order("o1"), order("o2")],
        runs=[merged("o1", pr_url_unverified="x"), merged("o2", pr_url_unverified="x")],
    )
    assert flagged.shared_prs == 0 and flagged.observed_merges() == {"unverified": 2}


# ---- approval time --------------------------------------------------------------


def test_an_executed_decision_has_no_authoritative_approval_time() -> None:
    """Every status change re-stamps resolved_at, so an executed decision's
    resolved_at is when it was marked executed, not approved."""
    rep = report(plans=[plan(status="executed", at=h(5))], runs=[merged(bound_repo=REPO)])
    ch = rep.chains[0]
    assert ch.approved_at is None and ch.invalid == ""
    assert stage(rep, "approval_to_merge").state == "unknown"
    assert rep.merges() == 0 and rep.observed_merges() == {"no_approval_time": 1}
    assert rep.interval_totals() == dict.fromkeys(CLASSES, 0.0)


# ---- chronology, cutoff and terminal states --------------------------------------


def test_invalid_and_future_merges_are_never_verified_merges() -> None:
    rep = report(
        orders=[order("o1"), order("o2")],
        runs=[merged("o1", 7, at=-1, bound_repo=REPO), merged("o2", 8, at=30, bound_repo=REPO)],
    )
    assert rep.chains[0].invalid == "merged before approval"
    assert all(v.state == "invalid" for v in rep.chains[0].stages.values())
    assert stage(rep, "approval_to_merge", 1).state == "censored"
    assert rep.merges() == 0
    assert rep.observed_merges() == {"after_cutoff": 1, "invalid": 1}
    assert rep.chains[0].intervals == {}


def test_a_closed_pr_alone_does_not_end_the_order() -> None:
    """The order may be requeued: a closed PR is an observation only."""
    rep = report(runs=[run("o1", pr_number=7, pr_state="closed")])
    assert rep.closed_prs() == 1 and rep.orders_ended() == {}
    assert stage(rep, "approval_to_merge").state == "censored"
    assert rep.chains[0].intervals["pending"] == 24 * 3600


@pytest.mark.parametrize("runs", [[], [run("o1", pr_number=7, pr_state="closed")]])
def test_an_ended_task_stops_pending_without_inventing_a_delivery(runs: list[Run]) -> None:
    rep = report(orders=[order("o1", status="cancelled")], runs=runs)
    assert rep.orders_ended() == {"cancelled": 1}
    assert stage(rep, "approval_to_merge").state == "unknown"
    assert stage(rep, "release").state == "unknown"
    assert rep.interval_totals() == dict.fromkeys(CLASSES, 0.0)
    assert rep.merges() == 0


def test_a_done_task_without_a_verified_merge_is_counted_as_ended() -> None:
    rep = report(orders=[order("o1", status="done")], runs=[merged()])
    assert rep.orders_ended() == {"done": 1} and rep.merges() == 0
    proven = report(orders=[order("o1", status="done")], runs=[merged(bound_repo=REPO)])
    assert proven.orders_ended() == {} and proven.merges() == 1


def test_an_open_order_is_censored_and_pending_to_the_read() -> None:
    rep = report(runs=[run("o1", pr_number=7, pr_state="open")])
    assert stage(rep, "approval_to_merge").state == "censored"
    assert stage(rep, "release").state == "censored"
    assert rep.chains[0].intervals["pending"] == 24 * 3600
    assert rep.orders_ended() == {}


def test_a_sibling_pr_that_never_merged_does_not_lend_its_identity() -> None:
    rep = report(
        runs=[
            run("o1", pr_number=5, pr_state="closed", completed_at=h(1)),
            merged("o1", 6, at=5, completed_at=h(4), bound_repo=REPO),
        ]
    )
    ch = rep.chains[0]
    assert ch.pr_number == 6 and not ch.pr_closed
    assert stage(rep, "approval_to_merge").seconds == 5 * 3600


# ---- passes are counted, never attributed ----------------------------------------


def test_a_pass_is_never_an_orders_queue_time() -> None:
    """Dot's probe: two orders that complete at 1h and 5h and one pass at
    0.25h. No record proves the pass picked either order."""
    rep = report(
        orders=[order("o1"), order("o2")],
        runs=[
            run("o1", pr_number=7, pr_state="open"),
            run("o2", pr_number=8, pr_state="open", completed_at=h(5)),
        ],
        claims=[PassClaim(T, P, h(0.25)), PassClaim(T, None, h(0.3))],
    )
    assert all(ch.stages["queue"].state == "unknown" for ch in rep.chains)
    assert rep.interval_totals()["waiting"] == 0
    assert (rep.passes_project, rep.passes_tenant_wide) == (1, 1)


# ---- joins and categories ---------------------------------------------------------


def test_runs_join_only_on_tenant_project_decision_and_order() -> None:
    rep = report(
        runs=[
            merged("o1", tenant_id=T2),
            merged("o1", 8, project="other"),
            merged(None, 9),
            merged("o1", 10, dry_run=True),
        ]
    )
    assert rep.chains[0].pr_number is None
    assert stage(rep, "approval_to_merge").state == "censored"


def test_a_plan_from_another_tenant_or_project_never_joins() -> None:
    rep = report(
        plans=[plan(), plan("d2", tenant=T2)],
        orders=[order("o1"), order("o9", "d2", tenant=T), order("o8", "d1", project="x")],
    )
    assert [c.task_id for c in rep.chains] == ["o1"]


def test_taskless_and_ended_plans_are_their_own_categories() -> None:
    rep = report(
        plans=[plan(), plan("d2"), plan("d3", status="timed_out", at=None)],
        orders=[order("o1")],
    )
    assert rep.taskless_plans == 1 and rep.ended_without_running == 1
    assert len(rep.chains) == 1


# ---- release -----------------------------------------------------------------------


def test_release_needs_a_proven_merge_and_a_healthy_deploy_of_its_exact_sha() -> None:
    m = merged(merge_sha="m7", bound_repo=REPO)
    ok = Deploy(T, P, "m7", "healthy", "production", h(4))
    assert stage(report(runs=[m], deploys=[ok]), "release").seconds == 3600
    assert stage(report(runs=[merged(merge_sha="m7")], deploys=[ok]), "release").state == "unknown"
    for bad in (
        Deploy(T, P, "m7", "failed", "production", h(4)),
        Deploy(T, P, "m7", "healthy", "preview", h(4)),
        Deploy(T, P, "head-sha", "healthy", "production", h(4)),
        Deploy(T2, P, "m7", "healthy", "production", h(4)),
        Deploy(T, P, "m7", "healthy", "production", None),
    ):
        assert stage(report(runs=[m], deploys=[bad]), "release").state == "unknown"


def test_todays_deploy_target_never_makes_a_past_release_not_applicable() -> None:
    rep = report(runs=[merged(bound_repo=REPO)], release_by_project={(T, P): "none"})
    assert stage(rep, "release").state == "unknown"
    assert rep.release_targets == {f"{T}/{P}": "none"}


# ---- output ------------------------------------------------------------------------


def test_text_and_json_carry_the_same_envelope() -> None:
    rep = report(
        orders=[order("o1"), order("o2"), order("o3", status="cancelled")],
        runs=[
            merged("o1", bound_repo=REPO),
            merged("o2", 8),
            run("o3", pr_number=9, pr_state="closed"),
        ],
        claims=[PassClaim(T, None, h(0.2))],
    )
    out = to_json(rep)
    json.dumps(out)  # serialisable
    assert out["as_of"] == NOW.isoformat() and out["scope"] == "test"
    assert out["orders"] == 3 and out["verified_merges"] == 1
    assert out["observed_unverified_merges"] == {"unproven": 1}
    assert out["closed_prs_observed"] == 1
    assert out["orders_ended_without_verified_merge"] == {"cancelled": 1}
    assert out["invalid_source_rows"] == 0
    assert out["execute_passes"] == {"tenant_wide": 1, "project": 0}
    assert set(out["stages"]) == set(STAGES)
    assert out["stages"]["approval_to_merge"]["n"] == 1
    assert out["stages"]["approval_to_merge"]["counts"]["unknown"] == 2
    assert set(out["interval_totals_s"]) == set(CLASSES)
    assert "not delivery proof" in out["note"] and len(out["chains"]) == 3
    lines = render(rep)
    assert lines[0].startswith("Stage read for test")
    assert "verified merges 1" in lines[1] and "unproven 1" in lines[1]
    assert "closed PRs observed 1" in lines[2]
    assert "tenant-wide 1" in lines[4]
    assert any(ln.startswith("approval_to_merge:") and "n=1" in ln for ln in lines)
    assert "not delivery proof" in lines[-1]


def test_the_cli_json_is_the_whole_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    import minions.throughput.load as load
    from minions.__main__ import app

    rep = report(runs=[merged(bound_repo=REPO)])
    monkeypatch.setattr(load, "read", lambda **kw: rep)
    res = CliRunner().invoke(app, ["throughput", "stages", "--tenant", T, "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output) == json.loads(json.dumps(to_json(rep), default=str))


# ---- the loader --------------------------------------------------------------------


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


def test_the_read_is_scoped_to_tenant_and_project_everywhere() -> None:
    cur = _Cur()
    rep = read_snapshot(cur, tenant=T, project=P, days=7)
    assert cur.sql[0][0] == "SELECT now()"
    assert not any("SET TRANSACTION" in s for s, _ in cur.sql)
    reads = cur.sql[1:]
    assert len(reads) == 6
    for sql, args in reads:
        assert "tenant_id = %s" in sql and "project = %s" in sql
        assert args[:2] == (T, P)
        assert not sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    jobs = next(s for s, _ in reads if "FROM jobs" in s)
    assert "project IS NULL" in jobs  # tenant-wide passes are counted too
    assert rep.as_of == NOW and "tenant" in rep.scope


class _RowsCur(_Cur):
    """Returns the given rows for the table each SELECT reads."""

    def __init__(self, rows: dict[str, list[Any]]) -> None:
        super().__init__()
        self.rows = rows

    def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        super().execute(sql, args)
        if sql != "SELECT now()":
            table = sql.split(" FROM ")[1].split()[0]
            self._rows = self.rows.get(table, [])


@pytest.mark.parametrize(
    "bad",
    [
        {"merged_at": "2026-12-28T13:00:00"},  # naive: never guess a timezone
        {"merged_at": "yesterday"},
        {"merged_at": 1735000000},
        {"pr_number": "7"},
        {"task_id": 7},
        {"pr_url": ["x"]},
    ],
)
def test_an_unreadable_source_field_invalidates_its_order_only(bad: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    d1, d2 = str(uuid4()), str(uuid4())
    good = {"task_id": "o2", "pr_number": 8, "pr_state": "merged",
            "merged_at": (now - timedelta(hours=1)).isoformat(),
            "pr_url": f"https://github.com/{REPO}/pull/8"}  # fmt: skip
    broken = {"task_id": "o1", "pr_number": 7, "pr_state": "merged",
              "merged_at": (now - timedelta(hours=1)).isoformat(),
              "pr_url": f"https://github.com/{REPO}/pull/7"}  # fmt: skip
    broken.update(bad)
    cur = _RowsCur(
        {
            "decisions": [
                (d1, T, P, "approved", now - timedelta(hours=4)),
                (d2, T, P, "approved", now - timedelta(hours=4)),
            ],
            "tasks": [("o1", d1, T, P, "review"), ("o2", d2, T, P, "review")],
            "engineer_runs": [
                (d1, T, P, now - timedelta(hours=2), json.dumps(broken), "o1"),
                (d2, T, P, now - timedelta(hours=2), json.dumps(good), "o2"),
            ],
        }
    )
    cur._rows = []
    rep = read_snapshot(cur, tenant=T, project=P, days=7)
    by_task = {c.task_id: c for c in rep.chains}
    assert by_task["o1"].invalid.startswith("unreadable")
    assert all(v.state == "invalid" for v in by_task["o1"].stages.values())
    assert rep.invalid_source_rows == 1
    assert by_task["o2"].invalid == "" and by_task["o2"].observed_merged_at is not None


def test_the_operator_read_is_explicitly_cross_tenant() -> None:
    cur = _Cur()
    rep = read_snapshot(cur, tenant=None, project=None, days=7)
    assert "all tenants (operator)" in rep.scope
    assert all("tenant_id = %s" not in s for s, _ in cur.sql)


def test_a_snapshot_connection_sets_isolation_before_the_tenant_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Postgres refuses SET TRANSACTION ISOLATION after any query, and the
    tenant scope runs two. The snapshot must be on the connection first."""
    import psycopg

    from minions.db.connection import connect, tenant_scope

    events: list[str] = []

    class FakeCur:
        def __enter__(self) -> FakeCur:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def execute(self, sql: str, args: Any = None) -> None:
            events.append(f"sql:{sql}")

    class FakeConn:
        def __enter__(self) -> FakeConn:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def __setattr__(self, k: str, v: Any) -> None:
            assert not any(e.startswith("sql:") for e in events), f"{k} set after a query"
            events.append(f"set:{k}={v}")

        def cursor(self) -> FakeCur:
            return FakeCur()

    monkeypatch.setenv("MINIONS_DATABASE_URL", "postgresql://fake")
    monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: FakeConn())
    with tenant_scope(T), connect(snapshot=True):
        pass
    assert events[:2] == [
        f"set:isolation_level={psycopg.IsolationLevel.REPEATABLE_READ}",
        "set:read_only=True",
    ]
    assert events[2] == 'sql:SET LOCAL ROLE "minions_app"'
    events.clear()
    with tenant_scope(T), connect():
        pass
    assert not any(e.startswith("set:") for e in events)  # other callers unchanged


def test_the_cli_needs_a_tenant_or_the_explicit_operator_flag() -> None:
    from typer.testing import CliRunner

    from minions.__main__ import app

    runner = CliRunner()
    assert runner.invoke(app, ["throughput", "stages"]).exit_code == 2
    both = runner.invoke(app, ["throughput", "stages", "--tenant", T, "--all-tenants"])
    assert both.exit_code == 2


# ---- against a real Postgres --------------------------------------------------------

_DDL = """
CREATE TABLE decisions (id uuid PRIMARY KEY, project text, status text,
    created_at timestamptz, resolved_at timestamptz, payload jsonb,
    sprint_number integer, tenant_id uuid);
CREATE TABLE tasks (id uuid PRIMARY KEY, decision_id uuid, project text, status text,
    tenant_id uuid);
CREATE TABLE engineer_runs (decision_id text, project text, completed_at timestamptz,
    payload jsonb, task_key text NOT NULL DEFAULT '', tenant_id uuid);
CREATE TABLE jobs (id uuid PRIMARY KEY, tenant_id uuid, project text, kind text,
    claimed_at timestamptz);
CREATE TABLE deployments (id uuid PRIMARY KEY, project text, merge_sha text, status text,
    tenant_id uuid);
CREATE TABLE tenant_projects (tenant_id uuid, project text, manifest_json jsonb);
"""
_TABLES = ("decisions", "tasks", "engineer_runs", "jobs", "deployments", "tenant_projects")


@pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
def test_the_scoped_cli_reads_one_tenant_in_one_read_only_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The production column names (checked against the live schema), the
    real connect() and tenant scope, the app role and RLS, two tenants."""
    import psycopg
    from typer.testing import CliRunner

    from minions.__main__ import app
    from minions.db.connection import connect, tenant_scope

    assert TEST_DB is not None
    schema = f"tput_{uuid4().hex[:8]}"
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"SET search_path TO {schema}")
        conn.execute(_DDL)
        for t in _TABLES:
            conn.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
            conn.execute(
                f"CREATE POLICY tenant_isolation ON {t} USING ("
                "coalesce(current_setting('app.tenant_id', true), '') = '' "
                "OR tenant_id = current_setting('app.tenant_id', true)::uuid)"
            )
        conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
        conn.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO minions_app")
        now = datetime.now(UTC)
        for tenant in (T, T2):
            d, task = uuid4(), uuid4()
            conn.execute(
                "INSERT INTO decisions VALUES (%s, %s, 'approved', %s, %s, '{}', 1, %s)",
                (d, P, now - timedelta(hours=5), now - timedelta(hours=4), tenant),
            )
            conn.execute(
                "INSERT INTO tasks VALUES (%s, %s, %s, %s, %s)", (task, d, P, "review", tenant)
            )
            payload = {
                "task_id": str(task), "pr_number": 7, "pr_state": "merged",
                "merged_at": (now - timedelta(hours=1)).isoformat(),
                "pr_url": f"https://github.com/{REPO}/pull/7",
            }  # fmt: skip
            conn.execute(
                "INSERT INTO engineer_runs VALUES (%s, %s, %s, %s, %s, %s)",
                (str(d), P, now - timedelta(hours=2), json.dumps(payload), str(task), tenant),
            )
            conn.execute(
                "INSERT INTO jobs VALUES (%s, %s, NULL, 'execute_approved', %s)",
                (uuid4(), tenant, now - timedelta(hours=3)),
            )
            conn.execute(
                "INSERT INTO tenant_projects VALUES (%s, %s, %s)",
                (tenant, P, json.dumps({"name": P, "deploy": {"target": "none"}})),
            )
    url = TEST_DB + ("&" if "?" in TEST_DB else "?") + f"options=-csearch_path%3D{schema}"
    monkeypatch.setenv("MINIONS_DATABASE_URL", url)
    monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
    try:
        with tenant_scope(T), connect(snapshot=True) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT current_user, current_setting('transaction_isolation'), "
                "current_setting('transaction_read_only'), count(*) FROM decisions"
            )
            assert cur.fetchone() == ("minions_app", "repeatable read", "on", 1)
            conn.rollback()

        res = CliRunner().invoke(
            app, ["throughput", "stages", "--tenant", T, "--project", P, "--json"]
        )
        assert res.exit_code == 0, res.output
        out = json.loads(res.output)
        assert out["orders"] == 1 and {c["tenant_id"] for c in out["chains"]} == {T}
        assert out["verified_merges"] == 0  # no bound repository is recorded
        assert out["observed_unverified_merges"] == {"unproven": 1}
        assert out["execute_passes"] == {"tenant_wide": 1, "project": 0}
        assert out["stages"]["release"]["counts"]["not_applicable"] == 0
    finally:
        with psycopg.connect(TEST_DB, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
