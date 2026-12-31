"""Native PostgreSQL check of the paid-fallback budget read (#166, Dot #795).

No production database is resolved: supply MINIONS_TEST_DATABASE_URL
explicitly for a disposable scratch server with rights to create a temporary
schema.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from minions import llm_failover

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")
HOLDS = next(Path("src/minions/db/migrations").glob("0067_*.sql"))
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
OTHER = "9d24dd7e-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)

# The columns the budget read touches, as in 0001/0046 and the tenant tables.
_TABLES = """
CREATE TABLE cost_log (
    id BIGSERIAL PRIMARY KEY, ts TIMESTAMPTZ NOT NULL, project TEXT, tenant_id UUID,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0, payload JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE tenant_projects (
    tenant_id UUID NOT NULL, project TEXT NOT NULL, manifest_json JSONB,
    PRIMARY KEY (tenant_id, project)
);
"""


@pytest.fixture
def pg(monkeypatch):  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "fallback_" + uuid4().hex
    assert PG
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(_TABLES)
            conn.execute(HOLDS.read_text())
            conn.execute(
                "INSERT INTO tenant_projects VALUES (%s, 'go-tally-key', %s), (%s, 'ts', %s)",
                (
                    T, json.dumps({"name": "go-tally", "monthly_budget_usd": 10}),
                    T, json.dumps({"name": "ts-tally", "monthly_budget_usd": 10}),
                ),
            )  # fmt: skip
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            yield conn, schema
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def _cost(conn, usd: float, project: str | None = "go-tally", *, days: int = 1, **payload):  # type: ignore[no-untyped-def]
    conn.execute(
        "INSERT INTO cost_log (ts, project, tenant_id, cost_usd, payload) VALUES (%s,%s,%s,%s,%s)",
        (NOW - timedelta(days=days), project, T, usd, json.dumps(payload)),
    )


def _hold(conn, amount: float, consumed: float = 0, status: str = "open") -> str:  # type: ignore[no-untyped-def]
    hid = str(uuid4())
    conn.execute(
        "INSERT INTO budget_holds (id, tenant_id, project, operation, amount_usd, consumed_usd, "
        "status, reason, closed_at) VALUES (%s,%s,'go-tally','x',%s,%s,%s,%s,%s)",
        (hid, T, amount, consumed, status, "r" if status in ("unknown", "released") else None,
         NOW if status in ("settled", "released") else None),
    )  # fmt: skip
    return hid


def test_native_one_snapshot_counts_ledger_shared_pool_and_live_holds(pg) -> None:  # type: ignore[no-untyped-def]
    conn, _ = pg
    _cost(conn, 3.0)
    _cost(conn, 1.0, None)  # tenant-unattributed
    _cost(conn, 0.5, "")  # also unattributed
    _cost(conn, 40.0, "ts-tally")  # another project: never counted
    _cost(conn, 2.0, days=40)  # last month: lifetime only
    _cost(conn, 5.0, kind="estimate", entry_id="e1")  # replaced below
    _cost(conn, 1.25, supersedes="e1", lineage="verified")
    hid = _hold(conn, 2.0, 0.5)  # owns $0.5 of the ledger: keeps 1.5
    _cost(conn, 0.5, entry_id="h1", hold_id=hid)
    _hold(conn, 9.0, status="settled")  # not live
    read = llm_failover.read_budget(T, "go-tally", now=NOW)
    assert read.keys == ("go-tally-key",)
    assert read.month_usd == Decimal("7.750000")  # 3 + 1 + 0.5 + 1.25 + 0.5 + 1.5
    assert read.lifetime_usd == Decimal("9.750000")
    refusal = llm_failover.budget_refusal(
        tenant_id=T, project="go-tally", scope_tenant=None, run_tenant=T,
        run_project="go-tally-key", read=read, amount_usd=2.25,
    )  # fmt: skip
    assert refusal is None  # 7.75 + 2.25 == 10: fits exactly
    refusal = llm_failover.budget_refusal(
        tenant_id=T, project="go-tally", scope_tenant=None, run_tenant=None, run_project=None,
        read=read, amount_usd=2.250001,
    )  # fmt: skip
    assert refusal is not None and "tenant budget reached" in refusal


def test_native_settlement_in_flight_never_reads_as_free_headroom(pg) -> None:  # type: ignore[no-untyped-def]
    """Dot #795 hold 2: $8 ledger + $2 live hold before settlement, $10
    ledger + $0 live after; one statement sees $10 either way."""
    import psycopg

    conn, schema = pg
    _cost(conn, 8.0)
    hid = _hold(conn, 2.0)
    assert llm_failover.read_budget(T, "go-tally", now=NOW).month_usd == Decimal("10")
    with psycopg.connect(PG, autocommit=False) as other:  # type: ignore[arg-type]
        other.execute(f"SET search_path TO {schema}")
        other.execute(
            "INSERT INTO cost_log (ts, project, tenant_id, cost_usd) VALUES (%s,'go-tally',%s,2)",
            (NOW - timedelta(hours=1), T),
        )
        other.execute(
            "UPDATE budget_holds SET consumed_usd = 2, status = 'settled', closed_at = now() "
            "WHERE id = %s",
            (hid,),
        )
        # Uncommitted: the read still sees the hold and not the charge.
        assert llm_failover.read_budget(T, "go-tally", now=NOW).month_usd == Decimal("10")
        other.commit()
    assert llm_failover.read_budget(T, "go-tally", now=NOW).month_usd == Decimal("10")


def test_native_a_missing_holds_table_refuses_rather_than_reads_zero(pg) -> None:  # type: ignore[no-untyped-def]
    import psycopg

    conn, _ = pg
    conn.execute("DROP TABLE budget_holds")
    with pytest.raises(psycopg.errors.UndefinedTable):
        llm_failover.read_budget(T, "go-tally", now=NOW)
    from minions import cost

    token = cost._attribution.set(
        {"project": "go-tally", "decision_id": "d", "role": "engineer", "tenant_id": T}
    )
    try:
        with pytest.raises(llm_failover.FallbackBudgetError, match="unreadable"):
            llm_failover.tenant_budget_guard(None, 0.01)  # type: ignore[arg-type]
    finally:
        cost._attribution.reset(token)


def test_native_rows_of_another_tenant_never_count(pg) -> None:  # type: ignore[no-untyped-def]
    conn, _ = pg
    conn.execute(
        "INSERT INTO tenant_projects VALUES (%s, 'go-tally', %s)",
        (OTHER, json.dumps({"name": "go-tally", "monthly_budget_usd": 1})),
    )
    conn.execute(
        "INSERT INTO cost_log (ts, project, tenant_id, cost_usd) VALUES (%s,'go-tally',%s,50)",
        (NOW - timedelta(days=1), OTHER),
    )
    read = llm_failover.read_budget(T, "go-tally", now=NOW)
    assert len(read.manifests) == 1 and read.month_usd == Decimal("0")


def test_native_the_budget_read_trusts_only_verified_lineage(pg) -> None:  # type: ignore[no-untyped-def]
    """#796's admission rule (Dot, #795 retarget): an unverified or ambiguous
    replacement leaves its estimate counted, an unverified negative counts
    zero, and a hold's gross consumed_usd is never read."""
    conn, _ = pg
    _cost(conn, 4.0, kind="estimate", entry_id="e2")
    _cost(conn, 0.0, supersedes="e2")  # legacy, unverified
    _cost(conn, 3.0, kind="estimate", entry_id="e3")
    _cost(conn, 0.0, supersedes="e3", lineage="ambiguous")
    _cost(conn, 2.0, entry_id="f2")
    _cost(conn, -2.0, kind="correction", corrects="f2")  # unverified: counts 0
    _hold(conn, 1.0, 1.0)  # gross says spent; it owns no rows, so keeps $1
    read = llm_failover.read_budget(T, "go-tally", now=NOW)
    assert read.month_usd == Decimal("10")  # 4 + 3 + 2 + 1
    _cost(conn, -1.0, kind="correction", corrects="f2", lineage="verified")
    assert llm_failover.read_budget(T, "go-tally", now=NOW).month_usd == Decimal("9")
