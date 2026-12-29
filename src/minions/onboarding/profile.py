"""Project profiler — read-only signal collection for the planning crew.

`build_profile(manifest, *, github_client=None)` walks the project's local
working tree (every manifest has `source.path`) and optionally enriches with
GitHub data when a client is supplied. No LLM calls, no writes, no network
beyond the optional GitHub client.

The result is a JSON-serializable Pydantic model that the planning crew
consumes as grounding context (see crews/planning.py).
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from minions.onboarding.testfiles import is_test_path

if TYPE_CHECKING:
    from minions.dossiers.store_factory import DossierStoreLike
    from minions.github.client import GitHubClient
    from minions.models.dossier import DossierDigest
    from minions.models.manifest import Manifest


# Files we never read (mirrors safety preamble + engineer crew forbidden list).
_FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {".env", ".env.local", ".env.production", ".env.development"}
)
_FORBIDDEN_GLOBS: tuple[str, ...] = (
    ".env*",
    "*.pem",
    "*.key",
    "credentials*",
)
_SKIP_DIRS: frozenset[str] = frozenset(
    {
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".git",
        ".next",
        "dist",
        "build",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "coverage",
        "target",
        ".turbo",
        ".cache",
    }
)
_SOURCE_EXTS: frozenset[str] = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".rb",
        ".java",
        ".kt",
        ".swift",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".sql",
        ".sh",
        ".vue",
        ".svelte",
        ".css",
        ".scss",
    }
)
# Public views of the walk rules, for reading the same facts from a list of
# paths (a reconstructed baseline reads a GitHub tree, not a checkout).
SKIP_DIRS = _SKIP_DIRS
SOURCE_EXTS = _SOURCE_EXTS
README_NAMES: tuple[str, ...] = ("README.md", "README.rst", "README.txt", "README")
PACKAGE_FILE_NAMES: tuple[str, ...] = (
    "package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod", "Gemfile",
)  # fmt: skip
CI_ROOT_FILES: tuple[str, ...] = (
    "amplify.yml", ".circleci/config.yml", ".gitlab-ci.yml", "azure-pipelines.yml",
)  # fmt: skip


def is_ci_path(rel: str) -> bool:
    """A CI config path, by the same rule ``_find_ci_files`` uses on a checkout."""
    if rel in CI_ROOT_FILES:
        return True
    head, _, name = rel.rpartition("/")
    return head == ".github/workflows" and name.endswith((".yml", ".yaml"))


_TODO_PATTERN = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")
# tasks.md "| 1.1 | foo | ✅ Done | bar |" or "| 2.3 | … | ⬜ Todo | … |"
_TASKS_MD_DONE = re.compile(r"✅\s*Done", re.IGNORECASE)
_TASKS_MD_TODO = re.compile(r"⬜\s*Todo|\bTodo\b", re.IGNORECASE)


class PackageFile(BaseModel):
    path: str
    kind: Literal["npm", "python", "rust", "go", "ruby", "other"]
    dep_count: int | None = None  # best-effort; None if not parseable cheaply


class TasksMdSummary(BaseModel):
    path: str
    total: int
    done: int
    remaining: int


class IssueRef(BaseModel):
    number: int
    title: str
    labels: list[str] = Field(default_factory=list)
    age_days: int | None = None


class DoneRef(BaseModel):
    """An issue closed or a PR merged recently: work that is already done."""

    number: int
    title: str
    age_days: int
    not_planned: bool = False  # closed as "not planned", not completed


class StackFacts(BaseModel):
    """What the repo is built with, from its files (#299). Planning reads
    this so it can't propose npm work for a Python repo."""

    kinds: list[str] = Field(default_factory=list)  # primary first; [] = unknown
    from_manifests: bool = False  # False: inferred from file extensions only
    run_hint: str | None = None
    manifests_present: list[str] = Field(default_factory=list)
    manifests_absent: list[str] = Field(default_factory=list)

    @property
    def primary(self) -> str:
        return self.kinds[0] if self.kinds else "unknown"


class CommitRef(BaseModel):
    sha: str  # short
    subject: str
    age_days: int


class ProjectProfile(BaseModel):
    """Read-only snapshot of a managed project, fed to the planning crew."""

    project: str
    source_kind: Literal["github", "local"]
    source_path: str
    repo: str | None = None
    default_branch: str = "main"

    languages: dict[str, int] = Field(default_factory=dict)  # ext (no dot) → file count
    package_files: list[PackageFile] = Field(default_factory=list)
    ci_files: list[str] = Field(default_factory=list)
    has_ci: bool = False
    # #419: None = not read. Lets a plan's "no existing tests / README" claim be
    # checked against the repo instead of taken on the model's word.
    has_tests: bool | None = None
    has_readme: bool | None = None

    readme_excerpt: str | None = None
    tasks_md: TasksMdSummary | None = None
    todo_count: int = 0

    open_issues: list[IssueRef] = Field(default_factory=list)
    recent_commits: list[CommitRef] = Field(default_factory=list)

    # #299: current facts that outrank memory, guidance and earlier sprints.
    stack: StackFacts = Field(default_factory=StackFacts)
    recently_closed: list[DoneRef] = Field(default_factory=list)
    recently_merged: list[DoneRef] = Field(default_factory=list)
    # True when issue and PR state came from GitHub; False when there was no
    # client or a read failed, so "no open issues" would not be a fact.
    github_facts: bool = False

    # Populated by ``build_profile`` when a dossier store is supplied. The
    # planning crew consumes the digest as additional grounding; freshness
    # gates the planning crew's behaviour (see ``crews/planning.py``).
    dossier_digest: DossierDigest | None = None
    dossier_freshness: str | None = None  # ok | stale | very_stale | none

    generated_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))

    @property
    def is_small(self) -> bool:
        """Nothing documented to work on (#299 D4): no open issues (read from
        GitHub, not assumed), no tasks.md work left, no TODOs."""
        issues_known = self.github_facts or self.source_kind == "local"
        tasks_left = self.tasks_md is not None and self.tasks_md.remaining > 0
        return issues_known and not self.open_issues and not tasks_left and not self.todo_count

    def facts_block(self) -> list[str]:
        """The facts section: first in the prompt, and it says it wins (#299)."""
        out = [
            "## Facts (current; these outrank memory, operator guidance and earlier sprints)",
            "",
        ]
        st = self.stack
        if st.kinds:
            how = "from its package manifests" if st.from_manifests else "from file types only"
            line = f"- Stack: {', '.join(st.kinds)} ({how})."
            if st.run_hint:
                line += f" Run or test with `{st.run_hint}`."
            out.append(line)
        else:
            out.append("- Stack: unknown (no source files or manifests recognised).")
        if st.manifests_absent:
            out.append(
                "- Not in the repo: "
                + ", ".join(st.manifests_absent)
                + ". Don't plan work that assumes them; adding one for this repo's own "
                "stack is fine."
            )
        out.append(
            f"- CI configured: {'yes (' + ', '.join(self.ci_files) + ')' if self.has_ci else 'no'}."
        )
        if self.is_small:
            out.append(
                f"- Small repo: no open issues, no tasks.md work, no TODOs. Propose at most "
                f"{SMALL_REPO_CAP} items, each naming the file it changes. Leave categories "
                "empty rather than invent work to fill them."
            )
        if not self.github_facts:
            out.append(
                "- Issue and PR state: unavailable this run. Don't assume an issue is "
                "open or a PR is pending; say so if an item depends on it."
            )
            return out
        out.append(
            f"- Open issues: {len(self.open_issues)}"
            + (" (listed below)." if self.open_issues else ".")
        )
        if self.recently_closed:
            out.append("- Closed in the last 21 days (done; never plan these as open work):")
            for i in self.recently_closed[:10]:
                why = " as not planned" if i.not_planned else ""
                out.append(f"  - #{i.number} {i.title} (closed{why} {i.age_days}d ago)")
        if self.recently_merged:
            out.append("- PRs merged in the last 21 days (shipped):")
            for pr in self.recently_merged[:10]:
                out.append(f"  - PR #{pr.number} {pr.title} ({pr.age_days}d ago)")
        return out

    def to_planning_context(self) -> str:
        """Compact Markdown rendering for the planning crew prompt."""
        out: list[str] = [f"# Project profile — {self.project}", ""]
        out.extend(self.facts_block())
        out.append("")
        out.append(f"- Source: `{self.source_kind}` at `{self.source_path}`")
        if self.repo:
            out.append(f"- Repo: `{self.repo}` (default branch: `{self.default_branch}`)")
        if self.languages:
            top = sorted(self.languages.items(), key=lambda kv: -kv[1])[:5]
            out.append("- Top languages: " + ", ".join(f"{e}({n})" for e, n in top))
        if self.package_files:
            out.append("- Package files:")
            for p in self.package_files:
                dc = f" — {p.dep_count} deps" if p.dep_count is not None else ""
                out.append(f"  - `{p.path}` ({p.kind}{dc})")
        if self.tasks_md:
            t = self.tasks_md
            out.append(
                f"- tasks.md: `{t.path}` — {t.done}/{t.total} done, **{t.remaining} remaining**"
            )
        out.append(f"- TODO/FIXME hits in source: {self.todo_count}")
        if self.readme_excerpt:
            out.append("\n## README excerpt\n")
            out.append(self.readme_excerpt)
        if self.open_issues:
            out.append("\n## Open issues (top 10)\n")
            for i in self.open_issues[:10]:
                age = f" — {i.age_days}d old" if i.age_days is not None else ""
                labels = f" [{', '.join(i.labels)}]" if i.labels else ""
                out.append(f"- #{i.number} {i.title}{labels}{age}")
        if self.recent_commits:
            out.append("\n## Recent commits\n")
            for c in self.recent_commits:
                out.append(f"- `{c.sha}` ({c.age_days}d) — {c.subject}")
        if self.dossier_digest is not None:
            from minions.dossiers.digest import render_digest_for_planning

            out.append("\n")
            out.append(render_digest_for_planning(self.dossier_digest))
        return "\n".join(out)


# Resolve the forward reference to DossierDigest used in the ProjectProfile
# model so Pydantic v2 can construct instances without callers having to call
# model_rebuild() themselves.
from minions.models.dossier import DossierDigest  # noqa: E402, F401  (resolves forward ref)

ProjectProfile.model_rebuild()


def build_profile(
    manifest: Manifest,
    *,
    github_client: GitHubClient | None = None,
    issue_limit: int = 10,
    commit_limit: int = 10,
    cache_dir: Path | None = None,
    github_token: str | None = None,
    dossier_store: DossierStoreLike | None = None,
) -> ProjectProfile:
    """Profile a managed project from its working tree.

    Resolution order:
    1. If ``manifest.source.path`` exists on disk, use it (operator's laptop).
    2. Else clone ``manifest.source.repo`` into ``cache_dir`` and use that
       (CI runners, fresh boxes, etc.).

    See :mod:`minions.working_tree` for the resolver. ``github_client`` is
    still optional and used for fetching open issues via the API.
    """
    from minions.working_tree import resolve_working_tree

    if cache_dir is None:
        # data/local/clones lives next to the JSON stores; the orchestrator
        # already creates data/local on startup.
        cache_dir = Path(__file__).resolve().parents[3] / "data" / "local" / "clones"

    root = resolve_working_tree(manifest, cache_dir=cache_dir, token=github_token)

    languages = _count_languages(root)
    package_files = _find_package_files(root)
    ci_files = _find_ci_files(root)
    readme = _read_readme(root)
    has_tests = _has_tests(root)
    has_readme = _has_readme(root)
    tasks_md = _parse_tasks_md(root)
    todo_count = _count_todos(root)
    recent_commits = _git_recent_commits(root, limit=commit_limit)

    open_issues: list[IssueRef] = []
    github_facts = False
    if github_client is not None and manifest.source.kind == "github":
        try:
            raw = github_client.list_open_issues(per_page=issue_limit)
            now = datetime.now(tz=UTC)
            for it in raw:
                age: int | None = None
                created = getattr(it, "created_at", None)
                if isinstance(created, datetime):
                    age = (now - created).days
                open_issues.append(
                    IssueRef(
                        number=it.number,
                        title=it.title,
                        labels=list(getattr(it, "labels", []) or []),
                        age_days=age,
                    )
                )
            github_facts = True
        except Exception:  # noqa: BLE001 — GitHub fetch is opportunistic enrichment
            open_issues = []
    recently_closed: list[DoneRef] = []
    recently_merged: list[DoneRef] = []
    if github_facts and github_client is not None:
        try:
            recently_closed, recently_merged = _done_refs(
                github_client, base=manifest.source.default_branch
            )
        except Exception:  # noqa: BLE001 — without these, "open" isn't a fact
            github_facts = False

    dossier_digest = None
    dossier_freshness: str | None = None
    if dossier_store is not None:
        try:
            from minions.dossiers.accepted import accepted_dossier
            from minions.dossiers.digest import digest_from_draft
            from minions.dossiers.freshness import compute_freshness

            latest = accepted_dossier(dossier_store, manifest.name)
            if latest is not None:
                dossier_digest = digest_from_draft(latest, manifest=manifest, repo_root=root)
                dossier_freshness = dossier_digest.freshness
            else:
                dossier_freshness = compute_freshness(
                    None, overrides=manifest.dossier.freshness_overrides
                ).label
        except Exception:  # noqa: BLE001 — dossier fetch is opportunistic
            dossier_digest = None
            dossier_freshness = None

    return ProjectProfile(
        project=manifest.name,
        source_kind=manifest.source.kind,
        source_path=str(root),
        repo=manifest.source.repo,
        default_branch=manifest.source.default_branch,
        languages=languages,
        package_files=package_files,
        ci_files=ci_files,
        has_ci=bool(ci_files),
        has_tests=has_tests,
        has_readme=has_readme,
        readme_excerpt=readme,
        tasks_md=tasks_md,
        todo_count=todo_count,
        open_issues=open_issues,
        recent_commits=recent_commits,
        stack=_stack_facts(root, package_files, languages),
        recently_closed=recently_closed,
        recently_merged=recently_merged,
        github_facts=github_facts,
        dossier_digest=dossier_digest,
        dossier_freshness=dossier_freshness,
    )


DONE_WINDOW = timedelta(days=21)
SMALL_REPO_CAP = 2  # sprint items for a repo with nothing documented to do


def _done_refs(gh: GitHubClient, *, base: str) -> tuple[list[DoneRef], list[DoneRef]]:
    now = datetime.now(tz=UTC)
    since = now - DONE_WINDOW
    closed = [
        DoneRef(
            number=i["number"],
            title=i["title"],
            age_days=(now - i["closed_at"]).days,
            not_planned=i.get("state_reason") == "not_planned",
        )
        for i in gh.list_closed_issues(since=since)
    ]
    merged = [
        DoneRef(number=p["number"], title=p["title"], age_days=(now - p["merged_at"]).days)
        for p in gh.list_merged_pull_requests(base=base, since=since, until=now)
    ]
    return closed, merged


_STACK_BY_PACKAGE: dict[str, str] = {
    "npm": "node", "python": "python", "go": "go", "rust": "rust", "ruby": "ruby",
}  # fmt: skip
_STACK_BY_EXT: dict[str, str] = {
    "py": "python", "js": "node", "jsx": "node", "ts": "node", "tsx": "node",
    "mjs": "node", "cjs": "node", "go": "go", "rs": "rust", "rb": "ruby",
}  # fmt: skip
_MANIFESTS: tuple[str, ...] = (
    "package.json", "requirements.txt", "pyproject.toml", "go.mod", "Cargo.toml", "Gemfile",
)  # fmt: skip


def _stack_facts(
    root: Path, package_files: list[PackageFile], languages: dict[str, int]
) -> StackFacts:
    """The repo's stack from its manifests, else its file types (#299)."""
    present = sorted({Path(p.path).name for p in package_files})
    absent = [m for m in _MANIFESTS if m not in present]
    kinds: list[str] = []
    for p in package_files:
        k = _STACK_BY_PACKAGE.get(p.kind)
        if k and k not in kinds:
            kinds.append(k)
    from_manifests = bool(kinds)
    if not kinds:
        weights: dict[str, int] = {}
        for ext, n in languages.items():
            k = _STACK_BY_EXT.get(ext)
            if k:
                weights[k] = weights.get(k, 0) + n
        kinds = sorted(weights, key=lambda k: -weights[k])
    return StackFacts(
        kinds=kinds,
        from_manifests=from_manifests,
        run_hint=_run_hint(root, kinds[0] if kinds else None),
        manifests_present=present,
        manifests_absent=absent,
    )


def _run_hint(root: Path, kind: str | None) -> str | None:
    """How a person runs it: a package script, the preflight test command,
    or the only top-level script."""
    if kind == "node":
        pkg_scripts = _package_scripts(root / "package.json")
        for name in ("start", "dev", "test"):
            if name in pkg_scripts:
                return "npm start" if name == "start" else f"npm run {name}"
    from minions.preflight.autodetect import autodetect

    test = autodetect(root).test
    if test:
        return test
    if kind == "python":
        entry = sorted(p.name for p in root.glob("*.py") if p.is_file())
        if len(entry) == 1:
            return f"python {entry[0]}"
    return None


def _package_scripts(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return scripts if isinstance(scripts, dict) else {}


# ---------------------------------------------------------------------------
# Filesystem walkers — small, dumb, deterministic.
# ---------------------------------------------------------------------------


def _is_forbidden(path: Path) -> bool:
    name = path.name
    if name in _FORBIDDEN_NAMES:
        return True
    return any(path.match(g) for g in _FORBIDDEN_GLOBS)


def _walk_source(root: Path) -> list[Path]:
    """Yield source files under root, skipping vendored/build/secret paths."""
    out: list[Path] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        if _is_forbidden(p):
            continue
        out.append(p)
    return out


def _count_languages(root: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for p in _walk_source(root):
        ext = p.suffix.lower()
        if ext in _SOURCE_EXTS:
            counts[ext.lstrip(".")] = counts.get(ext.lstrip("."), 0) + 1
    return counts


def _has_tests(root: Path) -> bool | None:
    try:
        for p in _walk_source(root):
            if is_test_path(str(p.relative_to(root))):
                return True
    except (OSError, ValueError):
        return None
    return False


def _has_readme(root: Path) -> bool:
    return any((root / n).exists() for n in ("README.md", "README.rst", "README.txt", "README"))


def _find_package_files(root: Path) -> list[PackageFile]:
    candidates: list[tuple[str, str]] = [
        ("package.json", "npm"),
        ("pyproject.toml", "python"),
        ("requirements.txt", "python"),
        ("Cargo.toml", "rust"),
        ("go.mod", "go"),
        ("Gemfile", "ruby"),
    ]
    found: list[PackageFile] = []
    for fname, kind in candidates:
        for p in root.rglob(fname):
            if any(part in _SKIP_DIRS for part in p.parts):
                continue
            rel = str(p.relative_to(root))
            dep_count = _count_deps(p, kind)
            found.append(PackageFile(path=rel, kind=kind, dep_count=dep_count))  # type: ignore[arg-type]
    return found


def _count_deps(path: Path, kind: str) -> int | None:
    try:
        if kind == "npm":
            data = json.loads(path.read_text())
            return len(data.get("dependencies", {})) + len(data.get("devDependencies", {}))
        if kind == "python" and path.name == "requirements.txt":
            return sum(
                1
                for line in path.read_text().splitlines()
                if line.strip() and not line.startswith("#")
            )
        # pyproject.toml / Cargo.toml / go.mod / Gemfile — skip; not worth a TOML parse here.
        return None
    except Exception:  # noqa: BLE001
        return None


def _find_ci_files(root: Path) -> list[str]:
    found: list[str] = []
    workflows = root / ".github" / "workflows"
    if workflows.is_dir():
        for p in workflows.glob("*.y*ml"):
            found.append(str(p.relative_to(root)))
    for fname in ("amplify.yml", ".circleci/config.yml", ".gitlab-ci.yml", "azure-pipelines.yml"):
        p = root / fname
        if p.exists():
            found.append(fname)
    return sorted(found)


def _read_readme(root: Path, *, max_chars: int = 800) -> str | None:
    for name in ("README.md", "README.rst", "README.txt", "README"):
        p = root / name
        if p.exists():
            try:
                text = p.read_text(errors="replace").strip()
                return text[:max_chars] + ("…" if len(text) > max_chars else "")
            except Exception:  # noqa: BLE001
                return None
    return None


def _parse_tasks_md(root: Path) -> TasksMdSummary | None:
    candidates = [
        root / "tasks.md",
        root / "openspec" / "tasks.md",
        root / "TASKS.md",
    ]
    for p in candidates:
        if not p.exists():
            continue
        try:
            text = p.read_text(errors="replace")
        except Exception:  # noqa: BLE001
            continue
        done = len(_TASKS_MD_DONE.findall(text))
        todo = len(_TASKS_MD_TODO.findall(text))
        total = done + todo
        if total == 0:
            continue
        return TasksMdSummary(
            path=str(p.relative_to(root)),
            total=total,
            done=done,
            remaining=todo,
        )
    return None


def _count_todos(root: Path, *, cap: int = 5000) -> int:
    """Count TODO/FIXME/XXX/HACK occurrences across source files. Capped."""
    hits = 0
    scanned = 0
    for p in _walk_source(root):
        if p.suffix.lower() not in _SOURCE_EXTS:
            continue
        scanned += 1
        if scanned > cap:
            break
        try:
            text = p.read_text(errors="replace")
        except Exception:  # noqa: BLE001
            continue
        hits += len(_TODO_PATTERN.findall(text))
    return hits


def _git_recent_commits(root: Path, *, limit: int) -> list[CommitRef]:
    """Best-effort `git log` against the project's working tree."""
    if not (root / ".git").exists():
        return []
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "log",
                f"-n{limit}",
                "--pretty=format:%h\t%ct\t%s",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        return []
    now = datetime.now(tz=UTC)
    out: list[CommitRef] = []
    for line in result.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        sha, ts_str, subject = parts
        try:
            ts = datetime.fromtimestamp(int(ts_str), tz=UTC)
        except ValueError:
            continue
        age = max(0, (now - ts).days)
        out.append(CommitRef(sha=sha, subject=subject, age_days=age))
    # Cap age field to a sane window so prompt context stays bounded.
    return [c if c.age_days < timedelta(days=3650).days else c for c in out]
