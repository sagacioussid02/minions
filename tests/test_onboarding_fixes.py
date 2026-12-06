"""Regression tests for first-run onboarding blockers (no GitHub token, cron exit code)."""

from contextlib import nullcontext
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

import minions.__main__ as cli
from minions.scheduled.scrum import ScrumOutcome, ScrumReport
from minions.scheduled.weekly_planning import PlanningOutcome, WeeklyPlanningReport
from minions.secrets import SecretNotFound, get_anthropic_api_key


class _GithubManifest:
    name = "Demo"
    tenant_id = None

    class source:  # noqa: N801
        kind = "github"
        repo = "owner/repo"


def _no_token() -> str:
    raise SecretNotFound("no token")


def test_open_github_client_optional_degrades_without_token(monkeypatch) -> None:
    monkeypatch.setattr(cli, "get_github_token", _no_token)
    assert cli._open_github_client(_GithubManifest(), required=False) is None


def test_open_github_client_required_still_exits_without_token(monkeypatch) -> None:
    import typer

    monkeypatch.setattr(cli, "get_github_token", _no_token)
    with pytest.raises(typer.Exit):
        cli._open_github_client(_GithubManifest())


def _report(*outcomes: PlanningOutcome) -> WeeklyPlanningReport:
    return WeeklyPlanningReport(started_at="t0", finished_at="t1", outcomes=list(outcomes))


@pytest.mark.parametrize(
    ("outcomes", "code"),
    [
        ([PlanningOutcome(project="a", status="error", error="boom")], 1),
        ([PlanningOutcome(project="a", status="throttled", error="budget")], 0),
    ],
)
def test_cron_weekly_exit_code(monkeypatch, outcomes, code) -> None:
    monkeypatch.setattr("minions.scheduled.run_weekly_planning", lambda **_: _report(*outcomes))
    result = CliRunner().invoke(cli.app, ["cron", "weekly"])
    assert result.exit_code == code


def test_cron_weekly_collapses_identical_errors(monkeypatch) -> None:
    outcomes = [PlanningOutcome(project=p, status="error", error="same") for p in "abc"]
    monkeypatch.setattr("minions.scheduled.run_weekly_planning", lambda **_: _report(*outcomes))
    result = CliRunner().invoke(cli.app, ["cron", "weekly"])
    assert result.output.count("same") == 1


def test_anthropic_key_error_names_plain_env_var(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        "minions.secrets.get_secret", lambda name: (_ for _ in ()).throw(SecretNotFound("x"))
    )
    with pytest.raises(SecretNotFound, match="ANTHROPIC_API_KEY"):
        get_anthropic_api_key()


@pytest.mark.parametrize("failing_sweep", ["planning", "scrum"])
def test_tenant_bootstrap_reports_failure_and_exits_nonzero(monkeypatch, failing_sweep) -> None:
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.cursor.return_value.__enter__.return_value.fetchall.return_value = [("repo", "Repo")]
    monkeypatch.setattr("minions.db.connection.connect", lambda: conn)
    monkeypatch.setattr("minions.db.connection.tenant_scope", lambda _: nullcontext())
    monkeypatch.setattr(cli, "_apply_pending_migrations", lambda: None)
    monkeypatch.setattr("minions.activity.append", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "get_anthropic_api_key", lambda: "test")
    monkeypatch.setattr(cli, "_store", lambda: object())
    monkeypatch.setattr(cli, "_notifier", lambda: object())
    monkeypatch.setattr("minions.config.portfolio.load_portfolio_config", lambda _: object())
    for path in (
        "minions.agents.memory_store_factory.make_agent_memory_store",
        "minions.agile.store_factory.make_agile_store",
        "minions.crews.engineer_runs_store_factory.make_engineer_runs_store",
        "minions.dossiers.store_factory.make_dossier_store",
        "minions.questions.store_factory.make_question_store",
    ):
        monkeypatch.setattr(path, lambda *args, **kwargs: object())
    planning_status = "error" if failing_sweep == "planning" else "submitted"
    planning = _report(
        PlanningOutcome(
            project="tenant:repo",
            status=planning_status,
            error="planning exploded" if failing_sweep == "planning" else None,
        )
    )
    scrum = ScrumReport(
        started_at="t0",
        finished_at="t1",
        outcomes=[
            ScrumOutcome(
                project="tenant:repo",
                status="error" if failing_sweep == "scrum" else "recorded",
                error="scrum exploded" if failing_sweep == "scrum" else None,
            )
        ],
    )
    monkeypatch.setattr("minions.scheduled.run_weekly_planning", lambda **kwargs: planning)
    monkeypatch.setattr("minions.scheduled.run_scrum", lambda **kwargs: scrum)

    result = CliRunner().invoke(cli.app, ["bootstrap-tenant", "--tenant", "tenant"])
    assert result.exit_code == 1
    assert f"{failing_sweep} exploded" in result.output


def test_tenant_execute_reports_failure_and_exits_nonzero(monkeypatch) -> None:
    from minions.scheduled.execute_approved import ExecuteApprovedReport, ExecuteOutcome

    monkeypatch.setattr(cli, "_apply_pending_migrations", lambda: None)
    monkeypatch.setattr(
        "minions.scheduled.tenant_execute.list_tenant_projects",
        lambda tenant_id=None: {"tenant": ["repo"]},
    )
    monkeypatch.setattr("minions.models.manifest.load_active_manifests", lambda _: {})
    monkeypatch.setattr("minions.sync.sync_pr_status", lambda **kwargs: None)
    monkeypatch.setattr(cli, "get_anthropic_api_key", lambda: "test")
    monkeypatch.setattr(cli, "_store", lambda: object())
    for path in (
        "minions.agents.memory_store_factory.make_agent_memory_store",
        "minions.crews.engineer_runs_store_factory.make_engineer_runs_store",
        "minions.dossiers.store_factory.make_dossier_store",
        "minions.tasks.store_factory.make_task_store",
    ):
        monkeypatch.setattr(path, lambda *args, **kwargs: object())
    report = ExecuteApprovedReport(
        started_at="t0",
        finished_at="t1",
        outcomes=[
            ExecuteOutcome(
                decision_id="decision",
                project="repo",
                status="error",
                reason="engineer failed",
            )
        ],
    )
    monkeypatch.setattr("minions.scheduled.run_execute_approved", lambda **kwargs: report)
    result = CliRunner().invoke(cli.app, ["execute-approved-tenant", "--tenant", "tenant"])
    assert result.exit_code == 1
    assert "engineer failed" in result.output
