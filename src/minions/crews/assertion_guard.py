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

# Skip markers, per stack (design D1 plus the accepted red-team additions
# `.only(`, `.todo(`, `.skipIf(`, `.fails(` for TS/JS). Like assertions,
# these are matched stack-agnostically: the patterns are distinct enough
# that one combined regex serves every stack.
_SKIP_MARKER = re.compile(
    r"\.skip\s*\("  # TS/JS .skip(, pytest.skip(, unittest .skip(
    r"|\bxit\s*\("
    r"|\bxdescribe\s*\("
    r"|\bxtest\s*\("
    r"|\.only\s*\("  # red-team: focuses one test, silencing the rest
    r"|\.todo\s*\("  # red-team
    r"|\.skipIf\s*\("  # red-team
    r"|\.fails\s*\("  # red-team
    r"|\bpytest\.mark\.skip\w*"
    r"|\bpytest\.mark\.xfail\b"
    r"|\bpytest\.skip\s*\("
    r"|\bunittest\.skip\w*"
    r"|\.skipTest\s*\("
    r"|\bt\.Skip\w*\s*\("  # Go t.Skip / t.Skipf / t.SkipNow
)

# Test-case definitions, per stack: the captured group is the test's name.
_TEST_DEF = (
    re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\("),  # Python
    re.compile(r"""\b(?:it|test|describe)\s*\(\s*(['"`])(.+?)\1"""),  # TS/JS, by name
    re.compile(r"^\s*func\s+(Test\w*)\s*\("),  # Go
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


def _skip_marker_lines(text: str) -> Counter[str]:
    return Counter(
        line.strip() for line in text.splitlines() if line.strip() and _SKIP_MARKER.search(line)
    )


def added_skip_markers(base: str, new: str) -> list[str]:
    """Skip-marker lines in ``new`` beyond their count in ``base``."""
    added = _skip_marker_lines(new) - _skip_marker_lines(base)
    out: list[str] = []
    for line, n in added.items():
        out.extend([line] * n)
    return out


def _test_names(text: str) -> Counter[str]:
    names: Counter[str] = Counter()
    for line in text.splitlines():
        for pattern in _TEST_DEF:
            m = pattern.search(line)
            if m:
                names[m.group(m.lastindex or 1)] += 1
                break
    return names


def removed_tests(base: str, new: str) -> list[str]:
    """Test-case definition names in ``base`` that ``new`` no longer has."""
    gone = _test_names(base) - _test_names(new)
    out: list[str] = []
    for name, n in gone.items():
        out.extend([name] * n)
    return out


def combined_findings(
    files: Iterable[tuple[str, str]], read_base: Callable[[str], str | None]
) -> list[str]:
    """All test-diff findings for a change set, each naming its kind.

    Combines ``removed_assertions``, ``added_skip_markers`` and
    ``removed_tests`` over the existing test files in ``files``
    ((path, new content); ``read_base`` yields the base content or None).
    Each finding is ``path: <kind>: <detail>`` where the kind is one of
    ``assertion removed``, ``skip marker added`` or ``test removed``.
    """
    found: list[str] = []
    for path, content in files:
        if not is_test_path(path):
            continue
        base = read_base(path)
        if not base:
            continue
        found.extend(
            f"{path}: assertion removed: {line}" for line in removed_assertions(base, content)
        )
        found.extend(
            f"{path}: skip marker added: {line}" for line in added_skip_markers(base, content)
        )
        found.extend(f"{path}: test removed: {name}" for name in removed_tests(base, content))
    return found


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
        "⏸️ **Held for your approval: existing tests changed**\n\n"
        "This change removes or rewrites assertions that were already in the "
        "tests, and neither the task nor the review asked for that. The old "
        "expectations may have been right, so this pull request won't be merged "
        "automatically.\n\n"
        f"{lines}{tail}\n\n"
        "Merge it if the new expectations are correct, or request changes."
    )


__all__ = [
    "HOLD_LABEL",
    "added_skip_markers",
    "assertion_changes",
    "hold_comment",
    "may_change_tests",
    "removed_assertions",
    "removed_tests",
    "combined_findings",
]
