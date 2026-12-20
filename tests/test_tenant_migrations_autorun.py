"""Tenant entry points must apply pending DB migrations themselves.

Regression test for the Dec 6, 2026 first-user findings: PR #202 (issue
#198, engineer-runs composite key) and PR #204 (issue #200, sandbox
budget backfill) both shipped as migrations, merged green — and never
took effect in production, because migrations were applied only by the
manual ``minions db migrate`` command, which no Actions workflow, web
path, or sweep ever runs. The tenant commands now call
``_apply_pending_migrations()`` before doing any tenant work.
"""

from __future__ import annotations

from contextlib import nullcontext

from typer.testing import CliRunner

import minions.__main__ as cli


def test_helper_reports_applied_migrations(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "minions.db.migrate.apply_migrations",
        lambda: ["0012_engineer_runs_composite_key.sql", "0026_backfill.sql"],
    )
    cli._apply_pending_migrations()
    out = capsys.readouterr().out
    assert "0012_engineer_runs_composite_key.sql" in out
    assert "0026_backfill.sql" in out


def test_helper_is_quiet_when_nothing_pending(monkeypatch, capsys) -> None:
    monkeypatch.setattr("minions.db.migrate.apply_migrations", lambda: [])
    cli._apply_pending_migrations()
    assert capsys.readouterr().out == ""


def test_execute_approved_tenant_migrates_before_sweeping(monkeypatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(cli, "_apply_pending_migrations", lambda: order.append("migrate"))
    monkeypatch.setattr(
        "minions.scheduled.tenant_execute.list_tenant_projects",
        lambda tenant_id=None: order.append("list") or {},
    )
    result = CliRunner().invoke(cli.app, ["execute-approved-tenant", "--all-tenants"])
    assert result.exit_code == 0
    assert order == ["migrate", "list"]


def test_bootstrap_tenant_migrates_before_reading_projects(monkeypatch) -> None:
    order: list[str] = []

    class _Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *args, **kwargs):
            order.append("query")

        def fetchall(self):
            return []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def cursor(self):
            return _Cursor()

    monkeypatch.setattr(cli, "_apply_pending_migrations", lambda: order.append("migrate"))
    monkeypatch.setattr("minions.db.connection.connect", lambda: _Conn())
    monkeypatch.setattr("minions.db.connection.tenant_scope", lambda _: nullcontext())
    CliRunner().invoke(cli.app, ["bootstrap-tenant", "--tenant", "tenant"])
    # No projects -> the command errors later; what matters is the order.
    assert order[0] == "migrate"
    assert "query" in order
