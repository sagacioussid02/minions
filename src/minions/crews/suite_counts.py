"""Suite counts from a test step's summary line (pr-claims-verification D5).

The merge recheck needs to know whether a PR's change made the suite
skip more tests than the base did — but nothing at merge time carries
counts (GitHub check runs carry a conclusion per check, nothing else).
So the counts are parsed where the fleet actually runs tests:
preflight. This module is the pure parser: a test step's output in,
``SuiteCounts`` or ``None`` out. No IO, no GitHub.

Recognised summaries:

- pytest: ``===== 41 passed, 2 failed, 3 skipped in 1.23s =====``
  (the final summary line; the last one in the output wins).
- vitest: `` Tests  1 failed | 41 passed | 3 skipped (45)``
  (the ``Tests`` line — never the ``Test Files`` line).
- jest: ``Tests: 1 failed, 41 passed, 3 skipped, 45 total``.

Anything else parses to ``None`` — notably ``go test`` output, which
prints no suite summary (``ok pkg 0.1s`` / per-test ``--- PASS``
lines). ``None`` means *unrecorded*, never zero: a caller that cannot
parse a summary must not invent counts.

``total`` is the collected total where the summary carries one
(jest's explicit ``total``, vitest's parenthesised count, pytest's
``collected N items`` line when it is in the output, else the sum of
pytest's outcome categories). It rides along for the record; the
passed / failed / skipped triple is the spec'd shape consumers use.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict


class SuiteCounts(BaseModel):
    """One suite run's counts: passed / failed / skipped (+ total seen)."""

    model_config = ConfigDict(frozen=True)

    passed: int
    failed: int
    skipped: int
    # The collected total, when the parser could see one (see module
    # docstring). None when no total was visible in the output.
    total: int | None = None


_COUNT_TOKEN_RE = re.compile(
    r"(\d+)\s+(passed|failed|skipped|errors?|xfailed|xpassed|deselected|total)\b"
)
_PYTEST_DURATION_RE = re.compile(r"\bin\s+\d+(?:\.\d+)?s\b")
_PYTEST_COLLECTED_RE = re.compile(r"\bcollected\s+(\d+)\s+items?\b")
_VITEST_TOTAL_RE = re.compile(r"\((\d+)\)\s*$")


def _tokens(line: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for count, kind in _COUNT_TOKEN_RE.findall(line):
        out["error" if kind.startswith("error") else kind] = int(count)
    return out


def _parse_jest_line(line: str) -> SuiteCounts | None:
    tokens = _tokens(line)
    if "passed" not in tokens and "failed" not in tokens:
        return None
    return SuiteCounts(
        passed=tokens.get("passed", 0),
        failed=tokens.get("failed", 0),
        skipped=tokens.get("skipped", 0),
        total=tokens.get("total"),
    )


def _parse_vitest_line(line: str) -> SuiteCounts | None:
    tokens = _tokens(line)
    if "passed" not in tokens and "failed" not in tokens:
        return None
    total_match = _VITEST_TOTAL_RE.search(line)
    total = int(total_match.group(1)) if total_match else None
    if total is None:
        total = tokens.get("passed", 0) + tokens.get("failed", 0) + tokens.get("skipped", 0)
    return SuiteCounts(
        passed=tokens.get("passed", 0),
        failed=tokens.get("failed", 0),
        skipped=tokens.get("skipped", 0),
        total=total,
    )


def _parse_pytest_line(line: str, output: str) -> SuiteCounts | None:
    stripped = line.strip()
    # The summary line is the ``=== … ===`` banner or carries the run's
    # duration ("41 passed in 0.5s"); prose mentioning counts is neither.
    if not (stripped.startswith("=") or _PYTEST_DURATION_RE.search(line)):
        return None
    tokens = _tokens(line)
    if "passed" not in tokens and "failed" not in tokens:
        return None
    collected = _PYTEST_COLLECTED_RE.findall(output)
    if collected:
        total: int | None = int(collected[-1])
    else:
        total = sum(
            tokens.get(kind, 0)
            for kind in ("passed", "failed", "skipped", "error", "xfailed", "xpassed")
        )
    return SuiteCounts(
        passed=tokens.get("passed", 0),
        failed=tokens.get("failed", 0),
        skipped=tokens.get("skipped", 0),
        total=total,
    )


def parse_suite_counts(output: str | None) -> SuiteCounts | None:
    """Parse one test step's output into ``SuiteCounts``, or ``None``.

    Lines are scanned from the end: the last summary in the output is
    the run's verdict (a rerun's earlier summary must not win). Output
    with no recognisable summary — garbled text, ``go test`` output,
    an empty tail — returns ``None``.
    """
    if not output:
        return None
    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if stripped.startswith("Tests:"):
            counts = _parse_jest_line(stripped)
            if counts is not None:
                return counts
        elif stripped.startswith("Tests "):
            counts = _parse_vitest_line(stripped)
            if counts is not None:
                return counts
        elif "passed" in stripped or "failed" in stripped:
            counts = _parse_pytest_line(line, output)
            if counts is not None:
                return counts
    return None


def skipped_count_failure(
    base: SuiteCounts | None,
    head: SuiteCounts | None,
    *,
    tested_sha: str | None,
    merging_sha: str | None,
    justified: bool,
) -> str | None:
    """The merge recheck's counts step (D6): a failure line, or ``None``.

    Fails only when every input is present and trusted:

    - both counts are recorded — missing counts are a no-op, never a
      block on a guess (unknown is not a verified pass either; it is
      simply not this step's call);
    - the counts were measured on the SHA being merged
      (``tested_sha == merging_sha``) — counts from another head are
      treated as missing, because the PR-time hold from tasks 4/5 is
      the check for that head and this step is the SHA-matched
      backstop;
    - ``head.skipped > base.skipped``; and
    - the increase is not justified by the task/review evidence (the
      caller decides that with ``may_change_tests``).

    The failure line names both counts, in D6's words. ``total`` is
    recorded on the counts for future use; D6 defines no total rule,
    so none is enforced here.
    """
    if base is None or head is None:
        return None
    if not tested_sha or not merging_sha or tested_sha != merging_sha:
        return None
    if justified or head.skipped <= base.skipped:
        return None
    return (
        f"suite skipped count rose from {base.skipped} (base) to {head.skipped} (head); "
        "the work order did not ask for tests to be skipped"
    )


__all__ = ["SuiteCounts", "parse_suite_counts", "skipped_count_failure"]
