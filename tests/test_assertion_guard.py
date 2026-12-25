"""Beta design rule 2: existing assertions are a regression net.

wordtally #5's repair made its tests pass by changing what they expected.
A change may add tests freely; dropping an existing assertion the task or
review didn't ask about holds the PR for the owner.
"""

from __future__ import annotations

from typing import Any

from minions.crews.assertion_guard import (
    HOLD_LABEL,
    assertion_changes,
    may_change_tests,
    removed_assertions,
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
