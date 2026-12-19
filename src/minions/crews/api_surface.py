"""Public-API surface extraction and diffing for the engineer guard (#427).

The ts-tally PR #3 failure: a PR rewrote ``src/index.ts`` as a barrel
re-exporting from modules that did not exist, renamed the public export
``splitEqually`` to ``splitEvenly``, and its body claimed "Existing APIs
unchanged". Nothing compared the pushed tree's public surface against
the base, so the rename shipped as prose.

This module is the deterministic half of the fix. It extracts the public
exports of TypeScript/JavaScript and Go source files, resolves barrel
re-exports against the post-change tree, and diffs base vs new surface:

* ``removed`` — exports the base had that the pushed tree no longer has
  (a re-export whose target module is missing does NOT count as present).
* ``dangling`` — re-exports in the new tree whose target module does not
  exist or does not export the name. A dangling re-export is a broken
  tree regardless of what it replaced.
* ``unverifiable`` — base exports hidden behind a wildcard re-export
  whose target could not be read. Never a block on its own, but the PR
  body must not claim the API was verified unchanged while any exist.

Pure functions over file contents — no GitHub, no filesystem. The caller
(engineer crew) supplies base contents, new contents, the post-change
tree path set, and a reader for files that are not part of the change
set.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass, field

TS_EXTS: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
GO_EXTS: tuple[str, ...] = (".go",)


def is_test_path(path: str) -> bool:
    """Test files have exports, but they are not the project's public API."""
    name = path.rsplit("/", 1)[-1]
    if name.endswith("_test.go"):
        return True
    if "/__tests__/" in f"/{path}":
        return True
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem.endswith((".test", ".spec")) or name.endswith((".test.d.ts", ".spec.d.ts"))


def is_source_path(path: str) -> bool:
    """A changed file that carries public API surface (TS/JS or Go)."""
    if is_test_path(path):
        return False
    return path.endswith(TS_EXTS + GO_EXTS)


# ---------------------------------------------------------------------------
# TypeScript / JavaScript
# ---------------------------------------------------------------------------

_NAME = r"[A-Za-z_$][\w$]*"
_REEXPORT_RE = re.compile(r"export\s+(?:type\s+)?\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]")
_EXPORT_LIST_RE = re.compile(r"export\s+(?:type\s+)?\{([^}]*)\}(?!\s*from)")
_WILDCARD_RE = re.compile(r"export\s*\*\s*from\s*['\"]([^'\"]+)['\"]")
_DECL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(rf"export\s+(?:declare\s+)?(?:async\s+)?function\s*\*?\s*({_NAME})"),
    re.compile(rf"export\s+(?:declare\s+)?(?:const|let|var)\s+({_NAME})"),
    re.compile(rf"export\s+(?:declare\s+)?(?:abstract\s+)?class\s+({_NAME})"),
    re.compile(rf"export\s+interface\s+({_NAME})"),
    re.compile(rf"export\s+type\s+({_NAME})"),
    re.compile(rf"export\s+enum\s+({_NAME})"),
    re.compile(rf"export\s+namespace\s+({_NAME})"),
)


def _parse_name_list(raw: str) -> list[tuple[str, str]]:
    """``{ A, B as C, type D }`` -> [(exported, original)] pairs."""
    out: list[tuple[str, str]] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("type "):
            part = part[5:].strip()
        if " as " in part:
            original, exported = (p.strip() for p in part.split(" as ", 1))
        else:
            original = exported = part
        if exported:
            out.append((exported, original))
    return out


@dataclass
class TsExports:
    """Exports of one TS/JS file.

    ``named``: exported name -> (original name, source module or None).
    A local declaration or ``export { X }`` has source None; a barrel
    re-export ``export { X } from './m'`` has source './m' and original
    name X (or the pre-``as`` name). ``wildcards``: module specifiers of
    ``export * from '...'`` lines, whose surface is the target's.
    """

    named: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    wildcards: list[str] = field(default_factory=list)


def ts_exports(content: str) -> TsExports:
    out = TsExports()
    for m in _REEXPORT_RE.finditer(content):
        for exported, original in _parse_name_list(m.group(1)):
            out.named[exported] = (original, m.group(2))
    for m in _EXPORT_LIST_RE.finditer(content):
        for exported, original in _parse_name_list(m.group(1)):
            out.named.setdefault(exported, (original, None))
    for pattern in _DECL_RES:
        for m in pattern.finditer(content):
            out.named.setdefault(m.group(1), (m.group(1), None))
    if re.search(r"export\s+default\b", content):
        out.named.setdefault("default", ("default", None))
    out.wildcards = _WILDCARD_RE.findall(content)
    return out


# ---------------------------------------------------------------------------
# Go
# ---------------------------------------------------------------------------

_GO_TOP_RE = re.compile(r"(?m)^(?:func\s+(?:\([^)]*\)\s+)?|type\s+|var\s+|const\s+)([A-Z]\w*)")
_GO_BLOCK_RE = re.compile(r"(?ms)^(?:var|const|type)\s*\((.*?)\)")
_GO_BLOCK_NAME_RE = re.compile(r"(?m)^\s+([A-Z]\w*)")


def go_exports(content: str) -> set[str]:
    """Capitalized package-level identifiers: funcs, methods, types, vars, consts."""
    out = set(_GO_TOP_RE.findall(content))
    for block in _GO_BLOCK_RE.findall(content):
        out.update(_GO_BLOCK_NAME_RE.findall(block))
    return out


# ---------------------------------------------------------------------------
# Diff
# ---------------------------------------------------------------------------


@dataclass
class ApiSurfaceDiff:
    checked: bool = False
    removed: list[str] = field(default_factory=list)
    # Removals the approved plan explicitly calls for — set by the
    # caller (the diff itself knows nothing of plans). Reported on the
    # PR body as planned changes, never as violations.
    excused_removals: list[str] = field(default_factory=list)
    dangling: list[str] = field(default_factory=list)
    unverifiable: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    verified: list[str] = field(default_factory=list)

    @property
    def violations(self) -> list[str]:
        """Human-readable blocks: removals and dangling re-exports."""
        out = [f"public export removed or renamed: `{r}`" for r in self.removed]
        out.extend(self.dangling)
        return out


def _resolve_module(spec: str, from_path: str, tree_paths: set[str]) -> str | None:
    """Resolve a relative module specifier to a path in the tree, or None."""
    if not spec.startswith("."):
        return None  # bare specifier: an installed package, not this repo's surface
    base = posixpath.normpath(posixpath.join(posixpath.dirname(from_path), spec))
    candidates = [base]
    candidates += [base + ext for ext in TS_EXTS]
    candidates += [f"{base}/index{ext}" for ext in TS_EXTS]
    for candidate in candidates:
        if candidate in tree_paths:
            return candidate
    return None


def diff_public_api(
    *,
    changed: list[tuple[str, str | None, str]],
    tree_paths: set[str],
    read_tree_file: Callable[[str], str | None],
) -> ApiSurfaceDiff:
    """Diff the public surface of the changed files, base vs new.

    ``changed`` is (path, base content or None when the file is new,
    new content) for every changed source file. ``tree_paths`` is the
    post-change tree. ``read_tree_file`` returns a tree file's
    post-change content (used to resolve re-exports into files the PR
    does not itself change).
    """
    diff = ApiSurfaceDiff()
    ts_changed = [c for c in changed if c[0].endswith(TS_EXTS)]
    go_changed = [c for c in changed if c[0].endswith(GO_EXTS)]
    if ts_changed or go_changed:
        diff.checked = True

    new_contents = {path: new for path, _base, new in changed}

    def post_change_content(path: str) -> str | None:
        if path in new_contents:
            return new_contents[path]
        return read_tree_file(path)

    # ---- TypeScript / JavaScript -------------------------------------------
    base_surface: dict[str, str] = {}  # name -> file that exported it at base
    for path, base, _new in ts_changed:
        if base is None:
            continue
        for name in ts_exports(base).named:
            base_surface.setdefault(name, path)

    new_surface: dict[str, tuple[str, str, str | None]] = {}  # name -> (file, original, source)
    wildcard_sources: list[tuple[str, str]] = []  # (file, spec)
    for path, _base, new in ts_changed:
        exports = ts_exports(new)
        for name, (original, source) in exports.named.items():
            new_surface.setdefault(name, (path, original, source))
        wildcard_sources.extend((path, spec) for spec in exports.wildcards)

    def reexport_resolves(name: str, original: str, source: str, from_path: str) -> bool | None:
        """True: the name is really exported. False: dangling. None: bare
        package specifier — outside this repo, not ours to judge."""
        target = _resolve_module(source, from_path, tree_paths)
        if target is None:
            return None if not source.startswith(".") else False
        target_content = post_change_content(target)
        if target_content is None:
            return False
        return original in ts_exports(target_content).named

    dangling_seen: set[str] = set()
    for name, (path, original, source) in sorted(new_surface.items()):
        if source is None:
            continue
        if reexport_resolves(name, original, source, path) is False:
            message = (
                f"`{path}` re-exports `{name}` from '{source}', which does not "
                "exist in the pushed tree or does not export it"
            )
            if message not in dangling_seen:
                dangling_seen.add(message)
                diff.dangling.append(message)

    def present_in_new(name: str) -> bool | None:
        """True present, False gone, None hidden behind an unreadable wildcard."""
        entry = new_surface.get(name)
        if entry is not None:
            path, original, source = entry
            if source is None:
                return True
            resolved = reexport_resolves(name, original, source, path)
            if resolved is not None:
                return resolved
            return True  # bare package re-export: not this repo's surface to lose
        unreadable_wildcard = False
        for from_path, spec in wildcard_sources:
            target = _resolve_module(spec, from_path, tree_paths)
            target_content = post_change_content(target) if target is not None else None
            if target_content is None:
                unreadable_wildcard = True
                continue
            if name in ts_exports(target_content).named:
                return True
        if unreadable_wildcard:
            return None
        return False

    for name, path in sorted(base_surface.items()):
        present = present_in_new(name)
        label = f"{path}: {name}"
        if present is True:
            diff.verified.append(label)
        elif present is None:
            diff.unverifiable.append(label)
        else:
            diff.removed.append(label)
    for name, (path, _original, _source) in sorted(new_surface.items()):
        if name not in base_surface:
            diff.added.append(f"{path}: {name}")

    # ---- Go ------------------------------------------------------------------
    # Compare per package directory over the union of the changed files:
    # an export that moves between two changed files of one package is
    # still present; one that only existed in a changed file's base and
    # in no changed file's new content is gone (an unchanged file cannot
    # gain it, and a duplicate at base would not have compiled).
    go_dirs: dict[str, dict[str, set[str]]] = {}
    for path, base, new in go_changed:
        bucket = go_dirs.setdefault(posixpath.dirname(path), {"base": set(), "new": set()})
        if base is not None:
            bucket["base"].update(go_exports(base))
        bucket["new"].update(go_exports(new))
    for directory, bucket in sorted(go_dirs.items()):
        where = directory or "."
        for name in sorted(bucket["base"] - bucket["new"]):
            diff.removed.append(f"{where}: {name}")
        for name in sorted(bucket["base"] & bucket["new"]):
            diff.verified.append(f"{where}: {name}")
        for name in sorted(bucket["new"] - bucket["base"]):
            diff.added.append(f"{where}: {name}")

    return diff
