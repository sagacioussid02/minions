"""Doc examples may only import what the code exports (beta design rule 5, R7).

ts-tally #4 (Dec 17): the crew's README example did
``import { splitEvenly, netBalances } from 'ts-tally'``. The package exports
``splitEqually``, not ``splitEvenly``, and both crew reviewers approved it
with "math and API references verified correct". A user copying the
example would get a compile error.

This check reads the fenced code blocks of every changed doc file and, for
each import from the project's own package, asks whether the package entry
point (as it will be after the merge) exports that name. It is deliberately
narrow: only imports from the project itself, only names, so a passing
check never needs a judgement call.

Pure: the caller passes ``read(path)``, which returns a file's content after
the merge (the PR's version if the PR changes it), or None.

Go (Dec 25, go-tally #4): the crew's README example called
``tally.FormatMoney``, which the package does not have, and both reviewers
approved it. A Go example names a package's identifiers as ``pkg.Name``, so
for Go the check reads every exported ``pkg.Name`` in a ``go`` block where
``pkg`` is this module's package (imported, or the root package when the
block imports nothing) and asks whether that package declares ``Name``. It
needs the file list (``list_files``) to read a package's files; without one
Go is not checked.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Protocol


class _Patch(Protocol):
    path: str
    content: str


Read = Callable[[str], str | None]
ListFiles = Callable[[], list[str] | None]

_DOC_SUFFIXES = (".md", ".mdx", ".rst", ".markdown")
_FENCE = re.compile(r"^```\s*([A-Za-z0-9_+-]*)[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)
_TS_LANGS = {"ts", "typescript", "js", "javascript", "tsx", "jsx", "mjs", ""}
_PY_LANGS = {"py", "python", "python3", "pycon", ""}
_GO_LANGS = {"go", "golang"}

_TS_IMPORT = re.compile(
    r"\bimport\s+(?:type\s+)?\{([^}]*)\}\s+from\s+['\"]([^'\"]+)['\"]", re.MULTILINE
)
_PY_IMPORT = re.compile(r"^\s*from\s+([A-Za-z_][\w.]*)\s+import\s+([^\n#]+)", re.MULTILINE)


def _ts_exports(source: str) -> set[str]:
    names = set(
        re.findall(
            r"\bexport\s+(?:declare\s+)?(?:default\s+)?(?:async\s+)?"
            r"(?:function\*?|const|let|var|class|interface|type|enum|abstract\s+class)\s+"
            r"([A-Za-z_$][\w$]*)",
            source,
        )
    )
    for block in re.findall(r"\bexport\s+(?:type\s+)?\{([^}]*)\}", source):
        for part in block.split(","):
            part = part.strip()
            if not part:
                continue
            # "a as b" exports b
            names.add(part.split(" as ")[-1].strip())
    return names


def _ts_reexports_all(source: str) -> list[str]:
    return re.findall(r"\bexport\s+\*\s+from\s+['\"]([^'\"]+)['\"]", source)


def _py_defines(source: str) -> set[str]:
    names = set(re.findall(r"^(?:async\s+)?def\s+([A-Za-z_]\w*)", source, re.MULTILINE))
    names |= set(re.findall(r"^class\s+([A-Za-z_]\w*)", source, re.MULTILINE))
    names |= set(re.findall(r"^([A-Za-z_]\w*)\s*(?::[^=\n]*)?=", source, re.MULTILINE))
    for line in re.findall(r"^\s*from\s+[.\w]+\s+import\s+([^\n#]+)", source, re.MULTILINE):
        for part in line.strip("() ").split(","):
            part = part.strip().strip("()")
            if part:
                names.add(part.split(" as ")[-1].strip())
    return names


def _package_json(read: Read) -> dict[str, object]:
    raw = read("package.json")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _ts_entry_candidates(pkg: dict[str, object]) -> list[str]:
    out: list[str] = []
    for key in ("types", "typings", "source", "module", "main"):
        value = pkg.get(key)
        if isinstance(value, str) and value:
            out.append(value.lstrip("./"))
    out += ["src/index.ts", "src/index.tsx", "index.ts", "src/index.js", "index.js"]
    # A built path (dist/index.js) maps back to its source.
    mapped = []
    for p in out:
        m = re.match(r"(?:dist|lib|build)/(.+)\.(?:d\.ts|js|mjs|cjs)$", p)
        if m:
            mapped += [f"src/{m.group(1)}.ts", f"src/{m.group(1)}.tsx"]
    return mapped + out


def _resolve_ts(read: Read, path: str) -> str | None:
    if path.endswith((".ts", ".tsx", ".js", ".mjs", ".d.ts")):
        content = read(path)
        if content is not None:
            return content
        stem = re.sub(r"\.(?:d\.ts|js|mjs)$", "", path)
        for ext in (".ts", ".tsx"):
            content = read(stem + ext)
            if content is not None:
                return content
        return None
    for ext in (".ts", ".tsx", ".js", "/index.ts", "/index.js"):
        content = read(path + ext)
        if content is not None:
            return content
    return None


def _ts_exported_names(read: Read, entry_path: str, depth: int = 0) -> set[str] | None:
    source = _resolve_ts(read, entry_path)
    if source is None:
        return None
    names = _ts_exports(source)
    if depth < 3:
        base = entry_path.rsplit("/", 1)[0] if "/" in entry_path else ""
        for rel in _ts_reexports_all(source):
            if not rel.startswith("."):
                continue
            target = _normalize(f"{base}/{rel}" if base else rel)
            more = _ts_exported_names(read, target, depth + 1)
            if more:
                names |= more
    return names


def _normalize(path: str) -> str:
    parts: list[str] = []
    for p in path.split("/"):
        if p in ("", "."):
            continue
        if p == ".." and parts:
            parts.pop()
        else:
            parts.append(p)
    return "/".join(parts)


_GO_MODULE = re.compile(r"^\s*module\s+(\S+)", re.MULTILINE)
_GO_PACKAGE = re.compile(r"^\s*package\s+([A-Za-z_]\w*)", re.MULTILINE)
_GO_IMPORT_ONE = re.compile(r'^\s*import\s+(?:([A-Za-z_]\w*|\.|_)\s+)?"([^"]+)"', re.MULTILINE)
_GO_IMPORT_BLOCK = re.compile(r"^\s*import\s*\(([^)]*)\)", re.MULTILINE | re.DOTALL)
_GO_SPEC = re.compile(r'^\s*(?:([A-Za-z_]\w*|\.|_)\s+)?"([^"]+)"', re.MULTILINE)
_GO_TOP = re.compile(
    r"^(?:func\s+([A-Za-z_]\w*)\s*[\[(]|type\s+([A-Za-z_]\w*)\b|(?:var|const)\s+([A-Za-z_]\w*)\b)",
    re.MULTILINE,
)
_GO_GROUP = re.compile(r"^(?:var|const|type)\s*\((.*?)^\)", re.MULTILINE | re.DOTALL)


def _strip_go_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", " ", source, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", source)


def _go_declared(source: str) -> set[str]:
    source = _strip_go_comments(source)
    names = {n for m in _GO_TOP.findall(source) for n in m if n}
    for body in _GO_GROUP.findall(source):
        names |= set(re.findall(r"^\s*([A-Za-z_]\w*)", body, re.MULTILINE))
    return names


def _go_package(read: Read, files: list[str], directory: str) -> tuple[str, set[str]] | None:
    """(package name, declared names) for the Go package in ``directory``."""
    name: str | None = None
    declared: set[str] = set()
    found = False
    for path in files:
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        if parent != directory or not path.endswith(".go") or path.endswith("_test.go"):
            continue
        source = read(path)
        if source is None:
            return None  # one unreadable file: the package is unknown
        found = True
        m = _GO_PACKAGE.search(_strip_go_comments(source))
        if m and name is None:
            name = m.group(1)
        declared |= _go_declared(source)
    if not found or name is None:
        return None
    return name, declared


def _go_imports(code: str) -> list[tuple[str | None, str]]:
    out = [(a or None, p) for a, p in _GO_IMPORT_ONE.findall(code)]
    for block in _GO_IMPORT_BLOCK.findall(code):
        out += [(a or None, p) for a, p in _GO_SPEC.findall(block)]
    return out


def _go_violations(
    blocks: list[tuple[str, str, str]], read: Read, list_files: ListFiles | None
) -> list[str]:
    go_blocks = [(p, c) for p, lang, c in blocks if lang in _GO_LANGS]
    if not go_blocks or list_files is None:
        return []
    mod_text = read("go.mod")
    mod = _GO_MODULE.search(mod_text or "")
    files = list_files()
    if mod is None or not files:
        return []
    module = mod.group(1)
    packages: dict[str, tuple[str, set[str]] | None] = {}

    def package(directory: str) -> tuple[str, set[str]] | None:
        if directory not in packages:
            packages[directory] = _go_package(read, files, directory)
        return packages[directory]

    out: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for path, code in go_blocks:
        bound: dict[str, tuple[str, set[str], str]] = {}
        imports = _go_imports(code)
        for alias, imp in imports:
            if imp != module and not imp.startswith(module + "/"):
                continue
            if alias in (".", "_"):
                continue
            directory = imp[len(module) :].strip("/")
            pkg = package(directory)
            if pkg is None:
                continue
            bound[alias or pkg[0]] = (pkg[0], pkg[1], directory or "the repo root")
        if not imports:
            root = package("")
            if root is not None:
                bound[root[0]] = (root[0], root[1], "the repo root")
        body = _strip_go_comments(code)
        for ident, (pkg_name, declared, where) in bound.items():
            for name in re.findall(rf"(?<![\w.]){re.escape(ident)}\.([A-Z]\w*)", body):
                key = (path, ident, name)
                if name in declared or key in seen:
                    continue
                seen.add(key)
                out.append(
                    f"`{path}`'s example uses `{ident}.{name}`, but package `{pkg_name}` "
                    f"({where}) does not declare `{name}`"
                )
    return out


def _doc_blocks(files: Iterable[_Patch]) -> list[tuple[str, str, str]]:
    out = []
    for f in files:
        if not f.path.lower().endswith(_DOC_SUFFIXES):
            continue
        for m in _FENCE.finditer(f.content):
            out.append((f.path, m.group(1).lower(), m.group(2)))
    return out


def doc_example_violations(
    files: Sequence[_Patch], read: Read, list_files: ListFiles | None = None
) -> list[str]:
    """Imports in changed doc examples that the project doesn't export."""
    blocks = _doc_blocks(files)
    if not blocks:
        return []
    out: list[str] = _go_violations(blocks, read, list_files)
    seen: set[tuple[str, str]] = set()

    pkg = _package_json(read)
    pkg_name = pkg.get("name") if isinstance(pkg.get("name"), str) else None
    ts_names: set[str] | None = None
    ts_entry: str | None = None
    if pkg_name:
        for candidate in _ts_entry_candidates(pkg):
            ts_names = _ts_exported_names(read, candidate)
            if ts_names is not None:
                ts_entry = candidate
                break

    for path, lang, code in blocks:
        if pkg_name and ts_names is not None and lang in _TS_LANGS:
            for names, module in _TS_IMPORT.findall(code):
                if module != pkg_name:
                    continue
                for raw in names.split(","):
                    name = raw.strip().split(" as ")[0].strip()
                    if name.startswith("type "):
                        name = name[5:].strip()
                    if not name or name in ts_names or (path, name) in seen:
                        continue
                    seen.add((path, name))
                    out.append(
                        f"`{path}`'s example imports `{name}` from `{pkg_name}`, "
                        f"but `{ts_entry}` does not export it"
                    )
        if lang in _PY_LANGS:
            for module, names in _PY_IMPORT.findall(code):
                module_path = module.replace(".", "/")
                source = None
                where = None
                for candidate in (
                    f"src/{module_path}/__init__.py",
                    f"{module_path}/__init__.py",
                    f"src/{module_path}.py",
                    f"{module_path}.py",
                ):
                    source = read(candidate)
                    if source is not None:
                        where = candidate
                        break
                if source is None or where is None:
                    continue  # not this project's module: out of scope
                defined = _py_defines(source)
                package_dir = where.rsplit("/", 1)[0] if where.endswith("__init__.py") else None
                for raw in names.strip("() ").split(","):
                    name = raw.strip().split(" as ")[0].strip()
                    if not name or name == "*" or name in defined or (path, name) in seen:
                        continue
                    if package_dir is not None and (
                        read(f"{package_dir}/{name}.py") is not None
                        or read(f"{package_dir}/{name}/__init__.py") is not None
                    ):
                        continue  # a submodule
                    seen.add((path, name))
                    out.append(
                        f"`{path}`'s example imports `{name}` from `{module}`, "
                        f"but `{where}` does not define it"
                    )
    return out
