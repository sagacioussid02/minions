"""`minions notify-test --tenant`: the owner path, with the address kept out of output."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

import minions.__main__ as cli

TENANT = "11111111-1111-1111-1111-111111111111"
runner = CliRunner()


def _run(*args: str) -> Any:
    return runner.invoke(cli.app, ["notify-test", *args])


def test_a_bad_workspace_id_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_x")
    r = _run("--tenant", "not-a-uuid; rm -rf")
    assert r.exit_code == 2
    assert "UUID" in r.output


def test_without_the_clerk_key_it_says_so_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CLERK_SECRET_KEY", raising=False)
    sent: list[str] = []
    monkeypatch.setattr(cli, "_send_to_tenant", lambda *a: sent.append("x"))
    r = _run("--tenant", TENANT)
    assert r.exit_code == 1 and "CLERK_SECRET_KEY" in r.output and sent == []


def test_an_unresolvable_owner_fails_without_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_x")
    monkeypatch.setattr("minions.notify.clerk_users.get_tenant_email", lambda t: None)
    sent: list[str] = []
    monkeypatch.setattr(cli, "_send_to_tenant", lambda *a: sent.append("x"))
    r = _run("--tenant", TENANT)
    assert r.exit_code == 1 and "No email address" in r.output and sent == []


def test_a_good_send_never_prints_the_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_x")
    monkeypatch.setattr(
        "minions.notify.clerk_users.get_tenant_email", lambda t: "owner@example.test"
    )
    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(cli, "_send_to_tenant", lambda *a: sent.append(a))
    r = _run("--tenant", TENANT)
    assert r.exit_code == 0 and len(sent) == 1 and sent[0][0] == TENANT
    assert "owner@example.test" not in r.output


def test_a_failed_send_exits_nonzero_and_names_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_x")
    monkeypatch.setattr(
        "minions.notify.clerk_users.get_tenant_email", lambda t: "owner@example.test"
    )

    def boom(*a: Any) -> None:
        raise ConnectionError("Connection unexpectedly closed")

    monkeypatch.setattr(cli, "_send_to_tenant", boom)
    r = _run("--tenant", TENANT)
    assert r.exit_code == 1 and "Connection unexpectedly closed" in r.output
    assert "owner@example.test" not in r.output


def test_founder_uses_the_secret_workspace_and_prints_no_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", TENANT)
    monkeypatch.setattr(
        "minions.notify.clerk_users.get_tenant_email", lambda t: "owner@example.test"
    )
    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(cli, "_send_to_tenant", lambda *a: sent.append(a))
    r = _run("--founder")
    assert r.exit_code == 0 and sent[0][0] == TENANT
    assert TENANT not in r.output and "owner@example.test" not in r.output


def test_founder_without_its_secret_or_with_tenant_too_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    r = _run("--founder")
    assert r.exit_code == 1 and "MINIONS_FOUNDER_TENANT_ID" in r.output
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", TENANT)
    assert _run("--founder", "--tenant", TENANT).exit_code == 2
