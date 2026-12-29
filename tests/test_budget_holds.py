"""beta-project-intelligence task 5: budget holds in their own table.

A hold reserves headroom before a paid call and is never spend: the cost
log stays the only record of money spent. Every budget check counts live
holds on top of the cost log with one rule, a hold and its cost row change
in one write, and a hold whose usage is unknown keeps counting until the
operator releases it. Each test runs on the JSON and the Postgres store.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions import cost
from minions.budget_holds import BudgetExhaustedError, HoldRefusedError, reserved
from minions.budget_holds.committed import committed_usd, held_usd
from minions.budget_holds.store import HoldStore, HoldStoreLike
from minions.cost import CostEntry

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
T = "11111111-2222-4333-8444-555555555555"
OTHER_T = "99999999-2222-4333-8444-555555555555"
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
MONTH = NOW.replace(day=1, hour=0)


def entry(usd: float, *, project: str = "go-tally", tenant: str | None = T, **kw: Any) -> CostEntry:
    return CostEntry(
        timestamp=kw.pop("at", NOW),
        project=project,
        decision_id="",
        role="po",
        model="claude-sonnet",
        input_tokens=10,
        output_tokens=10,
        cost_usd=usd,
        tenant_id=tenant,
        **kw,
    )


def _pg_tables(conn: Any) -> None:
    conn.execute("DROP TABLE IF EXISTS budget_holds CASCADE")
    conn.execute("DROP TABLE IF EXISTS cost_log CASCADE")
    conn.execute(
        "CREATE TABLE cost_log (id BIGSERIAL PRIMARY KEY, ts TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
        "project TEXT, role TEXT, decision_id TEXT, model TEXT NOT NULL, "
        "in_tokens INTEGER NOT NULL DEFAULT 0, out_tokens INTEGER NOT NULL DEFAULT 0, "
        "cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0, payload JSONB, tenant_id UUID, "
        "run_id UUID, writer_fleet TEXT, writer_commit TEXT, writer_db TEXT)"
    )
    conn.execute((MIGRATIONS / "0067_budget_holds.sql").read_text())
    conn.execute((MIGRATIONS / "0067_budget_holds.sql").read_text())  # idempotent


class _Backend:
    """A store plus a way to write cost rows where that store reads them."""

    def __init__(self, store: HoldStoreLike, add: Any) -> None:
        self.store = store
        self.add = add


@pytest.fixture(params=["json", "postgres"])
def backend(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[_Backend]:
    if request.param == "json":
        log = tmp_path / "cost.jsonl"
        yield _Backend(
            HoldStore(tmp_path / "holds.json", cost_log_path=log),
            lambda e: cost.append_entry(e, path=log),
        )
        return
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.budget_holds.store_postgres import PostgresHoldStore

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        _pg_tables(conn)

    def add(e: CostEntry) -> None:
        from minions.db.connection import connect

        with connect() as c, c.cursor() as cur:
            cost.pg_insert(cur, e)

    yield _Backend(PostgresHoldStore(), add)


def reserve(b: _Backend, usd: float, *, cap: float = 10.0, project: str = "go-tally", **kw: Any):
    return b.store.reserve(
        tenant_id=kw.pop("tenant_id", T),
        project=project,
        operation=kw.pop("operation", "beta.discovery"),
        amount_usd=usd,
        cap_usd=cap,
        since=MONTH,
        now=kw.pop("now", NOW),
    )


# ---- refused loudly -------------------------------------------------------------


@pytest.mark.parametrize(
    ("tenant", "project", "amount"),
    [(None, "go-tally", 1.0), ("", "go-tally", 1.0), ("not-a-uuid", "go-tally", 1.0),
     (T, "", 1.0), (T, "   ", 1.0), (T, "go-tally", 0.0), (T, "go-tally", float("nan"))],
)  # fmt: skip
def test_a_hold_with_no_tenant_project_or_amount_is_refused(
    backend: _Backend, tenant: Any, project: str, amount: float
) -> None:
    with pytest.raises(HoldRefusedError):
        reserve(backend, amount, project=project, tenant_id=tenant)
    assert backend.store.live() == []


# ---- headroom ---------------------------------------------------------------------


def test_a_reservation_counts_spend_and_live_holds_against_the_cap(backend: _Backend) -> None:
    backend.add(entry(6.0))
    reserve(backend, 3.0)
    with pytest.raises(BudgetExhaustedError) as e:
        reserve(backend, 1.5)  # 6 spent + 3 held + 1.5 > 10
    assert e.value.headroom_usd == pytest.approx(1.0)
    reserve(backend, 1.0)  # exactly the headroom left
    assert held_usd(backend.store.live(tenant_id=T, project="go-tally")) == pytest.approx(4.0)


def test_spend_outside_the_window_and_other_scopes_do_not_count(backend: _Backend) -> None:
    backend.add(entry(9.0, at=MONTH - timedelta(days=1)))  # last month
    backend.add(entry(9.0, project="ts-tally"))  # sibling project
    reserve(backend, 9.0, operation="beta.refresh", tenant_id=OTHER_T)  # another tenant
    reserve(backend, 9.5)  # go-tally has its whole cap


def test_a_superseded_estimate_is_not_counted_twice(backend: _Backend) -> None:
    backend.add(entry(4.0, entry_id="est-1", kind="estimate"))
    backend.add(entry(5.0, supersedes="est-1"))
    reserve(backend, 5.0)  # 5 spent, not 9


def test_competing_reservations_cannot_both_take_the_headroom(backend: _Backend) -> None:
    results: list[str] = []
    barrier = threading.Barrier(6)

    def go(i: int) -> None:
        barrier.wait()
        try:
            reserve(backend, 4.0, operation=f"beta.op{i}")
            results.append("ok")
        except BudgetExhaustedError:
            results.append("exhausted")

    threads = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 2  # 2 x 4 fits in 10, a third would not
    assert held_usd(backend.store.live()) == pytest.approx(8.0)


# ---- one write for a hold and its cost row ------------------------------------------


def test_a_cost_row_under_a_hold_consumes_it_and_settling_releases_the_rest(
    backend: _Backend,
) -> None:
    hold = reserve(backend, 3.0)
    backend.store.record_spend(hold.id, entry(1.25), now=NOW)
    live = backend.store.get(hold.id)
    assert live is not None and live.remaining_usd == pytest.approx(1.75)
    # spend 1.25 + held 1.75: the call is counted once, never twice or not at all
    with pytest.raises(BudgetExhaustedError):
        reserve(backend, 7.5)
    backend.store.settle(hold.id, now=NOW)
    assert backend.store.live() == []
    reserve(backend, 8.75)  # only the 1.25 actually spent still counts


def test_settling_twice_is_harmless_and_a_closed_hold_takes_no_more(backend: _Backend) -> None:
    hold = reserve(backend, 2.0)
    backend.store.settle(hold.id, now=NOW)
    backend.store.settle(hold.id, now=NOW)
    backend.store.record_spend(hold.id, entry(0.5), now=NOW)  # late row: still spend
    got = backend.store.get(hold.id)
    assert got is not None and got.status == "settled" and got.consumed_usd == 0.0
    reserve(backend, 9.5)


def test_a_wrong_project_row_is_spend_but_does_not_consume_the_hold(backend: _Backend) -> None:
    """Same-tenant wrong-project substitution (B4)."""
    hold = reserve(backend, 3.0)
    backend.store.record_spend(hold.id, entry(2.0, project="ts-tally"), now=NOW)
    backend.store.record_spend(hold.id, entry(2.0, tenant=OTHER_T), now=NOW)
    got = backend.store.get(hold.id)
    assert got is not None and got.consumed_usd == 0.0
    # ts-tally's 2.0 counts against ts-tally, not go-tally
    reserve(backend, 8.0, project="ts-tally")
    with pytest.raises(BudgetExhaustedError):
        reserve(backend, 0.5, project="ts-tally")


# ---- unknown usage holds; nothing expires on its own --------------------------------


def test_an_unknown_hold_keeps_counting_until_released(backend: _Backend) -> None:
    hold = reserve(backend, 4.0)
    backend.store.mark_unknown(hold.id, "the call timed out", now=NOW)
    much_later = NOW + timedelta(days=40)
    assert held_usd(backend.store.live(tenant_id=T)) == pytest.approx(4.0)
    with pytest.raises(BudgetExhaustedError):
        reserve(backend, 6.5, now=much_later)
    with pytest.raises(HoldRefusedError):
        backend.store.release(hold.id, " ", now=much_later)
    backend.store.release(hold.id, "operator checked the provider console", now=much_later)
    assert backend.store.live() == []
    reserve(backend, 10.0, now=much_later)


def test_an_open_hold_never_expires(backend: _Backend) -> None:
    hold = reserve(backend, 5.0)
    assert [h.id for h in backend.store.live()] == [hold.id]
    with pytest.raises(BudgetExhaustedError):
        reserve(backend, 5.5, now=NOW + timedelta(days=365))


# ---- the one writer path -------------------------------------------------------------


def test_reserved_settles_on_success_and_routes_cost_rows_to_the_hold(
    backend: _Backend, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if isinstance(backend.store, HoldStore):
        monkeypatch.setattr(cost, "_use_postgres", lambda: False)
    else:
        monkeypatch.setattr(cost, "_use_postgres", lambda: True)
    with reserved(
        tenant_id=T, project="go-tally", operation="beta.discovery", amount_usd=3.0,
        cap_usd=10.0, since=MONTH, store=backend.store, now=NOW,
    ) as hold:  # fmt: skip
        cost.append_entry(entry(1.0))
        mid = backend.store.get(hold.id)
        assert mid is not None and mid.consumed_usd == pytest.approx(1.0)
    done = backend.store.get(hold.id)
    assert done is not None and done.status == "settled"
    reserve(backend, 9.0)  # the 1.0 spent is all that counts


def test_reserved_marks_the_hold_unknown_when_the_call_fails(backend: _Backend) -> None:
    with pytest.raises(TimeoutError), reserved(
        tenant_id=T, project="go-tally", operation="beta.discovery", amount_usd=3.0,
        cap_usd=10.0, since=MONTH, store=backend.store, now=NOW,
    ):  # fmt: skip
        raise TimeoutError("provider did not answer")
    (h,) = backend.store.live()
    assert h.status == "unknown" and h.reason and "TimeoutError" in h.reason


def test_reserved_refuses_before_the_call_when_exhausted(backend: _Backend) -> None:
    ran = []
    with pytest.raises(BudgetExhaustedError):  # noqa: SIM117 - the body must not run
        with reserved(
            tenant_id=T, project="go-tally", operation="beta.discovery", amount_usd=11.0,
            cap_usd=10.0, since=MONTH, store=backend.store, now=NOW,
        ):  # fmt: skip
            ran.append(1)
    assert ran == [] and backend.store.live() == []


# ---- budget.evaluate counts holds; spend figures stay spend --------------------------


def _manifest(tmp_path: Path, tenant: str | None = T) -> Any:
    from minions.models.manifest import Manifest

    data: dict[str, Any] = {
        "name": "go-tally",
        "description": "test",
        "source": {"kind": "local", "path": str(tmp_path), "default_branch": "main"},
        "weekly_budget_usd": 2.5,
        "monthly_budget_usd": 10.0,
        "owner": "owner@example.com",
    }
    if tenant is not None:
        data["tenant_id"] = tenant
    return Manifest.model_validate(data)


def test_the_project_budget_check_counts_live_holds_but_not_as_spend(tmp_path: Path) -> None:
    from minions.budget import evaluate

    log = tmp_path / "cost.jsonl"
    store = HoldStore(tmp_path / "holds.json", cost_log_path=log)
    cost.append_entry(entry(6.0), path=log)
    before = evaluate(_manifest(tmp_path), cost_log_path=log, now=NOW, holds=store)
    reserve(_Backend(store, None), 3.0)
    after = evaluate(_manifest(tmp_path), cost_log_path=log, now=NOW, holds=store)
    assert before.month_to_date_usd == after.month_to_date_usd == pytest.approx(6.0)
    assert before.held_usd == 0.0 and after.held_usd == pytest.approx(3.0)
    assert after.fraction == pytest.approx(0.9) and after.state == "warn"
    assert "held for calls in progress" in after.describe()


def test_a_project_with_no_holds_is_judged_exactly_as_before(tmp_path: Path) -> None:
    from minions.budget import evaluate

    log = tmp_path / "cost.jsonl"
    cost.append_entry(entry(6.0), path=log)
    plain = evaluate(_manifest(tmp_path), cost_log_path=log, now=NOW)
    empty = evaluate(
        _manifest(tmp_path), cost_log_path=log, now=NOW, holds=HoldStore(tmp_path / "none.json")
    )
    founder = evaluate(_manifest(tmp_path, tenant=None), cost_log_path=log, now=NOW)
    assert plain.fraction == empty.fraction
    assert plain.state == empty.state and plain.held_usd == empty.held_usd == 0.0
    assert founder.held_usd == 0.0


# ---- one rule in Python and SQL ------------------------------------------------------


def test_the_python_and_sql_rules_agree() -> None:
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.budget_holds.store_postgres import PostgresHoldStore, committed_in

    rows = [
        entry(1.0),
        entry(2.0, entry_id="e1", kind="estimate"),
        entry(2.5, supersedes="e1"),
        entry(0.3, kind="correction", corrects="x"),
        entry(4.0, at=MONTH - timedelta(hours=1)),
        entry(7.0, project="ts-tally"),
        entry(9.0, tenant=OTHER_T),
    ]
    os.environ["MINIONS_DATABASE_URL"] = TEST_DB
    try:
        with psycopg.connect(TEST_DB, autocommit=True) as conn:
            _pg_tables(conn)
        from minions.db.connection import connect

        with connect() as c, c.cursor() as cur:
            for r in rows:
                cost.pg_insert(cur, replace(r, entry_id=r.entry_id or None))
        store = PostgresHoldStore()
        h = reserve(_Backend(store, None), 0.5)
        store.record_spend(h.id, entry(0.2), now=NOW)
        reserve(_Backend(store, None), 0.4)
        with connect() as c, c.cursor() as cur:
            sql_total = committed_in(cur, tenant_id=T, project="go-tally", since=MONTH)
        py_total = committed_usd(
            [*rows, entry(0.2)], store.live(), tenant_id=T, project="go-tally", since=MONTH
        )
        assert sql_total == pytest.approx(py_total)
        assert py_total == pytest.approx(1.0 + 2.5 + 0.3 + 0.2 + 0.3 + 0.4)
    finally:
        del os.environ["MINIONS_DATABASE_URL"]


def test_the_operator_cap_counts_launch_holds_and_skips_superseded_estimates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.launch.operator_cap import read_day_totals

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        _pg_tables(conn)
        conn.execute("DROP TABLE IF EXISTS tenant_projects CASCADE")
        conn.execute("DROP TABLE IF EXISTS activity_log CASCADE")
        conn.execute(
            "CREATE TABLE tenant_projects (tenant_id UUID, project TEXT, manifest_json JSONB)"
        )
        conn.execute(
            "CREATE TABLE activity_log (ts TIMESTAMPTZ, tenant_id UUID, project TEXT, "
            "event TEXT, payload JSONB)"
        )
        conn.execute(
            "INSERT INTO tenant_projects VALUES (%s, 'go-tally', "
            '\'{"name": "go-tally", "launch_eligible": "true"}\'), '
            "(%s, 'ts-tally', '{\"name\": \"ts-tally\"}')",
            (T, T),
        )
    from minions.budget_holds.store_postgres import PostgresHoldStore
    from minions.db.connection import connect

    with connect() as c, c.cursor() as cur:
        for r in (
            entry(1.0),
            entry(2.0, entry_id="e1", kind="estimate"),
            entry(2.5, supersedes="e1"),
            entry(5.0, project="ts-tally"),  # not in launch
        ):
            cost.pg_insert(cur, r)
    store = PostgresHoldStore()
    reserve(_Backend(store, None), 0.75)
    reserve(_Backend(store, None), 0.5, project="ts-tally")
    totals = read_day_totals(NOW.replace(hour=0))
    assert totals.llm_usd == pytest.approx(1.0 + 2.5 + 0.75)


def test_no_holds_table_yet_means_no_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before migration 0067 runs, every budget check still answers."""
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.budget_holds.store_postgres import PostgresHoldStore

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS budget_holds CASCADE")
    assert PostgresHoldStore().live(tenant_id=T) == []


# ---- #166: one snapshot, one lock ----------------------------------------------


def test_committed_in_reads_ledger_and_holds_in_one_statement() -> None:
    """Two SELECTs under READ COMMITTED can see the ledger before a
    concurrent settlement and the holds after it (Dot, #166 P1)."""
    from minions.budget_holds.store_postgres import committed_in

    class Cur:
        def __init__(self) -> None:
            self.sql: list[str] = []

        def execute(self, sql: str, params: Any = None) -> None:
            self.sql.append(sql)

        def fetchone(self) -> tuple[float]:
            return (8.0,)

    cur = Cur()
    assert committed_in(cur, tenant_id=T, project="go-tally", since=MONTH) == 8.0
    assert len(cur.sql) == 1
    assert "cost_log" in cur.sql[0] and "budget_holds" in cur.sql[0]


def _wait_for_advisory_waiter(conn: Any, timeout: float = 10.0) -> None:
    """Block until some backend is waiting on an advisory lock: a
    deterministic barrier, not a sleep."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = conn.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        ).fetchone()
        if row and row[0] > 0:
            return
        time.sleep(0.02)
    raise AssertionError("no backend ever waited on the project's lock")


@pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
@pytest.mark.parametrize("call", ["record_spend", "reserve_upper_case_tenant"])
def test_settlement_and_reservation_wait_for_the_projects_lock(
    backend: _Backend, call: str
) -> None:
    """A settlement, and a reservation naming the tenant in another
    spelling, both wait on the one per-project lock (Dot, #166 P1/P3)."""
    import psycopg

    from minions.budget_holds.store_postgres import PostgresHoldStore

    if not isinstance(backend.store, PostgresHoldStore):
        pytest.skip("Postgres only")
    hold = reserve(backend, 8.0)
    done = threading.Event()

    def run() -> None:
        if call == "record_spend":
            backend.store.record_spend(hold.id, entry(4.0), now=NOW)
        else:
            reserve(backend, 1.0, tenant_id=T.upper())
        done.set()

    with psycopg.connect(str(TEST_DB), autocommit=True) as watcher:
        with psycopg.connect(str(TEST_DB)) as holder:
            holder.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"budget_hold:{T}:go-tally",),
            )
            t = threading.Thread(target=run)
            t.start()
            _wait_for_advisory_waiter(watcher)
            assert not done.is_set()
            holder.commit()
        t.join(timeout=10)
    assert done.is_set()


def test_the_lock_key_has_one_spelling_for_a_tenant() -> None:
    """reserve() with an upper-case tenant and record_spend() reading the
    lower-case row must take the same lock (Dot, #166 P3)."""
    from minions.budget_holds.store_postgres import _lock_key

    assert _lock_key(T.upper(), "go-tally") == _lock_key(T, "go-tally")
    assert _lock_key("{" + T + "}", "go-tally") == _lock_key(T, "go-tally")
    assert _lock_key(T, "go-tally") != _lock_key(T, "ts-tally")
    with pytest.raises(ValueError):
        _lock_key("not-a-uuid", "go-tally")
