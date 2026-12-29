"""engineer-conflicts task 1: the conflict analysis."""

from __future__ import annotations

from typing import Any

from minions.conflicts.analyze import MAX_COMMITS, MAX_FILES, Commit, analyze_conflict, gather
from minions.crews.branch_update import BranchUpdate

PR = [
    Commit("p1" * 20, "Add the preview screen", ("web/app/preview.tsx", "web/lib/money.ts")),
    Commit("p2" * 20, "Round totals half-even in the preview", ("web/lib/money.ts",)),
]
BASE = [
    Commit(
        "b1" * 20, "Rename formatMoney to formatAmount", ("web/lib/money.ts", "web/lib/index.ts")
    ),
    Commit("b2" * 20, "Bump the linter", ("package.json",)),
]


def test_what_why_and_what_resolving_solves() -> None:
    a = analyze_conflict(["web/lib/money.ts"], PR, BASE, base_branch="main")
    assert a.what() == "Both this PR and `main` changed `web/lib/money.ts`."
    f = a.files[0]
    assert [c.subject for c in f.pr] == [
        "Round totals half-even in the preview",
        "Add the preview screen",
    ]  # newest first
    assert [c.subject for c in f.base] == ["Rename formatMoney to formatAmount"]
    assert "main changed it in `b1b1b1b` Rename formatMoney" in a.why()
    assert a.solves == (
        "The PR can merge again, keeping “Round totals half-even in the preview” on top of "
        "`main`'s “Rename formatMoney to formatAmount”."
    )
    body = a.render()
    assert body.startswith("**What conflicts.**")
    assert "  - on `main`: `b1b1b1b` Rename formatMoney to formatAmount" in body
    assert "**What resolving it solves.**" in body


def test_caps_and_missing_commits() -> None:
    files = [f"f{i}.py" for i in range(MAX_FILES + 3)]
    many = [Commit(f"{i:040d}", f"change {i}", ("f0.py",)) for i in range(MAX_COMMITS + 4)]
    a = analyze_conflict(files, many, [], pr_title="Add a crew loop")
    assert len(a.files) == MAX_FILES and a.more_files == 3
    assert "and 3 more" in a.what()
    assert (
        len(a.files[0].pr) == MAX_COMMITS
        and a.files[0].pr[0].subject == f"change {MAX_COMMITS + 3}"
    )
    assert "no commit found" in a.render()
    assert a.solves == "The PR can merge again, keeping “change 8” on top of `main`."
    assert analyze_conflict(["x"], [], []).solves == "The PR can merge again with `main`."


class _GH:
    def __init__(self, broken: bool = False) -> None:
        self.broken = broken

    def get_merge_base(self, *, base: str, head: str) -> str:
        if self.broken:
            raise RuntimeError("down")
        return "anc"

    def compare_commits(self, *, base: str, head: str) -> list[dict[str, str]]:
        side = PR if head == "head" else BASE
        return [{"sha": c.sha, "subject": c.subject} for c in side]

    def list_commit_shas(self, *, ref: str, path: str, per_page: int = 30) -> list[str]:
        side = PR if ref == "head" else BASE
        older = ["0" * 40]  # before the merge base: not on either side
        return [c.sha for c in reversed(side) if path in c.files] + older


def _update(**kw: Any) -> BranchUpdate:
    u = BranchUpdate("needs_owner", "main", "head", "base", **kw)
    return u


def test_gather_reads_both_sides_from_github() -> None:
    a = gather(_GH(), _update(blocked_path="web/lib/money.ts"))  # type: ignore[arg-type]
    assert a is not None
    assert [c.sha[:2] for c in a.files[0].pr] == ["p2", "p1"]
    assert [c.sha[:2] for c in a.files[0].base] == ["b1"]


def test_gather_without_conflicts_or_without_github() -> None:
    assert gather(_GH(), _update()) is None  # type: ignore[arg-type]
    a = gather(_GH(broken=True), _update(resolved_files=["a.py"]), pr_title="Add a loop")  # type: ignore[arg-type]
    assert a is not None and a.what() == "Both this PR and `main` changed `a.py`."
    assert "could not be read" in a.render()


def test_the_update_names_the_file_that_stopped_it() -> None:
    u = _update(resolved_files=["a.py"], blocked_path="b.py")
    assert u.conflicted == ["a.py", "b.py"]
    assert _update(resolved_files=["a.py"], blocked_path="a.py").conflicted == ["a.py"]
