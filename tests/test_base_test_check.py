"""pr-claims-verification task 3 (D3): the base-test evaluator.

Pure module (``crews/base_test_check.py``): candidates are the test-case
names a change set's test files define in head but not in base; an
injected fake runner reports how those candidates did on the base tree;
the verdict is pass / fail / unknown / exempt exactly as designed —
assertion failures only, errors are not failures, exemptions structural
(docs-only change set; work order with checks but no test_passes /
base_tests_pass), no test changes -> unknown/unverified.
"""

from __future__ import annotations

from minions.crews.base_test_check import (
    MAX_CHANGED_TEST_FILES,
    BaseRun,
    TestFileChange,
    candidate_tests,
    evaluate_base_tests,
    extract_candidates,
    extract_test_case_names,
    rendered_lines,
)
from minions.models.sprint_plan import WorkCheck

PY_BASE = "def test_existing():\n    assert split(10, 2) == 5\n"
PY_HEAD = PY_BASE + "\ndef test_format_money():\n    assert format_money(500) == '5.00'\n"
TS_BASE = "it('splits equally', () => { expect(split(10, 2)).toBe(5); });\n"
TS_HEAD = TS_BASE + "it('formats money', () => { expect(formatMoney(500)).toBe('5.00'); });\n"
GO_BASE = "package tally\n\nfunc TestSplit(t *testing.T) {}\n"
GO_HEAD = GO_BASE + "\nfunc TestFormatMoney(t *testing.T) {}\n"


def _runner(run: BaseRun | None, calls: list[list[str]] | None = None):
    def run_on_base(files: list[str]) -> BaseRun | None:
        if calls is not None:
            calls.append(files)
        return run

    return run_on_base


def _py_change() -> TestFileChange:
    return TestFileChange(path="tests/test_tally.py", head=PY_HEAD, base=PY_BASE)


# ---- candidate extraction ----------------------------------------------------


def test_candidates_are_names_in_head_but_not_base_per_stack() -> None:
    assert candidate_tests(_py_change()) == ["test_format_money"]
    ts = TestFileChange(path="src/tally.test.ts", head=TS_HEAD, base=TS_BASE)
    assert candidate_tests(ts) == ["formats money"]
    go = TestFileChange(path="tally_test.go", head=GO_HEAD, base=GO_BASE)
    assert candidate_tests(go) == ["TestFormatMoney"]


def test_new_file_contributes_every_name_it_defines() -> None:
    change = TestFileChange(path="tests/test_new.py", head=PY_HEAD, base=None)
    assert candidate_tests(change) == ["test_existing", "test_format_money"]


def test_existing_test_with_changed_body_is_not_a_candidate() -> None:
    changed_body = PY_BASE.replace("== 5", "== 6")
    change = TestFileChange(path="tests/test_tally.py", head=changed_body, base=PY_BASE)
    assert candidate_tests(change) == []


def test_extract_test_case_names_cover_describe_and_async_python() -> None:
    ts = "describe('tally', () => {});\ntest('adds', () => {});\n"
    assert extract_test_case_names("src/tally.spec.ts", ts) == ["tally", "adds"]
    py = "async def test_async_thing():\n    pass\n"
    assert extract_test_case_names("tests/test_x.py", py) == ["test_async_thing"]


def test_extract_candidates_skips_non_test_files() -> None:
    source = TestFileChange(path="src/tally.py", head="def test_nope():\n    pass\n", base=None)
    assert extract_candidates([source, _py_change()]) == ["test_format_money"]


# ---- verdict: pass / fail ------------------------------------------------------


def test_decoration_all_pass_on_base_fails_and_names_the_tests() -> None:
    calls: list[list[str]] = []
    result = evaluate_base_tests(
        [_py_change()], run_on_base=_runner(BaseRun(passed=["test_format_money"]), calls)
    )
    assert result.status == "fail"
    assert result.passed_on_base == ("test_format_money",)
    assert "test_format_money" in result.detail
    assert calls == [["tests/test_tally.py"]]


def test_real_test_one_assertion_failure_passes() -> None:
    run = BaseRun(failed_assertion=["test_format_money"], passed=[])
    result = evaluate_base_tests([_py_change()], run_on_base=_runner(run))
    assert result.status == "pass"
    assert result.failed_on_base == ("test_format_money",)


def test_assertion_failure_wins_over_passes_and_errors() -> None:
    head = PY_HEAD + "\ndef test_other():\n    assert True\n"
    change = TestFileChange(path="tests/test_tally.py", head=head, base=PY_BASE)
    run = BaseRun(
        failed_assertion=["test_format_money"],
        passed=["test_other"],
        errored={"test_unrelated": "boom"},
    )
    result = evaluate_base_tests([change], run_on_base=_runner(run))
    assert result.status == "pass"


# ---- verdict: unknown ------------------------------------------------------------


def test_error_only_run_is_unknown() -> None:
    run = BaseRun(errored={"test_format_money": "ImportError: cannot import name 'x'"})
    result = evaluate_base_tests([_py_change()], run_on_base=_runner(run))
    assert result.status == "unknown"
    assert result.errored_on_base == ("test_format_money",)


def test_runner_unavailable_is_unknown() -> None:
    result = evaluate_base_tests([_py_change()], run_on_base=_runner(None))
    assert result.status == "unknown"
    assert "could not be made" in result.detail


def test_no_runner_injected_is_unknown() -> None:
    result = evaluate_base_tests([_py_change()])
    assert result.status == "unknown"


def test_no_test_changes_is_unknown_unverified() -> None:
    source_only = [TestFileChange(path="src/tally.py", head="x = 1\n", base="x = 0\n")]
    calls: list[list[str]] = []
    result = evaluate_base_tests(source_only, run_on_base=_runner(BaseRun(), calls))
    assert result.status == "unknown"
    assert "unverified" in result.detail
    assert calls == []


def test_changed_existing_test_only_is_unknown_unverified() -> None:
    changed_body = TestFileChange(
        path="tests/test_tally.py", head=PY_BASE.replace("== 5", "== 6"), base=PY_BASE
    )
    result = evaluate_base_tests([changed_body], run_on_base=_runner(BaseRun()))
    assert result.status == "unknown"
    assert "unverified" in result.detail


def test_more_than_cap_changed_test_files_is_unknown_with_cap_named() -> None:
    files = [
        TestFileChange(
            path=f"tests/test_{i}.py",
            head=f"def test_new_{i}():\n    assert True\n",
            base=None,
        )
        for i in range(MAX_CHANGED_TEST_FILES + 1)
    ]
    calls: list[list[str]] = []
    result = evaluate_base_tests(files, run_on_base=_runner(BaseRun(), calls))
    assert result.status == "unknown"
    assert str(MAX_CHANGED_TEST_FILES) in result.detail
    assert "cap" in result.detail
    assert calls == []


def test_errored_on_missing_symbol_is_unknown_with_reason_recorded() -> None:
    run = BaseRun(
        errored={
            "test_format_money": "ImportError: cannot import name 'FormatMoney' from 'tally'",
        }
    )
    result = evaluate_base_tests(
        [_py_change()], run_on_base=_runner(run), adds_symbols=["FormatMoney"]
    )
    assert result.status == "unknown"
    assert "errored on missing FormatMoney" in result.detail


def test_errored_without_adds_symbols_records_plain_unknown() -> None:
    run = BaseRun(errored={"test_format_money": "ImportError: cannot import name 'FormatMoney'"})
    result = evaluate_base_tests([_py_change()], run_on_base=_runner(run))
    assert result.status == "unknown"
    assert "errored on missing" not in result.detail


# ---- verdict: exempt -------------------------------------------------------------


def test_docs_only_change_set_is_exempt() -> None:
    files = [
        TestFileChange(path="README.md", head="# new\n", base="# old\n"),
        TestFileChange(path="docs/guide.md", head="guide\n", base=None),
    ]
    calls: list[list[str]] = []
    result = evaluate_base_tests(files, run_on_base=_runner(BaseRun(), calls))
    assert result.status == "exempt"
    assert calls == []


def test_work_order_without_behaviour_checks_is_exempt() -> None:
    checks = [WorkCheck(kind="exports", arg="FormatMoney")]
    calls: list[list[str]] = []
    result = evaluate_base_tests(
        [_py_change()], checks=checks, run_on_base=_runner(BaseRun(), calls)
    )
    assert result.status == "exempt"
    assert calls == []


def test_work_order_with_behaviour_check_is_not_exempt() -> None:
    checks = [WorkCheck(kind="test_passes", arg="test_format_money")]
    run = BaseRun(failed_assertion=["test_format_money"])
    result = evaluate_base_tests([_py_change()], checks=checks, run_on_base=_runner(run))
    assert result.status == "pass"


def test_work_order_with_no_checks_is_not_exempt() -> None:
    run = BaseRun(passed=["test_format_money"])
    result = evaluate_base_tests([_py_change()], checks=[], run_on_base=_runner(run))
    assert result.status == "fail"


# ---- rendered lines ----------------------------------------------------------------


def test_rendered_lines_carry_status_and_detail() -> None:
    run = BaseRun(passed=["test_format_money"])
    result = evaluate_base_tests([_py_change()], run_on_base=_runner(run))
    lines = rendered_lines(result)
    assert lines == [result.render()]
    assert lines[0].startswith("base tests pass: fail — ")
    assert "test_format_money" in lines[0]
