"""#290: false claims about the repo are stopped before a PR opens.

The fixtures replay a beta user's PRs (placeholder repo acme-labs/demo-site,
which holds only .gitignore, CONTRIBUTING.md and README.md, has no CI, and
whose main is unprotected): a README with npm commands "used by the CI
pipeline", and a runbook saying CI and branch protection are live.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions.crews import engineer
from minions.crews.engineer import (
    EngineerOutput,
    FilePatch,
    _run_claim_gate,
    _ttl_file_block,
    claim_violations,
)
from minions.crews.pr_reviewer import find_unverifiable_claims
from minions.models.decision import Decision, DecisionType
from minions.models.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]
TREE = [".gitignore", "CONTRIBUTING.md", "README.md"]


def _doc(lines: list[str], name: str = "README.md") -> list[dict[str, Any]]:
    return [{"filename": name, "status": "modified", "patch": "\n".join("+" + x for x in lines)}]


# ---- the checker ------------------------------------------------------------


def test_npm_commands_said_to_run_in_ci_are_both_flagged() -> None:
    found = find_unverifiable_claims(
        _doc(["`npm test` is used by the CI pipeline to verify every pull request."]), TREE
    )
    assert any("no package.json" in v for v in found)
    assert any("describes CI as running" in v for v in found)


def test_a_renamed_docs_old_path_still_counts_as_existing() -> None:
    # A renamed doc's old path counts as existing for the doc-link
    # check: a doc linking to the pre-rename path is not flagged when
    # the PR itself renames that path (both rename paths are in the
    # merged file set, via changed_paths).
    pr = _doc(["See the [guide](docs/guide.md) for details."], "README.md") + [
        {
            "filename": "docs/new-guide.md",
            "previous_filename": "docs/guide.md",
            "status": "renamed",
            "patch": "",
        }
    ]
    assert find_unverifiable_claims(pr, TREE, branch_protected=False) == []


def test_a_runbook_claiming_live_ci_and_protection_is_flagged() -> None:
    runbook = [
        "The `test` job in GitHub Actions runs on every pull request.",
        "Branch protection on main requires the `test` status check to pass.",
    ]
    found = find_unverifiable_claims(_doc(runbook, "docs/runbook.md"), TREE, branch_protected=False)
    assert any("describes CI as running" in v for v in found)
    assert any("`main` is protected" in v for v in found)


def test_honest_disclosures_pass() -> None:
    lines = [
        "There is no CI yet; run `python hello.py` by hand to verify.",
        "Branch protection is not yet enabled on main.",
        "CI will be added in a later sprint.",
    ]
    assert find_unverifiable_claims(_doc(lines), TREE, branch_protected=False) == []


def test_a_pr_that_adds_the_workflow_may_describe_it() -> None:
    pr = _doc(["CI runs `python hello.py` on every pull request."]) + [
        {"filename": ".github/workflows/ci.yml", "status": "added", "patch": "+name: ci"}
    ]
    assert find_unverifiable_claims(pr, TREE) == []


def test_unknown_protection_is_not_judged_and_known_protection_passes() -> None:
    line = ["Branch protection on main requires one review."]
    assert find_unverifiable_claims(_doc(line), TREE, branch_protected=None) == []
    assert find_unverifiable_claims(_doc(line), TREE, branch_protected=True) == []


def test_other_tooling_needs_its_file() -> None:
    lines = [
        "Install with `pip install -r requirements.txt`.",
        "Then `poetry install` and `make test`.",
        "Or `docker compose up`.",
    ]
    joined = " ".join(find_unverifiable_claims(_doc(lines), TREE))
    for needed in ("requirements.txt does not exist", "pyproject.toml", "Makefile", "compose"):
        assert needed in joined
    tree = TREE + ["requirements.txt", "pyproject.toml", "Makefile", "compose.yaml"]
    assert find_unverifiable_claims(_doc(lines), tree) == []


# ---- the engineer's gate ------------------------------------------------------------


class _GitHub:
    def __init__(self, *, tree: list[str] | None = TREE, protected: bool | None = False) -> None:
        self.tree = tree
        self.protected = protected

    def list_files(self, *, branch: str) -> list[str]:
        if self.tree is None:
            raise RuntimeError("tree unreadable")
        return self.tree

    def branch_protected(self, branch: str) -> bool | None:
        return self.protected

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return "# demo-site\nRun `python hello.py`.\n" if path == "README.md" else None


FALSE_README = FilePatch(
    path="README.md",
    operation="update",
    content="# demo-site\nRun `python hello.py`.\nCI runs `npm test` on every pull request.\n",
)
TRUE_README = FilePatch(
    path="README.md",
    operation="update",
    content="# demo-site\nRun `python hello.py`.\nThere is no CI yet.\n",
)


def _out(f: FilePatch, body: str = "Docs update.") -> EngineerOutput:
    return EngineerOutput(pr_title="docs: readme", pr_body=body, files=[f])


def _decision() -> Decision:
    return Decision(
        project="Demo", type=DecisionType.FEATURE, summary="x", rationale="y",
        proposer_role="manager", proposer_agent_id="manager@Demo",
    )  # fmt: skip


def _gate(monkeypatch: pytest.MonkeyPatch, first: EngineerOutput, retry: EngineerOutput | None,
          gh: _GitHub | None = None, api_key: str | None = "k"):  # fmt: skip
    calls: list[dict[str, Any]] = []

    def llm(*_a: object, **kw: Any) -> EngineerOutput:
        calls.append(kw)
        assert retry is not None
        return retry

    monkeypatch.setattr(engineer, "_run_engineer_llm", llm)
    result = _run_claim_gate(
        decision=_decision(),
        manifest=load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=gh or _GitHub(),  # type: ignore[arg-type]
        api_key=api_key,
        eng_min=SimpleNamespace(),  # type: ignore[arg-type]
        output=first,
        allowed_files=first.files,
        base_branch="main",
        task=None,
        retry_attempt=0,
        existing_pr_number=None,
    )
    return result, calls


def test_only_lines_the_pr_adds_are_checked() -> None:
    found = claim_violations([FALSE_README], "Docs.", _GitHub(), "main")  # type: ignore[arg-type]
    assert found is not None and len(found) == 2  # npm + CI, not the existing lines


def test_the_pr_description_is_checked_too() -> None:
    body = "This PR documents the GitHub Actions workflow that runs on every PR."
    found = claim_violations([TRUE_README], body, _GitHub(), "main")  # type: ignore[arg-type]
    assert found == [
        "The PR description describes CI as running, but the repo has no CI workflow "
        "(.github/workflows is empty) and this PR adds none"
    ]


def test_clean_claims_open_the_pr_without_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    (out, files, found, skip), calls = _gate(monkeypatch, _out(TRUE_README), None)
    assert (skip, found, calls) == (None, [], [])
    assert files == [TRUE_README]


def test_false_claims_get_one_retry_told_what_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    (out, files, found, skip), calls = _gate(monkeypatch, _out(FALSE_README), _out(TRUE_README))
    assert skip is None and found == []
    assert files == [TRUE_README]
    assert any("no package.json" in c for c in calls[0]["claim_failure"])


def test_false_claims_twice_open_no_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    (out, files, found, skip), _ = _gate(monkeypatch, _out(FALSE_README), _out(FALSE_README))
    assert skip is not None and skip.startswith("claim check failed twice; no PR opened")
    assert found and any("describes CI as running" in v for v in found)


def test_an_unreadable_tree_is_unchecked_not_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    (out, files, found, skip), calls = _gate(
        monkeypatch, _out(FALSE_README), None, gh=_GitHub(tree=None)
    )
    assert skip is None and found is None and calls == []


def test_no_api_key_means_no_retry_and_no_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    (_o, _f, found, skip), calls = _gate(monkeypatch, _out(FALSE_README), None, api_key=None)
    assert skip is not None and skip.startswith("claim check failed and no api_key")
    assert calls == []


def test_the_reviewer_reads_file_contents_within_a_budget() -> None:
    block = _ttl_file_block([TRUE_README, FilePatch(path="big.md", content="x" * 20_000)])
    assert "There is no CI yet." in block
    assert "…(truncated)" in block
    assert "chars)" not in block


def test_a_stop_is_recorded_in_the_projects_feed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json

    log = tmp_path / "activity.jsonl"
    monkeypatch.setenv("MINIONS_ACTIVITY_LOG", str(log))
    monkeypatch.setattr("minions.activity.get_log_path", lambda: log)
    m = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    engineer._record_claim_block(
        _decision(), m, ["`README.md` describes CI as running, but …"], "claim check failed twice"
    )
    [row] = [json.loads(x) for x in log.read_text().splitlines()]
    assert row["event"] == "guardrail_blocked"
    assert row["crew"] == "guardrail:claim_check"
    assert row["claims"][0].startswith("`README.md` describes CI")
