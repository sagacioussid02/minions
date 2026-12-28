"""Sprint close test evidence: a work order's test checks read preflight's test step.

Before this, ``test_passes`` and ``base_tests_pass`` were always unknown:
the claim gate evaluated them before any test had run, and nothing passed
evidence later. go-tally Sprint 5 closed at 0 of 2 on Dec 28 with both
PRs merged in the window for that reason. Now preflight's test step
records named results where the runner can report them in a structured
form, and the engineer evaluates the work order again on the tree
preflight tested, with that step as the evidence. Text in the output is
never read as a result.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions.crews.engineer import FilePatch, _recheck_work_orders_after_preflight
from minions.crews.work_order_checks import StepTestEvidence, evaluate_work_order_checks
from minions.models.sprint_plan import WorkCheck
from minions.preflight.models import NetworkPosture, PreflightStepResult
from minions.preflight.runner import _run_step
from minions.preflight.test_results import JUNIT_FILE, TestRecord, _go, _junit, structured

# ---- which runners report structured results --------------------------------------


@pytest.mark.parametrize(
    ("command", "expected", "reads"),
    [
        ("go test ./...", "go test -json ./...", True),
        ("go test -race ./...", "go test -json -race ./...", True),
        ("go test", "go test -json", True),
        ("go test -json ./...", "go test -json ./...", False),
        ("pytest -q", f"pytest -q --junitxml={JUNIT_FILE}", True),
        ("python -m pytest tests", f"python -m pytest tests --junitxml={JUNIT_FILE}", True),
        ("pytest --junitxml=out.xml", "pytest --junitxml=out.xml", False),
        ("npm test", "npm test", False),
        ("pnpm test", "pnpm test", False),
        ("cargo test", "cargo test", False),
        ("cd api && go test ./...", "cd api && go test ./...", False),
    ],
)
def test_only_runners_with_a_structured_report_are_rewritten(
    command: str, expected: str, reads: bool
) -> None:
    got, parse = structured(command)
    assert got == expected
    assert (parse is not None) is reads


# ---- reading the reports ------------------------------------------------------------


def _ev(action: str, test: str | None = None, out: str | None = None) -> str:
    e: dict[str, Any] = {"Action": action, "Package": "example.com/go-tally"}
    if test:
        e["Test"] = test
    if out is not None:
        e["Output"] = out
    return json.dumps(e)


def test_go_json_events_become_named_results_and_plain_output() -> None:
    stream = "\n".join(
        [
            _ev("run", "TestFormatMoney"),
            _ev("output", "TestFormatMoney", "=== RUN   TestFormatMoney\n"),
            _ev("pass", "TestFormatMoney/negative"),
            _ev("pass", "TestFormatMoney"),
            _ev("fail", "TestParse"),
            _ev("skip", "TestSlow"),
            _ev("output", None, "FAIL\texample.com/go-tally\t0.01s\n"),
            "# example.com/go-tally [build failed]",
        ]
    )
    record, text = _go(stream, Path("."))
    assert record is not None and record.reporter == "go-json"
    assert "example.com/go-tally::TestFormatMoney" in record.passed
    assert record.failed == ("example.com/go-tally::TestParse",)
    assert record.skipped == ("example.com/go-tally::TestSlow",)
    assert "=== RUN   TestFormatMoney" in text and "[build failed]" in text
    assert '"Action"' not in text


def test_go_output_with_no_events_is_no_record() -> None:
    record, text = _go("go: cannot find main module", Path("."))
    assert record is None and text == "go: cannot find main module"


def test_junit_cases_become_named_results(tmp_path: Path) -> None:
    (tmp_path / JUNIT_FILE).write_text(
        "<testsuites><testsuite>"
        '<testcase classname="tests.test_cart" name="test_total"/>'
        '<testcase classname="tests.test_cart" name="test_tax[2]"><failure/></testcase>'
        '<testcase classname="tests.test_cart" name="test_boom"><error/></testcase>'
        '<testcase classname="tests.test_cart" name="test_later"><skipped/></testcase>'
        "</testsuite></testsuites>"
    )
    record, text = _junit("1 passed", tmp_path)
    assert record is not None and record.reporter == "junit"
    assert record.passed == ("tests.test_cart::test_total",)
    assert set(record.failed) == {"tests.test_cart::test_tax[2]", "tests.test_cart::test_boom"}
    assert text == "1 passed"
    assert _junit("x", tmp_path / "missing")[0] is None


def test_a_name_matches_exactly_by_its_last_part_or_as_a_parent() -> None:
    r = TestRecord(
        reporter="go-json",
        passed=("pkg::TestFormatMoney", "pkg::TestFormatMoney/negative", "t::test_total[1]"),
        failed=("pkg::TestParse/empty",),
        skipped=("pkg::TestSlow",),
    )
    assert r.outcome("TestFormatMoney") is True
    assert r.outcome("pkg::TestFormatMoney") is True
    assert r.outcome("test_total") is True
    assert r.outcome("TestParse") is False  # a failing subtest fails its parent
    assert r.outcome("TestSlow") is None  # skipped never counts as passed
    assert r.outcome("TestMissing") is None
    assert r.outcome("Format") is None  # no substring matches
    assert r.outcome("") is None


# ---- the evidence the checks read ---------------------------------------------------


def _step(*, ok: bool = True, timed_out: bool = False, tests: TestRecord | None = None) -> Any:
    return PreflightStepResult(
        step="test",
        command="go test ./...",
        exit_code=0 if ok else 1,
        ok=ok,
        timed_out=timed_out,
        tests=tests,
        stdout_tail="ok  example.com/go-tally  TestFormatMoney mentioned here",
    )


REC = TestRecord(reporter="go-json", passed=("pkg::TestFormatMoney",))


def test_base_tests_read_the_exit_code_and_named_tests_read_only_the_record() -> None:
    assert StepTestEvidence.from_step(None) is None
    assert StepTestEvidence.from_step(_step().model_copy(update={"step": "lint"})) is None
    ev = StepTestEvidence.from_step(_step(tests=REC))
    assert ev is not None and ev.base_tests_passed() is True
    assert ev.test_passed("TestFormatMoney") is True
    no_record = StepTestEvidence.from_step(_step())
    assert no_record is not None and no_record.base_tests_passed() is True
    # The output mentions the name, but text is never a result.
    assert no_record.test_passed("TestFormatMoney") is None
    failed = StepTestEvidence.from_step(_step(ok=False, tests=REC))
    assert failed is not None and failed.base_tests_passed() is False
    slow = StepTestEvidence.from_step(_step(ok=False, timed_out=True))
    assert slow is not None and slow.base_tests_passed() is None
    empty = StepTestEvidence.from_step(_step(tests=TestRecord(reporter="go-json")))
    assert empty is not None and empty.base_tests_passed() is None


def test_checks_evaluate_with_the_step_as_evidence() -> None:
    checks = [
        WorkCheck(kind="base_tests_pass"),
        WorkCheck(kind="test_passes", arg="TestFormatMoney"),
        WorkCheck(kind="test_passes", arg="TestParse"),
    ]
    results = evaluate_work_order_checks(
        checks,
        read_file=lambda _p: None,
        files=[],
        test_evidence=StepTestEvidence.from_step(_step(tests=REC)),
    )
    assert [r.status for r in results] == ["pass", "pass", "unknown"]


# ---- the real runners, end to end --------------------------------------------------


@pytest.mark.skipif(shutil.which("go") is None, reason="needs go")
def test_a_real_go_test_step_records_named_results(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/tally\n\ngo 1.21\n")
    (tmp_path / "money.go").write_text(
        'package tally\n\nimport "fmt"\n\n'
        "func FormatMoney(c int) string {\n"
        '\tif c < 0 {\n\t\treturn "-" + FormatMoney(-c)\n\t}\n'
        '\treturn fmt.Sprintf("$%d.%02d", c/100, c%100)\n}\n'
    )
    (tmp_path / "money_test.go").write_text(
        'package tally\n\nimport "testing"\n\n'
        "func TestFormatMoney(t *testing.T) {\n"
        '\tt.Run("negative", func(t *testing.T) {\n'
        '\t\tif got := FormatMoney(-500); got != "-$5.00" {\n'
        '\t\t\tt.Fatalf("got %q", got)\n\t\t}\n\t})\n}\n\n'
        'func TestBroken(t *testing.T) { t.Fatal("no") }\n'
    )
    home = tmp_path / "gohome"
    os.environ.setdefault("GOCACHE", str(home / "cache"))
    step = _run_step(
        step="test", command="go test ./...", scratch=tmp_path, timeout=300,
        network=NetworkPosture.ALLOW,
    )  # fmt: skip
    assert step.command == "go test ./..."  # the project's command is what's recorded
    assert step.tests is not None, step.stdout_tail + step.stderr_tail
    assert step.tests.outcome("TestFormatMoney") is True
    assert step.tests.outcome("TestBroken") is False
    assert '"Action"' not in step.stdout_tail
    assert "TestBroken" in step.stdout_tail  # the failure output still reads as before
    assert step.ok is False


def test_a_real_pytest_step_records_named_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "test_cart.py").write_text(
        "def test_total():\n    assert 1 + 1 == 2\n\ndef test_tax():\n    assert False\n"
    )
    bindir = Path(sys.executable).parent
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    step = _run_step(
        step="test", command="pytest -q -p no:cacheprovider", scratch=tmp_path, timeout=300,
        network=NetworkPosture.ALLOW,
    )  # fmt: skip
    assert step.tests is not None, step.stdout_tail + step.stderr_tail
    assert step.tests.outcome("test_total") is True
    assert step.tests.outcome("test_tax") is False


def test_other_steps_and_runners_are_untouched(tmp_path: Path) -> None:
    step = _run_step(
        step="lint", command="echo go test ./...", scratch=tmp_path, timeout=30,
        network=NetworkPosture.ALLOW,
    )  # fmt: skip
    assert step.tests is None and "go test ./..." in step.stdout_tail
    npm = _run_step(
        step="test", command="echo 'Tests: 3 passed'", scratch=tmp_path, timeout=30,
        network=NetworkPosture.ALLOW,
    )  # fmt: skip
    assert npm.tests is None and npm.ok


# ---- the engineer records the checks for the tree it pushes ---------------------------


class _Repo:
    def __init__(self, files: dict[str, str], *, fail: bool = False) -> None:
        self.files = files
        self.fail = fail

    def list_files(self, *, branch: str) -> list[str]:
        if self.fail:
            raise RuntimeError("tree unreadable")
        return list(self.files)

    def get_text_file(self, *, path: str, branch: str) -> str:
        return self.files[path]


def _task(*checks: dict[str, str]) -> Any:
    return SimpleNamespace(payload={"work_order": {"checks": list(checks)}})


GO_TALLY_S5 = _task(
    {"kind": "exports", "arg": "FormatMoney"},
    {"kind": "test_passes", "arg": "TestFormatMoney"},
    {"kind": "base_tests_pass"},
)
PATCH = [FilePatch(path="money.go", content="package tally\n\nfunc FormatMoney() {}\n")]
CLAIM_GATE = [
    "exports FormatMoney: pass — `FormatMoney` is exported by the snapshot",
    "test passes TestFormatMoney: unknown — no test-run record for this head names `TestFormatMoney`",
    "base tests pass: unknown — no test-run record for this head covers the base suite",
]


def test_go_tally_sprint_5_test_checks_pass_on_the_tested_tree() -> None:
    """The Dec 28 case: both test checks were unknown, so the floor counted 0."""
    got = _recheck_work_orders_after_preflight(
        task=GO_TALLY_S5, files=PATCH, checked_files=PATCH, github=_Repo({"go.mod": "x"}),  # type: ignore[arg-type]
        branch="main", preflight_state={"ok": True, "test_step": _step(tests=REC)},
        prior=CLAIM_GATE,
    )  # fmt: skip
    assert [line.split(" — ")[0] for line in got] == [
        "exports FormatMoney: pass",
        "test passes TestFormatMoney: pass",
        "base tests pass: pass",
    ]


def test_a_correction_after_the_claim_gate_is_checked_again() -> None:
    corrected = [FilePatch(path="money.go", content="package tally\n\nfunc formatMoney() {}\n")]
    got = _recheck_work_orders_after_preflight(
        task=GO_TALLY_S5, files=corrected, checked_files=PATCH, github=_Repo({}),  # type: ignore[arg-type]
        branch="main", preflight_state={"ok": True, "test_step": None}, prior=CLAIM_GATE,
    )  # fmt: skip
    assert got[0].startswith("exports FormatMoney: fail")


def test_nothing_new_or_an_unreadable_tree_keeps_the_claim_gate_record() -> None:
    same = _recheck_work_orders_after_preflight(
        task=GO_TALLY_S5, files=PATCH, checked_files=PATCH, github=_Repo({}),  # type: ignore[arg-type]
        branch="main", preflight_state={"ok": True}, prior=CLAIM_GATE,
    )  # fmt: skip
    assert same == CLAIM_GATE
    unreadable = _recheck_work_orders_after_preflight(
        task=GO_TALLY_S5, files=PATCH, checked_files=PATCH, github=_Repo({}, fail=True),  # type: ignore[arg-type]
        branch="main", preflight_state={"ok": True, "test_step": _step(tests=REC)},
        prior=CLAIM_GATE,
    )  # fmt: skip
    assert unreadable == CLAIM_GATE
    no_order = _recheck_work_orders_after_preflight(
        task=None, files=PATCH, checked_files=PATCH, github=_Repo({}),
        branch="main", preflight_state={"ok": True, "test_step": _step(tests=REC)}, prior=[],
    )  # fmt: skip
    assert no_order == []


def test_the_close_floor_reads_the_rechecked_lines_as_checks_passed() -> None:
    from minions.sprint_audit.floor import work_order_checks_pass

    before = SimpleNamespace(work_order_check_results=CLAIM_GATE)
    lines = _recheck_work_orders_after_preflight(
        task=GO_TALLY_S5, files=PATCH, checked_files=PATCH, github=_Repo({"go.mod": "x"}),  # type: ignore[arg-type]
        branch="main", preflight_state={"ok": True, "test_step": _step(tests=REC)},
        prior=CLAIM_GATE,
    )  # fmt: skip
    after = SimpleNamespace(work_order_check_results=lines)
    assert work_order_checks_pass(GO_TALLY_S5, before) is False  # Sprint 5's reading
    assert work_order_checks_pass(GO_TALLY_S5, after) is True
