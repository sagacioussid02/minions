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
from minions.lessons.store_postgres import PostgresLessonStore
from minions.models.learning import AgentLearningRecord
from minions.retro.store_postgres import PostgresRetroStore
from minions.scheduled.scheduler import _lessons_owed
from tests.test_lesson_producer import NOW
from tests.test_lesson_producer import SECOND as _SECOND
from tests.test_lesson_store import CANDIDATE, T, retro

# The live retro builder writes canonical seats ("engineer"); 0074's binding
# guard compares the stored seat as written, so the native fixture does too.
SECOND = _SECOND.model_copy(update={"seat": "engineer"})
PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = [
    next(Path("src/minions/db/migrations").glob(f"{n}_*.sql")) for n in ("0069", "0071", "0074")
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
        rep = produce(r, learning=learning, lessons=lessons, now=NOW)
    assert (rep.written, rep.bound, rep.failed) == (2, 2, [])
    got = learning.list_relevant(project="go-tally", limit=1, include_global=False)
    assert [x.fact for x in got] == [legacy.fact]
    assert [x.fact for x in learning.list_by_agent("engineer@go-tally")] == [legacy.fact]
    assert [x.fact for x in learning.list_all(include_inactive=True)] == [legacy.fact]
    assert learning.get(lesson_id(r, CANDIDATE)) is not None
    # Without the close's scope nothing is written.
    r2 = retros.write(retro(decision="d-2", lessons=[CANDIDATE]))
    assert produce(r2, learning=learning, lessons=lessons, now=NOW).failed == ["scope"]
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
        produce(done, learning=learning, lessons=lessons, now=NOW)
        # Only one of the owing retro's two lessons is bound.
        rec = record_for(owing, CANDIDATE)
        learning.save_if_absent(rec)
        lessons.bind(rec, bound_at=NOW)

    def row(r):  # type: ignore[no-untyped-def]
        return (r.tenant_id, r.project_id, r.project, r.decision_id, "written", r.written_at,
                None, r.id, len(r.lessons))  # fmt: skip

    now = NOW + timedelta(days=20)
    assert _lessons_owed([row(done), row(owing)], now) == {"d-owing"}
    # Past LESSONS_PRODUCE_FOR, nothing is owed.
    assert _lessons_owed([row(owing)], NOW + timedelta(days=60)) == set()
