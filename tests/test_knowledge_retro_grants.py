"""K-4 follow-up: the retro tables' app-role grants match their rules (0071)."""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

PG = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
T = "11111111-1111-1111-1111-111111111111"
P = "dddddddd-0000-0000-0000-0000000000aa"

_PRIVS = (
    "SELECT table_name, string_agg(privilege_type, ',' ORDER BY privilege_type) "
    "FROM information_schema.role_table_grants WHERE grantee = 'minions_app' "
    "AND table_schema = %s AND table_name IN ('knowledge_retros', "
    "'knowledge_retro_addenda') GROUP BY table_name ORDER BY table_name"
)


def test_the_migration_only_narrows_the_two_retro_tables() -> None:
    sql = (MIGRATIONS / "0071_knowledge_retro_append_only.sql").read_text()
    body = [ln for ln in sql.splitlines() if not ln.lstrip().startswith("--")]
    code = "\n".join(body)
    assert "ALL TABLES" not in code and "DEFAULT PRIVILEGES" not in code
    assert "REVOKE DELETE, TRUNCATE ON knowledge_retros FROM minions_app" in code
    assert "REVOKE UPDATE, DELETE, TRUNCATE ON knowledge_retro_addenda" in code


@pytest.mark.skipif(not PG, reason="needs MINIONS_TEST_DATABASE_URL")
def test_retros_update_but_never_delete_and_addenda_are_append_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With 0028's real default privileges on the schema: before 0071 the app
    role can delete retros and rewrite addenda; after it (run twice), a
    pending retro can still be updated to written, and nothing else can be
    changed or removed."""
    import psycopg

    from minions.db.connection import connect, tenant_scope

    assert PG is not None
    schema = f"krg_{uuid4().hex[:8]}"
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
        conn.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO minions_app"
        )
        conn.execute(f"SET search_path TO {schema}")
        conn.execute((MIGRATIONS / "0069_knowledge_retros.sql").read_text())
        # 0069 skips its policy when one of that name exists in any schema (as
        # in a shared test database); production has one schema. Make sure
        # this scratch schema has the same policy.
        for table in ("knowledge_retros", "knowledge_retro_addenda"):
            if not conn.execute(
                "SELECT 1 FROM pg_policies WHERE schemaname = %s AND tablename = %s",
                (schema, table),
            ).fetchone():
                conn.execute(
                    f"CREATE POLICY tenant_isolation ON {table} USING (tenant_id = COALESCE("
                    "NULLIF(current_setting('app.tenant_id', true), '')::uuid, tenant_id)) "
                    "WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', "
                    "true), '')::uuid, tenant_id))"
                )
        before = dict(conn.execute(_PRIVS, (schema,)).fetchall())
        fix = (MIGRATIONS / "0071_knowledge_retro_append_only.sql").read_text()
        conn.execute(fix)
        after = dict(conn.execute(_PRIVS, (schema,)).fetchall())
        conn.execute(fix)  # idempotent
        again = dict(conn.execute(_PRIVS, (schema,)).fetchall())
    assert before == {
        "knowledge_retro_addenda": "DELETE,INSERT,SELECT,UPDATE",
        "knowledge_retros": "DELETE,INSERT,SELECT,UPDATE",
    }
    assert (
        after
        == again
        == {
            "knowledge_retro_addenda": "INSERT,SELECT",
            "knowledge_retros": "INSERT,SELECT,UPDATE",
        }
    )

    url = PG + ("&" if "?" in PG else "?") + f"options=-csearch_path%3D{schema}"
    monkeypatch.setenv("MINIONS_DATABASE_URL", url)
    monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
    retro, addendum = str(uuid4()), str(uuid4())
    try:
        with tenant_scope(T):
            with connect() as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO knowledge_retros (id, tenant_id, project_id, project, "
                    "generation, decision_id, window_start, terminal_receipt_id, status, "
                    "created_at) VALUES (%s, %s, %s, 'p', 1, 'd', now(), 't', 'pending', now())",
                    (retro, T, P),
                )
                cur.execute(
                    "UPDATE knowledge_retros SET status = 'written', written_at = now() "
                    "WHERE id = %s",
                    (retro,),
                )
                cur.execute(
                    "INSERT INTO knowledge_retro_addenda (id, retro_id, tenant_id, project_id, "
                    "source_kind, source_ref, source_revision, created_at) VALUES "
                    "(%s, %s, %s, %s, 'correction', 'r', '1', now())",
                    (addendum, retro, T, P),
                )
                conn.commit()
            for sql in (
                "DELETE FROM knowledge_retros",
                "TRUNCATE knowledge_retros CASCADE",
                "UPDATE knowledge_retro_addenda SET source_ref = 'x'",
                "DELETE FROM knowledge_retro_addenda",
                "TRUNCATE knowledge_retro_addenda",
            ):
                with (
                    pytest.raises(psycopg.errors.InsufficientPrivilege),
                    connect() as conn,
                    conn.cursor() as cur,
                ):
                    cur.execute(sql)
            with connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT status FROM knowledge_retros WHERE id = %s", (retro,))
                assert cur.fetchone() == ("written",)
                cur.execute("SELECT count(*) FROM knowledge_retro_addenda")
                assert cur.fetchone() == (1,)
    finally:
        with psycopg.connect(PG, autocommit=True) as conn:
            conn.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM minions_app"
            )
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
