"""Native PostgreSQL integration for the dark K-5 lesson state store.

No production database is resolved: supply MINIONS_TEST_DATABASE_URL
explicitly for a disposable scratch server with rights to create a temporary
schema and role.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from minions.db.connection import tenant_scope
from minions.lessons.provenance import UntrustedSourceError, retro_source_id
from minions.lessons.state import UnboundLessonError
from minions.lessons.store import (
    LessonTenantScopeError,
    NotAdmissibleError,
)
from minions.lessons.store_postgres import PostgresLessonStore, _event_cols
from minions.retro.store import RetroScopeError
from minions.retro.store_postgres import PostgresRetroStore
from tests.test_lesson_store import BOUND, CANDIDATE, OTHER_T, P2, P, T, ev, lesson, retro

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = [
    next(Path("src/minions/db/migrations").glob(f"{n}_*.sql"))
    for n in ("0069", "0071", "0074", "0076")
]
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")


@pytest.fixture
def pg(monkeypatch):  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "lessons_" + uuid4().hex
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
            conn.execute(MIGRATIONS[-1].read_text())  # idempotent
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            retros = PostgresRetroStore()
            yield conn, PostgresLessonStore(), retros
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def test_native_bind_from_the_stored_retro_events_and_closes(pg) -> None:  # type: ignore[no-untyped-def]
    conn, store, retros = pg
    r = retros.write(retro())
    other = retros.write(retro(tenant=OTHER_T, decision="o"))
    rec = lesson(r)
    with pytest.raises(LessonTenantScopeError):
        store.bind(rec, bound_at=BOUND)
    with pytest.raises(RetroScopeError):
        retros.for_scope(T, P, 1)
    with tenant_scope(T):
        tb, res = store.bind(rec, bound_at=BOUND)
        assert res == "written" and tb.binding.project_id == P
        assert store.bind(rec, bound_at=BOUND + timedelta(hours=1)) == (tb, "duplicate")
        assert store.binding(T, str(rec.id)) == tb
        assert store.scope_of(rec, tenant_id=T) == tb.scope
        # Another tenant's retro cannot be read in this tenant's scope.
        foreign = lesson(other, project="go-tally")
        with pytest.raises(UntrustedSourceError, match="cannot be read"):
            store.bind(foreign, bound_at=BOUND)
        scope = tb.scope
        with pytest.raises(NotAdmissibleError):
            store.append(ev(scope, "cited", 5))
        assert store.append(ev(scope, "presented", 1))[1] == "written"
        assert store.append(ev(scope, "presented", 1))[1] == "duplicate"
        assert store.append(ev(scope, "cited", 5))[1] == "written"
        with pytest.raises(NotAdmissibleError, match="not recorded yet"):
            store.append(ev(scope, "applied", 9))
        with pytest.raises(UnboundLessonError):
            store.append(ev(scope.model_copy(update={"project_id": P2}), "presented", 2))
        assert [e.state for e in store.events(scope)] == ["presented", "cited"]
        assert [x.id for x in retros.for_scope(T, P, 1)] == [r.id]
    with tenant_scope(OTHER_T), pytest.raises(LessonTenantScopeError):
        store.events(scope)
    # The same lesson id moved to another candidate is a conflict.
    r2 = retros.write(retro(decision="d-2", lessons=[CANDIDATE.model_copy(update={"text": "X."})]))
    moved = rec.model_copy(
        update={"source_id": retro_source_id(r2.id, "engineer", "preflight:test"), "fact": "X."}
    )
    # #815 r3: refused before the store looks (not that candidate's id).
    with tenant_scope(T), pytest.raises(UntrustedSourceError, match="deterministic id"):
        store.bind(moved, bound_at=BOUND)


def test_native_capitalized_role_round_trips(pg) -> None:  # type: ignore[no-untyped-def]
    # #818: the candidate seat and the record's role keep the writer's
    # casing; the binding must still save (migration 0076's guard compares
    # seats in canonical form) and read back under the canonical seat.
    _, store, retros = pg
    # #815 strict identity: the record's source id is the canonical one; the
    # role-cased alias of the same candidate is refused and writes nothing.
    r = retros.write(retro(lessons=[CANDIDATE.model_copy(update={"seat": "Engineer"})]))
    rec = lesson(r, role="Engineer")
    with tenant_scope(T):
        tb, res = store.bind(rec, bound_at=BOUND)
        assert res == "written" and tb.binding.seat == "engineer"
        again, res = store.bind(rec, bound_at=BOUND)
        assert res == "duplicate" and again == tb
        assert store.binding(T, str(rec.id)) == tb
        assert store.scope_of(rec, tenant_id=T) == tb.scope
        alias = lesson(r, role="Engineer", source_id=f"{r.id}#Engineer:preflight:test")
        with pytest.raises((UntrustedSourceError, UnboundLessonError)):
            store.bind(alias, bound_at=BOUND)
        assert store.binding(T, str(alias.id)) is None


def test_native_seat_spelling_matches_the_json_store(pg) -> None:  # type: ignore[no-untyped-def]
    # #815 r5 (Dot): 0076 trims only spaces. A space-padded seat binds in both
    # stores; a tab-padded one is refused in both, and writes nothing.
    _, store, retros = pg
    spaced = retros.write(retro(lessons=[CANDIDATE.model_copy(update={"seat": " Engineer "})]))
    rec = lesson(spaced, role="Engineer")
    with tenant_scope(T):
        tb, res = store.bind(rec, bound_at=BOUND)
        assert res == "written" and tb.binding.seat == "engineer"
    tabbed = retros.write(
        retro(
            decision="d-tab",
            lessons=[CANDIDATE.model_copy(update={"seat": "\tEngineer\t"})],
        )
    )
    bad = lesson(tabbed, role="Engineer")
    with tenant_scope(T):
        with pytest.raises((UntrustedSourceError, UnboundLessonError)):
            store.bind(bad, bound_at=BOUND)
        assert store.binding(T, str(bad.id)) is None


def test_native_concurrent_appends_store_one_row_each(pg) -> None:  # type: ignore[no-untyped-def]
    _, store, retros = pg
    r = retros.write(retro())
    rec = lesson(r)
    with tenant_scope(T):
        tb, _ = store.bind(rec, bound_at=BOUND)

    def go(i: int) -> str:
        with tenant_scope(T):
            return store.append(ev(tb.scope, "presented", i % 3))[1]

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(go, range(12)))
    assert results.count("written") == 3
    with tenant_scope(T):
        assert len(store.events(tb.scope)) == 3

    def bind(_: int) -> str:
        with tenant_scope(T):
            return PostgresLessonStore().bind(rec, bound_at=BOUND)[1]

    with ThreadPoolExecutor(6) as pool:
        assert set(pool.map(bind, range(6))) == {"duplicate"}


def test_native_rls_append_only_and_schema_backstops(pg) -> None:  # type: ignore[no-untyped-def]
    import psycopg

    conn, store, retros = pg
    r = retros.write(retro())
    rec = lesson(r)
    with tenant_scope(T):
        tb, _ = store.bind(rec, bound_at=BOUND)
        store.append(ev(tb.scope, "presented", 1))
    lid = str(rec.id)
    app = "SET LOCAL ROLE minions_app"

    def as_app(sql: str, params: tuple[object, ...] = (), tenant: str | None = T):  # type: ignore[no-untyped-def]
        with conn.transaction():
            conn.execute(app)
            if tenant is not None:
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            return conn.execute(sql, params).fetchall()

    # Strict RLS: no tenant, or another tenant, sees nothing.
    assert as_app("SELECT 1 FROM lesson_bindings", tenant=None) == []
    assert as_app("SELECT 1 FROM lesson_events", tenant=OTHER_T) == []
    assert len(as_app("SELECT 1 FROM lesson_events")) == 1
    # Append-only for the app role.
    for sql in (
        "UPDATE lesson_bindings SET protection = 'owner'",
        "DELETE FROM lesson_events",
        "TRUNCATE lesson_events",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_app(sql)
    # Backstops as the owner: a retro binding is never protected.
    with pytest.raises(psycopg.errors.CheckViolation, match="retro_standard"):
        conn.execute(
            "INSERT INTO lesson_bindings SELECT tenant_id, %s, lesson_version, "
            "project_id, generation, seat, source_kind, source_ref, source_item, source_revision, "
            "decision_id, terminal_receipt_id, 'owner', bound_at, "
            "jsonb_set(jsonb_set(binding, '{binding,lesson_id}', to_jsonb(%s::text)), "
            "'{protection}', '\"owner\"') FROM lesson_bindings",
            (NEW_LESSON, NEW_LESSON),
        )
    # Columns must equal their JSON.
    with pytest.raises(psycopg.errors.CheckViolation, match="identity"):
        conn.execute(
            "INSERT INTO lesson_events SELECT tenant_id, lesson_id, lesson_version, project_id, "
            "generation, seat, state, 'another-decision', run_id, order_id, order_revision, "
            "evidence, source_time, observed_at, repeat('e', 64), event FROM lesson_events"
        )
    assert lid


NEW_REF = str(uuid4())
NEW_LESSON = str(uuid4())


def _binding_sql(**over: str) -> str:
    """An INSERT copying the stored binding under a new lesson id, with the
    given columns (and their JSON) replaced, so only the guard can refuse it."""
    cols = {
        "project_id": "project_id", "generation": "generation", "source_ref": "source_ref",
        "decision_id": "decision_id", "bound_at": "bound_at",
    }  # fmt: skip
    cols.update(over)
    js = "jsonb_set(binding, '{binding,lesson_id}', to_jsonb(%(lesson)s::text))"
    for k in over:
        path = "{binding," + k + "}" if k in ("project_id", "generation") else "{" + k + "}"
        val = f"to_jsonb(({cols[k]})::text)" if k != "generation" else f"to_jsonb({cols[k]})"
        js = f"jsonb_set({js}, '{path}', {val})"
    return (
        "INSERT INTO lesson_bindings SELECT tenant_id, %(lesson)s::uuid, lesson_version, "
        f"{cols['project_id']}, {cols['generation']}, seat, source_kind, {cols['source_ref']}, "
        f"source_item, source_revision, {cols['decision_id']}, terminal_receipt_id, protection, "
        f"{cols['bound_at']}, {js} FROM lesson_bindings"
    )


def test_native_app_role_cannot_write_what_the_store_forbids(pg) -> None:  # type: ignore[no-untyped-def]
    """Dot #788 hold 1, at the database boundary, as the app role in tenant T."""
    import psycopg

    conn, store, retros = pg
    r = retros.write(retro())
    foreign = retros.write(retro(tenant=OTHER_T, decision="o"))
    sib = retros.write(retro(project_id=P2, decision="s"))
    gen2 = retros.write(retro(generation=2, decision="g"))
    rec = lesson(r)
    with tenant_scope(T):
        tb, _ = store.bind(rec, bound_at=BOUND)
        store.append(ev(tb.scope, "presented", 1))

    def as_app(sql: str, params: dict[str, object] | tuple[object, ...] = ()) -> None:
        with conn.transaction():
            conn.execute("SET LOCAL ROLE minions_app")
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (T,))
            conn.execute(sql, params)

    bad_sources = [
        ({"source_ref": f"'{foreign.id}'::uuid"}, "cross-tenant retro"),
        ({"source_ref": f"'{sib.id}'::uuid"}, "same-tenant sibling project's retro"),
        ({"source_ref": f"'{gen2.id}'::uuid"}, "same-tenant other generation's retro"),
        ({"project_id": f"'{P2}'::uuid"}, "binding claims another project"),
        ({"generation": "2"}, "binding claims another generation"),
        ({"decision_id": "'decision-x'"}, "binding claims another decision"),
    ]
    for over, why in bad_sources:
        with pytest.raises(psycopg.errors.CheckViolation, match="source retro"):
            as_app(_binding_sql(**over), {"lesson": str(uuid4())})
        assert why
    # A binding made before its retro was written (Dot #788 r2 item 2).
    with pytest.raises(psycopg.errors.CheckViolation, match="source retro"):
        as_app(
            _binding_sql(
                bound_at=f"'{(r.written_at - timedelta(days=1)).isoformat()}'::timestamptz"
            ),
            {"lesson": str(uuid4())},
        )
    # A use a day before the binding, and an event seen before it happened.
    early = ev(tb.scope, "presented", -60 * 24, run_id="run-early")
    with pytest.raises(psycopg.errors.CheckViolation, match="predates"):
        as_app(
            "INSERT INTO lesson_events VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s)",
            (*_event_cols(early), Jsonb(early.model_dump(mode="json"))),
        )
    seen = ev(tb.scope, "presented", 30, run_id="run-seen")
    unseen = seen.model_construct(
        **{**dict(seen), "observed_at": seen.source_time - timedelta(hours=1)}
    )
    with pytest.raises(psycopg.errors.CheckViolation, match="observed"):
        as_app(
            "INSERT INTO lesson_events VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s)",
            (*_event_cols(unseen), Jsonb(unseen.model_dump(mode="json"))),
        )
    # Applied and verified: complete, model-valid rows with correct hashes.
    for state in ("applied", "verified"):
        e = ev(tb.scope, state, 5)
        with pytest.raises(psycopg.errors.CheckViolation):
            as_app(
                "INSERT INTO lesson_events VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s, %s, %s)",
                (*_event_cols(e), Jsonb(e.model_dump(mode="json"))),
            )
    # A citation without its run's presentation.
    c = ev(tb.scope, "cited", 6, run_id="run-z")
    with pytest.raises(psycopg.errors.CheckViolation, match="presentation"):
        as_app(
            "INSERT INTO lesson_events VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s)",
            (*_event_cols(c), Jsonb(c.model_dump(mode="json"))),
        )
    # A valid citation by the app role still goes in.
    ok = ev(tb.scope, "cited", 7)
    as_app(
        "INSERT INTO lesson_events VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
        "%s, %s, %s, %s, %s)",
        (*_event_cols(ok), Jsonb(ok.model_dump(mode="json"))),
    )
    with tenant_scope(T):
        assert [e.state for e in store.events(tb.scope)] == ["presented", "cited"]
