"""Sprint audit rules (openspec sprint-audit D2 to D4).

A sprint's verdict comes from what its merged pull requests changed: their
paths and the size of the change. A PR's title, body and comments are never
read, so a description that oversells cannot move the verdict. Everything
here is pure; the caller gathers the facts.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal

from minions.progress.paths import LOCK_FILES, PathClass, classify_path

RULES_VERSION = "sprint-audit/v1"

Verdict = Literal["valid", "thin", "invalid"]

# The smallest change that counts, by what the task was for.
MIN_CODE_LINES = 10  # code and tests together
MIN_DOCS_LINES = 5  # a docs task
MIN_OPS_LINES = 3  # an ops task: ci, config or dependency manifests

_GENERATED_DIRS = frozenset(
    {"dist", "build", "out", "vendor", "node_modules", "__snapshots__", ".next", "coverage"}
)
_GENERATED_SUFFIXES = (".min.js", ".min.css", ".map", ".snap", ".pb.go", "_pb2.py")
_OPS_CLASSES: frozenset[PathClass] = frozenset({"ci", "config", "deps"})


@dataclass(frozen=True)
class PrFile:
    filename: str
    additions: int
    deletions: int
    patch: str | None = None


@dataclass(frozen=True)
class SprintPR:
    number: int
    merged: bool
    files: tuple[PrFile, ...]
    task_id: str | None  # the sprint task it belongs to, if any


@dataclass(frozen=True)
class PlannedTask:
    id: str
    category: str  # feature, bug, tech_debt, ops, docs
    status: str


@dataclass(frozen=True)
class PrFact:
    number: int
    task: str | None
    classes: tuple[str, ...]
    lines: int
    meaningful: bool
    why: str


@dataclass(frozen=True)
class Reason:
    code: str
    text: str
    prs: tuple[int, ...] = ()


@dataclass(frozen=True)
class SprintAudit:
    verdict: Verdict
    reasons: tuple[Reason, ...]
    prs: tuple[PrFact, ...] = field(default_factory=tuple)


def is_ignored(f: PrFile) -> bool:
    """Lock files, generated output and binaries never count as change."""
    p = PurePosixPath(f.filename)
    if p.name in LOCK_FILES:
        return True
    if any(part in _GENERATED_DIRS for part in p.parts[:-1]):
        return True
    if p.name.endswith(_GENERATED_SUFFIXES):
        return True
    # Binary: GitHub sends no patch and no line counts.
    return f.patch is None and f.additions == 0 and f.deletions == 0


def whitespace_only(patch: str | None) -> bool:
    """True when every removed and added line differ only in whitespace.

    An unknown patch (too large, binary) is never whitespace-only."""
    if patch is None:
        return False
    removed: Counter[str] = Counter()
    added: Counter[str] = Counter()
    changed = False
    for line in patch.splitlines():
        if line.startswith(("---", "+++", "@@")):
            continue
        changed = changed or line.startswith(("-", "+"))
        if line.startswith("-"):
            key = "".join(line[1:].split())
            if key:
                removed[key] += 1
        elif line.startswith("+"):
            key = "".join(line[1:].split())
            if key:
                added[key] += 1
    return changed and removed == added


def _sizes(files: Iterable[PrFile]) -> tuple[dict[PathClass, int], dict[PathClass, int]]:
    """Lines and file counts per path class, over files that count."""
    lines: dict[PathClass, int] = {}
    count: dict[PathClass, int] = {}
    for f in files:
        if is_ignored(f) or whitespace_only(f.patch):
            continue
        c = classify_path(f.filename)
        lines[c] = lines.get(c, 0) + f.additions + f.deletions
        count[c] = count.get(c, 0) + 1
    return lines, count


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _describe(lines: dict[PathClass, int], count: dict[PathClass, int]) -> str:
    if not lines:
        return "no counted change (lock files, generated files or whitespace only)"
    parts = [
        f"{_plural(n, 'line')} of {c} in {_plural(count[c], 'file')}"
        for c, n in sorted(lines.items(), key=lambda kv: -kv[1])
    ]
    return ", ".join(parts)


def judge_pr(pr: SprintPR, task_category: str | None) -> PrFact:
    lines, count = _sizes(pr.files)
    code_tests = lines.get("code", 0) + lines.get("tests", 0)
    ops = sum(n for c, n in lines.items() if c in _OPS_CLASSES)
    meaningful = (
        code_tests >= MIN_CODE_LINES
        or (task_category == "docs" and lines.get("docs", 0) >= MIN_DOCS_LINES)
        or (task_category == "ops" and ops >= MIN_OPS_LINES)
    )
    return PrFact(
        number=pr.number,
        task=pr.task_id,
        classes=tuple(sorted(lines)),
        lines=sum(lines.values()),
        meaningful=meaningful,
        why=_describe(lines, count),
    )


def _refs(numbers: Iterable[int]) -> str:
    return ", ".join(f"#{n}" for n in numbers)


def audit_sprint(prs: Sequence[SprintPR], tasks: Sequence[PlannedTask]) -> SprintAudit:
    """The verdict for one closed sprint, with every reason that applies."""
    by_id = {t.id: t for t in tasks}
    merged = [p for p in prs if p.merged]
    facts = tuple(
        judge_pr(p, by_id[p.task_id].category if p.task_id in by_id else None) for p in merged
    )
    if not facts:
        return SprintAudit("invalid", (Reason("no_merges", "No pull request merged."),), facts)

    meaningful = [f for f in facts if f.meaningful]
    if not meaningful:
        shown = "; ".join(f"#{f.number} changed {f.why}" for f in facts[:3])
        more = f" (and {len(facts) - 3} more)" if len(facts) > 3 else ""
        return SprintAudit(
            "invalid",
            (
                Reason(
                    "nothing_meaningful",
                    f"Nothing merged made a meaningful change: {shown}{more}.",
                    tuple(f.number for f in facts),
                ),
            ),
            facts,
        )

    reasons: list[Reason] = []
    planned = [t for t in tasks if t.status != "cancelled"]
    shipped = {f.task for f in meaningful if f.task in by_id}
    if planned and len(shipped) * 2 < len(planned):
        reasons.append(
            Reason(
                "few_tasks_shipped",
                f"{len(shipped)} of {_plural(len(planned), 'planned task')} shipped a "
                "meaningful change.",
                tuple(f.number for f in meaningful if f.task in by_id),
            )
        )
    untraced = [f.number for f in facts if f.task not in by_id]
    if untraced:
        reasons.append(
            Reason(
                "untraced",
                f"{_refs(untraced)} {'does' if len(untraced) == 1 else 'do'} not belong to "
                "any task of this sprint.",
                tuple(untraced),
            )
        )
    if reasons:
        return SprintAudit("thin", tuple(reasons), facts)
    return SprintAudit(
        "valid",
        (
            Reason(
                "valid",
                f"{len(shipped)} of {_plural(len(planned), 'planned task')} shipped a "
                f"meaningful change across {_plural(len(meaningful), 'merged PR')}.",
                tuple(f.number for f in meaningful),
            ),
        ),
        facts,
    )
