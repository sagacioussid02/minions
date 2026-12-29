"""Writer identity & observability (One Source of Truth PR 1, design D3).

Observe mode only: the probe identifies the database a process resolved,
factories log their non-Postgres fallbacks, and run records carry writer
stamps. Nothing here changes which backend a store uses.
"""

from __future__ import annotations

import logging
import sys
import types
from pathlib import Path

import pytest

from minions.db import identity
from minions.db.identity import (
    DatabaseIdentity,
    deployment_commit,
    fallback_reason,
    fleet_identity,
    log_store_fallback,
    observe_startup_identity,
    probe_database_identity,
    reset_writer_identity,
    stamp_run,
    writer_stamp,
)

NEON_URL = (
    "postgresql://someuser:somepassword@ep-cool-rain-12345678.c-2.us-east-1.aws.neon.tech"
    "/neondb?sslmode=require"
)
NEON_POOLER_URL = (
    "postgresql://someuser:somepassword@ep-cool-rain-12345678-pooler.c-2.us-east-1.aws.neon.tech"
    "/neondb?sslmode=require"
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "MINIONS_DATABASE_URL",
        "DATABASE_URL",
        "MINIONS_STORE_BACKEND",
        "MINIONS_FLEET",
        "MINIONS_EXPECTED_DB_IDENTITY",
        "MINIONS_COMMIT",
        "GITHUB_SHA",
        "VERCEL_GIT_COMMIT_SHA",
        "GITHUB_ACTIONS",
        "GITHUB_REPOSITORY",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_writer_identity()
    yield
    reset_writer_identity()


def _no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the secrets step of the URL chain resolve nothing."""
    from minions.secrets import SecretNotFound

    def _raise(name: str) -> str:
        raise SecretNotFound(name)

    monkeypatch.setattr("minions.secrets.get_secret", _raise)
    monkeypatch.setattr("minions.db.connection.get_secret", _raise)


# ---- the probe: URL-derived identity ---------------------------------------


def test_probe_reads_neon_endpoint_and_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    ident = probe_database_identity(verify=False)
    assert ident.endpoint == "ep-cool-rain-12345678"
    assert ident.database == "neondb"
    assert ident.source == "env:MINIONS_DATABASE_URL"
    assert ident.verified is False


def test_probe_normalizes_the_pooler_host_to_the_same_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_POOLER_URL)
    ident = probe_database_identity(verify=False)
    assert ident.endpoint == "ep-cool-rain-12345678"
    assert ident.label == "ep-cool-rain-12345678/neondb (unverified)"


def test_probe_never_leaks_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    ident = probe_database_identity(verify=False)
    assert "somepassword" not in str(ident)
    assert "someuser" not in str(ident)
    assert "somepassword" not in ident.label


def test_probe_env_precedence_matches_the_connection_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@ep-other-999.c-1.aws.neon.tech/otherdb")
    ident = probe_database_identity(verify=False)
    assert ident.source == "env:DATABASE_URL"
    assert ident.database == "otherdb"
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    ident = probe_database_identity(verify=False)
    assert ident.source == "env:MINIONS_DATABASE_URL"
    assert ident.database == "neondb"


def test_probe_parses_keyword_value_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", "host=ep-kv-42.aws.neon.tech dbname=plaindb user=x")
    ident = probe_database_identity(verify=False)
    assert ident.endpoint == "ep-kv-42"
    assert ident.database == "plaindb"


def test_probe_unresolved_when_nothing_resolves(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_secret(monkeypatch)
    ident = probe_database_identity()
    assert ident.endpoint is None
    assert ident.database is None
    assert ident.source == "none"
    assert ident.verified is False
    assert ident.label == "unresolved"


# ---- the probe: live verification ------------------------------------------


class _FakeCursor:
    def __init__(self, database: str) -> None:
        self._database = database

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str) -> None:
        assert "current_database()" in sql

    def fetchone(self) -> tuple[str]:
        return (self._database,)


class _FakeConn:
    def __init__(self, database: str) -> None:
        self._database = database

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._database)


def _fake_psycopg(monkeypatch: pytest.MonkeyPatch, database: str) -> None:
    module = types.ModuleType("psycopg")
    module.connect = lambda url, **kwargs: _FakeConn(database)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", module)


def test_probe_verifies_against_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    _fake_psycopg(monkeypatch, "neondb")
    ident = probe_database_identity()
    assert ident.verified is True
    assert ident.database == "neondb"
    assert ident.label == "ep-cool-rain-12345678/neondb"


def test_probe_flags_a_database_name_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    _fake_psycopg(monkeypatch, "anotherdb")
    ident = probe_database_identity()
    assert ident.verified is False
    assert ident.database == "anotherdb"  # the server's name wins
    assert "differs" in ident.detail


def test_probe_survives_a_failed_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    module = types.ModuleType("psycopg")

    def _boom(url: str, **kwargs: object) -> None:
        raise RuntimeError("connection string with credentials in the message")

    module.connect = _boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", module)
    ident = probe_database_identity()
    assert ident.verified is False
    assert ident.database == "neondb"
    assert "credentials" not in ident.detail  # only the exception class is kept
    assert "RuntimeError" in ident.detail


# ---- expected vs runtime ------------------------------------------------------


def test_expectation_verified_when_expected_matches_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    monkeypatch.setenv("MINIONS_EXPECTED_DB_IDENTITY", "ep-cool-rain-12345678/neondb")
    _fake_psycopg(monkeypatch, "neondb")
    ident = probe_database_identity()
    assert ident.expectation == "verified"
    assert ident.stamp_label == "ep-cool-rain-12345678/neondb|verified"


def test_expectation_mismatch_names_what_was_expected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    monkeypatch.setenv("MINIONS_EXPECTED_DB_IDENTITY", "ep-other-branch-999/neondb")
    _fake_psycopg(monkeypatch, "neondb")
    ident = probe_database_identity()
    assert ident.expectation == "mismatch"
    assert ident.expected == "ep-other-branch-999/neondb"
    assert ident.stamp_label.endswith("|mismatch")


def test_expectation_mismatch_when_a_database_was_expected_but_none_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_secret(monkeypatch)
    monkeypatch.setenv("MINIONS_EXPECTED_DB_IDENTITY", "ep-cool-rain-12345678/neondb")
    ident = probe_database_identity()
    assert ident.endpoint is None
    assert ident.expectation == "mismatch"


def test_expectation_match_unverified_when_the_connection_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    monkeypatch.setenv("MINIONS_EXPECTED_DB_IDENTITY", "ep-cool-rain-12345678/neondb")
    module = types.ModuleType("psycopg")

    def _boom(url: str, **kwargs: object) -> None:
        raise RuntimeError("down")

    module.connect = _boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", module)
    ident = probe_database_identity()
    assert ident.expectation == "match-unverified"


def test_expectation_defaults_to_no_expectation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    ident = probe_database_identity(verify=False)
    assert ident.expectation == "no-expectation"
    assert ident.expected is None


def test_fingerprint_comes_from_the_connection_not_stored_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two deployments whose URLs name different endpoints can never produce
    # the same fingerprint, whatever the databases contain: the endpoint id
    # is a property of the connection target, not of the data (a cloned
    # branch gets a new endpoint and so a new fingerprint).
    monkeypatch.setenv("MINIONS_DATABASE_URL", NEON_URL)
    a = probe_database_identity(verify=False)
    monkeypatch.setenv(
        "MINIONS_DATABASE_URL",
        "postgresql://u:p@ep-cloned-branch-555.c-2.us-east-1.aws.neon.tech/neondb",
    )
    b = probe_database_identity(verify=False)
    assert a.endpoint != b.endpoint
    assert a.database == b.database == "neondb"


# ---- fleet + commit ----------------------------------------------------------


def test_fleet_identity_prefers_the_explicit_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FLEET", "worker")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert fleet_identity() == "worker"


def test_fleet_identity_detects_github_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", "sagacioussid02/minions")
    assert fleet_identity() == "github-actions:sagacioussid02/minions"


def test_fleet_identity_defaults_to_local() -> None:
    assert fleet_identity() == "local"


def test_deployment_commit_prefers_env_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    assert deployment_commit() == "a" * 40


def test_deployment_commit_falls_back_to_git(monkeypatch: pytest.MonkeyPatch) -> None:
    commit = deployment_commit()
    assert commit != "unknown"
    assert len(commit) >= 7
    int(commit, 16)  # a hex sha from this repo's checkout


# ---- fallback logging --------------------------------------------------------


def test_fallback_reason() -> None:
    assert fallback_reason("json") == "explicit_json"
    assert fallback_reason("") == "no_database_url"
    assert fallback_reason("postgres") == "no_database_url"


def test_log_store_fallback_is_structured_and_deduped(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="minions.db.identity"):
        log_store_fallback("decisions", backend="json", reason="explicit_json")
        log_store_fallback("decisions", backend="json", reason="explicit_json")
        log_store_fallback("decisions", backend="json", reason="no_database_url")
    lines = [r.message for r in caplog.records if "store_backend_fallback" in r.message]
    assert len(lines) == 2  # the duplicate was deduped
    assert "store=decisions" in lines[0]
    assert "backend=json" in lines[0]
    assert "reason=explicit_json" in lines[0]
    assert "reason=no_database_url" in lines[1]


def test_factory_logs_its_explicit_json_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from minions.approval.store_factory import make_decision_store

    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    with caplog.at_level(logging.WARNING, logger="minions.db.identity"):
        make_decision_store(tmp_path / "d.json")
    assert any(
        "store=decisions" in r.message and "reason=explicit_json" in r.message
        for r in caplog.records
    )


def test_factory_logs_its_silent_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from minions.tasks.store_factory import make_task_store

    _no_secret(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="minions.db.identity"):
        make_task_store(tmp_path / "t.json")
    assert any(
        "store=tasks" in r.message and "reason=no_database_url" in r.message for r in caplog.records
    )


# ---- run-record stamps --------------------------------------------------------


def test_json_run_store_stamps_the_writer(tmp_path: Path) -> None:
    from minions.runs.api import run_scope
    from minions.runs.store import RunStore

    store = RunStore(tmp_path / "runs.json")
    tenant = "11111111-1111-1111-1111-111111111111"
    with run_scope("job", "stamped", tenant_id=tenant, store=store) as run:
        pass
    got = store.get(tenant, run.id)
    assert got is not None
    assert got.writer_fleet == "local"
    assert got.writer_commit not in (None, "", "unknown")
    assert got.writer_db == "json"  # honest: this run wrote a file, not the database


def test_stamp_run_postgres_uses_the_verified_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.runs.model import Run

    verified = DatabaseIdentity(
        endpoint="ep-cool-rain-12345678",
        database="neondb",
        source="env:X",
        verified=True,
        expectation="verified",
    )
    monkeypatch.setattr(identity, "probe_database_identity", lambda **kw: verified)
    reset_writer_identity()
    run = Run(tenant_id="t", kind="job", title="x")
    stamp_run(run, backend="postgres")
    assert run.writer_db == "ep-cool-rain-12345678/neondb|verified"
    assert run.writer_fleet == "local"


def test_stamp_run_never_overwrites_the_first_writer() -> None:
    from minions.runs.model import Run

    run = Run(tenant_id="t", kind="job", title="x", writer_db="ep-first/db", writer_fleet="worker")
    stamp_run(run, backend="json")
    assert run.writer_db == "ep-first/db"
    assert run.writer_fleet == "worker"
    assert run.writer_commit  # the unstamped field still gets filled


def test_writer_stamp_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def _counting_probe(**kwargs: object) -> DatabaseIdentity:
        nonlocal calls
        calls += 1
        return DatabaseIdentity(None, None, "none", False)

    monkeypatch.setattr(identity, "probe_database_identity", _counting_probe)
    reset_writer_identity()
    writer_stamp()
    writer_stamp()
    assert calls == 1


# ---- startup assertion (observe mode) ----------------------------------------


def test_observe_startup_identity_never_raises_without_a_database(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _no_secret(monkeypatch)
    with caplog.at_level(logging.WARNING, logger="minions.db.identity"):
        ident = observe_startup_identity("cli:cron")
    assert ident is not None
    assert ident.endpoint is None
    assert any("writer_identity" in r.message for r in caplog.records)


def test_observe_startup_identity_logs_a_verified_identity(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    verified = DatabaseIdentity(
        endpoint="ep-cool-rain-12345678",
        database="neondb",
        source="env:X",
        verified=True,
        expectation="verified",
    )
    monkeypatch.setattr(identity, "probe_database_identity", lambda **kw: verified)
    reset_writer_identity()
    with caplog.at_level(logging.INFO, logger="minions.db.identity"):
        ident = observe_startup_identity("cli:worker")
    assert ident is verified
    assert any("ep-cool-rain-12345678/neondb" in r.message for r in caplog.records)
    assert any("expectation=verified" in r.message for r in caplog.records)


# ---- queue provenance ----------------------------------------------------------


def _job(**overrides: object):  # type: ignore[no-untyped-def]
    from datetime import UTC, datetime
    from uuid import UUID

    from minions.jobs.models import Job, JobKind

    base: dict[str, object] = {
        "tenant_id": UUID("11111111-1111-1111-1111-111111111111"),
        "kind": JobKind.SCRUM,
        "run_at": datetime(2026, 12, 20, tzinfo=UTC),
    }
    base.update(overrides)
    return Job(**base)  # type: ignore[arg-type]


def test_job_enqueue_stamps_the_writer() -> None:
    from minions.jobs.fake import FakeJobStore

    store = FakeJobStore()
    job = store.enqueue(_job())
    assert job.writer_fleet == "local"
    assert job.writer_commit
    assert job.writer_db == "memory"  # the in-memory store wrote no database
    assert job.payload == {}  # provenance lives in columns, never the payload


def test_job_enqueue_keeps_a_caller_provided_writer_stamp() -> None:
    from minions.jobs.fake import FakeJobStore

    store = FakeJobStore()
    job = store.enqueue(_job(writer_fleet="scheduler", writer_db="ep-x/db|verified"))
    assert job.writer_fleet == "scheduler"
    assert job.writer_db == "ep-x/db|verified"


# ---- the migration -------------------------------------------------------------


def test_migration_0051_adds_the_writer_stamp_columns() -> None:
    sql = (
        Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0051_writer_stamps.sql"
    ).read_text()
    for column in ("writer_fleet", "writer_commit", "writer_db"):
        assert f"ADD COLUMN IF NOT EXISTS {column}" in sql


def test_migration_0052_adds_the_writer_stamp_columns_to_jobs() -> None:
    sql = (
        Path(__file__).resolve().parents[1] / "src/minions/db/migrations/0052_job_writer_stamps.sql"
    ).read_text()
    assert "ALTER TABLE jobs" in sql
    for column in ("writer_fleet", "writer_commit", "writer_db"):
        assert f"ADD COLUMN IF NOT EXISTS {column}" in sql
