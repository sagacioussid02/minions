"""What a merge conflict is, why it happened and what resolving it solves
(engineer-conflicts D1).

``analyze_conflict`` is pure: the conflicted files and the commits on each
side since the merge base, each with the files it touched. ``gather`` reads
those from GitHub for a branch update.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from minions.crews.branch_update import BranchUpdate
    from minions.github.client import GitHubClient

logger = logging.getLogger(__name__)

MAX_FILES = 8
MAX_COMMITS = 5


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    files: tuple[str, ...] = ()

    def line(self) -> str:
        return f"`{self.sha[:7]}` {self.subject}"


@dataclass(frozen=True)
class FileConflict:
    path: str
    base: list[Commit]  # newest first
    pr: list[Commit]


@dataclass(frozen=True)
class ConflictAnalysis:
    base_branch: str
    files: list[FileConflict]
    solves: str
    more_files: int = 0
    notes: list[str] = field(default_factory=list)

    def what(self) -> str:
        names = ", ".join(f"`{f.path}`" for f in self.files) or "no files recorded"
        more = f" and {self.more_files} more" if self.more_files else ""
        return f"Both this PR and `{self.base_branch}` changed {names}{more}."

    def why(self) -> str:
        parts = []
        for f in self.files:
            base = "; ".join(c.line() for c in f.base) or "no commit found"
            pr = "; ".join(c.line() for c in f.pr) or "no commit found"
            parts.append(f"{f.path}: {self.base_branch} changed it in {base}; this PR in {pr}.")
        return " ".join(parts)

    def render(self) -> str:
        lines = ["**What conflicts.** " + self.what(), "", "**Why.**"]
        for f in self.files:
            lines.append(f"- `{f.path}`")
            lines += [f"  - on `{self.base_branch}`: {c.line()}" for c in f.base] or [
                f"  - on `{self.base_branch}`: no commit found"
            ]
            lines += [f"  - in this PR: {c.line()}" for c in f.pr] or [
                "  - in this PR: no commit found"
            ]
        lines += ["", "**What resolving it solves.** " + self.solves]
        lines += [f"\n_{n}_" for n in self.notes]
        return "\n".join(lines)


def _touching(commits: list[Commit], path: str) -> list[Commit]:
    return [c for c in reversed(commits) if path in c.files][:MAX_COMMITS]


def analyze_conflict(
    files: list[str],
    pr_commits: list[Commit],
    base_commits: list[Commit],
    *,
    base_branch: str = "main",
    pr_title: str | None = None,
) -> ConflictAnalysis:
    """Commits are oldest first, as GitHub's compare lists them."""
    shown = files[:MAX_FILES]
    conflicts = [
        FileConflict(path=p, base=_touching(base_commits, p), pr=_touching(pr_commits, p))
        for p in shown
    ]
    pr_change = next((f.pr[0].subject for f in conflicts if f.pr), None) or pr_title
    base_change = next((f.base[0].subject for f in conflicts if f.base), None)
    if pr_change and base_change:
        solves = (
            f"The PR can merge again, keeping “{pr_change}” on top of "
            f"`{base_branch}`'s “{base_change}”."
        )
    elif pr_change:
        solves = f"The PR can merge again, keeping “{pr_change}” on top of `{base_branch}`."
    else:
        solves = f"The PR can merge again with `{base_branch}`."
    return ConflictAnalysis(
        base_branch=base_branch,
        files=conflicts,
        solves=solves,
        more_files=max(0, len(files) - len(shown)),
    )


def _side(github: GitHubClient, *, since: str, ref: str, paths: list[str]) -> list[Commit]:
    listed = github.compare_commits(base=since, head=ref)
    on_side = {c["sha"] for c in listed}
    touched: dict[str, list[str]] = {}
    for p in paths:
        for sha in github.list_commit_shas(ref=ref, path=p):
            if sha in on_side:
                touched.setdefault(sha, []).append(p)
    return [Commit(c["sha"], c["subject"], tuple(touched.get(c["sha"], ()))) for c in listed]


def gather(
    github: GitHubClient, update: BranchUpdate, *, pr_title: str | None = None
) -> ConflictAnalysis | None:
    """The analysis for a branch update that met conflicts, or None when there
    were none. When GitHub cannot be read, the files are still named."""
    files = update.conflicted
    if not files:
        return None
    shown = files[:MAX_FILES]
    try:
        since = github.get_merge_base(base=update.base_sha, head=update.head_sha)
        pr = _side(github, since=since, ref=update.head_sha, paths=shown)
        base = _side(github, since=since, ref=update.base_sha, paths=shown)
    except Exception:  # noqa: BLE001 - the files alone still say what conflicts
        logger.warning("could not read the commits behind a conflict", exc_info=True)
        a = analyze_conflict(files, [], [], base_branch=update.base, pr_title=pr_title)
        a.notes.append("The commits on each side could not be read from GitHub.")
        return a
    return analyze_conflict(files, pr, base, base_branch=update.base, pr_title=pr_title)
