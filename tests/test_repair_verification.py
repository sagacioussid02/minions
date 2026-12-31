"""In-place repairs are verified before they are pushed (beta design, rule 2).

wordtally #5: a repair answering "Request changes" pushed a head whose own
tests failed. Preflight only ran for new PRs, the engineer read the default
branch instead of the PR's, and every file was its own commit. These tests
pin the fixed behaviour:

* a repair whose checks are red on the PR head pushes nothing and says so
  on the PR;
* the preflight checkout is the PR branch, and the engineer reads it;
* a green repair lands as ONE commit whose parent is the verified head;
* a branch that moved after verification refuses the push.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from minions.crews.engineer import EngineerOutput, FilePatch, run_engineer_crew
from minions.github.client import GitHubClient
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest
from minions.preflight.models import NetworkPosture, PreflightReport, PreflightStepResult

REPO_ROOT = Path(__file__).resolve().parents[1]
BRANCH = "minions/eng/implement-top-n-flag-bb0cc699"
TRAILER = "Minions-Run-Id: run-1\nMinions-Decision-Id: d"


def _decision() -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.BUG,
        summary="Fix changes requested on PR #5 (Demo)",
        rationale="review asked for changes",
        proposer_role="fix_decision",
        proposer_agent_id="fix_decision@Demo",
        status=DecisionStatus.APPROVED,
    )


def _report(*, ok: bool, tail: str = "") -> PreflightReport:
    return PreflightReport(
        project="Demo",
        commit_sha="abc",
        network_posture=NetworkPosture.ALLOW,
        ok=ok,
        steps=[
            PreflightStepResult(
                step="test",
                command="pytest",
                exit_code=0 if ok else 1,
                stderr_tail=tail,
                ok=ok,
            )
        ],
    )


class _Repo:
    """A MockTransport GitHub with one PR branch, recording every call."""

    def __init__(self, *, head: str = "prhead") -> None:
        self.head = head
        self.calls: list[tuple[str, str, Any]] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        body = json.loads(req.content) if req.content else None
        self.calls.append((req.method, path, body))
        if req.method == "GET" and path == "/repos/org/repo":
            return httpx.Response(
                200,
                json={
                    "full_name": "org/repo",
                    "default_branch": "main",
                    "private": False,
                    "html_url": "u",
                },
            )
        if req.method == "GET" and path == "/repos/org/repo/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "basesha"}})
        if req.method == "GET" and path == f"/repos/org/repo/git/ref/heads/{BRANCH}":
            return httpx.Response(200, json={"object": {"sha": self.head}})
        if req.method == "GET" and path.startswith("/repos/org/repo/compare/"):
            return httpx.Response(200, json={"commits": [{"commit": {"message": TRAILER}}]})
        if req.method == "GET" and path.startswith("/repos/org/repo/git/commits/"):
            return httpx.Response(200, json={"tree": {"sha": "headtree"}})
        if req.method == "POST" and path == "/repos/org/repo/git/trees":
            return httpx.Response(201, json={"sha": "newtree"})
        if req.method == "POST" and path == "/repos/org/repo/git/commits":
            return httpx.Response(201, json={"sha": "newcommit"})
        if req.method == "PATCH" and path == f"/repos/org/repo/git/refs/heads/{BRANCH}":
            return httpx.Response(200, json={"object": {"sha": "newcommit"}})
        if req.method == "POST" and path.endswith("/comments"):
            return httpx.Response(201, json={"id": 1})
        return httpx.Response(404, json={"message": "not found"})

    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] in {"POST", "PUT", "PATCH", "DELETE"}]

    def client(self) -> GitHubClient:
        return GitHubClient(token="x", repo="org/repo", transport=httpx.MockTransport(self.handler))


def _patch_checks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    ok: bool,
    tested_sha: str = "prhead",
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []

    def fake_resolve(manifest: object, cache_dir: object = None, **kw: Any) -> Path:
        resolved.append(kw)
        return tmp_path

    monkeypatch.setattr("minions.working_tree.resolve_working_tree", fake_resolve, raising=False)
    monkeypatch.setattr(
        "minions.preflight.runner.run_preflight",
        lambda **_kw: _report(ok=ok, tail="FAILED tests/test_counter.py::test_empty"),
    )
    monkeypatch.setattr("minions.crews.engineer._head_sha", lambda _clone: tested_sha)
    return resolved


def _run(repo: _Repo) -> Any:
    return run_engineer_crew(
        _decision(),
        load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=repo.client(),
        dry_run=False,
        api_key=None,
        output_override=EngineerOutput(
            pr_title="fix: address review",
            pr_body="Fixes the empty-string count.",
            files=[
                FilePatch(path="src/tally/counter.py", content="x = 1\n", operation="update"),
                FilePatch(path="tests/test_counter.py", content="y = 2\n", operation="update"),
            ],
        ),
        target_branch=BRANCH,
        existing_pr_number=5,
        is_review_response=True,
    )


def test_red_repair_pushes_nothing_and_says_so_on_the_pr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    resolved = _patch_checks(monkeypatch, tmp_path, ok=False)
    repo = _Repo()

    result = _run(repo)

    assert result.skipped is True
    assert result.skip_reason_code == "preflight_failed"
    assert resolved and resolved[0].get("ref") == BRANCH
    writes = repo.writes()
    # The only write is the comment on the PR: no tree, commit, ref or file.
    assert [(m, p) for m, p, _ in writes] == [("POST", "/repos/org/repo/issues/5/comments")]
    comment = writes[0][2]["body"]
    assert "not pushed" in comment
    assert "test_empty" in comment


def test_green_repair_lands_as_one_commit_on_the_verified_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_checks(monkeypatch, tmp_path, ok=True)
    repo = _Repo()

    result = _run(repo)

    assert result.skipped is False
    writes = [(m, p) for m, p, _ in repo.writes() if not p.endswith("/comments")]
    assert writes == [
        ("POST", "/repos/org/repo/git/trees"),
        ("POST", "/repos/org/repo/git/commits"),
        ("PATCH", f"/repos/org/repo/git/refs/heads/{BRANCH}"),
    ]
    by_path = {p: b for m, p, b in repo.calls if m in {"POST", "PATCH"}}
    tree = by_path["/repos/org/repo/git/trees"]
    assert tree["base_tree"] == "headtree"
    assert sorted(e["path"] for e in tree["tree"]) == [
        "src/tally/counter.py",
        "tests/test_counter.py",
    ]
    assert by_path["/repos/org/repo/git/commits"]["parents"] == ["prhead"]
    assert by_path[f"/repos/org/repo/git/refs/heads/{BRANCH}"]["force"] is False
    assert not any(m == "PUT" for m, _p, _b in repo.calls)


def test_branch_that_moved_after_verification_refuses_the_push(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_checks(monkeypatch, tmp_path, ok=True, tested_sha="olderhead")
    repo = _Repo(head="prhead")

    result = _run(repo)

    assert result.skipped is True
    assert result.skip_reason_code == "repair_head_moved"
    assert not any(p.endswith(("/git/trees", "/git/commits")) for _m, p, _b in repo.writes())
    assert not any(m == "PATCH" for m, _p, _b in repo.calls)


def test_repair_that_cannot_check_out_its_branch_is_not_pushed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(manifest: object, cache_dir: object = None, **_kw: Any) -> Path:
        raise RuntimeError("fetch failed")

    monkeypatch.setattr("minions.working_tree.resolve_working_tree", boom, raising=False)
    repo = _Repo()

    result = _run(repo)

    assert result.skipped is True
    assert result.skip_reason is not None and "nothing was pushed" in result.skip_reason
    assert not any(p.endswith(("/git/trees", "/git/commits")) for _m, p, _b in repo.writes())


def test_repair_reads_the_pr_branch_not_the_default_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The engineer's context comes from the branch it changes."""
    from minions.crews import engineer

    seen: list[str] = []

    def fake_llm(decision: object, manifest: object, eng_min: object, github: object,
                 base_branch: str, api_key: str, **_kw: Any) -> EngineerOutput:  # fmt: skip
        seen.append(base_branch)
        return EngineerOutput(pr_title="t", pr_body="b", files=[])

    monkeypatch.setattr(engineer, "_run_engineer_llm", fake_llm)
    monkeypatch.setattr(engineer, "build_named_agent", lambda *a, **k: object())
    repo = _Repo()
    result = run_engineer_crew(
        _decision(),
        load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=repo.client(),
        dry_run=False,
        api_key="k",
        target_branch=BRANCH,
        existing_pr_number=5,
        is_review_response=True,
    )
    assert seen == [BRANCH]
    assert result.skipped is True  # no files: nothing to push
