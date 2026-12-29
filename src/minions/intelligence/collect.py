"""Evidence collection for Beta (beta-project-intelligence I-1, I-1b, task 3).

Deterministic collectors, one per #720 D2 domain. Each reads only what it is
given, records its bounds, and returns a :class:`DomainRead` for
:func:`minions.intelligence.versioning.next_version`:

- the checkout is read from Git objects at the pinned SHA (:class:`GitSnapshot`),
  never from the working tree, so an uncommitted file is never evidence;
- GitHub metadata (check runs, deployments, open issues and PRs) and the
  owner's answers are passed in already fetched; ``None`` means the source
  could not be read, which is a gap, never "absent";
- configured and observed stay distinct: a workflow file supports "CI
  configured", a successful check run on the analyzed SHA supports "passed on
  this revision", and neither proves a healthy deployment;
- what a README or the owner says is a ``source_statement``, never observed;
- an unmerged PR's claims are never facts: only its number is recorded;
- file contents are read only from a short allow-list of manifests and docs,
  and a tracked secret-like file is reported by name only, never read.

:func:`findings` turns the facts into the bounded findings artifact Alpha
consumes (impact, evidence, risk, acceptance criteria).

Nothing here calls the network or a model. Nothing calls it yet: wiring it
into Beta comes with the lifecycle's analysis ``finish`` (task 4).
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from minions.intelligence.model import Fact
from minions.intelligence.versioning import DomainRead, FactDraft

#: The #720 D2 domains, in the order HQ shows them.
DOMAINS: tuple[str, ...] = (
    "product",
    "architecture",
    "code",
    "tests",
    "security",
    "devops",
    "infrastructure",
    "backlog",
)

EMPTY_SHA = "empty"
MAX_FILES = 5000
MAX_READ_BYTES = 64_000

_LANGUAGES: dict[str, str] = {
    ".go": "Go", ".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".rb": "Ruby", ".php": "PHP",
    ".cs": "C#", ".swift": "Swift", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++",
    ".sql": "SQL", ".sh": "Shell",
}  # fmt: skip
_MANIFESTS = ("go.mod", "package.json", "pyproject.toml", "requirements.txt", "Cargo.toml",
              "Gemfile", "pom.xml", "build.gradle")  # fmt: skip
_LOCKFILES = ("go.sum", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock",
              "poetry.lock", "Cargo.lock", "Gemfile.lock")  # fmt: skip
_DEPLOY_CONFIGS = ("Dockerfile", "docker-compose.yml", "docker-compose.yaml", "vercel.json",
                   "fly.toml", "netlify.toml", "render.yaml", "Procfile", "app.yaml",
                   "serverless.yml")  # fmt: skip
_ENTRYPOINTS = ("main.go", "__main__.py", "main.py", "app.py", "index.ts", "index.js",
                "server.ts", "server.js", "main.rs")  # fmt: skip
_TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|_test\.(go|py)$|(^|/)test_[^/]*\.py$|"
    r"\.(test|spec)\.(t|j)sx?$"
)
_SECRET_LIKE = re.compile(
    r"(^|/)(\.env(\.[^/]*)?|id_rsa|id_ed25519|[^/]*\.pem|[^/]*\.p12|credentials\.json)$"
)
_SECRET_OK = re.compile(r"\.(example|sample|template|dist)$")


# ---- the pinned checkout ------------------------------------------------------------


class GitSnapshot:
    """Read-only view of one commit's tree, through Git objects only."""

    def __init__(
        self, root: Path, sha: str, *, timeout_for: Callable[[float], float] | None = None
    ) -> None:
        """``timeout_for(cap)`` (optional) clamps each Git read's timeout to
        the refresh's time left and may raise to stop the read (K-2 fence)."""
        self.root = root
        self.sha = sha
        self._timeout_for = timeout_for
        self._files: list[str] | None = None
        self.truncated = False

    @property
    def empty(self) -> bool:
        return self.sha == EMPTY_SHA

    def files(self) -> list[str]:
        if self._files is None:
            if self.empty:
                self._files = []
            else:
                out = subprocess.run(
                    ["git", "-C", str(self.root), "ls-tree", "-r", "--name-only", self.sha],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=self._timeout(30),
                ).stdout.splitlines()
                self.truncated = len(out) > MAX_FILES
                self._files = sorted(out)[:MAX_FILES]
        return self._files

    def read(self, path: str) -> str | None:
        """A file's text at the SHA, up to :data:`MAX_READ_BYTES`, or None."""
        if self.empty:
            return None
        try:
            blob = subprocess.run(
                ["git", "-C", str(self.root), "cat-file", "blob", f"{self.sha}:{path}"],
                check=True,
                capture_output=True,
                timeout=self._timeout(10),
            ).stdout
        except (subprocess.SubprocessError, OSError):
            return None
        return blob[:MAX_READ_BYTES].decode("utf-8", errors="replace")

    def _timeout(self, cap: float) -> float:
        return self._timeout_for(cap) if self._timeout_for is not None else cap


@dataclass(frozen=True)
class GitHubInputs:
    """GitHub metadata, already fetched by an authorized caller.

    ``None`` on any field means it could not be read (no permission, an
    error), which the collectors report as a gap, never as "none"."""

    check_runs: Sequence[Mapping[str, Any]] | None = None
    deployments: Sequence[Mapping[str, Any]] | None = None
    open_issues: Sequence[Mapping[str, Any]] | None = None
    open_prs: Sequence[Mapping[str, Any]] | None = None
    revision: str | None = None  # e.g. the time or ETag the metadata was read at


@dataclass(frozen=True)
class OwnerInputs:
    goals: Sequence[str] | None = None
    roster: Mapping[str, str] | None = None  # role -> who
    revision: str | None = None


# ---- helpers -------------------------------------------------------------------------


@dataclass
class _Facts:
    domain: str
    at: datetime
    sha: str
    out: list[FactDraft] = field(default_factory=list)

    def tree(self, subject: str, value: Any, **locator: Any) -> None:
        """Corroborated by the tree at the pinned SHA."""
        self.out.append(
            FactDraft(
                domain=self.domain,
                subject=subject,
                value=value,
                classification="observed",
                kind="corroborated",
                evidence_type="file",
                source="checkout",
                source_revision=self.sha,
                observed_at=self.at,
                locator=locator,
            )  # fmt: skip
        )

    def says(self, subject: str, value: Any, source: str, revision: str | None,
             **locator: Any) -> None:  # fmt: skip
        """What a source says, recorded as said."""
        self.out.append(
            FactDraft(
                domain=self.domain,
                subject=subject,
                value=value,
                classification="unknown",
                kind="source_statement",
                evidence_type="statement",
                source=source,
                source_revision=revision,
                observed_at=self.at,
                locator=locator,
            )  # fmt: skip
        )

    def api(self, subject: str, value: Any, source: str, revision: str | None,
            **locator: Any) -> None:  # fmt: skip
        """Observed through an authorized API read."""
        self.out.append(
            FactDraft(
                domain=self.domain,
                subject=subject,
                value=value,
                classification="observed",
                kind="corroborated",
                evidence_type="api",
                source=source,
                source_revision=revision,
                observed_at=self.at,
                locator=locator,
            )  # fmt: skip
        )


def _bounds(snap: GitSnapshot, **extra: Any) -> dict[str, Any]:
    return {"max_files": MAX_FILES, "truncated": snap.truncated,
            "max_read_bytes": MAX_READ_BYTES, **extra}  # fmt: skip


def _base(path: str) -> str:
    return PurePosixPath(path).name


def _top_dirs(files: Iterable[str]) -> list[str]:
    return sorted({p.split("/", 1)[0] for p in files if "/" in p})


def _first_paragraph(text: str) -> tuple[str | None, str | None]:
    title = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#") and title is None:
            title = s.lstrip("#").strip() or None
            continue
        if s and not s.startswith(("#", "!", "[", "<", "|", "```")):
            return title, s[:300]
    return title, None


# ---- collectors ----------------------------------------------------------------------


def collect_product(snap: GitSnapshot, owner: OwnerInputs, at: datetime) -> DomainRead:
    f = _Facts("product", at, snap.sha)
    readme = next((p for p in snap.files() if _base(p).lower() in ("readme.md", "readme")
                   and "/" not in p), None)  # fmt: skip
    if readme is not None:
        f.tree("readme", True, path=readme)
        title, para = _first_paragraph(snap.read(readme) or "")
        if title:
            f.says("readme_title", title, "checkout", snap.sha, path=readme)
        if para:
            f.says("readme_summary", para, "checkout", snap.sha, path=readme)
    elif not snap.empty:
        f.tree("readme", False)
    if owner.goals is not None:
        f.says("owner_goals", list(owner.goals), "owner_goals", owner.revision)
    # A domain is read only when all of its sources were; otherwise the last
    # version's facts are carried forward as stale with this gap.
    gap = "" if owner.goals is not None else "the owner's goals could not be read"
    return DomainRead("product", not gap, tuple(f.out), gap=gap,
                      bounds=_bounds(snap, read=[readme] if readme else []))  # fmt: skip


def collect_architecture(snap: GitSnapshot, at: datetime) -> DomainRead:
    f = _Facts("architecture", at, snap.sha)
    files = snap.files()
    if snap.empty:
        f.tree("commits", 0)
    else:
        f.tree("top_level_directories", _top_dirs(files))
        entry = sorted(p for p in files if _base(p) in _ENTRYPOINTS or p.startswith("cmd/"))
        f.tree("entrypoints", entry[:20])
    return DomainRead("architecture", True, tuple(f.out), bounds=_bounds(snap, depth=1))


def collect_code(snap: GitSnapshot, at: datetime) -> DomainRead:
    f = _Facts("code", at, snap.sha)
    files = snap.files()
    if snap.empty:
        f.tree("source_files", 0)
        return DomainRead("code", True, tuple(f.out), bounds=_bounds(snap))
    langs = Counter(_LANGUAGES[s] for p in files if (s := PurePosixPath(p).suffix) in _LANGUAGES)
    f.tree("languages", dict(sorted(langs.items(), key=lambda kv: (-kv[1], kv[0]))))
    f.tree("source_files", sum(langs.values()))
    manifests = sorted(p for p in files if _base(p) in _MANIFESTS)
    f.tree("manifests", manifests)
    read: list[str] = []
    for m in manifests[:5]:
        text = snap.read(m) or ""
        read.append(m)
        if _base(m) == "go.mod":
            mod = re.search(r"^module\s+(\S+)", text, re.M)
            gov = re.search(r"^go\s+(\S+)", text, re.M)
            if mod:
                f.tree("go_module", mod.group(1), path=m)
            if gov:
                f.tree("go_version", gov.group(1), path=m)
        elif _base(m) == "package.json":
            try:
                pkg = json.loads(text)
            except ValueError:
                continue
            f.tree("npm_dependencies", len(pkg.get("dependencies") or {}), path=m)
            f.tree("npm_scripts", sorted((pkg.get("scripts") or {}).keys()), path=m)
    return DomainRead("code", True, tuple(f.out), bounds=_bounds(snap, read=read))


def collect_tests(snap: GitSnapshot, at: datetime) -> DomainRead:
    f = _Facts("tests", at, snap.sha)
    tests = [p for p in snap.files() if _TEST_FILE.search(p)]
    f.tree("test_files", len(tests))
    if tests:
        f.tree("test_file_examples", tests[:10])
    # Whether they pass is a devops fact, observed only from check runs.
    return DomainRead("tests", True, tuple(f.out), bounds=_bounds(snap))


def collect_security(snap: GitSnapshot, at: datetime) -> DomainRead:
    f = _Facts("security", at, snap.sha)
    files = snap.files()
    tracked = sorted(p for p in files if _SECRET_LIKE.search(p) and not _SECRET_OK.search(p))
    # Names only: a secret-like file is never read.
    f.tree("tracked_secret_like_files", tracked[:20])
    f.tree("security_policy", any(_base(p).upper() == "SECURITY.MD" for p in files))
    f.tree("dependency_updates_configured",
           any(p in (".github/dependabot.yml", ".github/dependabot.yaml", "renovate.json")
               for p in files))  # fmt: skip
    f.tree("lockfiles", sorted(p for p in files if _base(p) in _LOCKFILES))
    return DomainRead("security", True, tuple(f.out), bounds=_bounds(snap, read=[]))


def collect_devops(snap: GitSnapshot, gh: GitHubInputs, at: datetime) -> DomainRead:
    f = _Facts("devops", at, snap.sha)
    workflows = sorted(p for p in snap.files() if p.startswith(".github/workflows/")
                       and p.endswith((".yml", ".yaml")))  # fmt: skip
    f.tree("ci_configured", bool(workflows), workflows=workflows[:20])
    if gh.check_runs is None:
        return DomainRead("devops", False, tuple(f.out),
                          gap="check runs for the analyzed commit could not be read",
                          bounds=_bounds(snap))  # fmt: skip
    # Company-knowledge K-2 (Dot): a run counts for this revision only when its
    # own head SHA is the analyzed SHA; a run without one is unknown and never
    # matches. "passed" is strict: every run is on this SHA and every one
    # completed with success. Skipped or neutral runs beside successes, or any
    # SHA-less run, make the inventory incomplete ("partial" / "unknown"),
    # never a pass.
    on_sha = [c for c in gh.check_runs if c.get("head_sha") and c.get("head_sha") == snap.sha]
    unknown = [c for c in gh.check_runs if not c.get("head_sha")]
    done = [c for c in on_sha if c.get("status", "completed") == "completed"]
    failed = sorted(str(c.get("name")) for c in done
                    if c.get("conclusion") not in ("success", "neutral", "skipped"))  # fmt: skip
    succeeded = [c for c in done if c.get("conclusion") == "success"]
    state: Literal["passed", "failed", "pending", "partial", "skipped_only", "none", "unknown"]
    if failed:
        state = "failed"
    elif len(done) < len(on_sha):
        state = "pending"
    elif unknown:
        state = "unknown"
    elif not on_sha:
        state = "none"
    elif len(succeeded) == len(on_sha):
        state = "passed"
    elif succeeded:
        state = "partial"
    else:
        state = "skipped_only"
    f.api("checks_on_revision", state, "github_checks", gh.revision,
          sha=snap.sha, runs=len(on_sha), without_sha=len(unknown),
          failed=failed[:20])  # fmt: skip
    return DomainRead("devops", True, tuple(f.out), bounds=_bounds(snap, check_runs=len(on_sha)))


def collect_infrastructure(snap: GitSnapshot, gh: GitHubInputs, at: datetime) -> DomainRead:
    f = _Facts("infrastructure", at, snap.sha)
    configs = sorted(p for p in snap.files() if _base(p) in _DEPLOY_CONFIGS)
    f.tree("deploy_configured", bool(configs), configs=configs[:20])
    if gh.deployments is None:
        return DomainRead("infrastructure", False, tuple(f.out),
                          gap="deployments could not be read", bounds=_bounds(snap))  # fmt: skip
    latest = gh.deployments[0] if gh.deployments else None
    # A deployment's recorded state, never a claim that the app is healthy.
    f.api(
        "latest_deployment",
        None if latest is None else {
            "environment": latest.get("environment"), "state": latest.get("state"),
            "sha": latest.get("sha"), "on_analyzed_sha": latest.get("sha") == snap.sha,
        },
        "deployments", gh.revision,
    )  # fmt: skip
    return DomainRead("infrastructure", True, tuple(f.out),
                      bounds=_bounds(snap, deployments=len(gh.deployments)))  # fmt: skip


def collect_backlog(gh: GitHubInputs, owner: OwnerInputs, sha: str, at: datetime) -> DomainRead:
    f = _Facts("backlog", at, sha)
    gaps: list[str] = []
    if gh.open_issues is None:
        gaps.append("open issues could not be read")
    else:
        f.api("open_issues", len(gh.open_issues), "github_issues", gh.revision,
              numbers=[i.get("number") for i in gh.open_issues][:50])  # fmt: skip
    if gh.open_prs is None:
        gaps.append("open pull requests could not be read")
    else:
        # Numbers only: an unmerged PR's claims are never facts.
        f.api("open_prs", len(gh.open_prs), "github_prs", gh.revision,
              numbers=[p.get("number") for p in gh.open_prs][:50])  # fmt: skip
    if owner.roster is None:
        gaps.append("the configured team could not be read")
    else:
        f.api("roster_roles", sorted(owner.roster), "roster", owner.revision)
    return DomainRead("backlog", not gaps, tuple(f.out), gap="; ".join(gaps),
                      bounds={"max_numbers": 50})  # fmt: skip


def collect_all(
    snap: GitSnapshot, gh: GitHubInputs, owner: OwnerInputs, at: datetime
) -> list[DomainRead]:
    """Every domain's read, in :data:`DOMAINS` order."""
    return [
        collect_product(snap, owner, at),
        collect_architecture(snap, at),
        collect_code(snap, at),
        collect_tests(snap, at),
        collect_security(snap, at),
        collect_devops(snap, gh, at),
        collect_infrastructure(snap, gh, at),
        collect_backlog(gh, owner, snap.sha, at),
    ]


def source_revisions(
    snap: GitSnapshot, gh: GitHubInputs, owner: OwnerInputs
) -> dict[str, str | None]:
    """Per-source revisions for :func:`next_version`, for every source read."""
    revs: dict[str, str | None] = {"checkout": snap.sha}
    if gh.check_runs is not None:
        revs["github_checks"] = gh.revision
    if gh.deployments is not None:
        revs["deployments"] = gh.revision
    if gh.open_issues is not None:
        revs["github_issues"] = gh.revision
    if gh.open_prs is not None:
        revs["github_prs"] = gh.revision
    if owner.goals is not None:
        revs["owner_goals"] = owner.revision
    if owner.roster is not None:
        revs["roster"] = owner.revision
    return revs


# ---- the findings artifact -----------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    impact: Literal["high", "medium", "low"]
    title: str
    evidence: tuple[str, ...]  # fact ids
    risk: str
    acceptance: str


MAX_FINDINGS = 20


def findings(facts: Sequence[Fact]) -> list[Finding]:
    """The bounded findings artifact Alpha consumes. Only observed, current
    facts produce findings; a stale or unread domain produces none."""
    by = {(x.domain, x.subject): x for x in facts if not x.stale and x.classification == "observed"}
    out: list[Finding] = []

    def get(domain: str, subject: str) -> Fact | None:
        return by.get((domain, subject))

    if (x := get("security", "tracked_secret_like_files")) and x.value:
        out.append(Finding("high", "Secret-like files are committed", (x.id,),
                           "credentials in history can be read by anyone with the repo",
                           "the files are removed, ignored, and any real secret rotated"))  # fmt: skip
    if (x := get("devops", "checks_on_revision")) and x.value == "failed":
        out.append(Finding("high", "Checks fail on the analyzed commit", (x.id,),
                           "work merged on a failing main cannot be verified",
                           "every required check passes on the default branch"))  # fmt: skip
    if (x := get("devops", "ci_configured")) and x.value is False:
        out.append(Finding("medium", "No CI is configured", (x.id,),
                           "nothing checks a change before it merges",
                           "a workflow runs the project's tests on every pull request"))  # fmt: skip
    if (x := get("tests", "test_files")) and x.value == 0:
        src = get("code", "source_files")
        if src is None or (src.value or 0) > 0:
            out.append(Finding("medium", "No tests found", (x.id,),
                               "behaviour changes are not caught",
                               "a test suite covers the main entry points and runs in CI"))  # fmt: skip
    if (x := get("product", "readme")) and x.value is False:
        out.append(Finding("low", "No README", (x.id,),
                           "new contributors and the crew lack the project's purpose",
                           "a README states what the project does and how to run it"))  # fmt: skip
    if (x := get("security", "dependency_updates_configured")) and x.value is False:
        lock = get("security", "lockfiles")
        out.append(Finding("low", "Dependency updates are not automated",
                           tuple(i for i in (x.id, lock.id if lock else None) if i),
                           "vulnerable dependencies stay until someone notices",
                           "Dependabot or Renovate opens update PRs"))  # fmt: skip
    return out[:MAX_FINDINGS]


__all__ = [
    "DOMAINS",
    "EMPTY_SHA",
    "Finding",
    "GitHubInputs",
    "GitSnapshot",
    "OwnerInputs",
    "collect_all",
    "findings",
    "source_revisions",
]
