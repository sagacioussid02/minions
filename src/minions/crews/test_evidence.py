"""Test evidence for the engineer run's FINAL preflighted head.

Dot's pre-merge review of PR #747 (Dec 28) found the first version of
this module could still fabricate a pass: a green full-suite flag plus
a test *definition* in the tree returned True for a test that was in
fact SKIPPED, and for a test a filtered ``pytest -k Other`` run never
executed. This version removes every inference:

- ``test_passed(name)`` is True ONLY from an explicit per-test
  execution receipt (a machine-readable reporter record — pytest
  JUnit XML, vitest JSON, ``go test -json`` — naming that test, on
  this exact tree) that says it passed. It is False only from a
  receipt that says it failed. Skipped / errored / never-observed /
  merely defined are all None (unknown).
- Receipts are bound to the exact tree: ``tested_sha`` (the base the
  preflight gate checked out) AND ``tree_digest`` (a hash of the
  final file set the receipts were captured from) must both be
  present. A filtered run (``-k`` / ``--deselect`` / a scoped ``-run``)
  or a run with no ``tested_sha`` proves nothing at all.
- ``base_tests_passed()`` is True only when the FULL, unfiltered
  preflight test step executed green on this tree and its own
  machine-readable receipts cover the suite the step reported
  (``base_coverage_complete`` — set by the capture site from the
  preflight step's receipts and suite counts, never assumed). A
  scoped reporter run never proves the base suite. False only when
  that full step ran and failed; otherwise None.

The receipts come from instrumenting the ACTUAL final-preflight test
step (``preflight/runner.py`` attaches a machine-readable reporter to
that step and records the parsed per-test receipts on its result).
Only when a named ``test_passes`` check needs a test the preflight
receipts do not decide, and the exact tree is verified (tested_sha +
digest), may the capture fall back to ONE bounded scoped reporter run
for that named check.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any


def tree_digest_for(files: Iterable[tuple[str, str]], *, tested_sha: str | None) -> str:
    """Digest of the exact final tree an evidence object describes.

    Hashes the base the tree sits on (``tested_sha``) plus every final
    file's path and content, in sorted order. Two different final file
    sets — a repair, a correction attempt, a moved head — digest
    differently, so receipts captured for one tree cannot be replayed
    against another.
    """
    h = hashlib.sha256()
    h.update(f"base:{tested_sha or ''}\n".encode())
    for path, content in sorted(files):
        h.update(path.encode())
        h.update(b"\0")
        h.update(content.encode())
        h.update(b"\0")
    return h.hexdigest()


@dataclass(frozen=True)
class HeadTestEvidence:
    """The ``TestEvidence`` protocol, bound to one preflighted tree.

    ``passed`` / ``failed`` / ``errored`` / ``skipped`` are bare test
    names from execution receipts; ``passed_ids`` / ``failed_ids`` /
    ``skipped_ids`` / ``errored_ids`` are the receipts' full ids
    (``module::name``, ``file::title``, Go test name) — a check may
    name either form. ``defined`` is retained for the record only: a
    definition is NOT execution and never decides a verdict.
    ``suite_passed`` is the final preflight test step's own outcome;
    ``base_coverage_complete`` says that step was the full unfiltered
    suite and its receipts cover what it reported.
    """

    tested_sha: str | None = None
    suite_passed: bool | None = None
    passed: frozenset[str] = field(default_factory=frozenset)
    failed: frozenset[str] = field(default_factory=frozenset)
    errored: frozenset[str] = field(default_factory=frozenset)
    skipped: frozenset[str] = field(default_factory=frozenset)
    defined: frozenset[str] = field(default_factory=frozenset)
    passed_ids: frozenset[str] = field(default_factory=frozenset)
    failed_ids: frozenset[str] = field(default_factory=frozenset)
    errored_ids: frozenset[str] = field(default_factory=frozenset)
    skipped_ids: frozenset[str] = field(default_factory=frozenset)
    tree_digest: str | None = None
    base_coverage_complete: bool = False

    @property
    def _bound(self) -> bool:
        """Receipts count only when bound to an exact, verified tree."""
        return bool(self.tested_sha) and bool(self.tree_digest)

    def test_passed(self, name: str) -> bool | None:
        if not self._bound:
            return None
        if name in self.failed or name in self.failed_ids:
            return False
        if name in self.passed or name in self.passed_ids:
            return True
        # Skipped, errored, defined-but-unrecorded, suite-green-only:
        # none of these is an execution pass.
        return None

    def base_tests_passed(self) -> bool | None:
        if not self._bound or self.suite_passed is None:
            return None
        if self.suite_passed is False:
            # The full preflight step ran on this tree and failed —
            # a real execution record of failure.
            return False
        if not self.base_coverage_complete:
            # Green, but not proven to be the full suite's receipts
            # (filtered, scoped, or incomplete coverage): unknown.
            return None
        return True


def order_revision(checks: Sequence[Any], tree_digest: str | None) -> str:
    """The order revision an evaluation was judged under: the checks
    themselves plus the tree digest the evidence describes, hashed. A
    changed check set, or receipts for another tree, is a different
    revision, and lines recorded under the old one never describe it.

    The one definition, shared by the producer (the engineer run) and
    the consumer (the sprint floor), so both bind the same way."""
    from minions.models.sprint_plan import WorkCheck

    h = hashlib.sha256()
    for c in checks:
        if isinstance(c, dict):
            # The floor reads raw payload dicts; normalize them exactly as
            # the producer's WorkCheck does (aliases, "" defaults), so a
            # dict and its WorkCheck hash the same.
            try:
                c = WorkCheck.model_validate(c)
            except Exception:  # noqa: BLE001 — an unreadable check hashes as written
                c = SimpleNamespace(kind=c.get("kind"), arg=c.get("arg"), text=c.get("text"))
        kind = getattr(c, "kind", None) or ""
        arg = getattr(c, "arg", None) or ""
        text = getattr(c, "text", None) or ""
        h.update(f"{kind}:{arg}:{text}\n".encode())
    h.update(f"tree:{tree_digest or ''}".encode())
    return h.hexdigest()[:12]


_ANNOTATION = re.compile(r"\[evidence tested_sha=(\S+) tree=(\S+) rev=(\S+)\]")


@dataclass(frozen=True)
class EvidenceBinding:
    """The binding a recorded test-check line was judged under."""

    tested_sha: str | None
    tree_digest: str | None
    revision: str


def parse_evidence_annotation(line: str) -> EvidenceBinding | None:
    """The ``[evidence tested_sha=… tree=… rev=…]`` stamp on a recorded
    test-check line, or None when the line carries none."""
    m = _ANNOTATION.search(line)
    if m is None:
        return None
    sha, tree, rev = m.groups()
    return EvidenceBinding(
        tested_sha=None if sha == "none" else sha,
        tree_digest=None if tree == "none" else tree,
        revision=rev,
    )


__all__ = [
    "EvidenceBinding",
    "HeadTestEvidence",
    "order_revision",
    "parse_evidence_annotation",
    "tree_digest_for",
]
