"""Issue #197: a failed approval dispatch must not orphan a tenant decision.

The hourly backstop runs ``execute-approved-tenant --all-tenants``. These
tests cover its contract: every tenant is swept inside its own scope, one
tenant's failure never blocks another, and PR state is re-synced after the
execute pass.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from minions.__main__ import app
from minions.db import connection
from minions.scheduled.execute_approved import ExecuteApprovedReport, ExecuteOutcome
from minions.scheduled.tenant_execute import run_tenant_execute_sweep

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"


def _report(*statuses: str) -> ExecuteApprovedReport:
    now = datetime.now(tz=UTC).isoformat()
    return ExecuteApprovedReport(
        started_at=now,
        finished_at=now,
        outcomes=[
            ExecuteOutcome(decision_id=f"d{i}", project="p", status=s)  # type: ignore[arg-type]
            for i, s in enumerate(statuses)
        ],
    )


def test_each_tenant_is_swept_in_its_own_scope_with_compound_keys() -> None:
    seen: list[tuple[str | None, list[str]]] = []
    synced: list[tuple[str | None, str]] = []

    def execute(projects: list[str]) -> ExecuteApprovedReport:
        seen.append((connection._active_tenant.get(), projects))
        return _report("executed")

    def sync(tenant_id: str) -> None:
        synced.append((connection._active_tenant.get(), tenant_id))

    report = run_tenant_execute_sweep(
        {A: ["hello-minions"], B: ["ideate", "web"]}, execute=execute, sync_prs=sync
    )

    assert seen == [(A, [f"{A}:hello-minions"]), (B, [f"{B}:ideate", f"{B}:web"])]
    assert synced == [(A, A), (B, B)]
    assert connection._active_tenant.get() is None
    assert not report.failed


def test_one_tenants_failure_does_not_block_the_next() -> None:
    def execute(projects: list[str]) -> ExecuteApprovedReport:
        if projects[0].startswith(A):
            raise RuntimeError("github down")
        return _report("executed")

    report = run_tenant_execute_sweep({A: ["p"], B: ["p"]}, execute=execute)

    assert report.outcomes[0].error == "RuntimeError: github down"
    assert report.outcomes[1].report is not None
    assert report.outcomes[1].report.executed == 1
    assert report.failed


def test_an_errored_decision_fails_the_sweep() -> None:
    report = run_tenant_execute_sweep({A: ["p"]}, execute=lambda _: _report("error"))
    assert report.failed


def test_pr_sync_failure_is_recorded_but_not_fatal() -> None:
    def sync(_: str) -> None:
        raise ValueError("rate limited")

    report = run_tenant_execute_sweep(
        {A: ["p"]}, execute=lambda _: _report("skipped"), sync_prs=sync
    )

    assert report.outcomes[0].pr_sync_error == "ValueError: rate limited"
    assert not report.failed


@pytest.mark.parametrize(
    "args",
    [
        ["execute-approved-tenant"],
        ["execute-approved-tenant", "--tenant", A, "--all-tenants"],
    ],
)
def test_cli_requires_exactly_one_target(args: list[str]) -> None:
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2
