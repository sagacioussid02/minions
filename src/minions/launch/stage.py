"""Stage classifier: is a project a fresh start or a POC-ready repo?

Deterministic, no LLM call (always-busy-crew design section 4). Seven yes/no
signals; 4 or more is ``poc_ready``, 2 or fewer ``fresh``, 3 ``unknown``. An
unreadable signal counts as not met and says so in its detail.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Stage = Literal["fresh", "poc_ready", "unknown"]

POC_READY_AT = 4
FRESH_AT = 2
MIN_COMMITS = 20
MIN_SOURCE_LINES = 500

SIGNALS = (
    "runnable_entrypoint",
    "tests",
    "ci",
    "deploy",
    "commits",
    "readme_run_instructions",
    "source_size",
)

_SKIP_DIRS = frozenset(
    {"node_modules", ".venv", "venv", "__pycache__", ".git", ".next", "dist", "build",
     "coverage", "target", ".turbo", ".cache", ".pytest_cache", ".mypy_cache"}
)  # fmt: skip
_SOURCE_EXTS = frozenset(
    {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".rb", ".java", ".kt",
     ".swift", ".c", ".cpp", ".cs", ".vue", ".svelte"}
)  # fmt: skip
_ENTRYPOINT_FILES = ("__main__.py", "main.py", "app.py", "manage.py", "main.go", "server.js",
                     "index.js", "server.ts", "main.rs")  # fmt: skip
_DEPLOY_FILES = ("vercel.json", "netlify.toml", "fly.toml", "render.yaml", "Procfile",
                 "amplify.yml", "Dockerfile", "app.yaml", "railway.json")  # fmt: skip
_RUN_RX = re.compile(
    r"(?im)^#{1,4}\s*(getting started|quick ?start|usage|running|run|install(ation)?|development)\b"
    r"|```[a-z]*\n\s*\$?\s*(npm|pnpm|yarn|pip|uv|python3?|docker|make|cargo|go run|bundle)\b"
)


@dataclass(frozen=True)
class Signal:
    signal: str
    met: bool
    detail: str


@dataclass(frozen=True)
class StageVerdict:
    stage: Stage
    score: int
    evidence: list[Signal]


@dataclass(frozen=True)
class StageFacts:
    """What was read from the repo. ``None`` means it could not be read."""

    has_entrypoint: bool | None
    entrypoint_detail: str
    has_tests: bool | None
    has_ci: bool | None
    has_deploy: bool | None
    deploy_detail: str
    commit_count: int | None  # capped: 20 or more is all that matters
    readme_runs: bool | None
    source_lines: int | None


def classify_stage(f: StageFacts) -> StageVerdict:
    def yn(name: str, value: bool | None, yes: str, no: str) -> Signal:
        if value is None:
            return Signal(name, False, "could not be read")
        return Signal(name, value, yes if value else no)

    commits = (
        Signal("commits", False, "could not be read")
        if f.commit_count is None
        else Signal(
            "commits",
            f.commit_count >= MIN_COMMITS,
            f"{f.commit_count}{'+' if f.commit_count >= MIN_COMMITS else ''} commits",
        )
    )
    size = (
        Signal("source_size", False, "could not be read")
        if f.source_lines is None
        else Signal(
            "source_size",
            f.source_lines >= MIN_SOURCE_LINES,
            f"{f.source_lines} lines of source",
        )
    )
    evidence = [
        yn("runnable_entrypoint", f.has_entrypoint, f.entrypoint_detail or "found", "none found"),
        yn("tests", f.has_tests, "test files exist", "no tests found"),
        yn("ci", f.has_ci, "CI config exists", "no CI config"),
        yn("deploy", f.has_deploy, f.deploy_detail or "deploy config found", "no deploy config"),
        commits,
        yn("readme_run_instructions", f.readme_runs, "README says how to run it", "README has no run instructions"),
        size,
    ]  # fmt: skip
    score = sum(1 for s in evidence if s.met)
    stage: Stage = (
        "poc_ready" if score >= POC_READY_AT else "fresh" if score <= FRESH_AT else "unknown"
    )
    return StageVerdict(stage, score, evidence)


def collect_stage_facts(
    root: Path,
    *,
    commit_count: int | None,
    run_hint: str | None = None,
    has_ci: bool | None = None,
    production_url: str | None = None,
) -> StageFacts:
    """Read the seven facts from a working tree. Read-only, bounded."""
    files: list[Path] = []
    try:
        for p in root.rglob("*"):
            if len(files) >= 20000:
                break
            if p.is_file() and not any(part in _SKIP_DIRS for part in p.relative_to(root).parts):
                files.append(p)
    except OSError:
        return StageFacts(None, "", None, has_ci, None, "", commit_count, None, None)
    names = {p.name for p in files}
    rels = [str(p.relative_to(root)) for p in files]

    entry, entry_detail = bool(run_hint), f"run hint: {run_hint}" if run_hint else ""
    if not entry:
        for n in _ENTRYPOINT_FILES:
            if n in names:
                entry, entry_detail = True, n
                break
    if not entry:
        pkg = root / "package.json"
        if pkg.exists() and re.search(r'"(start|dev)"\s*:', _read(pkg)):
            entry, entry_detail = True, "package.json start/dev script"

    tests = any(
        r.startswith(("tests/", "test/")) or "/__tests__/" in r or "/tests/" in r
        or Path(r).name.startswith("test_") or ".test." in r or ".spec." in r
        for r in rels
    )  # fmt: skip
    ci = has_ci if has_ci is not None else any(
        r.startswith((".github/workflows/", ".circleci/")) or r in (".gitlab-ci.yml", "Jenkinsfile")
        for r in rels
    )  # fmt: skip
    deploy_file = next((n for n in _DEPLOY_FILES if n in names), None)
    deploy = bool(deploy_file or production_url)
    deploy_detail = deploy_file or (f"deployed URL {production_url}" if production_url else "")

    readme = next(
        (
            root / n
            for n in ("README.md", "README.rst", "README.txt", "README")
            if (root / n).exists()
        ),
        None,
    )
    readme_runs = bool(_RUN_RX.search(_read(readme))) if readme else False

    lines = 0
    for p in files:
        if p.suffix.lower() in _SOURCE_EXTS:
            lines += _read(p).count("\n") + 1
    return StageFacts(
        entry, entry_detail, tests, ci, deploy, deploy_detail, commit_count, readme_runs, lines
    )


def _read(p: Path | None) -> str:
    if p is None:
        return ""
    try:
        return p.read_text(errors="replace")
    except OSError:
        return ""


def local_commit_count(root: Path) -> int | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-list", "--count", "HEAD"],
            capture_output=True, text=True, timeout=20, check=True,
        )  # fmt: skip
        n = int(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    shallow = (root / ".git" / "shallow").exists()
    return None if shallow else n
