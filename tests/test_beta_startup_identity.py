"""beta-startup-lifecycle task 1: project identity, generation-aware baselines.

The Postgres half needs ``MINIONS_TEST_DATABASE_URL`` (a scratch database)
and is skipped without it. It runs migration 0063 over POPULATED 0045
tables and checks that old readers still work.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from minions.baseline.model import BaselineFacts, ProjectBaseline
from minions.baseline.store import BaselineStore
from minions.startup.identity import (
    ProjectRef,
    ProjectRefError,
    enrollment_enabled,
    resolve_project_ref,
    startup_key,
)

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"


def _baseline(generation: int = 1, sha: str = "a" * 40) -> ProjectBaseline:
    return ProjectBaseline(
        tenant_id=T,
        project="go-tally",
        source="onboarding",
        head_sha=sha,
        facts=BaselineFacts(languages={"go": 3}),
        generation=generation,
    )


# ---- identity ---------------------------------------------------------------


def test_the_startup_key_is_canonical_text() -> None:
    upper = startup_key(T.upper(), P.upper(), 1)
    assert upper == f"{T}:{P}:g1"
    assert ProjectRef(tenant_id=T, project_id=P, name="go-tally").key() == upper


def test_a_ref_refuses_a_bad_generation_or_mode() -> None:
    with pytest.raises(ValueError, match="generation"):
        ProjectRef(tenant_id=T, project_id=P, name="x", generation=0)
    with pytest.raises(ValueError, match="mode"):
        ProjectRef(tenant_id=T, project_id=P, name="x", startup_mode="alpha")  # type: ignore[arg-type]


def test_enrollment_is_off_unless_explicitly_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_BETA_ENROLLMENT", raising=False)
    assert enrollment_enabled() is False
    for value in ("1", "true", "yes", "ON"):
        monkeypatch.setenv("MINIONS_BETA_ENROLLMENT", value)
        assert enrollment_enabled() is False
    monkeypatch.setenv("MINIONS_BETA_ENROLLMENT", "on")
    assert enrollment_enabled() is True


class FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.sql = ""

    def execute(self, sql: str, params: tuple[Any, ...]) -> None:
        self.sql = sql

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows


def test_resolving_a_ref_refuses_none_and_many() -> None:
    row = (T, P, "go-tally", 1, "legacy")
    ref = resolve_project_ref(FakeCursor([row]), T, name="go-tally")
    assert ref.project_id == P and ref.enrolled is False
    with pytest.raises(ProjectRefError, match="no project"):
        resolve_project_ref(FakeCursor([]), T, name="nope")
    with pytest.raises(ProjectRefError, match="refused"):
        resolve_project_ref(FakeCursor([row, row]), T, name="go-tally")
    with pytest.raises(ValueError, match="exactly one"):
        resolve_project_ref(FakeCursor([row]), T)


# ---- generation-aware baselines (JSON) --------------------------------------


def test_each_generation_keeps_its_own_starting_snapshot(tmp_path: Path) -> None:
    current = {"gen": 1}
    store = BaselineStore(tmp_path / "b.json", current_generation_for=lambda _t, _p: current["gen"])
    assert store.save_if_absent(_baseline(1, "a" * 40)) is True
    assert store.save_if_absent(_baseline(1, "b" * 40)) is False  # written once
    # The repo is replaced: generation 2 has no starting point yet, and the
    # old repo's snapshot is never presented as its start.
    current["gen"] = 2
    assert store.get(T, "go-tally") is None
    assert store.save_if_absent(_baseline(2, "c" * 40)) is True
    got = store.get(T, "go-tally")
    assert got is not None and got.generation == 2 and got.head_sha == "c" * 40
    # The old generation stays readable as history.
    old = store.get(T, "go-tally", generation=1)
    assert old is not None and old.head_sha == "a" * 40


def test_an_old_json_row_reads_as_generation_one(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    row = {
        "tenant_id": T,
        "project": "go-tally",
        "captured_at": "2026-12-20T00:00:00Z",
        "source": "onboarding",
        "head_sha": None,
        "facts": {},
    }
    path.write_text(json.dumps([row]))
    got = BaselineStore(path).get(T, "go-tally")
    assert got is not None and got.generation == 1


# ---- Postgres: populated-data migration and the transaction -----------------


@pytest.fixture
def pg(monkeypatch: pytest.MonkeyPatch) -> Any:
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        for t in ("project_baselines", "project_summaries", "project_directions"):
            conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
        conn.execute("DROP TABLE IF EXISTS tenant_projects CASCADE")
        conn.execute("CREATE TABLE IF NOT EXISTS jobs (kind TEXT)")  # scratch db only
        # tenant_projects as the web app bootstraps it.
        conn.execute(
            "CREATE TABLE tenant_projects (tenant_id UUID NOT NULL, project TEXT NOT NULL, "
            "manifest_json JSONB NOT NULL DEFAULT '{}'::jsonb, "
            "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), PRIMARY KEY (tenant_id, project))"
        )
        conn.execute((MIGRATIONS / "0045_project_direction.sql").read_text())
        # Populated BEFORE 0063: two projects, one with a 0045 baseline.
        conn.execute(
            "INSERT INTO tenant_projects (tenant_id, project) VALUES (%s, 'go-tally'), "
            "(%s, 'ts-tally')",
            (T, T),
        )
        conn.execute(
            "INSERT INTO project_baselines (tenant_id, project, source, head_sha, facts) "
            "VALUES (%s, 'go-tally', 'onboarding', 'abc', '{}'::jsonb)",
            (T,),
        )
        conn.execute((MIGRATIONS / "0063_beta_startup_identity.sql").read_text())
        conn.execute((MIGRATIONS / "0063_beta_startup_identity.sql").read_text())  # idempotent
        yield conn


def test_the_migration_fills_identity_on_populated_rows(pg: Any) -> None:
    rows = pg.execute(
        "SELECT project, project_id, startup_mode, current_generation FROM tenant_projects "
        "ORDER BY project"
    ).fetchall()
    assert [r[0] for r in rows] == ["go-tally", "ts-tally"]
    assert all(r[1] is not None for r in rows)
    assert rows[0][1] != rows[1][1]  # one uuid per project
    assert {r[2] for r in rows} == {"legacy"}  # enrollment stays off
    assert {r[3] for r in rows} == {1}
    b = pg.execute("SELECT generation, project_id FROM project_baselines").fetchall()
    assert b == [(1, rows[0][1])]


def test_old_readers_still_find_one_row(pg: Any) -> None:
    # The 0045 reader's own query, unchanged.
    r = pg.execute(
        "SELECT tenant_id, project, captured_at, source, head_sha, facts "
        "FROM project_baselines WHERE tenant_id = %s AND project = %s",
        (T, "go-tally"),
    ).fetchall()
    assert len(r) == 1


def test_the_new_key_allows_a_second_generation_only(pg: Any) -> None:
    import psycopg

    pg.execute(
        "INSERT INTO project_baselines (tenant_id, project, source, generation, facts) "
        "VALUES (%s, 'go-tally', 'onboarding', 2, '{}'::jsonb)",
        (T,),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        pg.execute(
            "INSERT INTO project_baselines (tenant_id, project, source, generation, facts) "
            "VALUES (%s, 'go-tally', 'onboarding', 2, '{}'::jsonb)",
            (T,),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        pg.execute("UPDATE tenant_projects SET startup_mode = 'alpha'")


def test_postgres_store_reads_the_current_generation_only(pg: Any) -> None:
    from minions.baseline.store_postgres import PostgresBaselineStore

    store = PostgresBaselineStore()
    got = store.get(T, "go-tally")
    assert got is not None and got.generation == 1 and got.project_id is not None
    pg.execute("UPDATE tenant_projects SET current_generation = 2 WHERE project = 'go-tally'")
    assert store.get(T, "go-tally") is None  # never the old repo's snapshot
    assert store.save_if_absent(_baseline(2)) is True
    now = store.get(T, "go-tally")
    assert now is not None and now.generation == 2
    # A project with no tenant_projects row (a founder project) reads generation 1.
    assert store.get(T, "unlisted") is None


def test_the_snapshot_joins_the_callers_transaction(pg: Any) -> None:
    import psycopg

    from minions.baseline.store_postgres import PostgresBaselineStore

    store = PostgresBaselineStore()
    assert TEST_DB is not None
    # Rolled back with the caller: nothing is left behind.
    with psycopg.connect(TEST_DB) as conn:
        assert store.save_if_absent(_baseline(3), conn=conn) is True
        conn.rollback()
    assert store.get(T, "go-tally", generation=3) is None
    # Committed with the caller.
    with psycopg.connect(TEST_DB) as conn:
        assert store.save_if_absent(_baseline(3), conn=conn) is True
        conn.commit()
    assert store.get(T, "go-tally", generation=3) is not None


def test_capture_raises_inside_a_transaction_and_swallows_outside() -> None:
    from types import SimpleNamespace

    from minions.baseline import capture

    class Broken:
        def get(self, *_a: Any, **_k: Any) -> None:
            return None

        def save_if_absent(self, *_a: Any, **_k: Any) -> bool:
            raise RuntimeError("db down")

    manifest = SimpleNamespace(name="go-tally", stage=None, tenant_id=T)
    profile = SimpleNamespace(recent_commits=[])
    orig_tenant, orig_facts = capture.baseline_tenant, capture.facts_from_profile
    capture.baseline_tenant = lambda _m: T  # type: ignore[assignment]
    capture.facts_from_profile = lambda _p, _s: BaselineFacts()  # type: ignore[assignment]
    try:
        assert capture.capture_from_profile(Broken(), manifest, profile) is False  # type: ignore[arg-type]
        with pytest.raises(RuntimeError, match="db down"):
            capture.capture_from_profile(Broken(), manifest, profile, conn=object())  # type: ignore[arg-type]
    finally:
        capture.baseline_tenant = orig_tenant  # type: ignore[assignment]
        capture.facts_from_profile = orig_facts  # type: ignore[assignment]
