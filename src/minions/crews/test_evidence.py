"""Test evidence for the engineer run's FINAL preflighted head.

The claim gate evaluates a work order's DONE WHEN checks before
preflight — before the PR exists and before anything has run the
tests — so ``test_passes`` / ``base_tests_pass`` checks could only ever
read unknown there, and an unknown never counts at sprint close: every
test-carrying order was uncountable (go-tally Sprint 5 closed 0/2 with
both PRs merged in-window, Dec 28). This module is the evidence the
post-preflight re-evaluation injects into
``evaluate_work_order_checks``: it is captured from the run's final
preflight, after any correction attempts settle, and binds to that
gate's ``tested_sha`` and the exact final file set.

What counts as evidence — actual execution only:

- ``suite_passed`` is the final preflight test step's own outcome:
  the project's full suite really executed, locally, on the final
  tree. True / False when the step ran and passed / failed; None when
  no test step ran (no test command, or the step was dropped as
  inapplicable) — unrecorded, never invented.
- ``passed`` / ``failed`` / ``errored`` are per-test outcomes from a
  scoped run of the changed test files on the final tree, parsed from
  the machine-readable reporters (pytest JUnit XML, vitest JSON,
  ``go test -json``) by the same parsers the base-test runner uses —
  a named test's verdict comes from its own execution record.
- ``defined`` is the set of test-case names *defined* in the final
  tree's test files, extracted with the stack-aware definition
  patterns in ``base_test_check.extract_test_case_names``
  (``def test_*`` / ``func Test*`` / ``it('…')``). A name that is only
  mentioned — in a comment, a docstring, prose — is not a definition
  and never lands in this set.

``test_passed(name)`` is True only from a direct scoped-run pass, or
from the combination of a green full-suite execution at this head and
the name being a real definition in the tree. It is False only when
the scoped run recorded the test failing. Anything else — the test
errored in the scoped run, was never observed, is not defined — is
None: no record for this head, so the check stays unknown.

This is deliberately NOT the post-merge sweep's old
``MainTestEvidence`` shape: that class inferred a named test's pass
from a remote check-run aggregate plus the name appearing as a
substring anywhere in a test file's text — a skipped lint run and a
comment mentioning the test returned pass (Dot's replay, Dec 28).
Here every True traces to tests that actually executed at this head.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class HeadTestEvidence:
    """The ``TestEvidence`` protocol, bound to one preflighted head.

    ``tested_sha`` is the preflight gate's recorded head (the base
    checkout the final file set was verified on top of); the evidence
    is only ever built from the same run's final files, so it cannot
    describe a different tree. ``suite_passed`` is the final preflight
    test step's outcome (None when no test step ran).
    """

    tested_sha: str | None = None
    suite_passed: bool | None = None
    passed: frozenset[str] = field(default_factory=frozenset)
    failed: frozenset[str] = field(default_factory=frozenset)
    errored: frozenset[str] = field(default_factory=frozenset)
    defined: frozenset[str] = field(default_factory=frozenset)

    def test_passed(self, name: str) -> bool | None:
        if name in self.failed:
            return False
        if name in self.passed:
            return True
        if name in self.errored:
            # The test's file could not execute in the scoped run, so
            # there is no verdict for the test itself — unknown, never
            # a pass and never a fabricated fail.
            return None
        if self.suite_passed and name in self.defined:
            # The full suite executed green at this head and the name
            # is a real test-case definition in the final tree: the
            # test ran as part of that suite and did not fail it.
            return True
        return None

    def base_tests_passed(self) -> bool | None:
        return self.suite_passed


__all__ = ["HeadTestEvidence"]
