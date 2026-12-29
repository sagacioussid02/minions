"""beta-startup-lifecycle task 2: startup record and its durable operation.

Runs against the JSON store, and against Postgres when
``MINIONS_TEST_DATABASE_URL`` points at a scratch database (skipped otherwise).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from minions.startup.model import Outcome
from minions.startup.store import StartupStore, StartupStoreLike, operation_id

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
SIBLING = "1a2b3c4d-5b1c-4c9e-9b8e-6a1f4c7d2e10"
NOW = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
LEASE = timedelta(minutes=10)


def _bootstrap_postgres(conn: Any) -> None:
    for t in ("startup_operations", "project_startup", "project_baselines",
              "project_summaries", "project_directions", "tenant_projects"):  # fmt: skip
        conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
    conn.execute("CREATE TABLE IF NOT EXISTS jobs (kind TEXT)")
    conn.execute(
        "CREATE TABLE tenant_projects (tenant_id UUID NOT NULL, project TEXT NOT NULL, "
        "manifest_json JSONB NOT NULL DEFAULT '{}'::jsonb, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (tenant_id, project))"
    )
    conn.execute((MIGRATIONS / "0045_project_direction.sql").read_text())
    conn.execute("INSERT INTO tenant_projects (tenant_id, project) VALUES (%s, 'go-tally')", (T,))
    conn.execute("INSERT INTO tenant_projects (tenant_id, project) VALUES (%s, 'ts-tally')", (T,))
    conn.execute((MIGRATIONS / "0063_beta_startup_identity.sql").read_text())
    conn.execute("UPDATE tenant_projects SET project_id = %s WHERE project = 'go-tally'", (P,))
    conn.execute(
        "UPDATE tenant_projects SET project_id = %s WHERE project = 'ts-tally'", (SIBLING,)
    )
    conn.execute((MIGRATIONS / "0064_startup_records.sql").read_text())
    conn.execute((MIGRATIONS / "0064_startup_records.sql").read_text())  # idempotent


@pytest.fixture(params=["json", "postgres"])
def store(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[StartupStoreLike]:
    if request.param == "json":
        yield StartupStore(tmp_path / "startup.json")
        return
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.startup.store_postgres import PostgresStartupStore

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        _bootstrap_postgres(conn)
    yield PostgresStartupStore()


def _opened(store: StartupStoreLike) -> str:
    store.ensure_record(T, P, 1)
    op, _ = store.open_operation(T, P, 1, "beta")
    return op.id


def test_one_record_per_generation_starting_at_awaiting_completion(
    store: StartupStoreLike,
) -> None:
    a = store.ensure_record(T, P, 1)
    b = store.ensure_record(T, P, 1)
    assert (a.status, a.phase) == ("awaiting_completion", "beta")
    assert b.created_at == a.created_at
    assert store.get_record(T, P, 2) is None


def test_duplicate_completion_returns_the_same_operation(store: StartupStoreLike) -> None:
    store.ensure_record(T, P, 1)
    first, created1 = store.open_operation(T, P, 1, "beta")
    second, created2 = store.open_operation(T, P, 1, "beta")
    assert (created1, created2) == (True, False)
    assert first.id == second.id == operation_id(T, P, 1, "beta")
    rec = store.get_record(T, P, 1)
    assert rec is not None and rec.status == "queued"


def test_an_operation_needs_its_record(store: StartupStoreLike) -> None:
    with pytest.raises(Exception):  # noqa: B017,PT011 - LookupError (JSON) / FK violation (PG)
        store.open_operation(T, P, 9, "beta")


def test_add_project_touches_only_its_own_record(store: StartupStoreLike) -> None:
    store.ensure_record(T, SIBLING, 1)
    _opened(store)
    sibling = store.get_record(T, SIBLING, 1)
    assert sibling is not None and sibling.status == "awaiting_completion"


def test_one_live_claim_and_a_stale_result_is_rejected(store: StartupStoreLike) -> None:
    op_id = _opened(store)
    first = store.claim(op_id, now=NOW, lease=LEASE)
    assert first is not None and first.attempt == 1 and first.attempt_token
    assert store.claim(op_id, now=NOW + timedelta(minutes=5), lease=LEASE) is None
    # The lease expires; a new attempt claims the same operation.
    later = NOW + timedelta(minutes=11)
    second = store.claim(op_id, now=later, lease=LEASE)
    assert second is not None and second.attempt == 2 and second.id == op_id
    stale = Outcome(status="verified", baseline_ref="old")
    assert store.finish(op_id, first.attempt_token or "", stale, now=later) is False
    assert store.finish(op_id, second.attempt_token or "", Outcome(status="verified",
                        baseline_ref="b1"), now=later) is True  # fmt: skip
    rec = store.get_record(T, P, 1)
    assert rec is not None and rec.status == "verified" and rec.baseline_ref == "b1"


def test_an_expired_lease_cannot_commit(store: StartupStoreLike) -> None:
    op_id = _opened(store)
    op = store.claim(op_id, now=NOW, lease=LEASE)
    assert op is not None
    late = NOW + LEASE + timedelta(seconds=1)
    assert (
        store.finish(op_id, op.attempt_token or "", Outcome(status="verified"), now=late) is False
    )


def test_a_final_outcome_is_never_rerun(store: StartupStoreLike) -> None:
    op_id = _opened(store)
    op = store.claim(op_id, now=NOW, lease=LEASE)
    assert op is not None
    receipt = {"type": "alpha.v1", "mode": "full"}
    out = Outcome(status="partial", reason="2 gaps", successor_receipt=receipt)
    assert store.finish(op_id, op.attempt_token or "", out, now=NOW) is True
    again, created = store.open_operation(T, P, 1, "beta")
    assert created is False and again.committed
    assert store.claim(op_id, now=NOW + timedelta(hours=1), lease=LEASE) is None
    assert store.reopen(op_id, now=NOW + timedelta(hours=1)) is None
    rec = store.get_record(T, P, 1)
    assert rec is not None and rec.successor_receipt == receipt


def test_a_blocked_stop_reopens_the_same_operation(store: StartupStoreLike) -> None:
    op_id = _opened(store)
    op = store.claim(op_id, now=NOW, lease=LEASE)
    assert op is not None
    blocked = Outcome(status="blocked", block_kind="grant", reason="repo left the installation")
    assert store.finish(op_id, op.attempt_token or "", blocked, now=NOW) is True
    rec = store.get_record(T, P, 1)
    assert rec is not None and (rec.status, rec.block_kind) == ("blocked", "grant")
    # Nothing claims a blocked operation until it is reopened.
    assert store.claim(op_id, now=NOW + timedelta(minutes=1), lease=LEASE) is None
    reopened = store.reopen(op_id, now=NOW + timedelta(minutes=2))
    assert reopened is not None and reopened.id == op_id
    resumed = store.claim(op_id, now=NOW + timedelta(minutes=3), lease=LEASE)
    assert (
        resumed is not None and resumed.attempt == 2 and resumed.attempt_token != op.attempt_token
    )


def test_a_superseded_generation_fences_its_tokens(store: StartupStoreLike) -> None:
    op_id = _opened(store)
    op = store.claim(op_id, now=NOW, lease=LEASE)
    assert op is not None
    assert store.supersede(T, P, 1) is True
    assert store.supersede(T, P, 1) is False
    assert store.finish(op_id, op.attempt_token or "", Outcome(status="verified"), now=NOW) is False
    rec = store.get_record(T, P, 1)
    assert rec is not None and rec.status == "superseded"
    assert store.claim(op_id, now=NOW + timedelta(hours=1), lease=LEASE) is None


def test_an_outcome_names_its_block_kind_only_when_blocked() -> None:
    with pytest.raises(ValidationError):
        Outcome(status="blocked")
    with pytest.raises(ValidationError):
        Outcome(status="failed", block_kind="grant")
    assert Outcome(status="blocked", block_kind="budget").block_kind == "budget"


def test_concurrent_triggers_open_one_operation_on_postgres(
    store: StartupStoreLike,
) -> None:
    if isinstance(store, StartupStore):
        pytest.skip("real Postgres only")
    store.ensure_record(T, P, 1)
    results: list[bool] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def trigger() -> None:
        try:
            barrier.wait()
            _op, created = store.open_operation(T, P, 1, "beta")
            results.append(created)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=trigger) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert results.count(True) == 1 and len(results) == 8


def test_concurrent_claims_hand_out_one_token_on_postgres(store: StartupStoreLike) -> None:
    if isinstance(store, StartupStore):
        pytest.skip("real Postgres only")
    op_id = _opened(store)
    got: list[Any] = []
    barrier = threading.Barrier(6)

    def worker() -> None:
        barrier.wait()
        got.append(store.claim(op_id, now=NOW, lease=LEASE))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for g in got if g is not None) == 1
