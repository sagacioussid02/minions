"""Beta design rule 2: existing assertions are a regression net.

wordtally #5's repair made its tests pass by changing what they expected.
A change may add tests freely; dropping an existing assertion the task or
review didn't ask about holds the PR for the owner.
"""

from __future__ import annotations

from typing import Any

from minions.crews.assertion_guard import (
    HOLD_LABEL,
    added_skip_markers,
    assertion_changes,
    combined_findings,
    may_change_tests,
    removed_assertions,
    removed_tests,
)
from minions.crews.engineer import FilePatch, _held_assertions, _hold_for_changed_assertions

PY_BASE = """def test_top():
    assert top_n(words, 2) == [("a", 3), ("b", 2)]
    assert main(["-n", "2"]) == 0
"""


def test_a_changed_expectation_is_found_and_an_added_one_is_not() -> None:
    new = PY_BASE.replace('[("a", 3), ("b", 2)]', '[("a", 3)]') + "    assert len(x) == 1\n"
    assert removed_assertions(PY_BASE, new) == ['assert top_n(words, 2) == [("a", 3), ("b", 2)]']


def test_moving_lines_around_is_not_a_change() -> None:
    lines = PY_BASE.splitlines()
    moved = "\n".join([lines[0], lines[2], lines[1]])
    assert removed_assertions(PY_BASE, moved) == []


def test_go_and_ts_assertions_count_too() -> None:
    go = 'if got := Split(10, 3); got != 3 {\n\tt.Errorf("got %d", got)\n}\n'
    assert removed_assertions(go, "") == ['t.Errorf("got %d", got)']
    ts = "expect(formatMoney(-500)).toBe('-$5.00');\n"
    assert removed_assertions(ts, "expect(formatMoney(-500)).toBe('$-5.00');\n") == [
        "expect(formatMoney(-500)).toBe('-$5.00');"
    ]


def test_only_existing_test_files_are_checked() -> None:
    base = {"tests/test_cli.py": PY_BASE, "src/cli.py": "assert x\n"}
    files = [
        ("tests/test_cli.py", "def test_top():\n    pass\n"),
        ("src/cli.py", ""),
        ("tests/test_new.py", ""),
    ]
    out = assertion_changes(files, base.get)
    assert len(out) == 2 and all(o.startswith("tests/test_cli.py: ") for o in out)


def test_asking_for_test_changes_in_words_allows_them() -> None:
    assert may_change_tests("Update the CLI tests for the new --top flag.")
    assert may_change_tests("", "The expected output in test_cli is wrong.")
    assert not may_change_tests("Add a --top flag", "Keep argparse and main(argv).")


class _GH:
    def __init__(self) -> None:
        self.labels: list[str] = []
        self.comments: list[str] = []

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return PY_BASE if path == "tests/test_cli.py" else None

    def ensure_label(self, **_: Any) -> None:
        return None

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels.extend(labels)

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)


def test_the_engineer_holds_a_pr_that_drops_assertions() -> None:
    gh = _GH()
    files = [FilePatch(path="tests/test_cli.py", content="def test_top():\n    pass\n")]
    held = _held_assertions(
        gh,  # type: ignore[arg-type]
        files,
        read_branch="main",
        plan_text="Add a --top flag",
        review_pr=None,
    )
    assert len(held) == 2

    _hold_for_changed_assertions(gh, 5, held)  # type: ignore[arg-type]
    assert gh.labels == [HOLD_LABEL]
    assert "Held for your approval" in gh.comments[0] and "top_n" in gh.comments[0]


def test_skip_marker_added_per_stack_is_a_finding() -> None:
    py = "import pytest\n\n@pytest.mark.skip(reason='flaky')\ndef test_top():\n    assert x\n"
    assert added_skip_markers(PY_BASE, py) == ["@pytest.mark.skip(reason='flaky')"]
    assert added_skip_markers("def test_a():\n    pytest.skip('no')\n", "") == []
    ts_base = "it('works', () => { expect(x).toBe(1); });\n"
    ts_new = "it.skip('works', () => { expect(x).toBe(1); });\n"
    assert added_skip_markers(ts_base, ts_new) == [
        "it.skip('works', () => { expect(x).toBe(1); });"
    ]
    go_base = "func TestSplit(t *testing.T) {}\n"
    go_new = "func TestSplit(t *testing.T) {\n\tt.Skip('slow')\n}\n"
    assert added_skip_markers(go_base, go_new) == ["t.Skip('slow')"]


def test_red_team_markers_count_as_skips() -> None:
    base = "it('works', () => {});\nit('other', () => {});\n"
    new = "it.only('works', () => {});\nit.todo('other');\n"
    assert sorted(added_skip_markers(base, new)) == [
        "it.only('works', () => {});",
        "it.todo('other');",
    ]


def test_unchanged_skip_markers_are_not_findings() -> None:
    text = "@pytest.mark.xfail\ndef test_top():\n    assert x\n"
    assert added_skip_markers(text, text) == []
    # One more copy of an existing marker line is an addition (multiset).
    assert added_skip_markers(text, text + text.splitlines()[0] + "\n") == ["@pytest.mark.xfail"]


def test_whole_test_removed_with_sibling_assertions_intact() -> None:
    base = PY_BASE + "\n\ndef test_other():\n    assert len(words) == 3\n"
    assert removed_tests(base, PY_BASE) == ["test_other"]
    assert removed_tests(PY_BASE, PY_BASE) == []
    ts = "describe('money', () => {\n  it('formats', () => {});\n  it('rounds', () => {});\n});\n"
    assert removed_tests(ts, ts.replace("  it('rounds', () => {});\n", "")) == ["rounds"]
    go = "func TestSplit(t *testing.T) {}\nfunc TestJoin(t *testing.T) {}\n"
    assert removed_tests(go, "func TestSplit(t *testing.T) {}\n") == ["TestJoin"]


def test_combined_findings_name_their_kind() -> None:
    base = {"tests/test_cli.py": PY_BASE + "\n@pytest.mark.skip\ndef test_gone():\n    assert y\n"}
    new = "def test_top():\n    pass\n"
    out = combined_findings([("tests/test_cli.py", new)], base.get)
    kinds = {o.split(": ", 1)[1].split(":")[0] for o in out}
    assert kinds == {"assertion removed", "test removed"}
    skipped = combined_findings(
        [("tests/test_cli.py", PY_BASE + "    pytest.skip('x')\n")],
        {"tests/test_cli.py": PY_BASE}.get,
    )
    assert skipped == ["tests/test_cli.py: skip marker added: pytest.skip('x')"]


def test_clean_change_has_no_findings() -> None:
    new = PY_BASE + "\n\ndef test_extra():\n    assert len(words) > 0\n"
    assert combined_findings([("tests/test_cli.py", new)], {"tests/test_cli.py": PY_BASE}.get) == []


def test_exemption_suppresses_all_three_kinds_via_the_engineer() -> None:
    content = "@pytest.mark.skip\ndef test_top():\n    pass\n"
    files = [FilePatch(path="tests/test_cli.py", content=content)]
    held = _held_assertions(
        _GH(),  # type: ignore[arg-type]
        files,
        read_branch="main",
        plan_text="Update the tests: skip the flaky one and drop stale expectations.",
        review_pr=None,
    )
    assert held == []
    unexempt = _held_assertions(
        _GH(),  # type: ignore[arg-type]
        files,
        read_branch="main",
        plan_text="Add a --top flag",
        review_pr=None,
    )
    assert any("skip marker added" in h for h in unexempt)
    assert any("assertion removed" in h for h in unexempt)


def test_a_task_that_asks_for_new_expectations_is_not_held() -> None:
    files = [FilePatch(path="tests/test_cli.py", content="def test_top():\n    pass\n")]
    held = _held_assertions(
        _GH(),  # type: ignore[arg-type]
        files,
        read_branch="main",
        plan_text="The old expectations are wrong: update the tests to the new output.",
        review_pr=None,
    )
    assert held == []
