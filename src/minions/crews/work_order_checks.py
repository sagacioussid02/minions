"""A work order's DONE WHEN checks, evaluated against a tree snapshot.

work-orders-plan-gate D5: the same evaluator runs at PR time (against the
PR head) and after merge (against ``main``). It is a pure function of its
inputs — the caller injects a path → content provider for the snapshot,
the snapshot's file list, and (optionally) test evidence for the head —
so this module does no GitHub and no IO.

Every check returns pass / fail / unknown. Unknown means the snapshot or
the evidence cannot decide the check (no readable source files, a file
the provider cannot read, no test-run record for the head). Unknown is
never a pass: callers record it as unknown and only a fail blocks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, Protocol

from minions.crews.api_surface import (
    GO_EXTS,
    PY_EXTS,
    TS_EXTS,
    go_exports,
    is_source_path,
    py_exports,
    ts_exports,
)
from minions.models.sprint_plan import WorkCheck, render_work_check
from minions.preflight.test_results import TestRecord

CheckStatus = Literal["pass", "fail", "unknown"]

# Bound on source files read while building the snapshot's public surface.
# Beyond the cap the surface is partial; an ``exports`` check that fails
# only because of the cap is a known limitation, named in the detail.
MAX_SURFACE_FILES = 200


class TestEvidence(Protocol):
    """Test-run evidence for the snapshot's head.

    Each method returns True (a record shows it passed), False (a record
    shows it ran and did not pass) or None (no record for this head).
    """

    def test_passed(self, name: str) -> bool | None: ...

    def base_tests_passed(self) -> bool | None: ...


@dataclass(frozen=True)
class CheckResult:
    """One evaluated check: the check, its three-state outcome, and why."""

    check: WorkCheck
    status: CheckStatus
    detail: str

    def render(self) -> str:
        """One-line form for run records: ``exports FormatMoney: pass``."""
        return f"{render_work_check(self.check)}: {self.status} — {self.detail}"


def _snapshot_surface(
    read_file: Callable[[str], str | None], files: Iterable[str]
) -> tuple[set[str], int, bool]:
    """The snapshot's public surface: (names, readable source files, capped).

    Extraction reuses the ``api_surface`` extractors, test paths excluded
    the way ``is_source_path`` excludes them. A file the provider cannot
    read contributes nothing; a Python module that does not parse
    contributes nothing (``py_exports`` returns None for it).
    """
    surface: set[str] = set()
    readable = 0
    capped = False
    scanned = 0
    for path in files:
        if not is_source_path(path):
            continue
        if scanned >= MAX_SURFACE_FILES:
            capped = True
            break
        scanned += 1
        content = read_file(path)
        if content is None:
            continue
        readable += 1
        if path.endswith(TS_EXTS):
            surface.update(ts_exports(content).named)
        elif path.endswith(GO_EXTS):
            surface.update(go_exports(content))
        elif path.endswith(PY_EXTS):
            names = py_exports(content, package_init=path.endswith("__init__.py"))
            if names is not None:
                surface.update(names)
    return surface, readable, capped


def evaluate_work_order_checks(
    checks: Iterable[WorkCheck],
    *,
    read_file: Callable[[str], str | None],
    files: Iterable[str],
    test_evidence: TestEvidence | None = None,
) -> list[CheckResult]:
    """Evaluate ``checks`` against one tree snapshot, in order.

    ``read_file(path)`` returns the snapshot's text for ``path`` or None
    when the snapshot cannot produce it. ``files`` enumerates the
    snapshot's paths (the surface scan is bounded by
    ``MAX_SURFACE_FILES``). ``test_evidence`` is the head's test-run
    record; without one, ``test_passes`` and ``base_tests_pass`` are
    always unknown.
    """
    file_list = list(files)
    surface: set[str] | None = None
    surface_readable = 0
    surface_capped = False

    def get_surface() -> set[str]:
        nonlocal surface, surface_readable, surface_capped
        if surface is None:
            surface, surface_readable, surface_capped = _snapshot_surface(read_file, file_list)
        return surface

    out: list[CheckResult] = []
    for check in checks:
        if check.kind == "exports":
            names = get_surface()
            if surface_readable == 0:
                out.append(
                    CheckResult(
                        check,
                        "unknown",
                        "no source files in the snapshot could be read, "
                        "so its public surface is unknown",
                    )
                )
            elif check.arg in names:
                out.append(CheckResult(check, "pass", f"`{check.arg}` is exported by the snapshot"))
            else:
                detail = f"`{check.arg}` is not in the snapshot's public surface"
                if surface_capped:
                    detail += f" (surface scan capped at {MAX_SURFACE_FILES} source files)"
                out.append(CheckResult(check, "fail", detail))
        elif check.kind == "file_contains":
            content = read_file(check.arg)
            if content is None:
                out.append(
                    CheckResult(
                        check, "unknown", f"`{check.arg}` could not be read in the snapshot"
                    )
                )
            elif check.text in content:
                out.append(CheckResult(check, "pass", f"`{check.arg}` contains the expected text"))
            else:
                out.append(
                    CheckResult(check, "fail", f"`{check.arg}` does not contain {check.text!r}")
                )
        elif check.kind == "test_passes":
            verdict = test_evidence.test_passed(check.arg) if test_evidence is not None else None
            if verdict is None:
                out.append(
                    CheckResult(
                        check, "unknown", f"no test-run record for this head names `{check.arg}`"
                    )
                )
            elif verdict:
                out.append(
                    CheckResult(check, "pass", f"`{check.arg}` passed in the head's test run")
                )
            else:
                out.append(
                    CheckResult(check, "fail", f"`{check.arg}` did not pass in the head's test run")
                )
        elif check.kind == "base_tests_pass":
            verdict = test_evidence.base_tests_passed() if test_evidence is not None else None
            if verdict is None:
                out.append(
                    CheckResult(
                        check, "unknown", "no test-run record for this head covers the base suite"
                    )
                )
            elif verdict:
                out.append(CheckResult(check, "pass", "the base suite passed at this head"))
            else:
                out.append(CheckResult(check, "fail", "the base suite did not pass at this head"))
    return out


@dataclass(frozen=True)
class StepTestEvidence:
    """Test evidence from preflight's final test step, for the tree it tested.

    Preflight runs the project's tests on the base with this run's exact
    change applied, which is the tree the PR pushes, so its test step is a
    record for that head. Nothing here reads text from the output:

    - ``test_passed(name)`` reads only the step's structured record
      (``PreflightStepResult.tests``); without one it is unknown;
    - ``base_tests_passed()`` reads the step's exit code. A step that timed
      out is unknown, and so is a structured record in which no test ran.
    """

    completed: bool
    exit_ok: bool
    record: TestRecord | None

    @classmethod
    def from_step(cls, step: object | None) -> StepTestEvidence | None:
        """Evidence from a ``PreflightStepResult`` for the ``test`` step."""
        if step is None or getattr(step, "step", None) != "test":
            return None
        return cls(
            completed=not bool(getattr(step, "timed_out", False)),
            exit_ok=bool(getattr(step, "ok", False)),
            record=getattr(step, "tests", None),
        )

    def test_passed(self, name: str) -> bool | None:
        if self.record is None:
            return None
        return self.record.outcome(name)

    def base_tests_passed(self) -> bool | None:
        if not self.completed:
            return None
        if not self.exit_ok:
            return False
        if self.record is not None and self.record.ran == 0:
            return None
        return True


TEST_CHECK_KINDS = frozenset({"test_passes", "base_tests_pass"})


def check_failures(results: Iterable[CheckResult]) -> list[str]:
    """The failed checks, as claim-violation strings for the PR gate."""
    return [
        f"Work-order check failed: {render_work_check(r.check)} — {r.detail}"
        for r in results
        if r.status == "fail"
    ]


__all__ = [
    "MAX_SURFACE_FILES",
    "CheckResult",
    "CheckStatus",
    "TestEvidence",
    "check_failures",
    "evaluate_work_order_checks",
]
