"""Native PostgreSQL integration for the dark concern store (migration 0077).

No production database is resolved: supply MINIONS_TEST_DATABASE_URL for a
disposable scratch server that may create a temporary schema and role. The
migration runs on a fresh schema twice (idempotent); the store runs as the
app role with the transaction-local tenant GUC.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from minions.db.connection import tenant_scope
from minions.resilience.concerns import Concern, ConcernKey
from minions.resilience.detectors import Observation
from minions.resilience.store import ConcernStoreError
from minions.resilience.store_postgres import PostgresConcernStore

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATION = next(Path("src/minions/db/migrations").glob("*_resilience_concerns.sql"))
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")
T = str(uuid4())
U = str(uuid4())
NOW = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)


@pytest.fixture
def pg(monkeypatch: pytest.MonkeyPatch) -> Any:
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "concerns_" + uuid4().hex
    assert PG
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
            conn.execute(MIGRATION.read_text())
            conn.execute(MIGRATION.read_text())  # idempotent
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            yield conn
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def _obs(evidence: tuple[str, ...], *, tenant: str = T, label: str = "crew_failure") -> Observation:
    return Observation(
        "same_failure", tenant, "p", "org/repo", "k1", ("w1",), evidence, label, "same failure"
    )


def _concern(*obs: Observation, tenant: str = T, cause: str = "k1") -> Concern:
    return Concern(ConcernKey(tenant, "p", "org/repo", cause), tuple(obs))


def test_round_trip_and_replay(pg: Any) -> None:
    store = PostgresConcernStore()
    (a,) = store.record([_concern(_obs(("a1", "a2", "a3")))], NOW)
    (b,) = store.record(
        [_concern(_obs(("a3", "a2", "a1"))), _concern(_obs(("a1", "a2", "a3")))], NOW
    )
    assert a.concern_id == b.concern_id and b.count == 1
    assert [r.cause_key for r in store.list_for(T, "p")] == ["k1"]


def test_concurrent_writers_keep_one_concern_and_every_receipt(pg: Any) -> None:
    store = PostgresConcernStore()

    def write(i: int) -> None:
        store.record([_concern(_obs((f"e{i % 6}",)))], NOW)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(24)))
    (r,) = store.list_for(T, "p")
    assert r.count == 6


def test_conflicting_payload_rolls_back_the_batch(pg: Any) -> None:
    store = PostgresConcernStore()
    store.record([_concern(_obs(("a1",)))], NOW)
    other = _concern(
        Observation("same_failure", T, "p", "org/repo", "k2", ("w1",), ("b1",), "x", "r"),
        cause="k2",
    )
    with pytest.raises(ConcernStoreError):
        store.record([other, _concern(_obs(("a1",), label="unknown"))], NOW)
    assert [r.cause_key for r in store.list_for(T, "p")] == ["k1"]


def test_tenants_are_isolated_and_scope_is_required(pg: Any) -> None:
    store = PostgresConcernStore()
    store.record([_concern(_obs(("a1",)))], NOW)
    assert store.list_for(U, "p") == []
    with pytest.raises(ConcernStoreError):
        store.record([_concern(_obs(("a1",))), _concern(_obs(("a1",), tenant=U), tenant=U)], NOW)
    with tenant_scope(U), pytest.raises(ConcernStoreError):
        store.record([_concern(_obs(("a2",)))], NOW)


def test_app_role_cannot_update_or_delete(pg: Any) -> None:
    import psycopg

    PostgresConcernStore().record([_concern(_obs(("a1",)))], NOW)
    for sql in (
        "UPDATE resilience_concerns SET cause_key = 'x'",
        "DELETE FROM resilience_observations",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _as_app(pg, sql)


def _as_app(pg: Any, sql: str) -> None:
    with pg.transaction():
        pg.execute("SET LOCAL ROLE minions_app")
        pg.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
        pg.execute(sql)


# ---- r3: logical uniqueness and canonical evidence enforced by the database -----------

_INSERT_CONCERN = (
    "INSERT INTO resilience_concerns (tenant_id, concern_id, project_id, repo_id, cause_key,"
    " episode, opened_at) VALUES (%s, %s, 'p', %s, 'k9', 1, now())"
)


@pytest.mark.parametrize("repo", ["org/repo", None])
def test_db_refuses_two_ids_for_one_logical_cause(pg: Any, repo: str | None) -> None:
    import psycopg

    with pg.transaction():
        pg.execute("SET LOCAL ROLE minions_app")
        pg.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
        pg.execute(_INSERT_CONCERN, (T, "a" * 32, repo))
        with pytest.raises(psycopg.errors.UniqueViolation), pg.transaction():
            pg.execute(_INSERT_CONCERN, (T, "b" * 32, repo))


@pytest.mark.parametrize("evidence", [[" "], [""], ["a", "a"], [" a"], ["a", None]])
def test_db_refuses_blank_or_duplicate_evidence(pg: Any, evidence: list[str | None]) -> None:
    import psycopg

    with pg.transaction():
        pg.execute("SET LOCAL ROLE minions_app")
        pg.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
        pg.execute(_INSERT_CONCERN, (T, "c" * 32, None))
        with pytest.raises(psycopg.errors.CheckViolation), pg.transaction():
            pg.execute(
                "INSERT INTO resilience_observations (tenant_id, receipt_id, concern_id,"
                " detector, label, reason, evidence, observed_at)"
                " VALUES (%s, %s, %s, 'same_failure', 'x', 'r', %s, now())",
                (T, "d" * 32, "c" * 32, evidence),
            )


def test_store_refuses_a_cause_held_by_another_id_with_no_orphans(pg: Any) -> None:
    import psycopg

    pg.execute(
        "INSERT INTO resilience_concerns (tenant_id, concern_id, project_id, repo_id, cause_key,"
        " episode, opened_at) VALUES (%s, %s, 'p', 'org/repo', 'k1', 1, now())",
        (T, "e" * 32),
    )
    with pytest.raises(ConcernStoreError):
        PostgresConcernStore().record([_concern(_obs(("a1",)))], NOW)
    with psycopg.connect(PG or "", autocommit=True) as c:
        c.execute(f"SET search_path TO {pg.execute('SHOW search_path').fetchone()[0]}")
        n = c.execute("SELECT count(*) FROM resilience_observations").fetchone()
    assert n is not None and n[0] == 0


@pytest.mark.parametrize("project", ["\t", "p\n", " p", ""])
def test_db_refuses_untrimmed_scope(pg: Any, project: str) -> None:
    import psycopg

    with pg.transaction():
        pg.execute("SET LOCAL ROLE minions_app")
        pg.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
        with pytest.raises(psycopg.errors.CheckViolation), pg.transaction():
            pg.execute(
                "INSERT INTO resilience_concerns (tenant_id, concern_id, project_id, repo_id,"
                " cause_key, episode, opened_at) VALUES (%s, %s, %s, NULL, 'k', 1, now())",
                (T, "f" * 32, project),
            )


def test_db_refuses_a_second_receipt_id_for_one_observation(pg: Any) -> None:
    import psycopg

    insert = (
        "INSERT INTO resilience_observations (tenant_id, receipt_id, concern_id, detector,"
        " label, reason, evidence, observed_at)"
        " VALUES (%s, %s, %s, 'same_failure', 'x', 'r', %s, now())"
    )
    with pg.transaction():
        pg.execute("SET LOCAL ROLE minions_app")
        pg.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
        pg.execute(_INSERT_CONCERN, (T, "c" * 32, None))
        pg.execute(insert, (T, "1" * 32, "c" * 32, ["a", "b"]))
        with pytest.raises(psycopg.errors.UniqueViolation), pg.transaction():
            pg.execute(insert, (T, "2" * 32, "c" * 32, ["a", "b"]))
        with pytest.raises(psycopg.errors.CheckViolation), pg.transaction():
            pg.execute(insert, (T, "3" * 32, "c" * 32, ["b", "a"]))  # reordered is refused


def test_store_refuses_an_observation_held_by_another_receipt_id(pg: Any) -> None:
    from minions.resilience.store import concern_id

    store = PostgresConcernStore()
    (rec,) = store.record([_concern(_obs(("a1",)))], NOW)
    cid = concern_id(T, "p", "org/repo", "k1")
    assert rec.concern_id == cid
    pg.execute(
        "INSERT INTO resilience_observations (tenant_id, receipt_id, concern_id, detector,"
        " label, reason, evidence, observed_at)"
        " VALUES (%s, %s, %s, 'same_failure', 'x', 'r', %s, now())",
        (T, "9" * 32, cid, ["b1"]),
    )
    with pytest.raises(ConcernStoreError):
        store.record([_concern(_obs(("b1",)))], NOW)
    (after,) = store.list_for(T, "p")
    assert after.count == 2  # the raw row plus the first receipt; nothing new written
