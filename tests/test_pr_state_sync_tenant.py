"""Regression tests for issue #198: HQ never saw tenant PRs merge.

Two independent faults kept a merged tenant PR showing as open:

1. ``PostgresEngineerRunStore`` upserted ``ON CONFLICT (decision_id)`` while
   the production primary key is ``(decision_id, task_key)``. Postgres
   rejects that statement, callers suppress the error, and the run row
   that records the PR was never written.
2. ``sync_pr_status`` looked manifests up by bare project name, but tenant
   manifests are keyed ``"<tenant_id>:<project>"``. Every tenant run came
   back "manifest not found" and was never re-read from GitHub.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from minions.approval.store import DecisionStore
from minions.crews import engineer_runs_store_postgres as pg_runs
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.github.client import GitHubClient
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest
from minions.sync import sync_pr_status

TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"


class _Cursor:
    def __init__(self, calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        self.calls = calls

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((sql, params))

    def fetchone(self) -> None:
        return None


class _Conn:
    def __init__(self, calls: list[tuple[str, tuple[Any, ...]]]) -> None:
        self.calls = calls

    def cursor(self) -> _Cursor:
        return _Cursor(self.calls)


@pytest.fixture
def pg_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[Any, ...]]]:
    calls: list[tuple[str, tuple[Any, ...]]] = []

    @contextmanager
    def _connect() -> Iterator[_Conn]:
        yield _Conn(calls)

    monkeypatch.setattr(pg_runs, "connect", _connect)
    return calls


def _record(**overrides: Any) -> EngineerRunRecord:
    base: dict[str, Any] = {
        "decision_id": "dec-1",
        "project": "demo-site",
        "completed_at": datetime(2026, 12, 6, tzinfo=UTC),
        "pr_url": "https://github.com/acme-labs/demo-site/pull/2",
        "pr_number": 2,
    }
    base.update(overrides)
    return EngineerRunRecord(**base)


def _upsert_sql(calls: list[tuple[str, tuple[Any, ...]]]) -> tuple[str, tuple[Any, ...]]:
    inserts = [c for c in calls if "INSERT INTO engineer_runs" in c[0]]
    assert len(inserts) == 1
    return inserts[0]


def test_upsert_targets_the_composite_primary_key(pg_calls: list[Any]) -> None:
    pg_runs.PostgresEngineerRunStore().update(_record())
    sql, params = _upsert_sql(pg_calls)
    assert "ON CONFLICT (decision_id, task_key)" in sql
    # Single-task runs use the empty-string task key, not NULL.
    assert params[1] == ""


def test_upsert_keys_each_task_separately(pg_calls: list[Any]) -> None:
    pg_runs.PostgresEngineerRunStore().update(_record(task_id="task-7"))
    _, params = _upsert_sql(pg_calls)
    assert params[1] == "task-7"


def test_tenant_run_is_stamped_with_its_tenant(pg_calls: list[Any]) -> None:
    pg_runs.PostgresEngineerRunStore().update(_record(tenant_id=TENANT))
    sql, params = _upsert_sql(pg_calls)
    assert "tenant_id" in sql.split("VALUES")[0]
    assert params[-1] == TENANT


def test_founder_run_leaves_tenant_to_the_column_default(pg_calls: list[Any]) -> None:
    pg_runs.PostgresEngineerRunStore().update(_record())
    sql, _ = _upsert_sql(pg_calls)
    assert "tenant_id" not in sql.split("VALUES")[0]


def test_get_is_deterministic_across_task_rows(pg_calls: list[Any]) -> None:
    pg_runs.PostgresEngineerRunStore().get("dec-1")
    sql, _ = pg_calls[-1]
    assert "ORDER BY completed_at DESC LIMIT 1" in sql


def test_migration_matches_the_key_the_store_upserts_on() -> None:
    migration = (
        Path(__file__).resolve().parents[1]
        / "src/minions/db/migrations/0012_engineer_runs_composite_key.sql"
    ).read_text()
    assert "ADD PRIMARY KEY (decision_id, task_key)" in migration


# ---- sync_pr_status with tenant manifests -----------------------------------


def _tenant_manifest(tenant_id: str = TENANT, repo: str = "acme-labs/demo-site") -> Manifest:
    return Manifest.model_validate(
        {
            "name": "demo-site",
            "description": "t",
            "source": {"kind": "github", "repo": repo, "default_branch": "main"},
            "weekly_budget_usd": 25.0,
            "monthly_budget_usd": 100.0,
            "owner": "o@o",
            "tenant_id": tenant_id,
        }
    )


def _merged_pr_client(seen: list[str]) -> Callable[[Manifest], GitHubClient]:
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        return httpx.Response(
            200,
            json={
                "number": 2,
                "title": "x",
                "body": "",
                "state": "closed",
                "merged": True,
                "merged_at": "2026-12-06T04:33:00Z",
                "html_url": "https://github.com/acme-labs/demo-site/pull/2",
                "head": {"ref": "b", "sha": "s"},
                "base": {"ref": "main"},
            },
        )

    def _open(manifest: Manifest) -> GitHubClient:
        return GitHubClient(
            token="x", repo=manifest.source.repo or "", transport=httpx.MockTransport(handler)
        )

    return _open


def test_sync_resolves_tenant_manifests_by_tenant_and_name(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    store.update(_record(tenant_id=TENANT))
    seen: list[str] = []

    report = sync_pr_status(
        store=store,
        open_github_client=_merged_pr_client(seen),
        manifests={f"{TENANT}:demo-site": _tenant_manifest()},
    )

    assert [o.error for o in report.outcomes] == [None]
    # The lifecycle read comes first; PR 5 task 1 then enriches the same
    # record with GitHub's review + check state.
    assert seen == [
        "/repos/acme-labs/demo-site/pulls/2",
        "/repos/acme-labs/demo-site/pulls/2/reviews",
        "/repos/acme-labs/demo-site/commits/s/check-runs",
    ]
    synced = store.get("dec-1")
    assert synced is not None
    assert synced.pr_state == "merged"


def test_sync_never_reads_another_tenants_repo_for_a_shared_project_name(
    tmp_path: Path,
) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    store.update(_record(tenant_id=TENANT))
    seen: list[str] = []

    report = sync_pr_status(
        store=store,
        open_github_client=_merged_pr_client(seen),
        # Same display name, different tenant: must not match.
        manifests={"other:demo-site": _tenant_manifest("other", "someone/else")},
    )

    assert seen == []
    error = report.outcomes[0].error or ""
    # Actionable (#254): names the project, the tenant looked up, and who has it.
    assert error.startswith("manifest not found for project 'demo-site'")
    assert f"under tenant {TENANT}" in error
    assert "exists for: other" in error


def test_backfilled_stub_keeps_the_decisions_tenant(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "decisions.json")
    decision = Decision(
        project="demo-site",
        type=DecisionType.FEATURE,
        summary="Sprint 1 proposal for demo-site",
        rationale="r",
        diff_or_plan="p",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="manager@demo-site",
        status=DecisionStatus.EXECUTED,
        pr_url="https://github.com/acme-labs/demo-site/pull/2",
        tenant_id=TENANT,
    )
    decisions.save(decision)

    sync_pr_status(
        store=store,
        open_github_client=_merged_pr_client([]),
        manifests={f"{TENANT}:demo-site": _tenant_manifest()},
        decision_store=decisions,
    )

    stub = store.get(str(decision.id))
    assert stub is not None
    assert stub.tenant_id == TENANT
    assert stub.pr_state == "merged"


def test_a_run_hidden_by_rls_does_not_sink_the_whole_sync(tmp_path: Path) -> None:
    """A tenant decision whose run was filed under another tenant can't be
    rebuilt (the hidden row owns the key). That one rebuild fails; the sync
    carries on with every other PR instead of failing outright."""
    store = EngineerRunStore(tmp_path / "runs.json")
    store.update(_record(tenant_id=TENANT))
    decisions = DecisionStore(tmp_path / "decisions.json")
    hidden = Decision(
        project="demo-site",
        type=DecisionType.FEATURE,
        summary="Sprint 1 proposal for demo-site",
        rationale="r",
        diff_or_plan="p",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="manager@demo-site",
        status=DecisionStatus.EXECUTED,
        pr_url="https://github.com/acme-labs/demo-site/pull/9",
        tenant_id=TENANT,
    )
    decisions.save(hidden)
    real_update = store.update

    def update(record: EngineerRunRecord) -> EngineerRunRecord:
        if record.decision_id == str(hidden.id):
            raise RuntimeError("new row violates row-level security policy")
        return real_update(record)

    store.update = update  # type: ignore[method-assign]
    seen: list[str] = []
    report = sync_pr_status(
        store=store,
        open_github_client=_merged_pr_client(seen),
        manifests={f"{TENANT}:demo-site": _tenant_manifest()},
        decision_store=decisions,
    )
    assert [o.error for o in report.outcomes] == [None]
    # The lifecycle read comes first; PR 5 task 1 then enriches the same
    # record with GitHub's review + check state.
    assert seen == [
        "/repos/acme-labs/demo-site/pulls/2",
        "/repos/acme-labs/demo-site/pulls/2/reviews",
        "/repos/acme-labs/demo-site/commits/s/check-runs",
    ]
