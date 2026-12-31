"""#807 (strict): an order PROVEN to be already on main, at one pinned commit.

The plan-time already-on-main check in ``plan_grounding`` reads declarations
only. It accepts an order with no checks, skips ``base_tests_pass``, treats
``test_passes`` as unknown and matches ``file_contains`` as a raw substring, so
an exported stub or an old comment satisfies it. It stays advice (#825).

This is a separate, blocking branch with a much higher bar. An order counts as
a proven duplicate only when every one of these holds, and anything absent,
stale, mismatched or unverified leaves it alone:

* the plan carries an enabled, verified knowledge stamp for this project's
  canonical id, with a baseline id and generation;
* the pinned commit is the one that stamp read (``repo_sha``), the files were
  read at that commit, and the default-branch head re-read after the evidence
  is still that commit;
* the test evidence is bound to that exact commit and to the digest of the
  tree read there;
* the order is a feature that adds named symbols in named files (a fix relies
  on existing symbols, so a symbol that exists says nothing about it), with no
  subtasks and no other order in the plan claiming the same symbol;
* it pins at least one named ``test_passes`` check, and every one of its
  checks passes at that commit: a named test passed in an execution receipt,
  the full base suite passed, each export is declared by the order's own files
  with comments removed, and each ``file_contains`` text is in the file with
  comments removed.

The lifecycle sweep withdraws a proposal on a proof only once per project per
pinned commit (``DUPLICATE_MARKER`` with that commit on the record), so a
re-mint that proposes the same work again goes to the owner instead of round a
paid loop.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from minions.crews.plan_grounding import _REEXPORT, SECTIONS, _exported_by, _strip_comments
from minions.crews.test_evidence import tree_digest_for
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

DUPLICATE_MARKER = "already-on-main/v1"
# A tree larger than this is not digested here: unknown, never a withdrawal.
MAX_TREE_FILES = 2000

ALREADY_ON_MAIN = (
    "it adds what is already on the default branch: every check it pins already passes there"
)

# Trailing comments too: stripping more can only turn a match into unknown.
_TRAILING_COMMENT = re.compile(r"(?://|#).*$", re.MULTILINE)


class PinnedEvidence(Protocol):
    """Test-run receipts bound to one tree (``HeadTestEvidence`` fits)."""

    tested_sha: str | None
    tree_digest: str | None

    def test_passed(self, name: str) -> bool | None: ...

    def base_tests_passed(self) -> bool | None: ...


@dataclass(frozen=True)
class PinnedTree:
    """The repo as the sweep read it, at one commit.

    ``read_file`` reads at ``sha`` (never the moving default branch);
    ``files`` lists every path at ``sha``; ``head_after`` is the default
    branch's head re-read after the evidence was gathered.
    """

    project_id: str
    sha: str
    read_file: Callable[[str], str | None]
    files: tuple[str, ...]
    head_after: str | None


@dataclass(frozen=True)
class Proof:
    """One order proven to be on main, with what proved it."""

    index: int
    title: str
    sha: str
    checks: tuple[str, ...]

    def reason(self) -> str:
        return f'"{self.title}": {ALREADY_ON_MAIN} at {self.sha[:12]} ({"; ".join(self.checks)})'


def _plain(path: str, text: str) -> str:
    stripped = _strip_comments(path, text)
    if path.endswith(".py"):
        return re.sub(r"#.*$", "", stripped, flags=re.MULTILINE)
    return _TRAILING_COMMENT.sub("", stripped)


def _bound(plan: StructuredSprintPlan, tree: PinnedTree, evidence: PinnedEvidence) -> bool:
    k: dict[str, Any] = plan.knowledge or {}
    if k.get("enabled") is not True or k.get("pinned_verified") is not True:
        return False
    if not tree.project_id or str(k.get("project_id") or "") != tree.project_id:
        return False  # a foreign or missing baseline
    if not k.get("baseline_id") or not isinstance(k.get("generation"), int):
        return False
    if not tree.sha or k.get("repo_sha") != tree.sha or tree.head_after != tree.sha:
        return False  # the head moved, or the plan read another commit
    if evidence.tested_sha != tree.sha or not evidence.tree_digest:
        return False
    if len(tree.files) > MAX_TREE_FILES:
        return False
    contents: list[tuple[str, str]] = []
    for path in tree.files:
        text = tree.read_file(path)
        if text is None:
            return False
        contents.append((path, text))
    return tree_digest_for(contents, tested_sha=tree.sha) == evidence.tree_digest


def _claimed(items: Iterable[PlanItem]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        for name in dict.fromkeys(item.adds_symbols):
            counts[name] = counts.get(name, 0) + 1
    return counts


def _proof(
    item: PlanItem, tree: PinnedTree, evidence: PinnedEvidence, claimed: dict[str, int]
) -> tuple[str, ...] | None:
    if item.subtasks or not item.files or not item.adds_symbols:
        return None
    if any(claimed.get(name, 0) > 1 for name in item.adds_symbols):
        return None  # two orders claim one name: neither is proven
    if not any(c.kind == "test_passes" and c.arg for c in item.checks):
        return None  # no scoped behaviour pinned: declarations prove nothing
    exported: set[str] = set()
    for path in item.files:
        text = tree.read_file(path)
        if text is None or _REEXPORT.search(text):
            return None
        names = _exported_by(path, _strip_comments(path, text))
        if names is not None:  # a test or doc file exports nothing; it must exist
            exported |= names
    if any(name not in exported for name in item.adds_symbols):
        return None
    proof: list[str] = []
    for check in item.checks:
        if check.kind == "test_passes":
            if evidence.test_passed(check.arg) is not True:
                return None
            proof.append(f"test {check.arg} passed")
        elif check.kind == "base_tests_pass":
            if evidence.base_tests_passed() is not True:
                return None
            proof.append("base suite passed")
        elif check.kind == "exports":
            if check.arg not in exported:
                return None
            proof.append(f"exports {check.arg}")
        elif check.kind == "file_contains":
            text = tree.read_file(check.arg)
            if text is None or not check.text or check.text not in _plain(check.arg, text):
                return None
            proof.append(f"{check.arg} contains {check.text!r}")
        else:
            return None
    return tuple(dict.fromkeys(proof))


def proven_duplicates(
    plan: StructuredSprintPlan | None,
    tree: PinnedTree | None,
    evidence: PinnedEvidence | None,
) -> list[Proof]:
    """The plan's feature orders proven to be on main, [] when none or unknown."""
    if plan is None or tree is None or evidence is None:
        return []
    if not _bound(plan, tree, evidence):
        return []
    claimed = _claimed(item for section in SECTIONS for item in getattr(plan, section))
    out: list[Proof] = []
    for i, item in enumerate(plan.features):
        checks = _proof(item, tree, evidence, claimed)
        if checks:
            out.append(Proof(i, item.title, tree.sha, checks))
    return out


__all__ = [
    "ALREADY_ON_MAIN",
    "DUPLICATE_MARKER",
    "MAX_TREE_FILES",
    "PinnedEvidence",
    "PinnedTree",
    "Proof",
    "proven_duplicates",
]
