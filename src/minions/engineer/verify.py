"""Self-verification from the pushed code (engineer-loop D1, R13).

Before a PR may merge, the engineer states on the PR why it exists, what
changed and where, its risk, how it sits with the dossier and the working
agreements, what dependencies it adds, and which gates ran with what result.
Every line here is generated from the pushed tree, the diff and real gate
output, never from the engineer's memory of writing the change.

Three findings contradict a PR and block its merge (when the engineer loop
is on):

* **broken import**: a changed file imports a module of this repo that is not
  in the pushed tree, or a name that module does not define;
* **public export removed or renamed** (and dangling re-exports): the public
  surface diff of ``crews/api_surface.py`` (#427), now run on the pushed PR;
* **gate claim not borne out**: the PR body says tests/CI/lint pass while a
  check at the head did not succeed, or no check ran at all.

Pure functions over what the caller read from GitHub; no I/O here.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from minions.crews.api_surface import (
    TS_EXTS,
    _parse_name_list,
    _resolve_module,
    diff_public_api,
    is_test_path,
    ts_exports,
)

ContradictionKind = Literal["broken_import", "public_api", "gate_claim"]
SUCCESS = {"success", "neutral", "skipped"}
MAX_LINES = 8


@dataclass(frozen=True)
class Contradiction:
    kind: ContradictionKind
    path: str
    detail: str

    def line(self) -> str:
        where = f"`{self.path}`: " if self.path else ""
        return f"{where}{self.detail}"


@dataclass(frozen=True)
class Answer:
    key: str
    question: str
    lines: list[str]


@dataclass
class Verification:
    head_sha: str
    answers: list[Answer] = field(default_factory=list)
    contradictions: list[Contradiction] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.contradictions


@dataclass
class ChangedFile:
    path: str
    status: str  # added | modified | removed | renamed
    additions: int = 0
    deletions: int = 0
    base: str | None = None  # content at the base; None when added or unread
    head: str | None = None  # content at the head; None when removed or unread


@dataclass
class VerifyInputs:
    head_sha: str
    files: list[ChangedFile]
    tree_paths: set[str]  # the head tree
    read_head: Callable[[str], str | None]  # any head file, for import targets
    pr_body: str = ""
    checks: list[tuple[str, str | None]] = field(default_factory=list)  # (name, conclusion)
    preflight: list[tuple[str, bool]] = field(default_factory=list)  # (step, passed)
    why: list[str] = field(default_factory=list)  # task title, plan goal
    risk: tuple[str, str] = ("unknown", "")  # (level, reason)
    knowledge: list[str] = field(default_factory=list)  # dossier / learned lines on these paths
    agreements: list[str] = field(default_factory=list)
    new_dependencies: list[str] = field(default_factory=list)
    excused_removals: list[str] = field(default_factory=list)  # the plan calls for these
    aliases: dict[str, str] = field(default_factory=dict)  # "@/" -> "web/"


# ---- broken imports: Python ------------------------------------------------------


def _py_module_paths(module: str, roots: list[str]) -> list[str]:
    rel = module.replace(".", "/")
    out = []
    for root in roots:
        base = posixpath.join(root, rel) if root else rel
        out += [f"{base}.py", f"{base}/__init__.py"]
    return out


def _py_roots(tree_paths: set[str]) -> list[str]:
    roots = [""]
    if any(p.startswith("src/") for p in tree_paths):
        roots.insert(0, "src")
    return roots


def _first_party(tree_paths: set[str]) -> set[str]:
    """Top-level Python packages this repo defines."""
    out: set[str] = set()
    for p in tree_paths:
        parts = p.split("/")
        if parts[0] == "src" and len(parts) >= 3 and parts[-1] == "__init__.py":
            out.add(parts[1])
        elif len(parts) >= 2 and parts[-1] == "__init__.py":
            out.add(parts[0])
    return out


def _py_defines(content: str) -> set[str] | None:
    """Top-level names a module defines (None: unparsable, so not judged)."""
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return None
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.Import):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(a.asname or a.name for a in node.names)
        elif isinstance(node, (ast.If, ast.Try)):
            # TYPE_CHECKING blocks and optional imports: count what they bind.
            for sub in ast.walk(node):
                if isinstance(sub, (ast.FunctionDef, ast.ClassDef)):
                    names.add(sub.name)
                elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                    names.update((a.asname or a.name).split(".")[0] for a in sub.names)
                elif isinstance(sub, ast.Assign):
                    for t in sub.targets:
                        names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
    if "__getattr__" in names:
        return None  # module-level __getattr__: any name may exist
    return names


def _py_problems(f: ChangedFile, inputs: VerifyInputs) -> list[Contradiction]:
    if f.head is None:
        return []
    try:
        tree = ast.parse(f.head)
    except SyntaxError as e:
        return [
            Contradiction("broken_import", f.path, f"does not parse: {e.msg} (line {e.lineno})")
        ]
    roots = _py_roots(inputs.tree_paths)
    ours = _first_party(inputs.tree_paths)
    out: list[Contradiction] = []

    def resolve(module: str) -> str | None:
        return next((p for p in _py_module_paths(module, roots) if p in inputs.tree_paths), None)

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                pkg = posixpath.dirname(f.path)
                for _ in range(node.level - 1):
                    pkg = posixpath.dirname(pkg)
                base = posixpath.join(pkg, node.module.replace(".", "/")) if node.module else pkg
                target = next(
                    (p for p in (f"{base}.py", f"{base}/__init__.py") if p in inputs.tree_paths),
                    None,
                )
                label = "." * node.level + (node.module or "")
            else:
                if not node.module or node.module.split(".")[0] not in ours:
                    continue
                target, label = resolve(node.module), node.module
            if target is None:
                out.append(
                    Contradiction(
                        "broken_import",
                        f.path,
                        f"imports `{label}`, which is not in the pushed tree",
                    )
                )
                continue
            text = inputs.read_head(target)
            defined = _py_defines(text) if text is not None else None
            if defined is None:
                continue
            pkg_dir = posixpath.dirname(target) if target.endswith("__init__.py") else None
            for alias in node.names:
                if alias.name == "*" or alias.name in defined:
                    continue
                if pkg_dir and any(
                    p in inputs.tree_paths
                    for p in (f"{pkg_dir}/{alias.name}.py", f"{pkg_dir}/{alias.name}/__init__.py")
                ):
                    continue
                out.append(
                    Contradiction(
                        "broken_import",
                        f.path,
                        f"imports `{alias.name}` from `{label}`, which does not define it",
                    )
                )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in ours and resolve(alias.name) is None:
                    out.append(
                        Contradiction(
                            "broken_import",
                            f.path,
                            f"imports `{alias.name}`, which is not in the pushed tree",
                        )
                    )
    return out


# ---- broken imports: TypeScript / JavaScript --------------------------------------

_TS_IMPORT_RE = re.compile(
    r"""import\s+(?:type\s+)?(?:([A-Za-z_$][\w$]*)\s*,?\s*)?(?:\{([^}]*)\}|\*\s+as\s+[\w$]+)?\s*from\s*['"]([^'"]+)['"]"""
    r"""|import\s*['"]([^'"]+)['"]"""
    r"""|require\(\s*['"]([^'"]+)['"]\s*\)"""
)


def _ts_resolve(spec: str, from_path: str, inputs: VerifyInputs) -> tuple[bool, str | None]:
    """(ours, target): ours is False for a package import (not judged)."""
    for prefix, root in inputs.aliases.items():
        if spec.startswith(prefix):
            rel = posixpath.relpath(
                posixpath.join(root, spec[len(prefix) :]), posixpath.dirname(from_path) or "."
            )
            spec = rel if rel.startswith(".") else f"./{rel}"
            break
    if not spec.startswith("."):
        return False, None
    return True, _resolve_module(spec, from_path, inputs.tree_paths)


def _ts_problems(f: ChangedFile, inputs: VerifyInputs) -> list[Contradiction]:
    if f.head is None:
        return []
    out: list[Contradiction] = []
    for m in _TS_IMPORT_RE.finditer(f.head):
        default, names, spec = m.group(1), m.group(2), m.group(3) or m.group(4) or m.group(5)
        ours, target = _ts_resolve(spec, f.path, inputs)
        if not ours:
            continue
        if target is None:
            out.append(
                Contradiction(
                    "broken_import", f.path, f"imports `{spec}`, which is not in the pushed tree"
                )
            )
            continue
        if not names or not target.endswith(TS_EXTS):
            continue
        text = inputs.read_head(target)
        if text is None:
            continue
        exports = ts_exports(text)
        if exports.wildcards:
            continue  # a barrel: its surface is checked by the public-API diff
        for _exported, original in _parse_name_list(names):
            if original not in exports.named:
                out.append(
                    Contradiction(
                        "broken_import",
                        f.path,
                        f"imports `{original}` from `{spec}`, which does not export it",
                    )
                )
        if default and "default" not in exports.named and m.group(3):
            out.append(
                Contradiction(
                    "broken_import", f.path, f"imports a default from `{spec}`, which has none"
                )
            )
    return out


# ---- gate claims -------------------------------------------------------------------

_CLAIM_RE = re.compile(
    r"\b(?:all\s+)?(?:tests?|checks?|ci|lint(?:ing)?|type-?check(?:s|ing)?|build)\b[^.\n]{0,30}?"
    r"\b(?:pass(?:es|ed|ing)?|green|succeed(?:s|ed)?|clean)\b",
    re.IGNORECASE,
)


def _gate_claims(inputs: VerifyInputs) -> list[Contradiction]:
    claims = [m.group(0) for m in _CLAIM_RE.finditer(inputs.pr_body or "")]
    if not claims:
        return []
    if not inputs.checks:
        return [
            Contradiction(
                "gate_claim", "", f'the PR says "{claims[0]}", but no check ran on the pushed code'
            )
        ]
    bad = [f"{n} ({c or 'not finished'})" for n, c in inputs.checks if (c or "") not in SUCCESS]
    if bad:
        return [
            Contradiction(
                "gate_claim",
                "",
                f'the PR says "{claims[0]}", but at the head: {", ".join(bad[:5])}',
            )
        ]
    return []


# ---- the report --------------------------------------------------------------------


def _where(files: list[ChangedFile]) -> list[str]:
    dirs: dict[str, int] = {}
    for f in files:
        d = posixpath.dirname(f.path) or "(repo root)"
        dirs[d] = dirs.get(d, 0) + 1
    return [
        f"{d} ({n} file{'s' if n != 1 else ''})"
        for d, n in sorted(dirs.items(), key=lambda x: -x[1])
    ]


def verify_pr(inputs: VerifyInputs) -> Verification:
    files = inputs.files
    contradictions: list[Contradiction] = []
    for f in files:
        if f.status == "removed" or is_test_path(f.path):
            continue
        if f.path.endswith(".py"):
            contradictions += _py_problems(f, inputs)
        elif f.path.endswith(TS_EXTS):
            contradictions += _ts_problems(f, inputs)

    api = diff_public_api(
        changed=[
            (f.path, f.base, f.head)
            for f in files
            if f.head is not None and not is_test_path(f.path)
        ],
        tree_paths=inputs.tree_paths,
        read_tree_file=inputs.read_head,
    )
    for entry in api.removed:
        name = entry.rsplit(": ", 1)[-1]
        if name not in inputs.excused_removals and entry not in inputs.excused_removals:
            path = entry.split(": ", 1)[0] if ": " in entry else ""
            contradictions.append(
                Contradiction("public_api", path, f"public export removed or renamed: `{name}`")
            )
    contradictions += [Contradiction("public_api", "", d) for d in api.dangling]
    contradictions += _gate_claims(inputs)

    total_add = sum(f.additions for f in files)
    total_del = sum(f.deletions for f in files)
    changed_lines = [f"{f.path} ({f.status}, +{f.additions}/-{f.deletions})" for f in files]
    level, reason = inputs.risk
    gates = [f"{n}: {c or 'not finished'}" for n, c in inputs.checks] or [
        "No check ran on the pushed code."
    ]
    gates += [f"preflight {s}: {'passed' if ok else 'failed'}" for s, ok in inputs.preflight]
    answers = [
        Answer("why", "Why is this PR needed?", inputs.why or ["Not stated by the plan."]),
        Answer(
            "what",
            "What did I change?",
            [f"{len(files)} files, +{total_add}/-{total_del} lines.", *changed_lines[:MAX_LINES]],
        ),
        Answer("where", "Where did I change it?", _where(files)[:MAX_LINES]),
        Answer(
            "risk",
            "What is the risk, and how did I decide?",
            [f"{level}: {reason}" if reason else level],
        ),
        Answer(
            "knowledge",
            "Does it check out against the project's knowledge and dossier?",
            inputs.knowledge[:MAX_LINES] or ["Nothing on record touches these paths."],
        ),
        Answer(
            "agreements",
            "Am I violating any working agreement?",
            inputs.agreements[:MAX_LINES] or ["No working agreement applies to these paths."],
        ),
        Answer(
            "dependencies",
            "Am I introducing new dependencies?",
            inputs.new_dependencies[:MAX_LINES] or ["No."],
        ),
        Answer(
            "tests", "Did I test it: which gates ran, with what result?", gates[: MAX_LINES * 2]
        ),
    ]
    return Verification(inputs.head_sha, answers, contradictions)


MARKER = "<!-- minions:self-verification -->"


def render(v: Verification) -> str:
    """The PR comment."""
    head = (
        "✅ nothing contradicts the PR"
        if v.ok
        else f"⛔ {len(v.contradictions)} contradiction(s): this PR must not merge"
    )
    parts = [
        MARKER,
        f"### Self-verification, from the pushed code (`{v.head_sha[:7]}`)",
        head,
    ]
    if v.contradictions:
        parts.append("\n".join(f"- {c.line()}" for c in v.contradictions))
    for a in v.answers:
        parts.append(f"**{a.question}**\n" + "\n".join(f"- {ln}" for ln in a.lines))
    return "\n\n".join(parts)


# ---- new dependencies --------------------------------------------------------------

MANIFESTS = ("package.json", "pyproject.toml", "go.mod")
_REQ_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*([^#;]*)")
_PEP508_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_GO_REQ = re.compile(r"^\s*(?:require\s+)?([\w./-]+\.[\w./-]+)\s+(v[\w.+-]+)", re.MULTILINE)


def is_manifest(path: str) -> bool:
    name = posixpath.basename(path)
    return name in MANIFESTS or (name.startswith("requirements") and name.endswith(".txt"))


def _deps(path: str, text: str | None) -> dict[str, str]:
    """name -> version spec, best effort; an unparsable manifest gives {}."""
    if not text:
        return {}
    name = posixpath.basename(path)
    out: dict[str, str] = {}
    try:
        if name == "package.json":
            import json

            data = json.loads(text)
            for key in (
                "dependencies",
                "devDependencies",
                "peerDependencies",
                "optionalDependencies",
            ):
                for dep, spec in (data.get(key) or {}).items():
                    out[dep] = str(spec)
        elif name == "pyproject.toml":
            import tomllib

            data = tomllib.loads(text)
            project = data.get("project") or {}
            specs = list(project.get("dependencies") or [])
            for extra in (project.get("optional-dependencies") or {}).values():
                specs += list(extra)
            for spec in specs:
                m = _PEP508_NAME.match(spec)
                if m:
                    out[m.group(1).lower()] = spec[m.end() :].strip()
        elif name == "go.mod":
            for m in _GO_REQ.finditer(text):
                out[m.group(1)] = m.group(2)
        else:
            for line in text.splitlines():
                if line.strip().startswith(("#", "-")):
                    continue
                m = _REQ_LINE.match(line)
                if m:
                    out[m.group(1).lower()] = m.group(3).strip()
    except Exception:  # noqa: BLE001 - unparsable: nothing claimed either way
        return {}
    return out


def added_dependencies(files: list[ChangedFile]) -> list[str]:
    """New or re-versioned dependencies, as ``name spec (path, new|was …)``."""
    out: list[str] = []
    for f in files:
        if f.status == "removed" or not is_manifest(f.path):
            continue
        base, head = _deps(f.path, f.base), _deps(f.path, f.head)
        for dep, spec in sorted(head.items()):
            if dep not in base:
                out.append(f"{dep} {spec} ({f.path}, new)".replace("  ", " "))
            elif base[dep] != spec:
                out.append(f"{dep} {spec} ({f.path}, was {base[dep]})")
    return out
