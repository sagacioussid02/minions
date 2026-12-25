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
PY_EXTS: tuple[str, ...] = (".py",)


def is_test_path(path: str) -> bool:
    """Test files have exports, but they are not the project's public API."""
    name = path.rsplit("/", 1)[-1]
    if name.endswith("_test.go"):
        return True
    if name.endswith(".py") and (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or "/tests/" in f"/{path}"
        or "/test/" in f"/{path}"
    ):
        return True
    if "/__tests__/" in f"/{path}":
        return True
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem.endswith((".test", ".spec")) or name.endswith((".test.d.ts", ".spec.d.ts"))


# Test configuration files: deleting one can silence a suite as surely
# as deleting the tests themselves, so the deleted-file hold (claims
# task 2, red-team adaptation) treats them as test paths. Mechanical,
# by filename only — a pyproject.toml counts whether or not it carried
# a [tool.pytest] section, and package.json does not count (its test
# script / jest key are contents, not a path).
_TEST_CONFIG_NAMES = frozenset({"pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"})
_TEST_CONFIG_PREFIXES = ("vitest.config.", "jest.config.")


def is_test_config_path(path: str) -> bool:
    """A test runner's config file, by filename."""
    name = path.rsplit("/", 1)[-1]
    return name in _TEST_CONFIG_NAMES or name.startswith(_TEST_CONFIG_PREFIXES)


def is_test_related_path(path: str) -> bool:
    """A test file (``is_test_path``) or a test configuration file."""
    return is_test_path(path) or is_test_config_path(path)


def is_source_path(path: str) -> bool:
    """A changed file that carries public API surface (TS/JS, Go or Python).

    Python was missing (first-user test B2): a PR that changed
    ``def main(argv: list[str] | None = None) -> int`` to ``def main()``
    got "Public API: no source files changed; nothing to compare."
    """
    if is_test_path(path):
        return False
    return path.endswith(TS_EXTS + GO_EXTS + PY_EXTS)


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
    # Exports still present whose call signature changed in a way that
    # breaks an existing caller (Python): "path: name: old -> new".
    changed: list[str] = field(default_factory=list)
    excused_changes: list[str] = field(default_factory=list)

    @property
    def violations(self) -> list[str]:
        """Human-readable blocks: removals, breaking signature changes and
        dangling re-exports."""
        out = [f"public export removed or renamed: `{r}`" for r in self.removed]
        out.extend(f"public signature changed incompatibly: `{c}`" for c in self.changed)
        out.extend(self.dangling)
        return out


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PySignature:
    """The caller-visible shape of a public Python function."""

    positional: tuple[tuple[str, bool], ...]  # (name, has_default), incl. pos-only
    kwonly: tuple[tuple[str, bool], ...]
    varargs: bool
    varkw: bool
    returns: str | None

    def render(self) -> str:
        parts = [n + ("=…" if d else "") for n, d in self.positional]
        if self.varargs:
            parts.append("*args")
        elif self.kwonly:
            parts.append("*")
        parts.extend(n + ("=…" if d else "") for n, d in self.kwonly)
        if self.varkw:
            parts.append("**kwargs")
        ret = f" -> {self.returns}" if self.returns else ""
        return f"({', '.join(parts)}){ret}"


def _py_signature(node: object) -> PySignature:
    import ast

    assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    a = node.args
    positional = [*a.posonlyargs, *a.args]
    n_defaults = len(a.defaults)
    pos = tuple((arg.arg, i >= len(positional) - n_defaults) for i, arg in enumerate(positional))
    kw = tuple(
        (arg.arg, default is not None)
        for arg, default in zip(a.kwonlyargs, a.kw_defaults, strict=True)
    )
    returns = ast.unparse(node.returns) if node.returns is not None else None
    return PySignature(
        positional=pos,
        kwonly=kw,
        varargs=a.vararg is not None,
        varkw=a.kwarg is not None,
        returns=returns,
    )


def py_exports(content: str, *, package_init: bool = False) -> dict[str, PySignature | None] | None:
    """Public top-level names of a Python module: functions (with their
    signature), classes and ``__all__`` names (signature None).

    Returns None when the module does not parse — the caller treats that
    as unchecked, not clean.
    """
    import ast

    try:
        tree = ast.parse(content)
    except SyntaxError:
        return None
    out: dict[str, PySignature | None] = {}
    explicit: list[str] | None = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if not node.name.startswith("_"):
                out[node.name] = _py_signature(node)
        elif isinstance(node, ast.ClassDef):
            if not node.name.startswith("_"):
                out[node.name] = None
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    with_names = getattr(node.value, "elts", None) or []
                    explicit = [
                        e.value
                        for e in with_names
                        if isinstance(e, ast.Constant) and isinstance(e.value, str)
                    ]
        elif package_init and isinstance(node, ast.ImportFrom) and node.module:
            # ``from pkg.mod import name`` in a package __init__ is a
            # re-export the package's users import from.
            for alias in node.names:
                name = alias.asname or alias.name
                if not name.startswith("_") and name != "*":
                    out.setdefault(name, None)
    if explicit is not None:
        for name in explicit:
            out.setdefault(name, None)
    return out


def py_signature_breaks(old: PySignature, new: PySignature) -> list[str]:
    """Why ``new`` breaks a caller written against ``old`` (empty: it does not)."""
    reasons: list[str] = []
    new_pos = dict(new.positional)
    new_kw = dict(new.kwonly)
    for idx, (name, has_default) in enumerate(old.positional):
        if name in new_pos:
            new_idx = [n for n, _ in new.positional].index(name)
            if new_idx != idx and not new.varargs:
                reasons.append(f"parameter `{name}` moved position")
            if has_default and not new_pos[name]:
                reasons.append(f"parameter `{name}` lost its default")
        elif name in new_kw:
            reasons.append(f"parameter `{name}` became keyword-only")
        elif not new.varargs and not new.varkw:
            reasons.append(f"parameter `{name}` removed")
    for name, has_default in old.kwonly:
        if name in new_kw:
            if has_default and not new_kw[name]:
                reasons.append(f"parameter `{name}` lost its default")
        elif name not in new_pos and not new.varkw:
            reasons.append(f"parameter `{name}` removed")
    old_names = {n for n, _ in old.positional} | {n for n, _ in old.kwonly}
    for name, has_default in [*new.positional, *new.kwonly]:
        if name not in old_names and not has_default:
            reasons.append(f"new required parameter `{name}`")
    if old.varargs and not new.varargs:
        reasons.append("no longer accepts *args")
    if old.varkw and not new.varkw:
        reasons.append("no longer accepts **kwargs")
    if old.returns is not None and new.returns != old.returns:
        reasons.append(f"return type `{old.returns}` -> `{new.returns or 'unannotated'}`")
    return reasons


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
    py_changed = [c for c in changed if c[0].endswith(PY_EXTS)]
    if ts_changed or go_changed or py_changed:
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

    # ---- Python ------------------------------------------------------------
    # Per module: a public name the base module had must still be there,
    # and a function's signature must still accept every call the base
    # signature accepted. A module that does not parse is unverifiable.
    for path, base, new in py_changed:
        init = path.endswith("__init__.py")
        if base is None:
            created = py_exports(new, package_init=init) or {}
            diff.added.extend(f"{path}: {n}" for n in sorted(created))
            continue
        base_names = py_exports(base, package_init=init)
        new_names = py_exports(new, package_init=init)
        if base_names is None:
            continue
        if new_names is None:
            diff.unverifiable.extend(f"{path}: {n}" for n in sorted(base_names))
            continue
        for name, old_sig in sorted(base_names.items()):
            if name not in new_names:
                diff.removed.append(f"{path}: {name}")
                continue
            new_sig = new_names[name]
            if old_sig is not None and new_sig is not None:
                breaks = py_signature_breaks(old_sig, new_sig)
                if breaks:
                    diff.changed.append(
                        f"{path}: {name}{old_sig.render()} -> {name}{new_sig.render()} "
                        f"({'; '.join(breaks)})"
                    )
                    continue
            diff.verified.append(f"{path}: {name}")
        for name in sorted(set(new_names) - set(base_names)):
            diff.added.append(f"{path}: {name}")

    return diff
