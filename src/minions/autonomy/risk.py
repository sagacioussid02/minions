"""Deterministic risk floor and secret scan over a PR's changed files.

``effective_risk = max(planner label, floor)``: the floor can raise a label,
never lower it (always-busy-crew design 13.1).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from minions.initiative.policy import NEVER_CLASS_PATHS, glob_to_regex, repo_path

RISK_ORDER = {"low": 0, "medium": 1, "high": 2}
MAX_FILES = 25
MAX_LINES = 800

# Baseline protected paths: every never-class glob, so a manifest cannot loosen it.
_PROTECTED = [(cls, g, glob_to_regex(g)) for cls, gl in NEVER_CLASS_PATHS.items() for g in gl]

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("llm_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    (
        "hardcoded_credential",
        re.compile(
            r"""(?i)\b(api[_-]?key|secret|token|passwd|password)\b\s*[:=]\s*['"][^'"\s]{16,}['"]"""
        ),
    ),
]  # fmt: skip

Files = Sequence[Mapping[str, Any]]


def max_risk(a: str, b: str) -> str:
    return a if RISK_ORDER.get(a, 2) >= RISK_ORDER.get(b, 2) else b


def changed_paths(f: Mapping[str, Any]) -> list[str]:
    """Every path a changed-file record touches.

    A rename touches two paths: the destination (``filename``) and the
    source (``previous_filename``, as GitHub names it). Checking only the
    destination let a protected file be renamed away past every gate
    (Dot commercial audit Finding 1), so risk, scope and NOT checks all
    go through this helper. A deletion touches its one path, which is
    checked like any other — deleting a protected file is at least as
    strict as modifying it.
    """
    paths: list[str] = []
    for key in ("filename", "previous_filename"):
        path = str(f.get(key) or "")
        if path and path not in paths:
            paths.append(path)
    return paths


def protected_hits(files: Files, extra_globs: Sequence[str] = ()) -> list[str]:
    """Changed paths that match a protected glob, as ``path (class)``."""
    extra = [("project", g, glob_to_regex(g)) for g in extra_globs]
    hits: list[str] = []
    for f in files:
        for raw in changed_paths(f):
            path = repo_path(raw)
            for cls, _glob, rx in [*_PROTECTED, *extra]:
                if rx.match(path):
                    hits.append(f"{path} ({cls})")
                    break
    return hits


def risk_floor(
    files: Files, *, scope_mismatch: bool = False, extra_globs: Sequence[str] = ()
) -> tuple[str, list[str]]:
    """The lowest risk this diff can honestly have, and why."""
    reasons: list[str] = []
    hits = protected_hits(files, extra_globs)
    if hits:
        reasons.append(f"protected path: {hits[0]}")
    if scope_mismatch:
        reasons.append("changes outside the planned scope")
    if len(files) > MAX_FILES:
        reasons.append(f"{len(files)} files changed (more than {MAX_FILES})")
    lines = sum(int(f.get("additions") or 0) + int(f.get("deletions") or 0) for f in files)
    if lines > MAX_LINES:
        reasons.append(f"{lines} lines changed (more than {MAX_LINES})")
    if reasons:
        return "high", reasons
    source = [p for f in files for p in changed_paths(f) if not _is_test_or_doc(p)]
    dirs = {p.rsplit("/", 1)[0] if "/" in p else "" for p in source}
    if len(dirs) > 1:
        return "medium", [f"source files in {len(dirs)} directories"]
    return "low", ["tests, docs or one directory"]


def only_tests_or_docs(files: Files) -> bool:
    """True when every path the diff touches (both sides of a rename) is a
    test or a doc. Such a diff can't change what the product does, so it is
    the one kind that may crew-merge with no planned file list."""
    paths = [p for f in files for p in changed_paths(f)]
    return bool(paths) and all(_is_test_or_doc(p) for p in paths)


def _is_test_or_doc(path: str) -> bool:
    p = path.lower()
    return (
        p.startswith(("docs/", "test/", "tests/"))
        or "/tests/" in p
        or "/__tests__/" in p
        or p.endswith((".md", ".mdx", ".rst", ".txt"))
        or ".test." in p
        or ".spec." in p
        or "/test_" in p
        or p.startswith("test_")
    )


def scan_secrets(files: Files) -> tuple[list[str] | None, str | None]:
    """Pattern classes found on added lines, or ``(None, why)`` if unreadable.

    Names the class only, never the matched text. A file with no patch
    (binary or too large) cannot be read, and an unreadable diff counts as failed.
    """
    classes: list[str] = []
    for f in files:
        patch = f.get("patch")
        if patch is None:
            if int(f.get("additions") or 0) + int(f.get("deletions") or 0) == 0:
                continue  # a pure rename or mode change adds no text
            return None, f"no patch for {f.get('filename')}"
        for line in str(patch).splitlines():
            if not line.startswith("+") or line.startswith("+++"):
                continue
            for name, rx in _SECRET_PATTERNS:
                if rx.search(line) and name not in classes:
                    classes.append(name)
    return classes, None


_TEST_OR_DOC = re.compile(
    r"(^|/)(tests?|__tests__|docs?)/|(^|/)[^/]*(\.test\.|\.spec\.|_test\.)[^/]*$|\.md$"
)


def _norm(path: str) -> str:
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/")


def scope_mismatch(planned: Sequence[str] | None, files: Files | None) -> bool | None:
    """Did the PR change files its plan item never named?

    None when it cannot be told (no planned files recorded, or the PR's files
    are unreadable), which counts as unread, not as a match. A changed file is
    in scope when it is a planned path or sits under a planned directory; a
    rename must have BOTH its source and destination in scope. Tests
    and docs are allowed alongside planned code, but a PR that changes only
    tests and docs outside the plan is a mismatch.
    """
    if files is None:
        return None
    paths = [_norm(str(f)) for f in (planned or []) if _norm(str(f))]
    if not paths:
        return None
    changed = [_norm(p) for f in files for p in changed_paths(f)]
    changed = [c for c in changed if c]
    if not changed:
        return None

    def planned_hit(c: str) -> bool:
        return any(c == p or c.startswith(p + "/") or p.startswith(c + "/") for p in paths)

    code_in_plan = [c for c in changed if planned_hit(c)]
    for c in changed:
        if planned_hit(c):
            continue
        if _TEST_OR_DOC.search(c) and code_in_plan:
            continue
        return True
    return False


def _not_path_hit(entry: str, changed: str) -> bool:
    """Does a ``not_paths`` entry cover ``changed``?

    Entries are paths or directory prefixes; a trailing ``/*`` or ``**``
    is plain prefix semantics (``src/*`` forbids everything under ``src``).
    """
    e = _norm(entry)
    if e.endswith("/**"):
        e = e[:-3]
    elif e.endswith("/*"):
        e = e[:-2]
    e = e.strip("/")
    if not e:
        return False
    return changed == e or changed.startswith(e + "/")


def not_violations(
    work_order: Mapping[str, Any] | None,
    files: Files | None,
    removed: Sequence[str] | None = None,
) -> list[str]:
    """The work order's NOT lines this diff crosses (work-orders D6).

    ``work_order`` is the task's ``payload["work_order"]`` dict (or None:
    no order, no violations — behaviour is exactly as before). ``removed``
    is the ``removed`` list of an ``ApiSurfaceDiff`` (``"path: Name"``
    entries; a rename shows up as a removal of the old name), or None when
    no API diff is available at the call site — then the symbol half is
    skipped, never guessed. Each violation names the NOT entry hit.
    """
    if not work_order:
        return []
    out: list[str] = []
    not_paths = work_order.get("not_paths")
    if isinstance(not_paths, list) and files:
        changed = [_norm(p) for f in files for p in changed_paths(f)]
        for entry in not_paths:
            entry = str(entry)
            if any(c and _not_path_hit(entry, c) for c in changed):
                out.append(f"outside the work order: touched not_paths entry '{entry}'")
    not_symbols = work_order.get("not_symbols")
    if isinstance(not_symbols, list) and removed:
        removed_names = {r.rsplit(":", 1)[-1].strip() for r in removed if str(r).strip()}
        for symbol in not_symbols:
            symbol = str(symbol)
            if symbol in removed_names:
                out.append(
                    f"outside the work order: removed or renamed not_symbols entry '{symbol}'"
                )
    return out
