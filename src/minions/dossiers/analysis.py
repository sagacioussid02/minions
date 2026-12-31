"""Dossier analysis for one tenant project (dossier-at-onboarding D1, D6).

The ``dossier_analysis`` job runs this once a project is onboarded, and the
scheduler backstop runs it for a project that has no dossier and has never
had an analysis. The steps, each recorded on the job's run:

``clone`` → ``read`` → ``draft`` (the discoverer, which verifies its own
output and retries once) → ``store`` → ``queue_next``.

Outcomes:

* ``drafted``: the verified draft is stored; planning and scrum are queued.
* ``grounding``: the verifier rejected the draft after the discoverer's own
  retry. The draft is stored ``rejected`` with the verifier log, and planning
  and scrum are still queued. A retry cannot change it.
* ``budget``: the tenant is over its monthly budget. Nothing is spent;
  planning and scrum are queued (they meet the same budget gate).
* ``machinery``: clone, model or provider trouble. It retries; on the last
  attempt planning and scrum are queued anyway, so a broken analysis never
  blocks the project.

Opening the dossier PR (D5) and the v2 sections (D2, D3) come in later tasks.
The next steps queued here are planning and scrum with the same dedupe keys
onboarding uses; the direction session joins them with ``ten-sprint-plan``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID

from minions.crews.discoverer import DossierVerificationError, RepoReadings
from minions.dossiers.agreements import (
    MergeHistory,
    Protection,
    history_branches,
    read_working_agreements,
)
from minions.jobs.models import Job, JobKind, dossier_analysis_key, ritual_key
from minions.jobs.store import JobStore
from minions.models.dossier import DossierDraft, DossierStatus
from minions.models.manifest import Manifest
from minions.runs.api import RunHandle, current_run

AnalysisStatus = Literal["drafted", "grounding", "budget", "machinery", "dry_run"]

QUEUED_AFTER: tuple[JobKind, ...] = (JobKind.WEEKLY_PLANNING, JobKind.SCRUM)
NEXT_SOURCE = "dossier_analysis"

__all__ = ["AnalysisDeps", "AnalysisOutcome", "dossier_analysis_key", "run_dossier_analysis"]


@dataclass(frozen=True)
class AnalysisOutcome:
    status: AnalysisStatus
    detail: str
    draft_id: str | None = None
    queued: tuple[str, ...] = ()

    def line(self) -> str:
        """The job's outcome note."""
        queued = f"; queued {', '.join(self.queued)}" if self.queued else ""
        return f"dossier analysis {self.status}: {self.detail}{queued}"[:300]


@dataclass
class AnalysisDeps:
    """What the analysis needs from the outside world; injected so tests
    never clone, call a model or touch a database."""

    resolve_tree: Callable[[Manifest], Path]
    collect_readings: Callable[[Manifest, Path], RepoReadings]
    discover: Callable[[Manifest, RepoReadings], DossierDraft | None]
    save_draft: Callable[[DossierDraft], DossierDraft]
    over_budget: Callable[[Manifest], str | None]
    jobs: JobStore | None = None
    # D5: open the dossier PR and ask the owner; returns the draft as it now
    # stands (pr_open). None, or a manifest that keeps the dossier private,
    # opens nothing.
    open_pr: Callable[[Manifest, DossierDraft], DossierDraft] | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(tz=UTC)


QA_CREW_VERSION = "onboarding-qa/v1"


class _ReadsGitHub(Protocol):
    def get_branch_protection(self, branch: str) -> dict[str, Any] | None: ...
    def recent_merge_subjects(self, branch: str, *, limit: int = 200) -> list[str]: ...


def owner_answers_for(drafts: list[DossierDraft]) -> str:
    """The owner's onboarding answers, kept as a Q&A draft (onboarding-v2 D5)."""
    qa = [d for d in drafts if d.crew_version == QA_CREW_VERSION]
    if not qa:
        return ""
    return max(qa, key=lambda d: d.generated_at).markdown


def with_agreements(
    readings: RepoReadings,
    manifest: Manifest,
    *,
    gh: _ReadsGitHub | None,
    owner_answers: str = "",
) -> RepoReadings:
    """Add the working agreements (D3) and the owner's answers to the readings.

    Without a GitHub client only the repo's own files are read. A GitHub
    error other than "not protected / not allowed" propagates: the analysis
    treats it as machinery trouble and the job retries.
    """
    default = manifest.source.default_branch or "main"
    protection: Protection | None = None
    history = MergeHistory()
    if gh is not None:
        protection = Protection.from_api(gh.get_branch_protection(default))
        for branch in history_branches(readings.root, default):
            history.by_branch[branch] = gh.recent_merge_subjects(branch)
    agreements = read_working_agreements(
        readings.root, default_branch=default, protection=protection, history=history
    )
    return replace(readings, agreements=tuple(agreements), owner_answers=owner_answers)


def queue_next(jobs: JobStore | None, tenant_id: UUID, project: str, now: datetime) -> list[str]:
    """Queue planning and scrum now (D6). The store's dedupe keeps an
    already-active one, so this is safe to call more than once."""
    if jobs is None:
        return []
    queued: list[str] = []
    for kind in QUEUED_AFTER:
        job = jobs.enqueue(
            Job(
                tenant_id=tenant_id,
                project=project,
                kind=kind,
                run_at=now,
                dedupe_key=ritual_key(tenant_id, project, kind),
                payload={"source": NEXT_SOURCE},
                created_at=now,
            )
        )
        if job.run_at <= now:
            queued.append(job.kind.value)
    return queued


def _step(run: RunHandle | None, name: str) -> AbstractContextManager[None]:
    return run.step(name) if run is not None else nullcontext()


def run_dossier_analysis(
    manifest: Manifest,
    *,
    tenant_id: UUID,
    project: str,
    deps: AnalysisDeps,
    final_attempt: bool,
    dry_run: bool = False,
    run: RunHandle | None = None,
) -> AnalysisOutcome:
    """Analyse one project. Never raises for an expected failure: the caller
    turns the outcome into the job's result (see ``make_dossier_analysis_handler``).

    ``project`` is the job's slug, used for the queued jobs' keys;
    ``manifest.name`` is the display name the dossier is stored under.
    """
    run = run if run is not None else current_run()

    def finish(status: AnalysisStatus, detail: str, draft_id: str | None = None) -> AnalysisOutcome:
        queued: list[str] = []
        if not dry_run and (status != "machinery" or final_attempt):
            with _step(run, "queue_next"):
                queued = queue_next(deps.jobs, tenant_id, project, deps.clock())
        return AnalysisOutcome(status, detail, draft_id, tuple(queued))

    reason = deps.over_budget(manifest)
    if reason is not None:
        return finish("budget", reason)

    try:
        with _step(run, "clone"):
            root = deps.resolve_tree(manifest)
        with _step(run, "read"):
            readings = deps.collect_readings(manifest, root)
    except Exception as e:  # noqa: BLE001 - machinery: retried by the job
        return finish("machinery", f"could not read the repo: {e}"[:200])

    if dry_run:
        return AnalysisOutcome(
            "dry_run", f"read {manifest.name} at {readings.commit_sha[:12]}; no model call"
        )

    try:
        with _step(run, "draft"):
            draft = deps.discover(manifest, readings)
    except DossierVerificationError as e:
        rejected = e.draft.model_copy(
            update={"status": DossierStatus.REJECTED, "verifier_log": str(e)}
        )
        with _step(run, "store"):
            deps.save_draft(rejected)
        first = str(e).splitlines()[0] if str(e) else "verifier rejected the draft"
        return finish("grounding", first[:200], str(rejected.id))
    except Exception as e:  # noqa: BLE001 - model or provider trouble
        return finish("machinery", f"the discoverer failed: {type(e).__name__}: {e}"[:200])

    if draft is None:
        return finish("machinery", "the discoverer returned no draft")
    with _step(run, "store"):
        deps.save_draft(draft)
    detail = f"{len(draft.sections_present)} sections at {draft.commit_sha[:12]}"
    if deps.open_pr is not None and manifest.dossier.publish:
        # The draft is already stored, so a PR failure does not rerun the
        # analysis: it is reported, and the next refresh opens it.
        try:
            with _step(run, "pr"):
                opened = deps.open_pr(manifest, draft)
                deps.save_draft(opened)
            detail += f"; PR #{opened.pr_number} open, the owner is asked"
        except Exception as e:  # noqa: BLE001 - reported on the outcome
            detail += f"; the dossier PR could not be opened ({type(e).__name__}: {e})"[:160]
    return finish("drafted", detail, str(draft.id))
