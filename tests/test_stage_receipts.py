"""#751 T-1b: the additive, append-only order stage receipts."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from minions.stage_receipts.model import KINDS, SOURCES, StageReceipt
from minions.stage_receipts.record import record
from minions.stage_receipts.store import StageReceiptStore

T, T2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
P = "go-tally"
AT = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
MIGRATION = Path(__file__).resolve().parents[1] / (
    "src/minions/db/migrations/0070_order_stage_receipts.sql"
)
PG = os.environ.get("MINIONS_TEST_DATABASE_URL")


def fields(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tenant_id": T, "project": P, "decision_id": "d1", "order_id": "o1",
        "repo": "acme/go-tally", "pr_number": 7, "kind": "merged", "status": "merged",
        "source_time": AT, "observed_at": AT + timedelta(hours=1), "source": "github",
        "reference": "acme/go-tally#7", "merge_sha": "m7",
    }  # fmt: skip
    base.update(kw)
    return base


def receipt(**kw: Any) -> StageReceipt:
    return StageReceipt(**fields(**kw))


# ---- the event's identity -------------------------------------------------------


def test_observing_the_same_event_again_is_the_same_receipt() -> None:
    a = receipt()
    b = receipt(observed_at=AT + timedelta(days=2))  # a later mirror pass
    assert a.idempotency_key == b.idempotency_key and a.id == b.id


@pytest.mark.parametrize(
    "change",
    [
        {"status": "closed"},  # a new status
        {"source_time": AT + timedelta(minutes=1)},  # a new retry
        {"kind": "pr_opened"},
        {"reference": "acme/go-tally#8"},
        {"order_id": "o2"},  # the same PR for another order: its own receipt
        {"tenant_id": T2},
    ],
)
def test_a_new_status_retry_order_or_tenant_is_a_new_receipt(change: dict[str, Any]) -> None:
    assert receipt().idempotency_key != receipt(**change).idempotency_key


def test_the_same_instant_in_another_offset_is_the_same_event() -> None:
    same = AT.astimezone(timezone(timedelta(hours=-7)))
    assert receipt(source_time=same).idempotency_key == receipt().idempotency_key


# ---- what a receipt refuses -------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"source_time": datetime(2026, 12, 28, 12, 0)},  # naive: never guessed
        {"observed_at": datetime(2026, 12, 28, 13, 0)},
        {"source_time": None},
        {"kind": "opened_maybe"},
        {"source": "observed"},  # an observation is never a source of event time
        {"order_id": ""},
        {"reference": "  "},
        {"repo": None},  # a PR number needs its repository
        {"pr_number": 0},
        {"generation": 0},
        {"extra_field": 1},
    ],
)
def test_an_invalid_receipt_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        receipt(**bad)


def test_the_kinds_and_sources_match_the_migration() -> None:
    sql = MIGRATION.read_text()
    for k in KINDS:
        assert f"'{k}'" in sql
    for s in SOURCES:
        assert f"'{s}'" in sql
    assert "'observed'" not in sql


def test_the_repository_is_canonical() -> None:
    assert receipt(repo="Acme/Go-Tally.git").repo == "acme/go-tally"


# ---- the JSON store ----------------------------------------------------------------


def test_the_store_is_append_only_and_tells_duplicate_from_conflict(tmp_path: Path) -> None:
    store = StageReceiptStore(tmp_path / "r.json")
    a = receipt()
    assert store.put(a) == "written"
    assert store.put(receipt(observed_at=AT + timedelta(days=3))) == "duplicate"
    # Same event identity, different facts: the first stands.
    assert store.put(receipt(merge_sha="other")) == "conflict"
    assert store.for_decisions(T, P, ["d1"]) == [a]
    assert store.put(receipt(status="closed")) == "written"
    assert len(store.for_decisions(T, P, ["d1"])) == 2


def test_reads_are_scoped_to_tenant_project_and_decision(tmp_path: Path) -> None:
    store = StageReceiptStore(tmp_path / "r.json")
    for kw in ({}, {"tenant_id": T2}, {"project": "other"}, {"decision_id": "d2"}):
        store.put(receipt(**kw))
    got = store.for_decisions(T, P, ["d1"])
    assert [(r.tenant_id, r.project, r.decision_id) for r in got] == [(T, P, "d1")]
    assert store.for_decisions(T, P, []) == []


def test_reads_come_back_in_source_time_order(tmp_path: Path) -> None:
    store = StageReceiptStore(tmp_path / "r.json")
    late = receipt()
    early = receipt(kind="pr_opened", status="opened", source_time=AT - timedelta(hours=2))
    store.put(late)
    store.put(early)
    assert [r.kind for r in store.for_decisions(T, P, ["d1"])] == ["pr_opened", "merged"]


# ---- the producer's one entry point --------------------------------------------------


def test_record_never_raises_and_says_what_happened(tmp_path: Path) -> None:
    store = StageReceiptStore(tmp_path / "r.json")
    assert record(store, **fields()) == "written"
    assert record(store, **fields()) == "duplicate"
    assert record(store, **fields(merge_sha="x")) == "conflict"
    assert record(store, **fields(source_time=datetime(2026, 12, 28, 12, 0))) == "rejected"
    assert record(store, **fields(unknown=1)) == "rejected"

    class Down:
        def put(self, r: StageReceipt) -> str:
            raise ConnectionError("database unreachable")

        def for_decisions(self, *a: Any) -> list[StageReceipt]:
            return []

    assert record(Down(), **fields()) == "failed"  # type: ignore[arg-type]

    def broken_factory() -> Any:
        raise RuntimeError("no database URL")

    assert record(broken_factory, **fields()) == "failed"


def test_the_factory_uses_json_when_asked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from minions.stage_receipts.store_factory import make_stage_receipt_store

    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    assert isinstance(make_stage_receipt_store(tmp_path / "x.json"), StageReceiptStore)


# ---- Postgres ----------------------------------------------------------------------------


@pytest.mark.skipif(not PG, reason="needs MINIONS_TEST_DATABASE_URL")
def test_postgres_keeps_the_same_rules_under_rls(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real migration (twice: idempotent), the real store, the app role
    and RLS: a tenant sees and writes only its own receipts, and the app
    role cannot update or delete one."""
    import psycopg

    from minions.db.connection import connect, tenant_scope
    from minions.stage_receipts.store_postgres import PostgresStageReceiptStore

    assert PG is not None
    schema = f"osr_{uuid4().hex[:8]}"
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
        conn.execute(f"SET search_path TO {schema}")
        conn.execute(MIGRATION.read_text())
        conn.execute(MIGRATION.read_text())
    url = PG + ("&" if "?" in PG else "?") + f"options=-csearch_path%3D{schema}"
    monkeypatch.setenv("MINIONS_DATABASE_URL", url)
    monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
    store = PostgresStageReceiptStore()
    try:
        a = receipt()
        assert store.put(a) == "written"
        assert store.put(receipt(observed_at=AT + timedelta(days=1))) == "duplicate"
        assert store.put(receipt(merge_sha="other")) == "conflict"
        assert store.put(receipt(tenant_id=T2)) == "written"
        assert store.for_decisions(T, P, ["d1"]) == [a]

        with tenant_scope(T):
            assert [r.tenant_id for r in store.for_decisions(T2, P, ["d1"])] == []
            assert store.put(receipt(status="closed")) == "written"
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                store.put(receipt(tenant_id=T2, status="other"))
            for sql in (
                "UPDATE order_stage_receipts SET status = 'x'",
                "DELETE FROM order_stage_receipts",
            ):
                with (
                    pytest.raises(psycopg.errors.InsufficientPrivilege),
                    connect() as conn,
                    conn.cursor() as cur,
                ):
                    cur.execute(sql)
        assert len(store.for_decisions(T, P, ["d1"])) == 2
    finally:
        with psycopg.connect(PG, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
