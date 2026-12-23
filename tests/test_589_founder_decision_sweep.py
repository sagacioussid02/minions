"""Issue #589: founder decisions were invisible to the tenant execute sweep.

Founder decisions are filed with ``tenant_id=None`` ("None means the
founder"). ``PostgresDecisionStore.save`` omits the column for them, so the
column DEFAULT attributes the row to the founder tenant — but every read
reconstructed the Decision from the payload JSONB alone, so ``tenant_id``
came back ``None`` forever. The tenant sweep (``execute-approved-tenant
--all-tenants``) filters on ``(d.tenant_id, d.project)`` against manifests
keyed ``(founder_uuid, project)``, so every founder decision was silently
dropped: the sweep iterated the founder tenant and executed nothing.

The fix resolves ``tenant_id`` from the column on read (payload wins when
it carries one). These tests cover the store round-trip and the sweep end
to end: an approved founder decision, read back the way production reads
it, executes under the founder tenant's sweep.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from minions.approval import store_postgres
from minions.approval.store_postgres import PostgresDecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest
from minions.scheduled import execute_approved as execute_mod
from minions.scheduled.execute_approved import run_execute_approved

FOUNDER = "22042ccc-806e-4a95-97d8-cc3339d23023"
OTHER_TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"


def _decision(**overrides: Any) -> Decision:
    base: dict[str, Any] = {
        "project": "FounderProj",
        "type": DecisionType.FEATURE,
        "summary": "Founder sprint proposal",
        "rationale": "r",
        "diff_or_plan": "plan body",
        "risk": "low",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@FounderProj",
        "status": DecisionStatus.APPROVED,
    }
    base.update(overrides)
    return Decision(**base)


# ---- Fake Postgres read side -------------------------------------------------
#
# Production rows for a founder decision look like (payload, tenant_id)
# where payload->>'tenant_id' is null and the column holds the founder
# tenant id (stamped by the column DEFAULT on the unstamped INSERT).


class _ReadCursor:
    def __init__(self, rows: list[tuple[Any, Any]], calls: list[str]) -> None:
        self._rows = rows
        self._calls = calls

    def __enter__(self) -> _ReadCursor:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self._calls.append(sql)

    def fetchone(self) -> tuple[Any, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, Any]]:
        return list(self._rows)


class _ReadConn:
    def __init__(self, rows: list[tuple[Any, Any]], calls: list[str]) -> None:
        self._rows = rows
        self._calls = calls

    def cursor(self) -> _ReadCursor:
        return _ReadCursor(self._rows, self._calls)


@pytest.fixture
def pg_rows(monkeypatch: pytest.MonkeyPatch) -> tuple[list[tuple[Any, Any]], list[str]]:
    rows: list[tuple[Any, Any]] = []
    calls: list[str] = []

    @contextmanager
    def _connect() -> Iterator[_ReadConn]:
        yield _ReadConn(rows, calls)

    monkeypatch.setattr(store_postgres, "connect", _connect)
    return rows, calls


def _payload(decision: Decision) -> dict[str, Any]:
    return decision.model_dump(mode="json")


# ---- Store reads resolve tenant_id from the column ---------------------------


def test_get_resolves_founder_tenant_from_column(
    pg_rows: tuple[list[tuple[Any, Any]], list[str]],
) -> None:
    rows, _calls = pg_rows
    filed = _decision()  # tenant_id=None, as founder decisions are filed
    rows.append((_payload(filed), FOUNDER))

    got = PostgresDecisionStore().get(filed.id)

    assert got is not None
    assert got.tenant_id == FOUNDER


def test_list_by_status_resolves_founder_tenant_from_column(
    pg_rows: tuple[list[tuple[Any, Any]], list[str]],
) -> None:
    rows, _calls = pg_rows
    filed = _decision()
    rows.append((_payload(filed), FOUNDER))

    listed = PostgresDecisionStore().list_by_status(DecisionStatus.APPROVED)

    assert [d.tenant_id for d in listed] == [FOUNDER]


def test_list_all_resolves_founder_tenant_from_column(
    pg_rows: tuple[list[tuple[Any, Any]], list[str]],
) -> None:
    rows, _calls = pg_rows
    filed = _decision()
    rows.append((_payload(filed), FOUNDER))

    listed = PostgresDecisionStore().list_all()

    assert [d.tenant_id for d in listed] == [FOUNDER]


def test_payload_tenant_wins_over_the_column(
    pg_rows: tuple[list[tuple[Any, Any]], list[str]],
) -> None:
    """A decision re-stamped with a tenant keeps the payload's tenant even
    if the column still holds an older value (the upsert never rewrites
    the column, so the writer's last stamp is the truth)."""
    rows, _calls = pg_rows
    filed = _decision(tenant_id=OTHER_TENANT)
    rows.append((_payload(filed), FOUNDER))

    got = PostgresDecisionStore().get(filed.id)

    assert got is not None
    assert got.tenant_id == OTHER_TENANT


def test_null_column_leaves_tenant_unset(
    pg_rows: tuple[list[tuple[Any, Any]], list[str]],
) -> None:
    rows, _calls = pg_rows
    filed = _decision()
    rows.append((_payload(filed), None))

    got = PostgresDecisionStore().get(filed.id)

    assert got is not None
    assert got.tenant_id is None


def test_reads_select_the_tenant_id_column(
    pg_rows: tuple[list[tuple[Any, Any]], list[str]],
) -> None:
    """Regression guard: reads must select the column, not payload alone."""
    _rows, calls = pg_rows
    store = PostgresDecisionStore()
    store.get(_decision().id)
    store.list_all()
    store.list_by_status(DecisionStatus.APPROVED)

    assert len(calls) == 3
    assert all("tenant_id" in sql for sql in calls)


# ---- End to end: the founder tenant's sweep executes the decision ------------


class _StubStore:
    """In-memory DecisionStoreLike seeded with already-read decisions."""

    def __init__(self, decisions: list[Decision]) -> None:
        self._by_id = {d.id: d for d in decisions}

    def save(self, decision: Decision) -> None:
        self._by_id[decision.id] = decision

    def get(self, decision_id: UUID | str) -> Decision | None:
        return self._by_id.get(UUID(str(decision_id)))

    def list_all(self) -> list[Decision]:
        return list(self._by_id.values())

    def list_by_status(self, status: DecisionStatus) -> list[Decision]:
        return [d for d in self._by_id.values() if d.status is status]

    def update_status(
        self, decision_id: UUID | str, status: DecisionStatus, reason: str | None = None
    ) -> Decision:
        d = self.get(decision_id)
        assert d is not None
        d.status = status
        d.resolved_reason = reason
        return d


def _founder_manifest() -> Manifest:
    """The founder project's manifest as the backfilled DB row loads it:
    keyed "<founder_uuid>:<project>", carrying the founder tenant id."""
    return Manifest.model_validate(
        {
            "name": "FounderProj",
            "description": "test",
            "source": {"kind": "github", "repo": "founder/proj", "default_branch": "main"},
            "weekly_budget_usd": 3.0,
            "monthly_budget_usd": 13.0,
            "owner": "owner@example.com",
            "tenant_id": FOUNDER,
        }
    )


def _fake_github_client(_manifest: Any) -> Any:
    class _FakeClient:
        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

    return _FakeClient()


def _run_founder_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: _StubStore
) -> tuple[Any, list[tuple[Decision, Manifest]]]:
    monkeypatch.setattr(
        execute_mod,
        "load_active_manifests",
        lambda _dir: {f"{FOUNDER}:FounderProj": _founder_manifest()},
    )
    seen: list[tuple[Decision, Manifest]] = []

    def runner(decision: Decision, manifest: Manifest, **_kw: Any) -> EngineerResult:
        seen.append((decision, manifest))
        return EngineerResult(
            decision_id=str(decision.id),
            pr_url="https://example/pr/589",
            pr_number=589,
            branch_name="minions/eng/founder",
            files_changed=["README.md"],
            files_rejected=[],
            dry_run=False,
        )

    report = run_execute_approved(
        projects_dir=tmp_path,
        store=store,
        engineer_runs_store=EngineerRunStore(tmp_path / "engineer_runs.json"),
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        # Exactly what run_tenant_execute_sweep passes for the founder
        # tenant under --all-tenants.
        projects=[f"{FOUNDER}:FounderProj"],
    )
    return report, seen


def test_approved_founder_decision_executes_under_all_tenants_sweep(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_rows: tuple[list[tuple[Any, Any]], list[str]],
) -> None:
    rows, _calls = pg_rows
    filed = _decision()  # filed unstamped: payload tenant_id is null
    rows.append((_payload(filed), FOUNDER))

    # Read back through the real Postgres store — the object the sweep
    # sees in production.
    read_back = PostgresDecisionStore().list_by_status(DecisionStatus.APPROVED)
    assert len(read_back) == 1

    store = _StubStore(read_back)
    report, seen = _run_founder_sweep(tmp_path, monkeypatch, store)

    assert report.executed == 1
    assert [(str(d.id), m.tenant_id) for d, m in seen] == [(str(filed.id), FOUNDER)]
    saved = store.get(filed.id)
    assert saved is not None
    assert saved.status is DecisionStatus.EXECUTED


def test_unresolved_founder_decision_stays_invisible_to_the_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: the pre-fix read shape (tenant_id=None) is still filtered
    out by the sweep — the fix works because the store resolves the
    tenant, not because the sweep stopped checking."""
    store = _StubStore([_decision()])  # tenant_id=None, as the old read returned

    report, seen = _run_founder_sweep(tmp_path, monkeypatch, store)

    assert report.executed == 0
    assert seen == []
