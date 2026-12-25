"""Existing assertions are a regression net (beta design rule 2).

wordtally #5's repair made its tests pass by changing what they expected.
An engineer run may add tests freely, but when it edits an existing test
file and an assertion that was there is gone, the change is held for the
owner's approval unless the task or the review asked for test changes.
"Held" means the PR carries ``minions:needs-approval`` (so no autonomous
merge) and a comment names each assertion that changed.

Pure functions; the engineer crew wires them in.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable

from minions.crews.api_surface import is_test_path

HOLD_LABEL = "minions:needs-approval"
MAX_LISTED = 12

_ASSERTION = re.compile(
    r"\bassert\w*\b"  # Python assert, assertEqual, Go assert.Equal
    r"|\bpytest\.raises\b"
    r"|\bexpect\s*\("  # vitest / jest
    r"|\.to(?:Be|Equal|StrictEqual|Throw|Match|Contain|HaveLength)\w*\s*\("
    r"|\bt\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\b"  # Go testing
    r"|\brequire\.\w+\s*\("
    r"|\breflect\.DeepEqual\b"
)

# The task or review asks for test changes in so many words.
_ALLOWS = re.compile(
    r"\b(?:update|change|fix|rewrite|correct|adjust|replace|remove|delete|relax|tighten)\w*\b"
    r"[^.\n]{0,60}\b(?:tests?|assertions?|expectations?|expected (?:value|output)s?)\b"
    r"|\b(?:tests?|assertions?|expectations?|expected (?:values?|outputs?|results?))\b"
    r"[^.\n]{0,40}\b(?:is|are|was|were) "
    r"(?:wrong|incorrect|outdated|stale)\b",
    re.IGNORECASE,
)


def _assertion_lines(text: str) -> Counter[str]:
    return Counter(
        line.strip() for line in text.splitlines() if line.strip() and _ASSERTION.search(line)
    )


def removed_assertions(base: str, new: str) -> list[str]:
    """Assertion lines in ``base`` that ``new`` no longer has (by count)."""
    gone = _assertion_lines(base) - _assertion_lines(new)
    out: list[str] = []
    for line, n in gone.items():
        out.extend([line] * n)
    return out


def assertion_changes(
    files: Iterable[tuple[str, str]], read_base: Callable[[str], str | None]
) -> list[str]:
    """``path: line`` for every existing assertion the change set drops.

    ``files`` is (path, new content). A file with no base (a new file) or
    that isn't a test file is skipped.
    """
    found: list[str] = []
    for path, content in files:
        if not is_test_path(path):
            continue
        base = read_base(path)
        if not base:
            continue
        found.extend(f"{path}: {line}" for line in removed_assertions(base, content))
    return found


def may_change_tests(*texts: str) -> bool:
    """True when the task or review explicitly asks for test changes."""
    return any(_ALLOWS.search(t) for t in texts if t)


def hold_comment(changes: list[str]) -> str:
    shown = changes[:MAX_LISTED]
    more = len(changes) - len(shown)
    lines = "\n".join(f"- `{c}`" for c in shown)
    tail = f"\n- and {more} more" if more > 0 else ""
    return (
        "⏸️ **Held for your approval: existing test assertions changed**\n\n"
        "This change removes or rewrites assertions that were already in the "
        "tests, and neither the task nor the review asked for that. The old "
        "expectations may have been right, so this pull request won't be merged "
        "automatically.\n\n"
        f"{lines}{tail}\n\n"
        "Merge it if the new expectations are correct, or request changes."
    )


__all__ = [
    "HOLD_LABEL",
    "assertion_changes",
    "hold_comment",
    "removed_assertions",
    "may_change_tests",
]
