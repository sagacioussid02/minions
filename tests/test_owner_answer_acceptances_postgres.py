"""Native PostgreSQL integration for the dark #779 acceptance ledger.

No production database is resolved: supply MINIONS_TEST_DATABASE_URL explicitly
for a disposable scratch server, with rights to create a temporary schema/role.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from minions.db.connection import tenant_scope
from minions.questions.answer_episode import AnswerCommand, AnswerRefusedError
from minions.questions.answer_episode_postgres import PostgresAnswerAcceptanceStore
from minions.questions.answer_projection import initial_marker
from tests.test_owner_answer_episode import authority, binding

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATION = next(Path("src/minions/db/migrations").glob("*_owner_answer_acceptances.sql"))
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")


@pytest.fixture
def pg_store(monkeypatch):
    import psycopg

    schema = "answer_" + uuid4().hex
    b = binding()
    b2 = binding()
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
            conn.execute(
                "CREATE TABLE tenant_projects (tenant_id uuid, project_id uuid, "
                "project text, current_generation integer, manifest_json jsonb, "
                "PRIMARY KEY (tenant_id, project_id))"
            )
            conn.execute(
                "CREATE TABLE questions (id text PRIMARY KEY, tenant_id uuid, "
                "project text, status text, payload jsonb)"
            )
            for tbl in ("questions", "tenant_projects"):
                conn.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
                conn.execute(
                    f"CREATE POLICY scoped ON {tbl} USING "
                    "(tenant_id = NULLIF(current_setting('app.tenant_id', true),'')::uuid)"
                )
            conn.execute(MIGRATION.read_text())
            conn.execute(MIGRATION.read_text())
            for i in (b, b2):
                conn.execute(
                    "INSERT INTO tenant_projects VALUES (%s,%s,'same',%s,%s)",
                    (i.tenant_id, i.project_id, i.generation, Jsonb({"source": {"repo": i.repo}})),
                )
                conn.execute(
                    "INSERT INTO questions VALUES (%s,%s,'same','open',%s)",
                    (
                        str(i.question_id),
                        i.tenant_id,
                        Jsonb(
                            {
                                "id": str(i.question_id),
                                "project": "same",
                                "status": "open",
                                "question": "Release planning?",
                                "owner_answer_episode": initial_marker(i),
                            }
                        ),
                    ),
                )
                conn.execute(
                    "INSERT INTO owner_answer_bindings VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (
                        i.tenant_id,
                        i.question_id,
                        i.project_id,
                        i.generation,
                        i.repo,
                        i.initial_revision,
                        Jsonb(i.model_dump(mode="json")),
                    ),
                )
            # Restrict login connection per native test, never a real tenant.
            from psycopg.conninfo import make_conninfo

            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            # Fixture ONLY, not the authenticated production resolver.
            state = {"allowed": True, "seen": 0}

            def resolver(connection, bound, payload):
                role, tenant = connection.execute(
                    "SELECT current_user, current_setting('app.tenant_id', true)"
                ).fetchone()
                assert role == "minions_app" and tenant == str(bound.tenant_id)
                assert payload["id"] == str(bound.question_id)
                state["seen"] += 1
                return authority(bound, grant_current=state["allowed"])

            yield conn, b, b2, PostgresAnswerAcceptanceStore(resolver), state
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def cmd(b, version=0, revision=None, *, choice="release_now", text="", kind="answer"):
    return AnswerCommand(
        binding=b,
        expected_version=version,
        expected_revision=revision or b.initial_revision,
        kind=kind,
        choice=choice,
        text=text,
    )


def test_native_replay_and_competing_tab(pg_store):
    conn, b, _, store, state = pg_store
    yes = cmd(b)
    no = cmd(b, choice="hold")

    def run(c):
        with tenant_scope(str(b.tenant_id)):
            try:
                return store.accept(c)
            except AnswerRefusedError:
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcome = list(pool.map(run, [yes, no]))
    assert sum(r is not None for r in outcome) == 1
    winning = yes if outcome[0] else no
    accepted = next(r for r in outcome if r is not None)
    assert run(winning) == accepted
    with tenant_scope(str(b.tenant_id)):
        assert store.read(b).turns == (accepted,)
        context = store.accept(
            cmd(b, 1, accepted.revision, choice=None, text="wait", kind="context")
        )
        with pytest.raises(AnswerRefusedError, match="last follow-up"):
            store.accept(cmd(b, 2, context.revision, choice=None, text="more", kind="context"))
        final = store.accept(cmd(b, 2, context.revision))
        assert final.version == 3 and store.read(b).current_choice == "release_now"
        assert store.accept(winning) == accepted
        state["allowed"] = False
        with pytest.raises(AnswerRefusedError):
            store.accept(winning)
        with pytest.raises(AnswerRefusedError):
            store.read(b)
    assert conn.execute("SELECT count(*) FROM owner_answer_acceptances").fetchone() == (3,)
    status, payload = conn.execute(
        "SELECT status,payload FROM questions WHERE id=%s", (str(b.question_id),)
    ).fetchone()
    assert status == "answered" and payload["owner_answer_episode"]["version"] == 3
    assert payload["owner_answer_episode"]["revision"] == final.revision
    assert payload["answer"] is None and payload["answered_by"] is None
    assert payload["question"] == "Release planning?"


def test_native_rls_no_scope_append_only_and_generation_fence(pg_store):
    import psycopg

    conn, b, other, store, state = pg_store
    with pytest.raises(AnswerRefusedError):
        store.accept(cmd(b))
    with tenant_scope(str(other.tenant_id)), pytest.raises(AnswerRefusedError):
        store.accept(cmd(b))
    with tenant_scope(str(b.tenant_id)):
        receipt = store.accept(cmd(b))
    with conn.transaction():
        conn.execute("SET LOCAL ROLE minions_app")
        # Missing scope is not founder fallback, even at SQL level.
        assert conn.execute("SELECT count(*) FROM owner_answer_bindings").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(b.tenant_id),))
        assert conn.execute("SELECT count(*) FROM owner_answer_bindings").fetchone() == (1,)
        for sql in (
            "UPDATE owner_answer_acceptances SET revision=revision",
            "DELETE FROM owner_answer_bindings",
            "TRUNCATE owner_answer_acceptances",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(sql)
    conn.execute(
        "UPDATE tenant_projects SET current_generation=2 WHERE project_id=%s", (b.project_id,)
    )
    seen = state["seen"]
    with tenant_scope(str(b.tenant_id)), pytest.raises(AnswerRefusedError):
        store.accept(cmd(b))
    assert state["seen"] == seen
    assert conn.execute("SELECT count(*) FROM owner_answer_acceptances").fetchone() == (1,)
    assert receipt.version == 1


def test_native_rollback_projection_failure_and_stale_row_refusal(pg_store):
    import psycopg

    conn, b, _, store, _ = pg_store
    command = cmd(b)
    conn.execute(
        "ALTER TABLE questions ADD CONSTRAINT test_projection_failure CHECK (status <> 'answered')"
    )
    with tenant_scope(str(b.tenant_id)):
        with pytest.raises(psycopg.errors.CheckViolation):
            store.accept(command)
        assert store.read(b).version == 0
    assert conn.execute("SELECT count(*) FROM owner_answer_acceptances").fetchone() == (0,)
    conn.execute("ALTER TABLE questions DROP CONSTRAINT test_projection_failure")
    with tenant_scope(str(b.tenant_id)):
        turn = store.accept(command)
        assert store.accept(command) == turn
    # A stale old writer (test superuser) overwrites the existing projection.
    conn.execute(
        "UPDATE questions SET payload = payload - 'owner_answer_episode' WHERE id=%s",
        (str(b.question_id),),
    )
    with tenant_scope(str(b.tenant_id)), pytest.raises(AnswerRefusedError, match="projection"):
        store.accept(command)
    with tenant_scope(str(b.tenant_id)), pytest.raises(AnswerRefusedError, match="projection"):
        store.read(b)
    assert conn.execute("SELECT count(*) FROM owner_answer_acceptances").fetchone() == (1,)
