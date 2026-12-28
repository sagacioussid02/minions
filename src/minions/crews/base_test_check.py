"""New tests must fail on base: a pure evaluator with an injected runner.

pr-claims-verification D3: a new test that also passes without the change
proves nothing — it is decoration. This module decides, from the change
set and one injected base run, whether the PR's new tests actually test
the change. It mirrors ``crews/work_order_checks.py``: a pure function
of its inputs, no GitHub, no IO. The caller (task 4, in the engineer
run) injects a runner that executes the new tests against the base tree
with only the test-file changes applied; this module extracts the
candidates and renders the verdict.

Verdict — ``BaseTestResult`` with status ``pass | fail | unknown |
exempt``:

- ``exempt`` — the change set is docs-only (every changed file is a doc
  file, per the claim gate's existing ``_is_doc_file``), or the task's
  work order carries checks and none of them is ``test_passes`` /
  ``base_tests_pass`` (the order itself declares no behaviour change).
  Exemption is read off structure — file kinds and the order's check
  kinds — never off prose.
- ``unknown`` — no candidates (no test changes: recorded as
  *unverified*, not a pass), the runner returned ``None`` (the run
  could not be made), every candidate errored (collection/import errors
  are not assertion failures), or more than ``MAX_CHANGED_TEST_FILES``
  changed test files (the cap, named in the detail). Unknown records
  *why*: when every candidate errored and an error text implicates a
  symbol the change adds (the caller passes the order's
  ``adds_symbols``), the detail records it distinctly — ``errored on
  missing <symbol>`` — still unknown, never a pass, but the record
  shows the test at least reaches the new code.
- ``pass`` — at least one candidate failed by assertion on base.
- ``fail`` — at least one candidate executed on base and none failed by
  assertion: every runnable new test passes without the change. The
  result names the tests that passed on base.

Unknown never counts as a pass anywhere the result is consumed, and
only ``fail`` holds (the hold itself is task 4's wiring).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

from minions.crews.api_surface import TS_EXTS, is_test_path
from minions.crews.pr_reviewer import _is_doc_file
from minions.models.sprint_plan import WorkCheck

BaseTestStatus = Literal["pass", "fail", "unknown", "exempt"]

# Bound on changed test files the base run may cover. Beyond the cap the
# check is unknown, with the cap named in the detail (D4's bound, applied
# here so the verdict never silently covers a partial run).
MAX_CHANGED_TEST_FILES = 10

_BEHAVIOUR_CHECK_KINDS = frozenset({"test_passes", "base_tests_pass"})


@dataclass(frozen=True)
class TestFileChange:
    """One changed file: its path, head content, and base content.

    ``base`` is None when the file is new (no base version). ``head`` is
    the post-change text. Non-test files may be included so the
    docs-only exemption can see the whole change set; they contribute no
    candidates.
    """

    __test__ = False  # not a pytest test class, despite the name

    path: str
    head: str
    base: str | None = None


@dataclass(frozen=True)
class BaseRun:
    """One base run's per-candidate outcome, as sorted by the runner.

    ``failed_assertion``: candidate names that ran on base and failed an
    assertion. ``passed``: candidate names that ran on base and passed.
    ``errored``: candidate name -> the error text for candidates that
    could not execute (collection/import errors and the like); a plain
    iterable of names is also accepted and normalised to empty texts.
    Names that are not candidates are ignored by the evaluator.
    """

    failed_assertion: Iterable[str] = ()
    errored: Mapping[str, str] | Iterable[str] = field(default_factory=dict)
    passed: Iterable[str] = ()
    # Execution receipts (test-evidence fix, Dot #747 review): tests the
    # reporter recorded as SKIPPED (they did not execute — never a pass),
    # and the full execution id per bare name (``module::name`` /
    # ``file::title``) so a verdict can be traced to one collected record.
    skipped: Iterable[str] = ()
    execution_ids: Mapping[str, str] = field(default_factory=dict)

    def error_texts(self) -> dict[str, str]:
        if isinstance(self.errored, Mapping):
            return dict(self.errored)
        return dict.fromkeys(self.errored, "")


class BaseRunner(Protocol):
    """The injected runner: run the candidates on base, or return None.

    Called with the changed test files' paths. ``None`` means the run
    could not be made (no test step, unparseable output, checkout
    failure) — the verdict is then unknown.
    """

    def __call__(self, files: list[str]) -> BaseRun | None: ...


@dataclass(frozen=True)
class BaseTestResult:
    """The verdict: its four-state status, why, and the evidence names."""

    status: BaseTestStatus
    detail: str
    candidates: tuple[str, ...] = ()
    passed_on_base: tuple[str, ...] = ()
    failed_on_base: tuple[str, ...] = ()
    errored_on_base: tuple[str, ...] = ()

    def render(self) -> str:
        """One-line form for run records: ``base tests pass: fail — …``."""
        return f"base tests pass: {self.status} — {self.detail}"


def rendered_lines(result: BaseTestResult) -> list[str]:
    """The result as rendered lines for the run record (task 4 records these)."""
    return [result.render()]


# ---------------------------------------------------------------------------
# Candidate extraction
# ---------------------------------------------------------------------------

_PY_TEST_RE = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(", re.MULTILINE)
_TS_TEST_RE = re.compile(r"""\b(?:it|test|describe)(?:\.\w+)?\s*\(\s*(['"`])(.*?)\1""")
_GO_TEST_RE = re.compile(r"^\s*func\s+(Test\w*)\s*\(", re.MULTILINE)


def extract_test_case_names(path: str, content: str) -> list[str]:
    """Test-case names defined in one file's text, in appearance order.

    Python ``def test_*`` / ``async def test_*``; TS/JS ``it('…')`` /
    ``test('…')`` / ``describe('…')`` by name; Go ``func Test*``. The
    stack is chosen by the file's extension; an unrecognised extension
    is tried against every stack.
    """
    if path.endswith(".py"):
        patterns = (_PY_TEST_RE,)
    elif path.endswith(".go"):
        patterns = (_GO_TEST_RE,)
    elif path.endswith(TS_EXTS):
        patterns = (_TS_TEST_RE,)
    else:
        patterns = (_PY_TEST_RE, _TS_TEST_RE, _GO_TEST_RE)
    names: list[str] = []
    for pattern in patterns:
        for match in pattern.finditer(content):
            # The TS pattern's name is group 2 (group 1 is the quote).
            name = match.group(2) if pattern is _TS_TEST_RE else match.group(1)
            if name and name not in names:
                names.append(name)
    return names


def candidate_tests(change: TestFileChange) -> list[str]:
    """New test-case names in one changed test file: in head, not in base.

    An existing test whose body changed is *not* a candidate — changed
    existing tests are the assertion guard's territory (D1). A new file
    (base None) contributes every name it defines.
    """
    head_names = extract_test_case_names(change.path, change.head)
    if change.base is None:
        return head_names
    base_names = set(extract_test_case_names(change.path, change.base))
    return [name for name in head_names if name not in base_names]


def extract_candidates(files: Iterable[TestFileChange]) -> list[str]:
    """All candidates across the changed test files, in order, deduped."""
    out: list[str] = []
    for change in files:
        if not is_test_path(change.path):
            continue
        for name in candidate_tests(change):
            if name not in out:
                out.append(name)
    return out


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _check_kinds(checks: Iterable[WorkCheck] | None) -> list[str] | None:
    """The work order's check kinds, or None when no checks were carried."""
    if checks is None:
        return None
    kinds: list[str] = []
    for check in checks:
        kind = getattr(check, "kind", check)
        if isinstance(kind, str):
            kinds.append(kind)
    return kinds


def _missing_symbols(errored: dict[str, str], adds_symbols: Iterable[str]) -> list[str]:
    """Symbols from ``adds_symbols`` named by an errored test's error text.

    The record is descriptive — the verdict stays unknown either way —
    so a plain name match in the error text is enough to record that
    the test errored on the symbol the change adds.
    """
    texts = [text for text in errored.values() if text]
    found: list[str] = []
    for symbol in adds_symbols:
        if symbol and any(symbol in text for text in texts) and symbol not in found:
            found.append(symbol)
    return found


def evaluate_base_tests(
    files: Iterable[TestFileChange],
    *,
    checks: Iterable[WorkCheck] | None = None,
    run_on_base: BaseRunner | Callable[[list[str]], BaseRun | None] | None = None,
    adds_symbols: Iterable[str] = (),
) -> BaseTestResult:
    """Evaluate the base-test check over one change set.

    ``files`` is the whole change set (test and non-test files alike).
    ``checks`` is the task's work order checks, when the order carries
    any. ``run_on_base`` is the injected runner; without one, a change
    set that reaches the run is unknown (the run could not be made).
    ``adds_symbols`` is the order's added symbols, used only to record
    *why* an all-errored run errored.
    """
    change_set = list(files)

    if change_set and all(_is_doc_file(change.path) for change in change_set):
        return BaseTestResult(
            "exempt",
            "the change set is docs-only, so there is no behaviour for a new test to test",
        )

    kinds = _check_kinds(checks)
    if kinds and not _BEHAVIOUR_CHECK_KINDS.intersection(kinds):
        return BaseTestResult(
            "exempt",
            "the work order carries checks but none is test_passes / base_tests_pass, "
            "so the order declares no behaviour change",
        )

    test_files = [change for change in change_set if is_test_path(change.path)]
    if len(test_files) > MAX_CHANGED_TEST_FILES:
        return BaseTestResult(
            "unknown",
            f"{len(test_files)} changed test files exceed the cap of "
            f"{MAX_CHANGED_TEST_FILES} changed test files, so no base run was made",
        )

    candidates = extract_candidates(test_files)
    if not candidates:
        return BaseTestResult(
            "unknown",
            "no new test cases in the change set, so this check verified nothing (unverified)",
        )
    candidate_set = set(candidates)

    run = run_on_base([change.path for change in test_files]) if run_on_base is not None else None
    if run is None:
        return BaseTestResult(
            "unknown",
            "the base run could not be made, so the new tests are unverified",
            candidates=tuple(candidates),
        )

    def in_candidate_order(names: Iterable[str]) -> tuple[str, ...]:
        seen = {name for name in names if name in candidate_set}
        return tuple(name for name in candidates if name in seen)

    failed = in_candidate_order(run.failed_assertion)
    passed = in_candidate_order(run.passed)
    error_texts = {n: t for n, t in run.error_texts().items() if n in candidate_set}
    errored = in_candidate_order(error_texts)

    if failed:
        return BaseTestResult(
            "pass",
            "new test(s) failed by assertion on base: " + ", ".join(f"`{n}`" for n in failed),
            candidates=tuple(candidates),
            passed_on_base=passed,
            failed_on_base=failed,
            errored_on_base=errored,
        )
    if passed:
        return BaseTestResult(
            "fail",
            "new test(s) passed on base, so they do not test the change: "
            + ", ".join(f"`{n}`" for n in passed),
            candidates=tuple(candidates),
            passed_on_base=passed,
            errored_on_base=errored,
        )
    if errored:
        missing = _missing_symbols(error_texts, adds_symbols)
        if missing:
            detail = (
                "no new test executed on base (errors are not assertion failures): "
                + "; ".join(f"errored on missing {symbol}" for symbol in missing)
                + " — the test reaches the new code, but this check cannot verify it"
            )
        else:
            detail = (
                "no new test executed on base (errors are not assertion failures): "
                + ", ".join(f"`{n}`" for n in errored)
            )
        return BaseTestResult(
            "unknown",
            detail,
            candidates=tuple(candidates),
            errored_on_base=errored,
        )
    return BaseTestResult(
        "unknown",
        "no new test could execute on base, so the new tests are unverified",
        candidates=tuple(candidates),
    )


__all__ = [
    "MAX_CHANGED_TEST_FILES",
    "BaseRun",
    "BaseRunner",
    "BaseTestResult",
    "BaseTestStatus",
    "TestFileChange",
    "candidate_tests",
    "evaluate_base_tests",
    "extract_candidates",
    "rendered_lines",
    "extract_test_case_names",
]
