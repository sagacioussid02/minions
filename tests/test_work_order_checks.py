"""work-orders-plan-gate task 5 (D5): DONE WHEN checks at PR time.

Two layers: the pure evaluator (``crews/work_order_checks.py``) over an
injected snapshot + test evidence, and its wiring into the engineer
claim gate (``crews/engineer.py:claim_violations`` / ``_run_claim_gate``),
where a failed check is a claim violation and an unknown is recorded on
the run, never treated as a pass.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from minions.crews import engineer
from minions.crews.engineer import EngineerOutput, FilePatch, _run_claim_gate, claim_violations
from minions.crews.work_order_checks import (
    MAX_SURFACE_FILES,
    CheckResult,
    check_failures,
    evaluate_work_order_checks,
)
from minions.models.decision import Decision, DecisionType
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import WorkCheck
from minions.models.task import Task

REPO_ROOT = Path(__file__).resolve().parents[1]

GO_SOURCE = 'package tally\n\nfunc FormatMoney(cents int) string { return "" }\n'
TS_SOURCE = "export function splitEqually() { return []; }\n"
PY_SOURCE = "def format_money(cents):\n    return ''\n"


def _reader(tree: dict[str, str]):
    return lambda path: tree.get(path)


def _eval(checks, tree, evidence=None):
    return evaluate_work_order_checks(
        checks, read_file=_reader(tree), files=list(tree), test_evidence=evidence
    )


def _statuses(results: list[CheckResult]) -> list[str]:
    return [r.status for r in results]


# ---- exports ---------------------------------------------------------------


def test_exports_pass_and_fail_per_language() -> None:
    tree = {"tally.go": GO_SOURCE, "src/index.ts": TS_SOURCE, "tally.py": PY_SOURCE}
    checks = [
        WorkCheck(kind="exports", arg="FormatMoney"),
        WorkCheck(kind="exports", arg="splitEqually"),
        WorkCheck(kind="exports", arg="format_money"),
        WorkCheck(kind="exports", arg="SplitEvenly"),
    ]
    assert _statuses(_eval(checks, tree)) == ["pass", "pass", "pass", "fail"]


def test_exports_ignores_test_files() -> None:
    tree = {"tally_test.go": "package tally\n\nfunc TestHelper() {}\n"}
    results = _eval([WorkCheck(kind="exports", arg="TestHelper")], tree)
    # The only source file is a test file: nothing readable counts as
    # surface, so the check is unknown, not a fail.
    assert _statuses(results) == ["unknown"]


def test_exports_unknown_when_no_source_files_readable() -> None:
    results = _eval([WorkCheck(kind="exports", arg="Anything")], {"README.md": "# hi\n"})
    assert _statuses(results) == ["unknown"]
    assert "no source files" in results[0].detail


def test_exports_unknown_when_provider_reads_nothing() -> None:
    results = evaluate_work_order_checks(
        [WorkCheck(kind="exports", arg="FormatMoney")],
        read_file=lambda _p: None,
        files=["tally.go"],
    )
    assert _statuses(results) == ["unknown"]


def test_exports_surface_scan_is_capped() -> None:
    tree = {f"src/mod{i}.py": f"def fn_{i}():\n    pass\n" for i in range(MAX_SURFACE_FILES + 5)}
    tree[f"src/mod{MAX_SURFACE_FILES + 4}.py"] = "def late_symbol():\n    pass\n"
    results = _eval([WorkCheck(kind="exports", arg="late_symbol")], tree)
    assert _statuses(results) == ["fail"]
    assert "capped" in results[0].detail


# ---- file_contains -----------------------------------------------------------


def test_file_contains_pass_fail_unknown() -> None:
    tree = {"docs/guide.md": "Install with pip.\n"}
    checks = [
        WorkCheck(kind="file_contains", arg="docs/guide.md", text="pip"),
        WorkCheck(kind="file_contains", arg="docs/guide.md", text="poetry"),
        WorkCheck(kind="file_contains", arg="docs/missing.md", text="pip"),
    ]
    assert _statuses(_eval(checks, tree)) == ["pass", "fail", "unknown"]


# ---- test evidence -----------------------------------------------------------


class _Evidence:
    def __init__(self, tests: dict[str, bool], base: bool | None) -> None:
        self._tests = tests
        self._base = base

    def test_passed(self, name: str) -> bool | None:
        return self._tests.get(name)

    def base_tests_passed(self) -> bool | None:
        return self._base


def test_test_passes_three_states() -> None:
    checks = [
        WorkCheck(kind="test_passes", arg="TestSplit"),
        WorkCheck(kind="test_passes", arg="TestMerge"),
        WorkCheck(kind="test_passes", arg="TestUnrecorded"),
    ]
    evidence = _Evidence({"TestSplit": True, "TestMerge": False}, base=None)
    assert _statuses(_eval(checks, {}, evidence)) == ["pass", "fail", "unknown"]


def test_test_passes_unknown_without_evidence_provider() -> None:
    results = _eval([WorkCheck(kind="test_passes", arg="TestSplit")], {})
    assert _statuses(results) == ["unknown"]


def test_base_tests_pass_three_states() -> None:
    check = [WorkCheck(kind="base_tests_pass")]
    assert _statuses(_eval(check, {}, _Evidence({}, base=True))) == ["pass"]
    assert _statuses(_eval(check, {}, _Evidence({}, base=False))) == ["fail"]
    assert _statuses(_eval(check, {}, _Evidence({}, base=None))) == ["unknown"]
    assert _statuses(_eval(check, {})) == ["unknown"]


def test_check_failures_renders_only_fails() -> None:
    results = _eval(
        [
            WorkCheck(kind="exports", arg="FormatMoney"),
            WorkCheck(kind="exports", arg="Nope"),
            WorkCheck(kind="test_passes", arg="TestSplit"),
        ],
        {"tally.go": GO_SOURCE},
    )
    failures = check_failures(results)
    assert len(failures) == 1
    assert "exports Nope" in failures[0]


# ---- wiring: the engineer claim gate -----------------------------------------

TREE = ["README.md", "tally.go"]


class _GitHub:
    """The claim-gate fake: main holds tally.go WITHOUT FormatMoney."""

    def list_files(self, *, branch: str) -> list[str]:
        return TREE

    def branch_protected(self, branch: str) -> bool | None:
        return False

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        if path == "tally.go":
            return "package tally\n\nfunc SplitEqually() {}\n"
        if path == "README.md":
            return "# demo\n"
        return None


def _task(checks: list[dict[str, Any]]) -> Task:
    return Task(
        decision_id=uuid4(),
        project="Demo",
        category="feature",
        title="Add FormatMoney",
        description="...",
        owner_role="engineer",
        payload={"work_order": {"files": ["tally.go"], "checks": checks}},
    )


def test_failing_exports_check_is_a_claim_violation() -> None:
    patch = FilePatch(path="README.md", operation="update", content="# demo\n")
    results: list[CheckResult] = []
    found = claim_violations(
        [patch],
        "Docs.",
        _GitHub(),  # type: ignore[arg-type]
        "main",
        work_order_checks=[WorkCheck(kind="exports", arg="FormatMoney")],
        check_results_out=results,
    )
    assert found is not None
    assert any("Work-order check failed" in v and "FormatMoney" in v for v in found)
    assert _statuses(results) == ["fail"]


def test_passing_exports_check_adds_no_violation() -> None:
    patch = FilePatch(
        path="tally.go",
        operation="update",
        content="package tally\n\nfunc SplitEqually() {}\n\nfunc FormatMoney() {}\n",
    )
    results: list[CheckResult] = []
    found = claim_violations(
        [patch],
        "Adds FormatMoney.",
        _GitHub(),  # type: ignore[arg-type]
        "main",
        work_order_checks=[WorkCheck(kind="exports", arg="FormatMoney")],
        check_results_out=results,
    )
    assert found == []
    assert _statuses(results) == ["pass"]


def test_exports_check_sees_a_symbol_in_a_new_file() -> None:
    """go-tally Sprint 0 and Sprint 1 (Dec 26): FormatMoney lives in a new
    file, format_money.go, and the check only scanned the repo's existing
    files, so it failed every time."""
    patch = FilePatch(
        path="format_money.go",
        operation="create",
        content='package tally\n\nfunc FormatMoney(cents int) string { return "" }\n',
    )
    results: list[CheckResult] = []
    found = claim_violations(
        [patch],
        "Adds FormatMoney.",
        _GitHub(),  # type: ignore[arg-type]
        "main",
        work_order_checks=[WorkCheck(kind="exports", arg="FormatMoney")],
        check_results_out=results,
    )
    assert found == []
    assert _statuses(results) == ["pass"]


def test_unknown_test_check_is_recorded_not_a_violation() -> None:
    patch = FilePatch(path="README.md", operation="update", content="# demo\n")
    results: list[CheckResult] = []
    found = claim_violations(
        [patch],
        "Docs.",
        _GitHub(),  # type: ignore[arg-type]
        "main",
        work_order_checks=[WorkCheck(kind="test_passes", arg="TestFormatMoney")],
        check_results_out=results,
    )
    assert found == []
    assert _statuses(results) == ["unknown"]


def test_no_work_order_checks_behaves_as_before() -> None:
    patch = FilePatch(path="README.md", operation="update", content="# demo\n")
    found = claim_violations([patch], "Docs.", _GitHub(), "main")  # type: ignore[arg-type]
    assert found == []


# ---- wiring: _run_claim_gate with a task --------------------------------------


def _decision() -> Decision:
    return Decision(
        project="Demo", type=DecisionType.FEATURE, summary="x", rationale="y",
        proposer_role="manager", proposer_agent_id="manager@Demo",
    )  # fmt: skip


def _gate(task: Task | None, monkeypatch: pytest.MonkeyPatch):
    patch = FilePatch(path="README.md", operation="update", content="# demo\n")
    out = EngineerOutput(pr_title="feat: x", pr_body="Docs.", files=[patch])
    monkeypatch.setattr(
        engineer, "_run_engineer_llm", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError())
    )
    return _run_claim_gate(
        decision=_decision(),
        manifest=load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=_GitHub(),  # type: ignore[arg-type]
        api_key=None,
        eng_min=SimpleNamespace(),  # type: ignore[arg-type]
        output=out,
        allowed_files=[patch],
        base_branch="main",
        task=task,
        retry_attempt=0,
        existing_pr_number=None,
    )


def test_gate_blocks_a_failing_work_order_check(monkeypatch: pytest.MonkeyPatch) -> None:
    task = _task([{"kind": "exports", "arg": "FormatMoney"}])
    _out, _files, found, skip = _gate(task, monkeypatch)
    assert skip is not None and "claim check failed" in skip
    assert found is not None and any("FormatMoney" in v for v in found)
    assert _out.work_order_check_results is not None
    assert any(r.startswith("exports FormatMoney: fail") for r in _out.work_order_check_results)


def test_gate_records_unknown_and_opens_the_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    task = _task([{"kind": "test_passes", "arg": "TestFormatMoney"}])
    out, _files, found, skip = _gate(task, monkeypatch)
    assert skip is None and found == []
    assert out.work_order_check_results is not None
    assert any("unknown" in r for r in out.work_order_check_results)


def test_gate_without_a_work_order_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    out, _files, found, skip = _gate(None, monkeypatch)
    assert skip is None and found == []
    assert out.work_order_check_results == []
