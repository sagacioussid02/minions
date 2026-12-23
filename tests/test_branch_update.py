"""The crew's merge of the default branch into its PR (crews/branch_update.py).

A fake repository holds three trees (ancestor, branch, main); ``git
merge-file`` itself is real.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minions.approval.store import DecisionStore
from minions.crews.branch_update import Hunk, llm_resolver, update_branch_with_base
from minions.crews.engineer import _branch_has_operator_commits
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.questions.store import QuestionStore
from minions.scheduled.pr_owner_sweep import run_pr_owner_sweep
from tests.test_pr_owner_sweep import (
    _FIXED_DECISION_ID,
    REPO_ROOT,
    _decision,
    _record,
    _SilentNotifier,
)

APP = "def greet():\n    return 'hi'\n\n\n# a\n# b\n# c\n\n\ndef bye():\n    return 'bye'\n"


class _Repo:
    def __init__(self, ancestor: dict, ours: dict, theirs: dict) -> None:
        self.trees = {"anc": ancestor, "head": ours, "main": theirs}
        self.blobs: dict[str, bytes] = {}
        self.entries: list[dict[str, Any]] = []
        self.parents: list[str] = []
        self.comments: list[str] = []
        self.labels: list[str] = []
        self.pushed: list[str] = []

    def __enter__(self) -> _Repo:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def get_default_branch(self) -> str:
        return "main"

    def get_branch_ref(self, branch: str) -> Any:
        sha = "main" if branch == "main" else "head"
        return type("Ref", (), {"sha": sha})()

    def get_merge_base(self, *, base: str, head: str) -> str:
        return "anc"

    def get_tree_entries(self, commit: str) -> dict[str, tuple[str, str]]:
        out = {}
        for path, text in self.trees[commit].items():
            data = text if isinstance(text, bytes) else text.encode()
            sha = f"blob-{hash(data)}"
            self.blobs[sha] = data
            out[path] = ("100644", sha)
        return out

    def get_blob(self, sha: str) -> bytes:
        return self.blobs[sha]

    def get_commit_tree_sha(self, commit: str) -> str:
        return f"tree-{commit}"

    def create_tree(self, *, base_tree: str, entries: list) -> str:
        assert base_tree == "tree-main"
        self.entries = entries
        return "new-tree"

    def create_commit(self, *, message: str, tree: str, parents: list[str]) -> str:
        assert "Minions-Run-Id: " in message
        self.parents = parents
        return "merge-commit"

    def update_branch_ref(self, *, branch: str, sha: str) -> None:
        self.pushed.append(sha)

    def get_pr_check_status(self, _n: int) -> tuple[str, None]:
        return "success", None

    def get_pr_merge_state(self, _n: int) -> str:
        return "dirty"

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels += labels


def _update(repo: _Repo, **kw: Any):
    return update_branch_with_base(repo, branch="minions/x", decision_id="d", **kw)  # type: ignore[arg-type]


def _clashing() -> _Repo:
    return _Repo(
        {"app.py": APP},
        {"app.py": APP.replace("'hi'", "'hello'")},
        {"app.py": APP.replace("'hi'", "'howdy'")},
    )


def test_merges_without_a_model_when_changes_do_not_clash() -> None:
    repo = _Repo(
        {"app.py": APP, "gone.txt": "x"},
        {"app.py": APP.replace("'hi'", "'hello'"), "test_app.py": "t"},
        {"app.py": APP.replace("'bye'", "'later'"), "gone.txt": "x", "new.md": "m"},
    )
    result = _update(repo)
    assert result.status == "updated"
    assert repo.parents == ["head", "main"]  # a real merge commit clears the conflict
    assert repo.pushed == ["merge-commit"]
    by_path = {e["path"]: e for e in repo.entries}
    assert set(by_path) == {"app.py", "gone.txt", "test_app.py"}  # new.md is already on main
    assert "'hello'" in by_path["app.py"]["content"]
    assert "'later'" in by_path["app.py"]["content"]
    assert by_path["gone.txt"]["sha"] is None


def test_model_only_replaces_the_clashing_block() -> None:
    repo = _clashing()
    seen: list[Hunk] = []

    def resolver(path: str, hunks: list[Hunk]) -> list[str]:
        seen.extend(hunks)
        return ["    return 'hello, howdy'"]

    result = _update(repo, resolver=resolver)
    assert result.status == "resolved"
    assert result.resolved_files == ["app.py"]
    assert "hello" in seen[0].ours
    assert "howdy" in seen[0].theirs
    assert repo.entries[0]["content"] == APP.replace("'hi'", "'hello, howdy'")


def test_pushes_nothing_when_it_cannot_merge_safely() -> None:
    for resolver in (
        None,
        lambda p, h: None,
        lambda p, h: ["    return ((("],  # does not parse
        lambda p, h: [""],  # drops both sides
    ):
        repo = _clashing()
        result = _update(repo, resolver=resolver)
        assert result.status == "needs_owner"
        assert result.reason
        assert repo.pushed == []

    deleted = _Repo({"a.py": "1\n"}, {"a.py": "2\n"}, {})
    assert "deleted" in (_update(deleted).reason or "")
    binary = _Repo({"i.png": b"\x00a"}, {"i.png": b"\x00b"}, {"i.png": b"\x00c"})
    assert "binary" in (_update(binary).reason or "")


def test_dry_run_reads_only_and_never_calls_the_model() -> None:
    repo = _clashing()

    def resolver(path: str, hunks: list[Hunk]) -> list[str]:
        raise AssertionError("a dry run must not spend money")

    result = _update(repo, resolver=resolver, dry_run=True)
    assert result.resolved_files == ["app.py"]
    assert repo.pushed == []


def test_resolver_asks_about_the_block_and_reads_the_answer(monkeypatch: Any) -> None:
    prompts: list[str] = []
    answers = ['Sure:\n{"replacements": ["    return 1"]}', '{"replacements": null}', "no"]

    class _LLM:
        def call(self, prompt: str) -> str:
            prompts.append(prompt)
            return answers[len(prompts) - 1]

    monkeypatch.setattr("minions.llm.llm_for_role", lambda *a, **k: _LLM())
    resolve = llm_resolver(record=_record(), api_key="k")
    hunk = Hunk(ours="ours\n", ancestor="", theirs="theirs\n", before="def f():\n")
    assert resolve("app.py", [hunk]) == ["    return 1"]
    assert "ours" in prompts[0]
    assert "theirs" in prompts[0]
    assert resolve("app.py", [hunk]) is None
    assert resolve("app.py", [hunk]) is None


def _sweep(tmp_path: Path, repo: _Repo, **record: Any):
    runs = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs.update(_record(**record))
    decisions.save(_decision())

    def go():
        report = run_pr_owner_sweep(
            projects_dir=REPO_ROOT / "projects",
            store=decisions,
            engineer_runs_store=runs,
            questions_store=QuestionStore(tmp_path / "q.json"),
            open_github_client=lambda _m: repo,  # type: ignore[arg-type,return-value]
            notifier=_SilentNotifier(),
            dry_run=False,
        )
        return report.outcomes[0], runs.get(_FIXED_DECISION_ID)

    return go


def test_sweep_merges_an_escalated_pr_and_resets_its_review(tmp_path: Path) -> None:
    repo = _Repo({"a": "1", "b": "1"}, {"a": "2", "b": "1"}, {"a": "1", "b": "2"})
    go = _sweep(
        tmp_path,
        repo,
        escalated_question_id="q1",
        review_status="crew_approved",
        conflict_resolution_queued_at="2026-01-01T00:00:00Z",
    )
    outcome, record = go()
    assert outcome.status == "retried"
    assert repo.pushed == ["merge-commit"]
    assert record is not None
    assert record.review_status == "not_started"
    assert record.conflict_resolution_queued_at is None
    assert not record.owner_must_merge
    assert "conflict is gone" in repo.comments[0]


def test_sweep_says_once_why_it_cannot_merge(tmp_path: Path) -> None:
    repo = _clashing()  # no api key, so no model
    go = _sweep(tmp_path, repo)
    outcome, record = go()
    assert outcome.status == "escalated"
    assert record is not None
    assert record.conflict_blocked_key == "head:main"
    assert "could not merge" in repo.comments[0]
    outcome, _ = go()
    assert outcome.status == "skipped"
    assert len(repo.comments) == 1


def test_shared_history_does_not_count_as_operator_commits() -> None:
    class _GH:
        def get_default_branch(self) -> str:
            return "main"

        def list_commits_ahead_of(self, *, base: str, head: str) -> list:
            return [{"commit": {"message": "x\n\nMinions-Run-Id: 1\n"}}]

    assert not _branch_has_operator_commits(_GH(), "minions/x")  # type: ignore[arg-type]
