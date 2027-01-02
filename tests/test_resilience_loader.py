"""Read-only picture loader and `minions resilience observe`: strict reads,
PR-local policy, and the workspace as the authority for what is read."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from minions.github.client import GitHubClient, ReadResult
from minions.resilience import (
    ProgressState,
    ReadOutcome,
    Scope,
    classify_progress,
    detect_all,
    render_picture,
)
from minions.resilience.loader import load_picture

NOW = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
HEAD = "a" * 40
PRSHA = "b" * 40
SCOPE = Scope("t", "p", "org/repo")
REQ_APP = {"required_status_checks": {"checks": [{"context": "tests", "app_id": 7}]}}


def _run(sha: str, app: int = 7, conclusion: str = "success", rid: str = "11") -> dict[str, Any]:
    return {"id": rid, "name": "tests", "status": "completed", "conclusion": conclusion,
            "head_sha": sha, "app_id": str(app)}  # fmt: skip


class FakeReader:
    repo = "org/repo"

    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        self.calls: list[str] = []

    def get_default_branch(self) -> str:
        self.calls.append("branch")
        return "main"

    def get_branch_ref(self, branch: str) -> Any:
        self.calls.append("ref")
        if "ref_error" in self.kw:
            raise self.kw["ref_error"]
        return SimpleNamespace(sha=HEAD)

    def read_branch_protection(self, branch: str) -> tuple[str, dict[str, Any] | None]:
        self.calls.append(f"protection:{branch}")
        return self.kw.get("protection", {}).get(branch, ("protected", REQ_APP))

    def read_open_pull_requests(self, *, per_page: int = 100) -> ReadResult:
        self.calls.append("prs")
        base = self.kw.get("pr_base", "main")
        return self.kw.get("prs") or ReadResult(
            [
                {
                    "number": 7,
                    "head_sha": PRSHA,
                    "base_ref": base,
                    "base_sha": "c" * 40,
                    "base_repo": "org/repo",
                }
            ],  # fmt: skip
            "complete",
        )

    def read_check_runs(self, sha: str, *, per_page: int = 100) -> ReadResult:
        self.calls.append(f"checks:{sha[:1]}")
        runs = self.kw.get("runs", {}).get(sha[:1])
        if isinstance(runs, ReadResult):
            return runs
        return ReadResult(runs if runs is not None else [_run(sha)], "complete")


def test_complete_read_renders_passing_and_delivery_unknown() -> None:
    p = load_picture(FakeReader(), SCOPE, NOW)
    assert p.required_checks == (("app:7", "tests"),)
    pr = p.open_prs[0]
    assert pr.checks_read is ReadOutcome.COMPLETE and pr.base_ref == "main"
    text = render_picture(p, now=NOW)
    assert text.count("required checks passing") == 2 and "org/repo#7" in text
    assert classify_progress(p, NOW)[0] is ProgressState.UNKNOWN
    assert [o.label for o in detect_all(p, NOW)] == ["unknown"]


def test_refuses_a_reader_for_another_repository_before_any_read() -> None:
    r = FakeReader()
    with pytest.raises(ValueError):
        load_picture(r, Scope("t", "p", "org/other"), NOW)
    assert r.calls == []


def test_same_name_check_from_another_app_does_not_pass() -> None:
    r = FakeReader(runs={"a": [_run(HEAD, app=8)]})
    text = render_picture(load_picture(r, SCOPE, NOW), now=NOW)
    assert "Default branch main" in text and "not passed yet" in text


def test_requirement_without_app_is_unknown_policy() -> None:
    prot = {"main": ("protected", {"required_status_checks": {"contexts": ["tests"]}})}
    p = load_picture(FakeReader(protection=prot), SCOPE, NOW)
    assert p.required_checks is None


def test_pr_uses_its_own_base_policy() -> None:
    prot = {"main": ("protected", REQ_APP), "release": ("no_access", None)}
    p = load_picture(FakeReader(protection=prot, pr_base="release"), SCOPE, NOW)
    assert p.open_prs[0].required_checks is None
    assert "required checks unknown" in render_picture(p, now=NOW).splitlines()[-1]


def test_no_access_to_protection_is_unknown_not_unprotected() -> None:
    p = load_picture(FakeReader(protection={"main": ("no_access", None)}), SCOPE, NOW)
    assert p.required_checks is None


def test_truncated_or_unreadable_reads_are_kept() -> None:
    r = FakeReader(
        prs=ReadResult([], "unreadable"),
        runs={"a": ReadResult([_run(HEAD)], "truncated")},
    )
    p = load_picture(r, SCOPE, NOW)
    assert p.prs_read is ReadOutcome.UNREADABLE and p.head_checks_read is ReadOutcome.TRUNCATED
    text = render_picture(p, now=NOW)
    assert "not a count of zero" in text and "not known to pass" in text


def test_failed_ref_read_is_recorded() -> None:
    class Boom(Exception):
        status_code = 403

    p = load_picture(FakeReader(ref_error=Boom()), SCOPE, NOW)
    assert p.head_checks_read is ReadOutcome.NO_ACCESS


# ---- strict client reads over a mock transport ------------------------------------


def _client(handler: Any) -> GitHubClient:
    return GitHubClient(token="x", repo="org/repo", transport=httpx.MockTransport(handler))


def test_wrong_shape_is_unreadable() -> None:
    c = _client(lambda req: httpx.Response(200, json={"message": "wrong shape"}))
    assert c.read_open_pull_requests().outcome == "unreadable"
    assert c.read_check_runs(HEAD).outcome == "unreadable"


def test_total_count_above_returned_is_truncated() -> None:
    body = {"total_count": 2, "check_runs": [{"id": 1, "name": "t", "app": {"id": 7}}]}
    c = _client(lambda req: httpx.Response(200, json=body))
    res = c.read_check_runs(HEAD)
    assert res.outcome == "truncated" and res.items[0]["app_id"] == "7"


def test_link_next_is_truncated() -> None:
    pr = {
        "number": 1,
        "head": {"sha": PRSHA},
        "base": {"ref": "main", "repo": {"full_name": "org/repo"}},
    }
    c = _client(
        lambda req: httpx.Response(
            200, json=[pr], headers={"link": '<https://x?page=2>; rel="next"'}
        )
    )
    assert c.read_open_pull_requests().outcome == "truncated"


def test_protection_403_is_no_access_and_404_checks_branch() -> None:
    def h403(req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "forbidden"})

    assert _client(h403).read_branch_protection("main") == ("no_access", None)

    def h404(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/protection"):
            return httpx.Response(404, json={"message": "Branch not protected"})
        return httpx.Response(200, json={"name": "main"})

    assert _client(h404).read_branch_protection("main") == ("unprotected", None)


# ---- the CLI: the workspace is the authority ----------------------------------------


def _manifest(tenant: str) -> Any:
    return SimpleNamespace(name="demo", tenant_id=tenant, source=SimpleNamespace(repo="org/repo"))


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import minions.__main__ as main
    import minions.config.portfolio_per_tenant as per_tenant
    import minions.intelligence.live as live

    state: dict[str, Any] = {"opened": 0, "manifests": {"owner-a:demo": _manifest("owner-a")}}
    monkeypatch.setattr(per_tenant, "load_tenant_manifests", lambda: state["manifests"])

    def canonical(m: Any) -> tuple[Any, str]:
        ref = SimpleNamespace(
            tenant_id=m.tenant_id, project_id="11111111-1111-1111-1111-111111111111"
        )
        return SimpleNamespace(ref=ref, repo="org/repo"), ""

    monkeypatch.setattr(live, "resolve_canonical", canonical)

    class Client(FakeReader):
        def __enter__(self) -> Client:
            return self

        def __exit__(self, *a: object) -> None:
            return None

    def open_client(m: Any, **kw: object) -> Any:
        state["opened"] += 1
        return Client()

    monkeypatch.setattr(main, "_open_github_client", open_client)
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    state["app"] = main.app
    return state


def test_cli_refuses_another_workspaces_project(cli: dict[str, Any]) -> None:
    res = CliRunner().invoke(cli["app"], ["resilience", "observe", "demo", "--tenant", "owner-b"])
    assert res.exit_code == 1 and cli["opened"] == 0
    assert "owner-a" not in res.output


def test_cli_refuses_unknown_project_without_listing_names(cli: dict[str, Any]) -> None:
    res = CliRunner().invoke(cli["app"], ["resilience", "observe", "nope", "--tenant", "owner-a"])
    assert res.exit_code == 1 and cli["opened"] == 0 and "demo" not in res.output


def test_cli_reads_the_workspaces_own_project(cli: dict[str, Any]) -> None:
    res = CliRunner().invoke(cli["app"], ["resilience", "observe", "demo", "--tenant", "owner-a"])
    assert res.exit_code == 0, res.output
    assert cli["opened"] == 1 and "Project picture" in res.output


def test_cli_refuses_a_client_for_another_repo(
    cli: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import minions.intelligence.live as live

    monkeypatch.setattr(
        live,
        "resolve_canonical",
        lambda m: (
            SimpleNamespace(
                ref=SimpleNamespace(tenant_id="owner-a", project_id="x"), repo="org/other"
            ),
            "",
        ),
    )
    res = CliRunner().invoke(cli["app"], ["resilience", "observe", "demo", "--tenant", "owner-a"])
    assert res.exit_code == 1 and "canonical repository" in res.output
