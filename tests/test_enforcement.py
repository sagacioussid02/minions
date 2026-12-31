"""Enforcement machinery (One Source of Truth PR 4 — design D2/D4/D8, §3).

Everything here is dark by default: with ``MINIONS_ENFORCE_SOURCE_OF_TRUTH``
unset, the guard is PR 1's logging and nothing refuses. The tests pin both
halves — dark means identical behavior; enabled means loud refusal — plus
the D4 takeover rehearsal in an isolated tenant and the D8 demo-seed fence.
"""

from __future__ import annotations

import importlib.util
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from minions.db import enforcement, identity
from minions.db.enforcement import (
    StartupRefusedError,
    StoreUnavailableError,
    emit_enforcement_alert,
    enforce_startup_identity,
    enforcement_enabled,
    execution_allowed,
    execution_role,
    guard_store_fallback,
    reset_enforcement,
)
from minions.db.identity import DatabaseIdentity, WriterStamp, reset_writer_identity
from minions.jobs.fake import FakeJobStore
from minions.jobs.models import Job, JobKind, JobLostError, JobStatus
from minions.scheduled.tenant_execute import run_tenant_execute_sweep
from minions.scheduled.worker import WorkerDeps, run_worker_once
from minions.tenants import TenantProvisioningForbiddenError, provision_tenant

T0 = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)

_ENV_VARS = (
    "MINIONS_ENFORCE_SOURCE_OF_TRUTH",
    "MINIONS_EXECUTION_ROLE",
    "MINIONS_ALERT_WEBHOOK_URL",
    "MINIONS_DATABASE_URL",
    "DATABASE_URL",
    "MINIONS_STORE_BACKEND",
    "MINIONS_EXPECTED_DB_IDENTITY",
    "MINIONS_DEMO_SEED",
    "MINIONS_FLEET",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    reset_enforcement()
    reset_writer_identity()
    yield
    reset_enforcement()
    reset_writer_identity()


def _enforce(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_ENFORCE_SOURCE_OF_TRUTH", "1")
    reset_enforcement()


# ---- the switch ---------------------------------------------------------------


def test_enforcement_is_dark_by_default() -> None:
    assert enforcement_enabled() is False
    # The guard is then exactly PR 1's logging: no raise, even for the
    # no-database fallback enforcement exists to forbid.
    guard_store_fallback("agile", backend="json", reason="no_database_url")


def test_guard_raises_when_enforced_and_no_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _enforce(monkeypatch)
    with pytest.raises(StoreUnavailableError, match="agile"):
        guard_store_fallback("agile", backend="json", reason="no_database_url")
    # The refusal alerted on the non-Postgres channel (stderr).
    err = capsys.readouterr().err
    assert "minions_enforcement_alert" in err
    assert "store_fallback_refused" in err


def test_guard_never_raises_for_explicit_json(monkeypatch: pytest.MonkeyPatch) -> None:
    _enforce(monkeypatch)
    guard_store_fallback("agile", backend="json", reason="explicit_json")


def test_factory_raises_when_enforced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _enforce(monkeypatch)
    monkeypatch.setattr("minions.agile.store_factory.has_database_url", lambda: False)
    from minions.agile.store_factory import make_agile_store

    with pytest.raises(StoreUnavailableError):
        make_agile_store(tmp_path / "agile.json")


def test_factory_behaves_as_today_when_dark(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("minions.agile.store_factory.has_database_url", lambda: False)
    from minions.agile.store_factory import make_agile_store

    store = make_agile_store(tmp_path / "agile.json")
    assert store is not None  # the JSON store, exactly as before PR 4


# ---- startup assertion, enforce mode -------------------------------------------


def _stamp(ident: DatabaseIdentity) -> WriterStamp:
    return WriterStamp(fleet="test-fleet", commit="a" * 40, database=ident)


def test_enforce_startup_is_noop_when_dark(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> WriterStamp:
        raise AssertionError("dark mode must not even probe")

    monkeypatch.setattr(identity, "writer_stamp", _boom)
    assert enforce_startup_identity("cli:test") is None


def test_enforce_startup_passes_when_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    _enforce(monkeypatch)
    ident = DatabaseIdentity(
        endpoint="ep-prod",
        database="neondb",
        source="env:MINIONS_DATABASE_URL",
        verified=True,
        expectation="verified",
        expected="ep-prod/neondb",
    )
    monkeypatch.setattr(identity, "writer_stamp", lambda: _stamp(ident))
    assert enforce_startup_identity("cli:test") is ident


@pytest.mark.parametrize(
    "ident",
    [
        # No expectation configured: nothing to verify against.
        DatabaseIdentity("ep-prod", "neondb", "env:MINIONS_DATABASE_URL", True),
        # Expected something else.
        DatabaseIdentity(
            "ep-other",
            "neondb",
            "env:MINIONS_DATABASE_URL",
            True,
            expectation="mismatch",
            expected="ep-prod/neondb",
        ),
        # Matched on URL values only, never confirmed against the server.
        DatabaseIdentity(
            "ep-prod",
            "neondb",
            "env:MINIONS_DATABASE_URL",
            False,
            expectation="match-unverified",
            expected="ep-prod/neondb",
        ),
        # No database at all.
        DatabaseIdentity(None, None, "none", False, "no database URL resolved"),
    ],
)
def test_enforce_startup_refuses_anything_unverified(
    monkeypatch: pytest.MonkeyPatch, ident: DatabaseIdentity
) -> None:
    _enforce(monkeypatch)
    monkeypatch.setattr(identity, "writer_stamp", lambda: _stamp(ident))
    with pytest.raises(StartupRefusedError):
        enforce_startup_identity("cli:test")


# ---- the alert channel ----------------------------------------------------------


def test_alert_webhook_failure_never_raises(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("MINIONS_ALERT_WEBHOOK_URL", "http://alerts.invalid/hook")

    def _down(*args: object, **kwargs: object) -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(enforcement.urllib.request, "urlopen", _down)
    emit_enforcement_alert("startup_identity_refused", entry="cli:test")
    assert "startup_identity_refused" in capsys.readouterr().err


# ---- execution role (D4 handoff fence) ------------------------------------------


def test_execution_role_defaults_to_executor() -> None:
    assert execution_role() == "executor"
    assert execution_allowed() is True


def test_execution_role_enqueue_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_EXECUTION_ROLE", "enqueue-only")
    reset_enforcement()
    assert execution_role() == "enqueue-only"
    assert execution_allowed() is False


def test_execution_role_invalid_value_falls_back_loudly(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("MINIONS_EXECUTION_ROLE", "execut0r")
    reset_enforcement()
    assert execution_role() == "executor"
    assert "invalid value" in caplog.text


def _worker_deps(store: FakeJobStore, ran: list[str]) -> WorkerDeps:
    def materialize(now: datetime) -> None:
        store.enqueue(
            Job(
                tenant_id=uuid4(), project="p", kind=JobKind.SCRUM, run_at=T0 - timedelta(minutes=1)
            )
        )

    return WorkerDeps(
        store=store,
        handlers={JobKind.SCRUM: lambda job: ran.append("ran") or "ok"},
        materialize=materialize,
        clock=lambda: T0,
        heartbeat_interval=3600,
    )


def test_worker_pass_is_fenced_when_enqueue_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_EXECUTION_ROLE", "enqueue-only")
    reset_enforcement()
    store = FakeJobStore()
    ran: list[str] = []
    report = run_worker_once(_worker_deps(store, ran), worker_id="w1", max_seconds=60)
    assert report.skipped_for_role is True
    assert ran == []  # nothing executed
    (job,) = store.all()
    assert job.status == JobStatus.PENDING  # the arrival is preserved in the queue


def test_worker_pass_executes_when_executor() -> None:
    store = FakeJobStore()
    ran: list[str] = []
    report = run_worker_once(_worker_deps(store, ran), worker_id="w1", max_seconds=60)
    assert report.skipped_for_role is False
    assert ran == ["ran"]


def test_tenant_execute_sweep_is_fenced_when_enqueue_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MINIONS_EXECUTION_ROLE", "enqueue-only")
    reset_enforcement()
    executed: list[str] = []
    synced: list[str] = []
    tenant_id = str(uuid4())
    report = run_tenant_execute_sweep(
        {tenant_id: ["p"]},
        execute=lambda keys: executed.extend(keys) or None,  # type: ignore[return-value]
        sync_prs=lambda tid: synced.append(tid),
    )
    assert executed == []  # the second claimant executed nothing
    assert synced == [tenant_id]  # PR sync, a projection, still runs
    (outcome,) = report.outcomes
    assert outcome.error is not None and "fenced" in outcome.error


# ---- takeover rehearsal (B4): isolated tenant, replaceable workers ---------------


def test_takeover_rehearsal_stale_owner_cannot_finalize() -> None:
    store = FakeJobStore()
    tenant_id = uuid4()  # an isolated rehearsal tenant, not a real one
    job = store.enqueue(
        Job(tenant_id=tenant_id, project="p", kind=JobKind.SCRUM, run_at=T0 - timedelta(minutes=1))
    )

    # Worker A claims and then dies: no heartbeat for longer than the lease.
    (claimed_a,) = store.claim_due(worker_id="worker-a", now=T0, limit=1)
    assert claimed_a.claimed_by == "worker-a"
    later = T0 + timedelta(minutes=20)
    assert store.reap_stale(now=later) == 1

    # Worker B (the replacement) reclaims the same job.
    (claimed_b,) = store.claim_due(worker_id="worker-b", now=later, limit=1)
    assert claimed_b.id == job.id and claimed_b.claimed_by == "worker-b"
    assert claimed_b.attempts == 2

    # The stale owner can neither heartbeat nor finalize what it lost.
    with pytest.raises(JobLostError):
        store.heartbeat(job.id, worker_id="worker-a", now=later)
    with pytest.raises(JobLostError):
        store.complete(job.id, "stale result", worker_id="worker-a", now=later)

    # The current owner finalizes, exactly once.
    store.complete(job.id, "done", worker_id="worker-b", now=later)
    finished = store.get(job.id)
    assert finished is not None and finished.status == JobStatus.SUCCEEDED
    assert finished.outcome == "done"


# ---- demo-seed fence (task 4, D8) -------------------------------------------------


def _seed_module() -> object:
    import sys

    path = Path(__file__).resolve().parent.parent / "scripts" / "seed_sentry_demo.py"
    spec = importlib.util.spec_from_file_location("seed_sentry_demo", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve via sys.modules
    spec.loader.exec_module(module)
    return module


def test_seed_refuses_without_isolated_attestation() -> None:
    module = _seed_module()
    assert module.demo_seed_refusal(clear_only=False) is not None


def test_seed_clear_only_needs_no_attestation() -> None:
    module = _seed_module()
    assert module.demo_seed_refusal(clear_only=True) is None


def test_seed_allowed_with_attestation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_DEMO_SEED", "isolated")
    module = _seed_module()
    assert module.demo_seed_refusal(clear_only=False) is None


def test_seed_refuses_the_production_database_by_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MINIONS_DEMO_SEED", "isolated")
    monkeypatch.setenv("MINIONS_EXPECTED_DB_IDENTITY", "ep-prod-1234/neondb")
    prod = DatabaseIdentity(
        endpoint="ep-prod-1234",
        database="neondb",
        source="env:MINIONS_DATABASE_URL",
        verified=True,
        expectation="verified",
        expected="ep-prod-1234/neondb",
    )
    monkeypatch.setattr(identity, "probe_database_identity", lambda verify=True: prod)
    module = _seed_module()
    # Even with the attestation, even for cleanup: production is production.
    assert module.demo_seed_refusal(clear_only=False) is not None
    assert module.demo_seed_refusal(clear_only=True) is not None


def test_seed_ignores_tenant_naming(monkeypatch: pytest.MonkeyPatch) -> None:
    # A non-production database with the attestation seeds fine — the
    # fence keys on database identity, never on what the tenant is called.
    monkeypatch.setenv("MINIONS_DEMO_SEED", "isolated")
    monkeypatch.setenv("MINIONS_EXPECTED_DB_IDENTITY", "ep-prod-1234/neondb")
    staging = DatabaseIdentity(
        endpoint="ep-staging-99",
        database="neondb",
        source="env:MINIONS_DATABASE_URL",
        verified=True,
        expectation="mismatch",
        expected="ep-prod-1234/neondb",
    )
    monkeypatch.setattr(identity, "probe_database_identity", lambda verify=True: staging)
    module = _seed_module()
    assert module.demo_seed_refusal(clear_only=False) is None


# ---- tenant provisioning is read-only (task 5) -------------------------------------


def test_python_provisioning_is_forbidden() -> None:
    with pytest.raises(TenantProvisioningForbiddenError, match="createTenant"):
        provision_tenant("user_123")


def test_no_python_source_writes_tenant_rows() -> None:
    root = Path(__file__).resolve().parent.parent
    pattern = re.compile(
        r"INSERT\s+INTO\s+tenants\b|UPDATE\s+tenants\b|DELETE\s+FROM\s+tenants\b", re.I
    )
    offenders: list[str] = []
    for base in (root / "src" / "minions", root / "scripts"):
        for path in base.rglob("*.py"):
            if pattern.search(path.read_text()):
                offenders.append(str(path.relative_to(root)))
    assert offenders == []
