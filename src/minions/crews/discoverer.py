"""Discoverer crew — produces and verifies ``PROJECT_DOSSIER.md`` for a project.

The crew does a *read-only* deep pass over the project working tree (already
cloned by ``working_tree.resolve_working_tree``) and emits a structured
markdown dossier with mandatory ``path:line`` citations.

Sequential roles (all already present in ``models/roles.py``):

    TEAM_ARCHITECT      → Architecture + Data flow sections
    CLOUD_DEVOPS        → Infra & deploy topology section
    SECURITY_CHAMPION   → Security posture section
    PRINCIPAL           → Hot spots + Tech-debt + Recent incidents sections

After the LLM tasks run, a deterministic synthesizer assembles the final
markdown (frontmatter + body) and a deterministic verifier walks every
``path:line`` claim and fails the run if any path does not exist at
``commit_sha`` or the line range is out of bounds.

By design, the discoverer has **zero git-write / PR / merge tools**: every
``crewai.Agent`` we instantiate is created via ``make_crewai_agent``, which
binds no tools. The PR open path lives in Phase 5 and routes through the
engineer crew's existing approval gate.
"""

from __future__ import annotations

import contextlib
import logging
import re
import subprocess
import textwrap
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from minions.activity import crew_run
from minions.agents.roster import build_named_agent
from minions.cost import clear_attribution, set_attribution
from minions.dossiers.agreements import WorkingAgreement
from minions.models.dossier import (
    REQUIRED_SECTION_ORDER_V2,
    DossierDraft,
    DossierSection,
)
from minions.models.roles import Role
from minions.observability import add_metadata, observe_crew

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

CREW_VERSION = "discoverer/v2"
CREW_VERSION_V1 = "discoverer/v1"

# The headers each version requires, in order (dossier-at-onboarding D2).
V1_HEADERS: tuple[tuple[str, DossierSection], ...] = (
    ("# Architecture", DossierSection.ARCHITECTURE),
    ("# Data model & flows", DossierSection.DATA),
    ("# Infra & deploy topology", DossierSection.INFRA),
    ("# Security posture", DossierSection.SECURITY),
    ("# Hot spots", DossierSection.HOT_SPOTS),
    ("# Tech-debt register", DossierSection.TECH_DEBT),
    ("# Recent incidents", DossierSection.INCIDENTS),
    ("# Open questions", DossierSection.QUESTIONS),
)
V2_HEADERS: tuple[tuple[str, DossierSection], ...] = (
    ("# Purpose", DossierSection.PURPOSE),
    ("# Functional requirements", DossierSection.FUNCTIONAL),
    ("# Non-functional requirements", DossierSection.NON_FUNCTIONAL),
    ("# Build & run", DossierSection.BUILD),
    ("# Infra & deploy topology", DossierSection.INFRA),
    ("# Branching & working agreements", DossierSection.BRANCHING),
    ("# Architecture", DossierSection.ARCHITECTURE),
    ("# Data model & flows", DossierSection.DATA),
    ("# Security posture", DossierSection.SECURITY),
    ("# Hot spots", DossierSection.HOT_SPOTS),
    ("# Tech-debt register", DossierSection.TECH_DEBT),
    ("# Recent incidents", DossierSection.INCIDENTS),
    ("# Open questions", DossierSection.QUESTIONS),
)
BRANCHING_HEADER = "# Branching & working agreements"
PURPOSE_HEADER = "# Purpose"

# Citations that are not file lines (D4): checked against the working
# agreements read at analysis time, or the owner's onboarding answers.
_SOURCE_CITATION = re.compile(
    r"`(branch-protection:[^`\s]+|commits:[^`\s]+->[^`\s]+|github:default-branch|owner:onboarding)`"
)
OWNER_CITATION = "owner:onboarding"

# Matches ``path/to/file.ext:42`` or ``path/to/file.ext:42-71`` inside
# backticks. Used by the verifier to find every claim that must check out
# against ``commit_sha``. Backticks anchor the match so we don't trip on
# prose phrases that happen to contain a colon-digit substring.
_CITATION_PATTERN = re.compile(r"`([A-Za-z0-9_./\-]+\.[A-Za-z0-9]+):(\d+)(?:-(\d+))?`")


# ---------------------------------------------------------------------------
# Repo readings — deterministic, read-only walk fed into the LLM tasks.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RepoReadings:
    """Structured snapshot of a project's working tree at ``commit_sha``.

    All fields are derived from a read-only walk of the cloned working tree;
    no LLM calls and no GitHub API calls. Passed verbatim into the LLM task
    prompts so the model has concrete material to cite.
    """

    project: str
    root: Path
    commit_sha: str
    tree_summary: str  # depth-limited directory listing
    package_files: str  # newline-joined manifest paths + dep counts
    ci_files: str
    infra_files: str  # deploy configs (vercel.json, fly.toml, etc.)
    readme_excerpt: str
    recent_commits: str  # `git log` excerpt, last ~30 commits
    high_churn_files: str  # files most touched in last 90d
    todo_top_files: str  # files with the most TODO/FIXME/XXX hits
    # dossier-at-onboarding D3: read deterministically, restated in the
    # branching section; and the owner's own onboarding answers (Purpose only).
    agreements: tuple[WorkingAgreement, ...] = ()
    owner_answers: str = ""
    # First-user test M1: the dossier was written from file *names* only
    # ("the repo readings do not include file contents"), so it said the
    # CLI took several files, CI's Python version was unknown and the repo
    # had one commit. These carry the contents that settle such facts.
    source_excerpts: str = ""
    history_note: str = ""


def collect_repo_readings(manifest: Manifest, root: Path) -> RepoReadings:
    """Build a RepoReadings snapshot for a resolved working tree.

    The discovery prompts feed entirely off this struct, so anything the LLM
    is expected to cite must originate here.
    """
    commit_sha = _git_head(root)
    history_note = _deepen_history(root)
    return RepoReadings(
        project=manifest.name,
        root=root,
        commit_sha=commit_sha,
        tree_summary=_render_tree(root, max_depth=2, max_entries=200),
        package_files=_render_package_files(root),
        ci_files=_render_ci_files(root),
        infra_files=_render_infra_files(root),
        readme_excerpt=_render_readme(root, max_chars=1500),
        recent_commits=_render_recent_commits(root, limit=30),
        high_churn_files=_render_high_churn(root, days=90, limit=15),
        todo_top_files=_render_todo_top(root, limit=10),
        source_excerpts=_render_source_excerpts(root),
        history_note=history_note,
    )


# ---------------------------------------------------------------------------
# Verifier — deterministic, no LLM. Fails the run on bad citations.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifierResult:
    ok: bool
    log: str
    citations_checked: int
    citations_failed: int


def dossier_version(markdown: str) -> str:
    """The ``crew:`` the dossier was written by; v1 when it does not say."""
    if markdown.startswith("---\n"):
        end = markdown.find("\n---\n", 4)
        for line in markdown[4 : max(end, 4)].splitlines():
            if line.startswith("crew:"):
                return line.split(":", 1)[1].strip()
    return CREW_VERSION_V1


def headers_for(version: str) -> tuple[tuple[str, DossierSection], ...]:
    return V2_HEADERS if version == CREW_VERSION else V1_HEADERS


def verify_dossier(
    markdown: str,
    *,
    root: Path,
    commit_sha: str,
    agreements: tuple[WorkingAgreement, ...] = (),
    owner_answers: str = "",
    pinned: bool = False,
) -> VerifierResult:
    """Validate every citation in the produced dossier.

    ``pinned`` (beta-startup-lifecycle S-5) checks citations against the Git
    object at ``commit_sha`` only: a file present only on disk, a missing
    object, an unknown sha or a dirty checkout fails. The default keeps the
    legacy behaviour, which falls back to the live tree.

    Rules (failures abort the crew run before any persistence):

    * Each non-frontmatter claim outside prose section headers MUST cite a
      ``path:line`` or ``path:start-end`` anchor (counted, not enforced
      per-claim — the spec asks for "every claim", but we cannot reliably
      classify what is a claim vs. a header; in practice the verifier fails
      when the citation count is zero across the body, *and* fails when any
      cited path is invalid).
    * Every cited path must exist at ``commit_sha`` (``git cat-file -e``).
    * Every cited line range must be within the file's line count at
      ``commit_sha``.
    * The required sections, for the dossier's own ``crew:`` version, must
      appear in the required order.

    v2 (dossier-at-onboarding D3, D4) adds:

    * ``branch-protection:``, ``commits:`` and ``github:default-branch``
      citations must match a working agreement read at analysis time;
      ``owner:onboarding`` needs the owner's answers and is allowed only in
      the Purpose section.
    * Every claim in the branching section cites a working agreement, and a
      claim citing an inferred one says "(inferred)".
    """
    log_lines: list[str] = []
    body = _strip_frontmatter(markdown)
    version = dossier_version(markdown)

    section_check = _check_section_order(body, version)
    if section_check:
        log_lines.append(f"section_order: {section_check}")
        return VerifierResult(False, "\n".join(log_lines), 0, 0)

    citations = list(_CITATION_PATTERN.finditer(body))
    sources = list(_SOURCE_CITATION.finditer(body)) if version == CREW_VERSION else []
    if not citations and not sources:
        log_lines.append("no path:line citations found in dossier body")
        return VerifierResult(False, "\n".join(log_lines), 0, 0)

    if pinned:
        dirty = _pinned_checkout_problem(root, commit_sha)
        if dirty:
            log_lines.append(f"pinned: {dirty}")
            return VerifierResult(False, "\n".join(log_lines), len(citations), len(citations))

    failed = 0
    for m in citations:
        path, start, end = m.group(1), int(m.group(2)), m.group(3)
        end_line = int(end) if end else start
        problem = (
            _check_pinned_citation(root, commit_sha, path, start, end_line)
            if pinned
            else _check_citation(root, commit_sha, path, start, end_line)
        )
        if problem:
            failed += 1
            log_lines.append(f"`{path}:{start}` -> {problem}")

    if version == CREW_VERSION:
        problems = _check_v2(body, agreements, owner_answers)
        failed += len(problems)
        log_lines.extend(problems)

    total = len(citations) + len(sources)
    if failed:
        log_lines.insert(0, f"{failed}/{total} citations failed")
        return VerifierResult(False, "\n".join(log_lines), total, failed)

    log_lines.append(f"all {total} citations resolved at {commit_sha[:8]}")
    return VerifierResult(True, "\n".join(log_lines), total, 0)


def _section_bodies(body: str, version: str) -> dict[str, str]:
    """``{header: text}`` for the version's headers present in ``body``."""
    marks = sorted(
        (idx, header) for header, _ in headers_for(version) if (idx := body.find(header)) >= 0
    )
    out: dict[str, str] = {}
    for i, (idx, header) in enumerate(marks):
        nxt = marks[i + 1][0] if i + 1 < len(marks) else len(body)
        out[header] = body[idx + len(header) : nxt]
    return out


def _evidence_of(line: str) -> list[str]:
    """Every citation in ``line``, normalised to agreement evidence form."""
    out = [m.group(1) for m in _SOURCE_CITATION.finditer(line)]
    for m in _CITATION_PATTERN.finditer(line):
        end = m.group(3) or m.group(2)
        out.append(f"{m.group(1)}:{m.group(2)}-{end}")
    return out


def _check_v2(body: str, agreements: tuple[WorkingAgreement, ...], owner_answers: str) -> list[str]:
    problems: list[str] = []
    known = {a.evidence: a for a in agreements}
    sections = _section_bodies(body, CREW_VERSION)

    for m in _SOURCE_CITATION.finditer(body):
        cite = m.group(1)
        if cite == OWNER_CITATION:
            if not owner_answers.strip():
                problems.append(f"`{cite}` -> the owner gave no onboarding answers")
        elif cite not in known:
            problems.append(f"`{cite}` -> no working agreement says so")
    # Only the Purpose section may cite the owner.
    tag = f"`{OWNER_CITATION}`"
    outside = body.count(tag) - sections.get(PURPOSE_HEADER, "").count(tag)
    if outside > 0:
        problems.append(f"{tag} -> only the Purpose section may cite the owner")

    for raw in sections.get(BRANCHING_HEADER, "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cited = [known[e] for e in _evidence_of(line) if e in known]
        if not cited:
            problems.append(f"branching claim with no matching agreement: {line[:120]!r}")
        elif any(a.kind == "inferred" for a in cited) and "(inferred)" not in line:
            problems.append(f"inferred agreement not marked (inferred): {line[:120]!r}")
    return problems


def _check_section_order(body: str, version: str = CREW_VERSION_V1) -> str | None:
    """Return a problem description if required sections are missing/out of order."""
    cursor = 0
    for header, section in headers_for(version):
        idx = body.find(header, cursor)
        if idx < 0:
            return f"missing or out-of-order section: '{header}' ({section.value})"
        cursor = idx + len(header)
    return None


def _check_citation(root: Path, commit_sha: str, path: str, start: int, end: int) -> str | None:
    """Return None if citation is valid; else a problem string."""
    if end < start:
        return f"end line {end} < start line {start}"
    if not (root / path).exists() and not _git_path_exists(root, commit_sha, path):
        return "path does not exist at commit_sha"
    line_count = _git_line_count(root, commit_sha, path)
    if line_count is None:
        # Fall back to live tree; if that fails too, treat as missing.
        try:
            live = (root / path).read_text(errors="replace")
            line_count = live.count("\n") + 1
        except (OSError, ValueError):
            return "path does not exist at commit_sha"
    if end > line_count:
        return f"end line {end} > file length {line_count}"
    return None


_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


def _pinned_checkout_problem(root: Path, commit_sha: str) -> str | None:
    """Why a pinned check can't trust ``root``, or None."""
    if not _SHA.fullmatch(commit_sha or ""):
        return f"commit_sha is not a full commit id: {commit_sha!r}"
    try:
        kind = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-t", commit_sha],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return "the commit object is missing"
    if kind != "commit":
        return f"commit_sha names a {kind}, not a commit"
    if status.strip():
        return "the checkout has uncommitted changes"
    return None


def _check_pinned_citation(
    root: Path, commit_sha: str, path: str, start: int, end: int
) -> str | None:
    """Like :func:`_check_citation`, from the Git object only, never the disk."""
    if start < 1:
        return f"start line {start} < 1"
    if end < start:
        return f"end line {end} < start line {start}"
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "cat-file", "blob", f"{commit_sha}:{path}"],
            check=True,
            capture_output=True,
            timeout=5,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return "path does not exist at commit_sha"
    line_count = len(out.splitlines())
    if end > line_count:
        return f"end line {end} > file length {line_count}"
    return None


def _strip_frontmatter(markdown: str) -> str:
    if markdown.startswith("---\n"):
        end = markdown.find("\n---\n", 4)
        if end >= 0:
            return markdown[end + 5 :]
    return markdown


# ---------------------------------------------------------------------------
# Crew entrypoint.
# ---------------------------------------------------------------------------


@observe_crew("discoverer")
def run_discoverer(
    manifest: Manifest,
    *,
    api_key: str | None = None,
    dry_run: bool = True,
    readings: RepoReadings | None = None,
    output_override: str | None = None,
) -> DossierDraft | None:
    """Run the discoverer crew for a project. Returns a DossierDraft on success.

    ``dry_run`` (default) returns ``None`` after collecting readings — no LLM
    calls, no persistence. ``output_override`` short-circuits the LLM stage
    and is used by tests + the operator-supplied dossier path.
    """
    add_metadata(
        crew="discoverer",
        project=manifest.name,
        dry_run=dry_run,
    )

    if readings is None:
        from minions.working_tree import resolve_working_tree

        cache_dir = Path(__file__).resolve().parents[3] / "data" / "local" / "clones"
        root = resolve_working_tree(manifest, cache_dir=cache_dir)
        readings = collect_repo_readings(manifest, root)

    if dry_run and output_override is None:
        logger.info(
            "discoverer dry-run for %s at %s — no LLM, no persistence",
            manifest.name,
            readings.commit_sha[:8],
        )
        return None

    def verify(md: str) -> VerifierResult:
        return verify_dossier(
            md,
            root=readings.root,
            commit_sha=readings.commit_sha,
            agreements=readings.agreements,
            owner_answers=readings.owner_answers,
        )

    if output_override is not None:
        markdown = output_override
        verifier = verify(markdown)
    else:
        if api_key is None:
            raise ValueError("api_key required when dry_run=False and no override")
        markdown = _produce(manifest, readings, api_key, feedback=None)
        verifier = verify(markdown)
        if not verifier.ok:
            # D1: the discoverer's own retry, told what the verifier rejected.
            logger.info("dossier verifier failed for %s; retrying once", manifest.name)
            markdown = _produce(manifest, readings, api_key, feedback=verifier.log)
            verifier = verify(markdown)

    sections_present = _sections_in_markdown(markdown)

    draft = DossierDraft(
        project=manifest.name,
        commit_sha=readings.commit_sha,
        markdown=markdown,
        sections_present=sections_present,
        verifier_log=verifier.log,
        crew_version=dossier_version(markdown),
        generated_at=datetime.now(UTC),
    )

    if not verifier.ok:
        # Per spec: verifier failure aborts the run BEFORE persistence / PR open.
        # We return the draft for inspection so the caller can decide whether
        # to log it; we do NOT save it to the store here.
        logger.warning(
            "dossier verifier failed for %s: %s",
            manifest.name,
            verifier.log,
        )
        raise DossierVerificationError(verifier.log, draft=draft)

    return draft


def _produce(
    manifest: Manifest, readings: RepoReadings, api_key: str, *, feedback: str | None
) -> str:
    """One crew run, with cost attribution and a run id for transcripts."""
    set_attribution(
        project=manifest.name,
        decision_id=None,
        role="team_architect",  # primary author; cost shows up under architect
        tenant_id=manifest.tenant_id,
        founder=manifest.tenant_id is None,
    )
    try:
        with crew_run(
            crew="discoverer",
            project=manifest.name,
            agents=[
                "team_architect",
                "cloud_devops",
                "security_champion",
                "principal",
            ],
            decision_id=None,
            tenant_id=manifest.tenant_id,
        ) as run_id:
            return _llm_produce_markdown(
                manifest, readings, api_key, run_id=run_id, feedback=feedback
            )
    finally:
        clear_attribution()


class DossierVerificationError(RuntimeError):
    """Raised when the verifier rejects a produced dossier."""

    def __init__(self, log: str, *, draft: DossierDraft) -> None:
        super().__init__(log)
        self.draft = draft


# ---------------------------------------------------------------------------
# LLM stage — sequential CrewAI crew across the four roles.
# ---------------------------------------------------------------------------


def _llm_produce_markdown(
    manifest: Manifest,
    readings: RepoReadings,
    api_key: str,
    *,
    run_id: str | None = None,
    feedback: str | None = None,
) -> str:
    from crewai import Crew, Process, Task

    from minions.crews.factory import make_crewai_agent

    # Retain MinionAgents so transcript capture can pick up display_name.
    architect_min = build_named_agent(
        Role.TEAM_ARCHITECT,
        project=manifest.name,
        manifest=manifest,
    )
    devops_min = build_named_agent(
        Role.CLOUD_DEVOPS,
        project=manifest.name,
        manifest=manifest,
    )
    security_min = build_named_agent(
        Role.SECURITY_CHAMPION,
        project=manifest.name,
        manifest=manifest,
    )

    architect = make_crewai_agent(
        architect_min,
        api_key=api_key,
        max_tokens=4000,
    )
    devops = make_crewai_agent(
        devops_min,
        api_key=api_key,
        max_tokens=2000,
    )
    security = make_crewai_agent(
        security_min,
        api_key=api_key,
        max_tokens=2000,
    )
    principal_min = build_named_agent(
        Role.PRINCIPAL,
        project=manifest.name,
        manifest=manifest,
    )
    principal = make_crewai_agent(
        principal_min,
        api_key=api_key,
        max_tokens=4000,
    )

    context = _render_readings_for_prompt(readings)

    product_task = Task(
        description=_prompt(
            "TEAM_ARCHITECT",
            sections=(
                PURPOSE_HEADER,
                "# Functional requirements",
                "# Non-functional requirements",
            ),
            context=context,
            owner_answers=readings.owner_answers,
            feedback=feedback,
        ),
        agent=architect,
        expected_output=(
            "Three markdown sections (# Purpose, # Functional requirements, "
            "# Non-functional requirements). Every claim cites a file, or "
            "`owner:onboarding` in # Purpose only."
        ),
    )
    arch_task = Task(
        description=_prompt(
            "TEAM_ARCHITECT",
            sections=("# Architecture", "# Data model & flows"),
            context=context,
            feedback=feedback,
        ),
        agent=architect,
        expected_output=(
            "Two markdown sections (# Architecture, # Data model & flows). "
            "Every claim cites a file with `path:line` or `path:start-end`."
        ),
    )
    devops_task = Task(
        description=_prompt(
            "CLOUD_DEVOPS",
            sections=("# Build & run", "# Infra & deploy topology"),
            context=context,
            feedback=feedback,
        ),
        agent=devops,
        expected_output=(
            "Two markdown sections (# Build & run, # Infra & deploy topology) with cited claims."
        ),
    )
    security_task = Task(
        description=_prompt(
            "SECURITY_CHAMPION",
            sections=("# Security posture",),
            context=context,
            feedback=feedback,
        ),
        agent=security,
        expected_output="One markdown section (# Security posture) with cited claims.",
    )
    principal_task = Task(
        description=_prompt(
            "PRINCIPAL",
            sections=(
                "# Hot spots",
                "# Tech-debt register",
                "# Recent incidents (last 90d)",
                "# Open questions for operator",
            ),
            context=context,
            feedback=feedback,
        ),
        agent=principal,
        expected_output=(
            "Four markdown sections (Hot spots, Tech-debt register, Recent "
            "incidents, Open questions) with cited claims for the first three."
        ),
    )

    crew = Crew(
        agents=[architect, devops, security, principal],
        tasks=[product_task, devops_task, arch_task, security_task, principal_task],
        process=Process.sequential,
        verbose=False,
    )
    result = crew.kickoff()

    product_md = _task_output(product_task) or ""
    arch_md = _task_output(arch_task) or str(result)
    devops_md = _task_output(devops_task) or ""
    security_md = _task_output(security_task) or ""
    principal_md = _task_output(principal_task) or ""

    # Phase 3 of crew-transcripts: persist each role's output so the
    # Stage feed + per-run transcript page can render the working session.
    if run_id:
        from minions.transcripts.capture import record_task_default

        for seq, (agent_min, role_str, task) in enumerate(
            [
                (architect_min, "team_architect", product_task),
                (architect_min, "team_architect", arch_task),
                (devops_min, "cloud_devops", devops_task),
                (security_min, "security_champion", security_task),
                (principal_min, "principal_engineer", principal_task),
            ]
        ):
            record_task_default(
                run_id=run_id,
                project=manifest.name,
                crew="discoverer",
                agent_role=role_str,
                agent_display_name=agent_min.display_name,
                sequence=seq,
                role_in_conversation="task_output",
                task_output=task.output,
            )

    return assemble_dossier(
        readings=readings,
        product_md=product_md,
        branching_md=render_branching_section(readings.agreements),
        architect_md=arch_md,
        devops_md=devops_md,
        security_md=security_md,
        principal_md=principal_md,
    )


def _task_output(task: object) -> str | None:
    """Best-effort extract of a Task's raw text output."""
    out = getattr(task, "output", None)
    if out is None:
        return None
    raw = getattr(out, "raw", None)
    if isinstance(raw, str):
        return raw
    return str(out)


def render_branching_section(agreements: tuple[WorkingAgreement, ...]) -> str:
    """The branching section, written from the working agreements alone
    (D3): it restates them, so it can never claim what was not read."""
    lines = [BRANCHING_HEADER, ""]
    if not agreements:
        return ""
    lines.extend(f"- {a.render_cited()}" for a in agreements)
    return "\n".join(lines)


def assemble_dossier(
    *,
    readings: RepoReadings,
    architect_md: str,
    devops_md: str,
    security_md: str,
    principal_md: str,
    product_md: str = "",
    branching_md: str = "",
) -> str:
    """Concatenate per-role markdown into the final dossier body with frontmatter,
    in the v2 order: product, devops, branching, architect, security, principal."""
    frontmatter = (
        "---\n"
        f"generated_at: {datetime.now(UTC).isoformat()}\n"
        f"commit_sha: {readings.commit_sha}\n"
        f"crew: {CREW_VERSION}\n"
        f"sections_present: "
        f"[{', '.join(s.value for s in REQUIRED_SECTION_ORDER_V2)}]\n"
        "---\n\n"
    )
    body = "\n\n".join(
        s.strip()
        for s in (product_md, devops_md, branching_md, architect_md, security_md, principal_md)
        if s and s.strip()
    )
    return frontmatter + body + "\n"


def _sections_in_markdown(markdown: str) -> list[DossierSection]:
    body = _strip_frontmatter(markdown)
    order = headers_for(dossier_version(markdown))
    return [section for header, section in order if header in body]


def _prompt(
    role: str,
    *,
    sections: tuple[str, ...],
    context: str,
    owner_answers: str = "",
    feedback: str | None = None,
) -> str:
    section_list = "\n".join(f"  - {s}" for s in sections)
    owner = ""
    if owner_answers.strip():
        owner = (
            "\n## The owner's own words (from onboarding)\n\n"
            "In # Purpose only, you may cite these as `owner:onboarding`.\n\n"
            + owner_answers.strip()
            + "\n"
        )
    retry = ""
    if feedback:
        retry = (
            "\n## Your last draft was rejected\n\n"
            "The verifier found these problems. Fix them; cite only what exists.\n\n"
            + feedback.strip()[:2000]
            + "\n"
        )
    return (
        textwrap.dedent(
            f"""\
        You are the {role} for this project. Produce the following dossier
        section(s) in markdown, in order, using only the repo readings below
        as source-of-truth:

        {section_list}

        ## Hard rules

        - Every concrete claim about the codebase MUST cite a file with
          backticks, in the form `path/to/file.ext:line` or
          `path/to/file.ext:start-end`. Example: "The webhook handler retries
          on 5xx (`src/webhook/handler.ts:42-71`)."
        - Do not fabricate paths. If you cannot cite a path from the readings
          below, do not make the claim.
        - When a claim is your inference rather than something the repo
          states, end it with "(inferred)".
        - Stay inside your assigned section(s). Do not emit other section
          headers.

        ## Repo readings

        {context}
        """
        )
        + owner
        + retry
    )


def _render_readings_for_prompt(r: RepoReadings) -> str:
    return textwrap.dedent(
        f"""\
        Project: {r.project}
        Commit:  {r.commit_sha}

        ### Directory tree (depth 2)
        ```
        {r.tree_summary}
        ```

        ### Package / dependency files
        {r.package_files or "(none found)"}

        ### CI files
        {r.ci_files or "(none found)"}

        ### Infra / deploy files
        {r.infra_files or "(none found)"}

        ### README excerpt
        {r.readme_excerpt or "(no README)"}

        ### Recent commits (most recent first)
        {r.history_note}
        {r.recent_commits or "(no git history)"}

        ### Source files (current contents; cite these for what the code does)
        {r.source_excerpts or "(none read)"}

        ### High-churn files (last 90d)
        {r.high_churn_files or "(no git history)"}

        ### Top TODO/FIXME-heavy files
        {r.todo_top_files or "(none)"}
        """
    )


# ---------------------------------------------------------------------------
# Filesystem + git helpers (no LLM).
# ---------------------------------------------------------------------------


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


def _git_head(root: Path) -> str:
    if not (root / ".git").exists():
        return "unknown"
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return out.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "unknown"


def _git_path_exists(root: Path, sha: str, path: str) -> bool:
    if sha == "unknown":
        return False
    try:
        subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{sha}:{path}"],
            check=True,
            capture_output=True,
            timeout=5,
        )
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def _git_line_count(root: Path, sha: str, path: str) -> int | None:
    if sha == "unknown":
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "show", f"{sha}:{path}"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return out.stdout.count("\n") + 1
    except (subprocess.SubprocessError, OSError):
        return None


def _render_tree(root: Path, *, max_depth: int, max_entries: int) -> str:
    lines: list[str] = []
    count = 0
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        parts = rel.parts
        if any(p in _SKIP_DIRS for p in parts):
            continue
        if len(parts) > max_depth:
            continue
        prefix = "  " * (len(parts) - 1)
        suffix = "/" if path.is_dir() else ""
        lines.append(f"{prefix}{parts[-1]}{suffix}")
        count += 1
        if count >= max_entries:
            lines.append("… (truncated)")
            break
    return "\n".join(lines)


def _render_package_files(root: Path) -> str:
    names = (
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "Cargo.toml",
        "go.mod",
        "Gemfile",
    )
    found: list[str] = []
    for name in names:
        for p in root.rglob(name):
            if any(part in _SKIP_DIRS for part in p.parts):
                continue
            found.append(f"- `{p.relative_to(root)}`")
    return "\n".join(sorted(set(found)))


MAX_CI_CHARS_PER_FILE = 2000


def _fenced(path: Path, root: Path, max_chars: int) -> str:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return f"- `{path.relative_to(root)}` (unreadable)"
    cut = text[:max_chars] + ("\n# … truncated" if len(text) > max_chars else "")
    return f"- `{path.relative_to(root)}`\n```\n{cut}\n```"


def _render_ci_files(root: Path) -> str:
    """CI files with their contents (first-user test M1: the Python version
    CI pins is in the file, not its name)."""
    found: list[str] = []
    wf = root / ".github" / "workflows"
    if wf.is_dir():
        for p in sorted(wf.glob("*.y*ml")):
            found.append(_fenced(p, root, MAX_CI_CHARS_PER_FILE))
    for fname in ("amplify.yml", ".circleci/config.yml", ".gitlab-ci.yml", "azure-pipelines.yml"):
        p = root / fname
        if p.exists():
            found.append(_fenced(p, root, MAX_CI_CHARS_PER_FILE))
    return "\n".join(found)


_SOURCE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".rb", ".java")
SMALL_REPO_SOURCE_FILES = 25
MAX_SOURCE_CHARS_PER_FILE = 3000
MAX_SOURCE_CHARS_TOTAL = 24000
_ENTRY_POINT_NAMES = ("__init__.py", "__main__.py", "cli.py", "main.py", "app.py", "index.ts")


def _render_source_excerpts(root: Path) -> str:
    """Source file contents: every file of a small repo, else entry points.

    Bounded by MAX_SOURCE_CHARS_TOTAL so a big repo cannot crowd the prompt.
    """
    files = [
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix in _SOURCE_SUFFIXES
        and not any(part in _SKIP_DIRS for part in p.relative_to(root).parts)
    ]
    if len(files) > SMALL_REPO_SOURCE_FILES:
        files = [p for p in files if p.name in _ENTRY_POINT_NAMES]
    files.sort(key=lambda p: (len(p.relative_to(root).parts), str(p)))
    out: list[str] = []
    total = 0
    for p in files:
        block = _fenced(p, root, MAX_SOURCE_CHARS_PER_FILE)
        if total + len(block) > MAX_SOURCE_CHARS_TOTAL:
            out.append(f"- ({len(files) - len(out)} more source file(s) not shown)")
            break
        total += len(block)
        out.append(block)
    return "\n".join(out)


def _deepen_history(root: Path, *, depth: int = 50) -> str:
    """Fetch enough history for the commit readings, or say it is partial.

    The working tree is a ``--depth=1`` clone, so ``git log`` showed one
    commit and the dossier claimed the repo had a single commit (first-user
    test M1). Best-effort: on any failure the readings say so instead.
    """
    if not (root / ".git").exists():
        return ""

    def _shallow() -> bool:
        try:
            out = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "--is-shallow-repository"],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (subprocess.SubprocessError, OSError):
            return False
        return out.stdout.strip() == "true"

    if not _shallow():
        return ""
    with contextlib.suppress(subprocess.SubprocessError, OSError):
        subprocess.run(
            ["git", "-C", str(root), "fetch", "--quiet", f"--deepen={depth - 1}"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
    if _shallow():
        return (
            "(Partial history: this is a shallow clone, so the list below may "
            "not reach the first commit. Do not state how many commits the "
            "repo has.)"
        )
    return ""


def _render_infra_files(root: Path) -> str:
    candidates = (
        "vercel.json",
        "fly.toml",
        "render.yaml",
        "Dockerfile",
        "docker-compose.yml",
        "next.config.js",
        "next.config.ts",
        "next.config.mjs",
        "firebase.json",
        "wrangler.toml",
        "serverless.yml",
    )
    found: list[str] = []
    for name in candidates:
        for p in root.rglob(name):
            if any(part in _SKIP_DIRS for part in p.parts):
                continue
            found.append(f"- `{p.relative_to(root)}`")
    return "\n".join(sorted(set(found)))


def _render_readme(root: Path, *, max_chars: int) -> str:
    for name in ("README.md", "README.rst", "README.txt", "README"):
        p = root / name
        if p.exists():
            try:
                text = p.read_text(errors="replace").strip()
            except OSError:
                return ""
            return text[:max_chars] + ("…" if len(text) > max_chars else "")
    return ""


def _render_recent_commits(root: Path, *, limit: int) -> str:
    if not (root / ".git").exists():
        return ""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "log", f"-n{limit}", "--pretty=format:%h %s"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, OSError):
        return ""
    return out.stdout.strip()


def _render_high_churn(root: Path, *, days: int, limit: int) -> str:
    if not (root / ".git").exists():
        return ""
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "log",
                f"--since={days}.days",
                "--name-only",
                "--pretty=format:",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        return ""
    counts: dict[str, int] = {}
    for line in out.stdout.splitlines():
        name = line.strip()
        if not name or any(part in _SKIP_DIRS for part in Path(name).parts):
            continue
        counts[name] = counts.get(name, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])[:limit]
    return "\n".join(f"- `{p}` ({n} touches)" for p, n in ranked)


def _render_todo_top(root: Path, *, limit: int) -> str:
    pattern = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b")
    hits: dict[str, int] = {}
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        if p.suffix.lower() not in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".rb"}:
            continue
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        n = len(pattern.findall(text))
        if n:
            hits[str(p.relative_to(root))] = n
    ranked = sorted(hits.items(), key=lambda kv: -kv[1])[:limit]
    return "\n".join(f"- `{path}` ({n})" for path, n in ranked)
