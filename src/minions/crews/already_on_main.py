"""#807 (strict): an order PROVEN to be already on main, at one pinned commit.

The plan-time already-on-main check in ``plan_grounding`` reads declarations
only. It accepts an order with no checks, skips ``base_tests_pass``, treats
``test_passes`` as unknown and matches ``file_contains`` as a raw substring, so
an exported stub or an old comment satisfies it. It stays advice (#825).

This is a separate, blocking branch with a much higher bar. Anything absent,
stale, mismatched or unverified leaves the order alone. An order counts as a
proven duplicate only when every one of these holds:

* binding: the plan carries an enabled, verified knowledge stamp whose tenant,
  canonical project, repository, baseline id and generation (a positive
  integer) are the ones the sweep itself selected for the decision's own
  project, and whose ``repo_sha`` is the full pinned commit (a stamp with no
  repository, from before #807, is declined); the default-branch head re-read after the evidence
  is still that commit;
* one tree: the sweep materialized every file at that commit once (bounded),
  and the test evidence is bound to that commit and to that tree's digest;
* the base suite passed there, as a full unfiltered run, whatever checks the
  order lists;
* the order is a feature that adds named symbols in named files (a fix relies
  on existing symbols, so a symbol that exists says nothing about it), with no
  subtasks and no other order claiming the same symbol;
* identity: the order is, to the letter, an order already delivered and
  verified for this canonical project (``behaviour_identity``: its title,
  acceptance, files, added symbols and checks, normalized), tested by the same
  test file text it was verified with (``delivered_key``). Test names and
  green receipts alone never establish behaviour, so an order with new or
  reworded acceptance is never proven, however its tests look;
* it pins at least one ``test_passes`` check by its full receipt id
  (``file::name``) in one of the order's own files, that exact id passed at
  the pinned commit, and no receipt for the same test was skipped, failed or
  errored. A bare name or a test in another file proves nothing;
* every other check passes: each export is declared by the order's own files
  with comments removed, and each ``file_contains`` text is in the file with
  comments removed.

The set of delivered identities is gathered by the sweep from verified,
merged orders (none is wired yet, so nothing is proven in production). The
lifecycle closes only a proposal whose every order is proven, once per
project and commit (``DUPLICATE_MARKER``).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from minions.crews.plan_grounding import _REEXPORT, SECTIONS, _exported_by, _strip_comments
from minions.crews.test_evidence import tree_digest_for
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

DUPLICATE_MARKER = "already-on-main/v1"
# A tree larger than this is not materialized: unknown, never a withdrawal.
MAX_TREE_FILES = 2000

ALREADY_ON_MAIN = (
    "it adds what is already on the default branch: every check it pins already passes there"
)

_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
# Trailing comments too: stripping more can only turn a match into unknown.
_TRAILING_COMMENT = re.compile(r"(?://|#).*$", re.MULTILINE)
_SPACE = re.compile(r"\s+")


class PinnedEvidence(Protocol):
    """Test-run receipts bound to one tree (``HeadTestEvidence`` fits)."""

    @property
    def tested_sha(self) -> str | None: ...
    @property
    def tree_digest(self) -> str | None: ...
    @property
    def passed_ids(self) -> frozenset[str]: ...
    @property
    def failed(self) -> frozenset[str]: ...
    @property
    def errored(self) -> frozenset[str]: ...
    @property
    def skipped(self) -> frozenset[str]: ...
    @property
    def failed_ids(self) -> frozenset[str]: ...
    @property
    def errored_ids(self) -> frozenset[str]: ...
    @property
    def skipped_ids(self) -> frozenset[str]: ...

    def base_tests_passed(self) -> bool | None: ...


@dataclass(frozen=True)
class PinnedTree:
    """What the sweep selected and read for one project, at one commit.

    ``files`` is every path at ``sha`` with its text, read once; ``tenant_id``,
    ``project`` (the decision's own name it was resolved from), ``project_id``,
    ``repo``, ``baseline_id`` and ``generation`` are the canonical identity and
    the durable baseline the sweep itself selected (never the plan's word for
    them); ``delivered`` holds the ``delivered_key`` of orders already
    delivered and verified for that project; ``head_after`` is the default
    branch's head re-read after the evidence was gathered.
    """

    tenant_id: str
    project: str
    project_id: str
    repo: str
    sha: str
    baseline_id: str
    generation: int
    files: Mapping[str, str]
    head_after: str | None
    delivered: frozenset[str] = frozenset()

    def key(self) -> str:
        """The once-per-project-and-commit claim key."""
        return f"{self.tenant_id}:{self.project_id}:{self.sha}"


@dataclass(frozen=True)
class Proof:
    """One order proven to be on main, with what proved it."""

    section: str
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


def _norm(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def behaviour_identity(item: PlanItem) -> str:
    """The normalized identity of what an order asks for: title, acceptance,
    files, added symbols and checks. Two orders share it only when they ask
    for the same thing, word for word up to case and spacing."""
    h = hashlib.sha256()
    h.update(f"title:{_norm(item.title)}\n".encode())
    h.update(f"accept:{_norm(item.acceptance_criteria)}\n".encode())
    for path in sorted(set(item.files)):
        h.update(f"file:{path}\n".encode())
    for name in sorted(set(item.adds_symbols)):
        h.update(f"adds:{name}\n".encode())
    for line in sorted({f"{c.kind}:{c.arg}:{_norm(c.text)}" for c in item.checks}):
        h.update(f"check:{line}\n".encode())
    return h.hexdigest()


def delivered_key(item: PlanItem, files: Mapping[str, str]) -> str | None:
    """What a delivered, verified order is remembered by: its
    ``behaviour_identity`` and the exact text of the test files its
    ``test_passes`` checks name, in ``files``. A rewritten or emptied test is
    another key. None when a named test file is not in ``files``."""
    h = hashlib.sha256()
    for path in sorted({c.arg.partition("::")[0] for c in item.checks if c.kind == "test_passes"}):
        text = files.get(path)
        if not path or text is None:
            return None
        h.update(f"{path}\0{text}\0".encode())
    return f"{behaviour_identity(item)}:{h.hexdigest()}"


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _bound(plan: StructuredSprintPlan, tree: PinnedTree, evidence: PinnedEvidence) -> bool:
    k: dict[str, Any] = plan.knowledge or {}
    if k.get("enabled") is not True or k.get("pinned_verified") is not True:
        return False
    if not (tree.tenant_id and tree.project and tree.project_id and tree.repo and tree.baseline_id):
        return False
    if str(k.get("repo") or "") != tree.repo:
        return False  # another repository, or a stamp from before #807
    if str(k.get("tenant_id") or "") != tree.tenant_id:
        return False
    if str(k.get("project_id") or "") != tree.project_id:
        return False  # a foreign or missing project
    if k.get("baseline_id") != tree.baseline_id:
        return False  # not the baseline the sweep selected
    if not _positive_int(tree.generation) or not _positive_int(k.get("generation")):
        return False
    if k.get("generation") != tree.generation:
        return False
    if not _FULL_SHA.match(tree.sha) or k.get("repo_sha") != tree.sha:
        return False
    if tree.head_after != tree.sha:
        return False  # the head moved after the read
    if evidence.tested_sha != tree.sha or not _DIGEST.match(evidence.tree_digest or ""):
        return False
    if not tree.files or len(tree.files) > MAX_TREE_FILES:
        return False
    if tree_digest_for(tree.files.items(), tested_sha=tree.sha) != evidence.tree_digest:
        return False
    return evidence.base_tests_passed() is True  # always, whatever the order lists


def _claimed(items: Iterable[PlanItem]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        for name in dict.fromkeys(item.adds_symbols):
            counts[name] = counts.get(name, 0) + 1
    return counts


def _test_proven(arg: str, item: PlanItem, tree: PinnedTree, evidence: PinnedEvidence) -> bool:
    path, sep, name = arg.partition("::")
    if not sep or not path or not name or path not in item.files:
        return False  # a bare name, or a test outside the order's own files
    if arg not in evidence.passed_ids:
        return False
    for bad in (evidence.failed_ids, evidence.errored_ids, evidence.skipped_ids):
        if any(i == arg or i.rpartition("::")[2] == name for i in bad):
            return False
    if name in evidence.failed or name in evidence.errored or name in evidence.skipped:
        return False
    return path in tree.files


def _proof(
    item: PlanItem, tree: PinnedTree, evidence: PinnedEvidence, claimed: dict[str, int]
) -> tuple[str, ...] | None:
    if item.subtasks or not item.files or not item.adds_symbols:
        return None
    if delivered_key(item, tree.files) not in tree.delivered:
        return None  # no delivered, verified order asked for exactly this, tested so
    if any(claimed.get(name, 0) > 1 for name in item.adds_symbols):
        return None  # two orders claim one name: neither is proven
    if not any(c.kind == "test_passes" and c.arg for c in item.checks):
        return None  # no scoped behaviour pinned: declarations prove nothing
    exported: set[str] = set()
    for path in item.files:
        text = tree.files.get(path)
        if text is None or _REEXPORT.search(text):
            return None
        names = _exported_by(path, _strip_comments(path, text))
        if names is not None:  # a test or doc file exports nothing; it must exist
            exported |= names
    if any(name not in exported for name in item.adds_symbols):
        return None
    proof: list[str] = ["base suite passed"]
    for check in item.checks:
        if check.kind == "test_passes":
            if not _test_proven(check.arg, item, tree, evidence):
                return None
            proof.append(f"test {check.arg} passed")
        elif check.kind == "base_tests_pass":
            continue  # required for every order, above
        elif check.kind == "exports":
            if check.arg not in exported:
                return None
            proof.append(f"exports {check.arg}")
        elif check.kind == "file_contains":
            text = tree.files.get(check.arg)
            if text is None or not check.text or check.text not in _plain(check.arg, text):
                return None
            proof.append(f"{check.arg} contains {check.text!r}")
        else:
            return None
    return tuple(dict.fromkeys(proof))


def order_count(plan: StructuredSprintPlan) -> int:
    return sum(len(getattr(plan, section)) for section in SECTIONS)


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
            out.append(Proof("features", i, item.title, tree.sha, checks))
    return out


__all__ = [
    "ALREADY_ON_MAIN",
    "DUPLICATE_MARKER",
    "MAX_TREE_FILES",
    "PinnedEvidence",
    "PinnedTree",
    "Proof",
    "behaviour_identity",
    "delivered_key",
    "order_count",
    "proven_duplicates",
]
