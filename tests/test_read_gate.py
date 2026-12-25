"""Beta design rule 3: the engineer never rewrites a file it hasn't read whole.

go-tally's first build (Dec 21) edited tally.go from an anchor the model had
never seen, and context files are cut at a few thousand characters, so a
whole-file "update" of a long README dropped its tail. These tests pin the
gate that runs after the model answers and before anything is pushed.
"""

from __future__ import annotations

from typing import Any

from minions.crews import engineer
from minions.crews.engineer import (
    MAX_FULL_READ_CHARS,
    EngineerOutput,
    FilePatch,
    _run_read_gate,
    _shown_in_full,
    unread_updates,
)

TREE = ["go.mod", "tally.go", "tally_test.go", "README.md"]


class _GH:
    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    def list_files(self, *, branch: str) -> list[str]:
        return list(self.files)

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self.files.get(path)


def _out(*paths: str, read: list[str] | None) -> EngineerOutput:
    return EngineerOutput(
        pr_title="fix: x",
        pr_body="b",
        files=[FilePatch(path=p, content="new", operation="update") for p in paths],
        read_in_full=read,
    )


def test_an_existing_file_not_read_whole_is_flagged_whatever_its_label() -> None:
    out = EngineerOutput(
        pr_title="t",
        pr_body="b",
        files=[
            FilePatch(path="tally.go", content="x", operation="create"),
            FilePatch(path="new_test.go", content="x", operation="create"),
            FilePatch(path="go.mod", content="x", operation="update"),
        ],
        read_in_full=["go.mod"],
    )
    assert unread_updates(out, set(TREE)) == ["tally.go"]


def test_outputs_not_built_from_a_prompt_are_not_checked() -> None:
    assert unread_updates(_out("tally.go", read=None), set(TREE)) == []


def test_a_truncated_file_does_not_count_as_read() -> None:
    files = [("README.md", "intro\n\n[... truncated]\n"), ("tally.go", "package tally\n")]
    assert _shown_in_full(files) == {"tally.go"}


def test_the_gate_shows_the_file_whole_and_asks_once_more() -> None:
    engineer._READ_WHOLE.set(())
    gh = _GH({p: f"// {p}\n" for p in TREE})
    seen: list[list[tuple[str, str]]] = []

    def retry(extra: list[tuple[str, str]]) -> EngineerOutput:
        seen.append(extra)
        return _out("tally.go", read=["tally.go"])

    out, skip = _run_read_gate(
        output=_out("tally.go", read=["go.mod"]), github=gh, base_branch="main", retry=retry
    )

    assert skip is None
    assert seen == [[("tally.go", "// tally.go\n")]]
    assert out.read_in_full == ["tally.go"]
    # Later retries in the same run see the file too.
    assert dict(engineer._READ_WHOLE.get()) == {"tally.go": "// tally.go\n"}


def test_still_unread_after_the_retry_stops_the_run() -> None:
    engineer._READ_WHOLE.set(())
    gh = _GH(dict.fromkeys(TREE, "x"))
    out, skip = _run_read_gate(
        output=_out("tally.go", read=[]),
        github=gh,
        base_branch="main",
        retry=lambda _extra: _out("README.md", read=["tally.go"]),
    )
    assert skip is not None and "README.md" in skip and "nothing was pushed" in skip


def test_a_file_too_long_to_show_whole_is_refused_without_a_retry() -> None:
    engineer._READ_WHOLE.set(())
    gh = _GH({"README.md": "x" * (MAX_FULL_READ_CHARS + 1), "go.mod": "m"})
    calls: list[Any] = []

    out, skip = _run_read_gate(
        output=_out("README.md", read=[]),
        github=gh,
        base_branch="main",
        retry=lambda extra: calls.append(extra) or _out(read=[]),
    )
    assert skip is not None and "too long" in skip
    assert calls == []


def test_an_output_that_read_everything_passes_untouched() -> None:
    gh = _GH(dict.fromkeys(TREE, "x"))
    first = _out("tally.go", read=["tally.go"])
    out, skip = _run_read_gate(
        output=first, github=gh, base_branch="main", retry=lambda _e: _out(read=[])
    )
    assert skip is None and out is first
