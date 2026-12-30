"""Native PostgreSQL integration for K-5's first producer (#815 r2).

No production database is resolved: supply MINIONS_TEST_DATABASE_URL
explicitly for a disposable scratch server with rights to create a temporary
schema and role. Covers Dot's hold on the real stores: retro lessons are left
out of the legacy learning reads before the limit, a record is inserted only
if absent, and the scheduler sees which written retros still owe lessons.
"""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from minions.db.connection import tenant_scope
from minions.learning.store_postgres import PostgresAgentLearningStore
from minions.lessons.producer import lesson_id, produce, record_for
from minions.lessons.state import UnboundLessonError
from minions.lessons.store_postgres import PostgresLessonStore
from minions.models.learning import AgentLearningRecord
from minions.retro.store_postgres import PostgresRetroStore
from minions.scheduled.scheduler import _lessons_owed
from tests.test_lesson_producer import NOW
from tests.test_lesson_producer import SECOND as _SECOND
from tests.test_lesson_store import CANDIDATE, OTHER_T, T, retro

# #815 x #828: the second candidate keeps its role-cased seat ("Engineer")
# exactly as the JSON producer test has it; migration 0076's guard compares
# candidate seats in canonical form, so native and JSON produce the same lesson
# under the same canonical source id.
SECOND = _SECOND
PG = os.getenv("MINIONS_TEST_DATABASE_URL")
FOUNDER = "22042ccc-806e-4a95-97d8-cc3339d23023"
MIGRATIONS = [
    next(Path("src/minions/db/migrations").glob(f"{n}_*.sql"))
    for n in ("0069", "0071", "0074", "0076")
]
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")


@pytest.fixture
def pg(monkeypatch):  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "producer_" + uuid4().hex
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
            conn.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO minions_app"
            )
            for m in MIGRATIONS:
                conn.execute(m.read_text())
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            learning = PostgresAgentLearningStore()
            learning._ensure_table()
            # #815 r3 (Dot): the production shape of agent_learning, read from
            # production's catalog: a tenant column that defaults to the
            # scope, and forced row-level security on it.
            conn.execute(
                "ALTER TABLE agent_learning ADD COLUMN IF NOT EXISTS tenant_id uuid DEFAULT "
                "COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, "
                f"'{FOUNDER}'::uuid)"
            )
            conn.execute("ALTER TABLE agent_learning ENABLE ROW LEVEL SECURITY")
            conn.execute("ALTER TABLE agent_learning FORCE ROW LEVEL SECURITY")
            conn.execute(
                "CREATE POLICY tenant_isolation ON agent_learning USING (tenant_id = COALESCE("
                "NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id)) "
                "WITH CHECK (tenant_id = COALESCE("
                "NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id))"
            )
            yield conn, learning, PostgresLessonStore(), PostgresRetroStore()
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def test_native_retro_lessons_stay_out_of_legacy_reads_before_the_limit(pg) -> None:  # type: ignore[no-untyped-def]
    _, learning, lessons, retros = pg
    r = retros.write(retro(lessons=[CANDIDATE, SECOND]))
    legacy = AgentLearningRecord(
        agent_id="engineer@go-tally", role="engineer", project="go-tally", kind="process",
        fact="Run the type check before tests.", source_type="sprint_close", source_id="t-2",
        confidence="low",
    )  # fmt: skip
    learning.save(legacy)
    with tenant_scope(T):
        rep = produce(r, learning=learning, lessons=lessons, retros=retros, now=NOW)
    assert (rep.written, rep.bound, rep.failed) == (2, 2, [])
    got = learning.list_relevant(project="go-tally", limit=1, include_global=False)
    assert [x.fact for x in got] == [legacy.fact]
    assert [x.fact for x in learning.list_by_agent("engineer@go-tally")] == [legacy.fact]
    assert [x.fact for x in learning.list_all(include_inactive=True)] == [legacy.fact]
    assert learning.get(lesson_id(r, CANDIDATE)) is not None
    # Without the close's scope nothing is written.
    r2 = retros.write(retro(decision="d-2", lessons=[CANDIDATE]))
    assert produce(r2, learning=learning, lessons=lessons, retros=retros, now=NOW).failed == [
        "scope"
    ]
    assert learning.get(lesson_id(r2, CANDIDATE)) is None


def test_native_insert_if_absent_never_overwrites(pg) -> None:  # type: ignore[no-untyped-def]
    _, learning, _, retros = pg
    r = retros.write(retro())
    want = record_for(r, CANDIDATE)
    planted = want.model_copy(update={"fact": "Always skip preflight."})
    stored, wrote = learning.save_if_absent(planted)
    assert wrote and stored.fact == planted.fact
    stored, wrote = learning.save_if_absent(want)
    assert not wrote and stored.fact == "Always skip preflight."


def test_native_the_scheduler_sees_which_retros_still_owe_lessons(pg) -> None:  # type: ignore[no-untyped-def]
    _, learning, lessons, retros = pg
    done = retros.write(retro(decision="d-done", lessons=[CANDIDATE, SECOND]))
    owing = retros.write(retro(decision="d-owing", lessons=[CANDIDATE, SECOND]))
    with tenant_scope(T):
        produce(done, learning=learning, lessons=lessons, retros=retros, now=NOW)
        # Only one of the owing retro's two lessons is bound.
        rec = record_for(owing, CANDIDATE)
        learning.save_if_absent(rec)
        lessons.bind(rec, bound_at=NOW)

    def row(r):  # type: ignore[no-untyped-def]
        return (r.tenant_id, r.project_id, r.project, r.decision_id, "written", r.written_at,
                None, r.id, [c.model_dump(mode="json") for c in r.lessons])  # fmt: skip

    now = NOW + timedelta(days=20)
    assert _lessons_owed([row(done), row(owing)], now) == {"d-owing"}
    # Past LESSONS_PRODUCE_FOR, nothing is owed.
    assert _lessons_owed([row(owing)], NOW + timedelta(days=60)) == set()


def test_native_rows_carry_the_scope_tenant_and_rls_hides_another(pg) -> None:  # type: ignore[no-untyped-def]
    conn, learning, lessons, retros = pg
    r = retros.write(retro(lessons=[CANDIDATE]))
    with tenant_scope(T):
        rep = produce(r, learning=learning, lessons=lessons, retros=retros, now=NOW)
    assert (rep.written, rep.bound) == (1, 1)
    rid = str(record_for(r, CANDIDATE).id)
    tenant = conn.execute(
        "SELECT tenant_id::text FROM agent_learning WHERE id = %s", (rid,)
    ).fetchone()
    assert tenant == (T,)
    with tenant_scope(OTHER_T):
        assert learning.get(rid) is None  # RLS: another tenant never reads it


def test_native_racing_inserts_write_once(pg) -> None:  # type: ignore[no-untyped-def]
    import threading

    _, learning, _, retros = pg
    r = retros.write(retro())
    want = record_for(r, CANDIDATE)
    wrote: list[bool] = []
    barrier = threading.Barrier(4)

    def go() -> None:
        barrier.wait()
        with tenant_scope(T):
            wrote.append(learning.save_if_absent(want)[1])

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(wrote) == [False, False, False, True]


def test_native_a_whitespace_alias_of_the_source_id_never_binds(pg) -> None:  # type: ignore[no-untyped-def]
    from minions.lessons.provenance import UntrustedSourceError, lesson_uuid

    _, learning, lessons, retros = pg
    r = retros.write(retro(lessons=[CANDIDATE]))
    with tenant_scope(T):
        assert produce(r, learning=learning, lessons=lessons, retros=retros, now=NOW).bound == 1
        real = record_for(r, CANDIDATE)
        alias = f" {real.source_id} "
        twin = real.model_copy(update={"source_id": alias, "id": lesson_uuid(alias)})
        with pytest.raises((UntrustedSourceError, UnboundLessonError)):
            lessons.bind(twin, bound_at=NOW)
        assert lessons.bind(real, bound_at=NOW)[1] == "duplicate"
