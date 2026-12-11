"""#299 chunk 1: the planner sees the repo's current facts first."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from minions.crews.planning import _conversation_signal_summary, _grounding_note
from minions.models.manifest import Manifest
from minions.onboarding import build_profile

NOW = datetime.now(tz=UTC)


def _manifest(path: Path) -> Manifest:
    return Manifest.model_validate(
        {
            "name": "demo-site",
            "description": "test",
            "source": {
                "kind": "github",
                "repo": "acme-labs/demo-site",
                "path": str(path),
                "default_branch": "main",
            },
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 4.0,
            "owner": "owner@example.com",
        }
    )


class _GitHub:
    """Issue #1 closed two days ago by PR #4; nothing open."""

    def __init__(self, *, fail_closed: bool = False) -> None:
        self.fail_closed = fail_closed

    def list_open_issues(self, **_: object) -> list[object]:
        return []

    def list_closed_issues(self, **_: object) -> list[dict[str, object]]:
        if self.fail_closed:
            raise RuntimeError("rate limited")
        return [
            {"number": 1, "title": "Add a CONTRIBUTING.md", "closed_at": NOW - timedelta(days=2),
             "state_reason": "completed"},
        ]  # fmt: skip

    def list_merged_pull_requests(self, **_: object) -> list[dict[str, object]]:
        return [{"number": 4, "title": "Add CONTRIBUTING.md", "merged_at": NOW - timedelta(days=2)}]


def _python_repo(root: Path) -> Path:
    (root / "hello.py").write_text('print("hello, minions")\n')
    (root / "README.md").write_text("# hello\n")
    return root


def test_a_python_script_repo_states_its_stack_and_what_it_lacks(tmp_path: Path) -> None:
    prof = build_profile(_manifest(_python_repo(tmp_path)), github_client=_GitHub())  # type: ignore[arg-type]
    assert prof.stack.kinds == ["python"]
    assert prof.stack.from_manifests is False
    assert prof.stack.run_hint == "python hello.py"
    assert "package.json" in prof.stack.manifests_absent
    md = prof.to_planning_context()
    assert md.index("## Facts") < md.index("## README")
    assert "Stack: python (from file types only). Run or test with `python hello.py`." in md
    assert "Not in the repo: package.json, requirements.txt" in md
    assert "CI configured: no." in md


def test_a_closed_issue_reads_as_done_not_open(tmp_path: Path) -> None:
    prof = build_profile(_manifest(_python_repo(tmp_path)), github_client=_GitHub())  # type: ignore[arg-type]
    assert prof.github_facts is True
    assert [i.number for i in prof.recently_closed] == [1]
    assert [p.number for p in prof.recently_merged] == [4]
    md = prof.to_planning_context()
    assert "- Open issues: 0." in md
    assert "never plan these as open work" in md
    assert "#1 Add a CONTRIBUTING.md (closed 2d ago)" in md
    assert "PR #4 Add CONTRIBUTING.md (2d ago)" in md
    assert "## Open issues" not in md


def test_unread_github_state_is_not_presented_as_fact(tmp_path: Path) -> None:
    for client in (None, _GitHub(fail_closed=True)):
        prof = build_profile(_manifest(_python_repo(tmp_path)), github_client=client)  # type: ignore[arg-type]
        assert prof.github_facts is False
        md = prof.to_planning_context()
        assert "Issue and PR state: unavailable" in md
        assert "Open issues: 0" not in md


def test_a_node_repo_runs_its_own_script(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"scripts": {"start": "node index.js"}}')
    (tmp_path / "index.js").write_text("console.log(1)\n")
    prof = build_profile(_manifest(tmp_path))
    assert prof.stack.kinds == ["node"]
    assert prof.stack.from_manifests is True
    assert prof.stack.run_hint == "npm start"
    assert "package.json" not in prof.stack.manifests_absent


def test_signals_and_grounding_note_name_the_facts(tmp_path: Path) -> None:
    prof = build_profile(_manifest(_python_repo(tmp_path)), github_client=_GitHub())  # type: ignore[arg-type]
    summary = _conversation_signal_summary(prof)
    assert "stack=python" in summary
    assert "closed in 21d=1" in summary
    assert "no strong signals" not in summary
    assert "issues and PRs read" in _grounding_note(prof)
    assert _grounding_note(None).startswith(" (no repo profile")
    unread = prof.model_copy(update={"github_facts": False, "dossier_freshness": "none"})
    note = _grounding_note(unread)
    assert "issue and PR state unavailable" in note
    assert "ungrounded by dossier" in note


def test_closed_issues_skip_prs_and_old_closes() -> None:
    from minions.github.client import GitHubClient

    since = NOW - timedelta(days=21)
    items = [
        {"number": 9, "title": "a PR", "closed_at": NOW.isoformat(), "pull_request": {}},
        {"number": 3, "title": "old close, new comment",
         "closed_at": (NOW - timedelta(days=40)).isoformat()},
        {"number": 1, "title": "done", "closed_at": NOW.isoformat(), "state_reason": "completed"},
    ]  # fmt: skip
    gh = GitHubClient.__new__(GitHubClient)
    gh.repo = "acme-labs/demo-site"
    gh._request = lambda *_a, **_k: SimpleNamespace(json=lambda: items)  # type: ignore[method-assign]
    out = gh.list_closed_issues(since=since)
    assert [i["number"] for i in out] == [1]
