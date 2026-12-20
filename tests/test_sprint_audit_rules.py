"""Sprint audit rules (openspec sprint-audit task 1)."""

from __future__ import annotations

import pytest

from minions.sprint_audit.rules import (
    MIN_CODE_LINES,
    MIN_DOCS_LINES,
    MIN_OPS_LINES,
    PlannedTask,
    PrFile,
    SprintPR,
    audit_sprint,
    is_ignored,
    judge_pr,
    whitespace_only,
)


def f(name: str, add: int, rm: int = 0, patch: str | None = "@@ x") -> PrFile:
    return PrFile(name, add, rm, patch)


def pr(n: int, *files: PrFile, task: str | None = "t1", merged: bool = True) -> SprintPR:
    return SprintPR(n, merged, tuple(files), task)


def task(i: str = "t1", category: str = "feature", status: str = "done") -> PlannedTask:
    return PlannedTask(i, category, status)


# ── what counts ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name",
    ["package-lock.json", "web/yarn.lock", "dist/app.js", "web/.next/x.js", "a/b.min.js",
     "src/__snapshots__/x.snap", "api/x.pb.go", "vendor/lib/y.go"],
)  # fmt: skip
def test_ignored_paths(name: str) -> None:
    assert is_ignored(f(name, 500))


def test_binary_is_ignored_but_a_big_unknown_patch_is_not() -> None:
    assert is_ignored(PrFile("logo.png", 0, 0, None))
    assert not is_ignored(PrFile("src/big.py", 4000, 0, None))


def test_whitespace_only() -> None:
    assert whitespace_only("@@ -1 +1 @@\n-def a():\n+def  a():\n-  return 1\n+    return 1")
    assert not whitespace_only("@@ -1 +1 @@\n-x = 1\n+x = 2")
    assert not whitespace_only(None)


def test_code_threshold_edges() -> None:
    assert not judge_pr(pr(1, f("src/a.py", MIN_CODE_LINES - 1)), "feature").meaningful
    assert judge_pr(
        pr(1, f("src/a.py", MIN_CODE_LINES - 5), f("tests/test_a.py", 5)), "feature"
    ).meaningful


def test_docs_count_only_for_a_docs_task() -> None:
    docs = pr(1, f("README.md", MIN_DOCS_LINES))
    assert judge_pr(docs, "docs").meaningful
    assert not judge_pr(docs, "feature").meaningful
    assert not judge_pr(pr(1, f("README.md", MIN_DOCS_LINES - 1)), "docs").meaningful


def test_ops_count_only_for_an_ops_task() -> None:
    ci = pr(1, f(".github/workflows/ci.yml", MIN_OPS_LINES))
    assert judge_pr(ci, "ops").meaningful
    assert not judge_pr(ci, "feature").meaningful
    # A lock file is never the ops change.
    assert not judge_pr(pr(1, f("package-lock.json", 900)), "ops").meaningful


def test_an_oversold_description_changes_nothing() -> None:
    # "Implements the billing flow": only a lock file and 2 lines of docs.
    fact = judge_pr(pr(7, f("package-lock.json", 1200, 300), f("docs/billing.md", 2)), "feature")
    assert not fact.meaningful
    assert fact.why == "2 lines of docs in 1 file"


def test_why_is_in_words() -> None:
    fact = judge_pr(pr(1, f("src/a.py", 10, 2), f("src/b.py", 3)), "feature")
    assert fact.why == "15 lines of code in 2 files"
    assert fact.lines == 15


# ── the verdict ───────────────────────────────────────────────────────────


def test_nothing_merged_is_invalid() -> None:
    a = audit_sprint([pr(1, f("src/a.py", 50), merged=False)], [task()])
    assert a.verdict == "invalid"
    assert a.reasons[0].text == "No pull request merged."
    assert a.prs == ()


def test_nothing_meaningful_is_invalid_and_names_the_prs() -> None:
    a = audit_sprint([pr(12, f("docs/x.md", 2))], [task()])
    assert a.verdict == "invalid"
    assert a.reasons[0].code == "nothing_meaningful"
    assert "#12 changed 2 lines of docs in 1 file" in a.reasons[0].text
    assert a.reasons[0].prs == (12,)


def test_fewer_than_half_shipped_is_thin() -> None:
    tasks = [task("t1"), task("t2"), task("t3")]
    a = audit_sprint([pr(1, f("src/a.py", 40), task="t1")], tasks)
    assert a.verdict == "thin"
    assert a.reasons[0].text == "1 of 3 planned tasks shipped a meaningful change."


def test_cancelled_tasks_are_not_planned_work() -> None:
    tasks = [task("t1"), task("t2", status="cancelled"), task("t3", status="cancelled")]
    assert audit_sprint([pr(1, f("src/a.py", 40), task="t1")], tasks).verdict == "valid"


def test_an_untraced_pr_is_thin() -> None:
    a = audit_sprint([pr(1, f("src/a.py", 40)), pr(15, f("src/b.py", 40), task=None)], [task()])
    assert a.verdict == "thin"
    assert a.reasons[0].text == "#15 does not belong to any task of this sprint."


def test_both_thin_reasons_are_kept() -> None:
    tasks = [task("t1"), task("t2"), task("t3")]
    a = audit_sprint([pr(1, f("src/a.py", 40)), pr(2, f("src/b.py", 40), task="other")], tasks)
    assert [r.code for r in a.reasons] == ["few_tasks_shipped", "untraced"]


def test_valid() -> None:
    tasks = [task("t1"), task("t2", category="docs")]
    a = audit_sprint([pr(1, f("src/a.py", 40)), pr(2, f("README.md", 8), task="t2")], tasks)
    assert a.verdict == "valid"
    assert (
        a.reasons[0].text == "2 of 2 planned tasks shipped a meaningful change across 2 merged PRs."
    )
