"""Weekly planning sweep — runs the planning crew across every active project.

Schedule: Mon 09:00 local (per `cadence_profiles.v0_frugal.weekly_planning`).
Outcome: one Decision Record per project, submitted for approval through the
standard pipeline (Decision Store + notifier).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import nullcontext, suppress
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, Field

from minions.activity import ActivityEntry, append
from minions.approval.service import NotificationError, resolve, submit_for_approval
from minions.approval.store import DecisionStore
from minions.budget import evaluate as evaluate_budget
from minions.budget import maybe_notify
from minions.config.portfolio import PortfolioConfig
from minions.crews.devils_advocate import attach_critique, should_critique
from minions.crews.plan_grounding import (
    PLANNER_VERSION,
    FileLookup,
    PlanFacts,
    SprintFact,
    SymbolLookup,
    surface_symbol_lookup,
)
from minions.crews.planning import (
    PlanningNothingGroundedError,
    PlanningRefusedStaleError,
    PriorSprint,
    run_planning_crew,
)
from minions.crews.security import attach_review as attach_security_review
from minions.crews.security import should_review as should_security_review
from minions.models.agile import AgileRitualRecord
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest, load_active_manifests
from minions.models.question import QuestionRecord
from minions.notify.base import Notifier
from minions.onboarding import build_profile
from minions.onboarding.profile import ProjectProfile
from minions.questions.outcomes import planning_notes
from minions.repo_health.store import in_cooldown
from minions.runs.api import activate, resolve_tenant, start_run
from minions.settings.derive import load_settings
from minions.settings.permit import ActionContext, Permit, may
from minions.sprint_audit.planning import last_audit_for
from minions.war_room.priority import live_room_for

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from minions.agents.memory_store_factory import AgentMemoryStoreLike
    from minions.agile.store_factory import AgileStoreLike
    from minions.baseline.store import BaselineStoreLike
    from minions.crews.engineer_runs_store_factory import EngineerRunStoreLike
    from minions.crews.plan_grounding import RefLookup
    from minions.direction.model import DirectionRecord
    from minions.direction.store import DirectionStoreLike
    from minions.dossiers.store_factory import DossierStoreLike
    from minions.github.client import GitHubClient
    from minions.repo_health.store import CloneHealthStoreLike
    from minions.runs.store import RunStoreLike


_WEEKDAY_NAMES = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def _weekday_name(idx: int) -> str:
    """Map ``datetime.weekday()`` (Mon=0…Sun=6) to the lowercase day name."""
    return _WEEKDAY_NAMES[idx]


class PlanningOutcome(BaseModel):
    project: str
    status: Literal["submitted", "skipped", "error", "throttled", "dossier_very_stale"]
    decision_id: str | None = None
    error: str | None = None
    profile_summary: str | None = None  # short one-line context for the digest
    budget_fraction: float | None = None  # populated when status == "throttled"
    # Populated only on the clone-health cooldown skip (#543): the
    # authoritative next-attempt time, carried structurally so the worker
    # defers the job to it instead of reading a date out of the error text.
    retry_after: datetime | None = None


class WeeklyPlanningReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[PlanningOutcome] = Field(default_factory=list)

    @property
    def submitted(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "submitted")

    @property
    def errored(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "error")

    @property
    def throttled(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "throttled")


def _run_outcome(runs: EngineerRunStoreLike | None, decision_id: str) -> SprintFact:
    """What an approved sprint's engineer run came to (#328)."""
    run = None
    if runs is not None:
        with suppress(Exception):
            run = runs.get(decision_id)
    if run is None or not run.pr_url:
        return "not_started"
    state = (run.pr_state or "").lower()
    if state == "merged":
        return "shipped"
    if state == "closed":
        return "not_shipped"
    return "in_progress"


def _project_sprints(store: DecisionStore, manifest: Manifest) -> list[Decision]:
    try:
        decisions = store.list_all()
    except Exception:  # noqa: BLE001
        logger.warning("could not read prior sprints for %s", manifest.name, exc_info=True)
        return []
    return [
        d
        for d in decisions
        if d.project == manifest.name
        and d.tenant_id == manifest.tenant_id
        and d.sprint_number is not None
        and "[DRY RUN]" not in d.summary
    ]


def sprint_facts(
    store: DecisionStore, manifest: Manifest, runs: EngineerRunStoreLike | None = None
) -> dict[int, SprintFact]:
    """What became of every prior sprint of the project, for the grounding
    check on sprint citations (#328). The newest record per number wins."""
    facts: dict[int, SprintFact] = {}
    for d in sorted(_project_sprints(store, manifest), key=lambda d: d.created_at):
        n = int(d.sprint_number or 0)
        if d.status in (DecisionStatus.APPROVED, DecisionStatus.EXECUTED):
            facts[n] = _run_outcome(runs, str(d.id))
        elif d.status is DecisionStatus.PENDING:
            facts[n] = "pending"
        elif d.status in (DecisionStatus.REJECTED, DecisionStatus.TIMED_OUT):
            facts.setdefault(n, "rejected")
    return facts


def recent_approved_sprints(
    store: DecisionStore,
    manifest: Manifest,
    *,
    limit: int = 3,
    runs: EngineerRunStoreLike | None = None,
) -> list[PriorSprint]:
    """Item titles of the project's latest approved or executed sprints (#229),
    with what became of each (#328).

    The planner gets them as "don't re-propose", and is told which shipped
    and which shipped nothing. Best effort: an unreadable store means
    planning goes ahead without them.
    """
    approved = sorted(
        (
            d
            for d in _project_sprints(store, manifest)
            if d.status in (DecisionStatus.APPROVED, DecisionStatus.EXECUTED)
        ),
        key=lambda d: d.sprint_number or 0,
        reverse=True,
    )[:limit]
    out: list[PriorSprint] = []
    for d in approved:
        plan = d.structured_plan
        titles = (
            [
                item.title
                for section in (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs)
                for item in section
            ]
            if plan is not None
            else []
        )
        out.append(PriorSprint(int(d.sprint_number or 0), titles, _run_outcome(runs, str(d.id))))
    return out


def _file_lookup(gh: object | None, branch: str) -> FileLookup | None:
    """A file's text on the default branch, for file-content claims (#328)."""
    read = getattr(gh, "get_text_file", None)
    if read is None:
        return None

    def lookup(path: str) -> str | None:
        text = read(path=path, branch=branch)
        return text if isinstance(text, str) else None

    return lookup


def _symbol_lookup(gh: object | None, branch: str) -> SymbolLookup | None:
    """The default branch's public surface as a symbol lookup
    (work-orders-plan-gate D2), built on the same GitHub client as
    ``PlanFacts``: the tree listing from ``list_files`` and file contents
    from ``get_text_file``. Without both reads the gate stays inert."""
    list_files = getattr(gh, "list_files", None)
    if list_files is None:
        return None

    def files() -> list[str] | None:
        paths = list_files(branch=branch)
        return paths if isinstance(paths, list) else None

    return surface_symbol_lookup(_file_lookup(gh, branch), files)


def _plan_permit(
    decision: Decision, manifest: Manifest, settings_store: Any, within_budget: bool | None
) -> Permit:
    """May this sprint plan run without the owner's approval (project-settings D3)?
    ``owner_approves`` (the default, and what an unsaved project gets) never does."""
    plan = decision.structured_plan
    has_features = None if plan is None else bool(plan.features)
    loaded = load_settings(settings_store, resolve_tenant(manifest.tenant_id), manifest)
    return may(
        loaded.settings,
        "run_sprint_plan",
        ActionContext(plan_has_features=has_features, within_budget=within_budget),
    )


def _has_real_sprint_proposal(store: DecisionStore, manifest: Manifest) -> bool:
    """Unknown history is not permission to draft or auto-approve a first plan."""
    return any(
        d.project == manifest.name
        and d.tenant_id == manifest.tenant_id
        and d.type is not DecisionType.DOSSIER_MERGE
        and (d.sprint_number is not None or d.structured_plan is not None)
        and "[DRY RUN]" not in d.summary
        for d in store.list_all()
    )


def _hold_first_draft_for_owner(store: DecisionStore, manifest: Manifest) -> bool:
    """#541: an unanswered dossier lets the first plan draft, not auto-start."""
    try:
        rows = store.list_all()
    except Exception:  # noqa: BLE001 - unknown approval state must not auto-start work
        logger.warning(
            "could not verify launch approval state for %s", manifest.name, exc_info=True
        )
        return True
    project = [d for d in rows if d.project == manifest.name and d.tenant_id == manifest.tenant_id]
    return any(
        d.type is DecisionType.DOSSIER_MERGE and d.status is DecisionStatus.PENDING for d in project
    ) and not any(
        d.type is not DecisionType.DOSSIER_MERGE
        and (d.sprint_number is not None or d.structured_plan is not None)
        and "[DRY RUN]" not in d.summary
        for d in project
    )


def _audit_gave_up(store: DecisionStore, manifest: Manifest) -> bool:
    """Whether the newest prior sprint's audit stopped retrying."""
    from minions.sprint_audit.close import gave_up

    prior = [d for d in _project_sprints(store, manifest) if isinstance(d.sprint_number, int)]
    if not prior:
        return False
    newest = max(prior, key=lambda d: (d.sprint_number or 0, d.created_at))
    return gave_up(newest)


def _knowledge_for(manifest: Manifest, *, live: bool) -> dict[str, Any]:
    """The planning keywords for company-knowledge K-3: none for a tenant
    with no project in the knowledge cohort (nothing is resolved or read);
    otherwise the pinned context (after a bounded inline refresh on live
    runs), its state, the refresh's disposition and the check run just
    before the context is shown. Never raises."""
    try:
        from minions.intelligence.cohort import enabled_projects

        tenant = str(manifest.tenant_id or "")
        if not tenant or not enabled_projects(tenant):
            return {}
        from minions.intelligence.live import resolve_canonical
        from minions.intelligence.planning import (
            KnowledgeContext,
            pin_for_planning,
            presentation_check,
        )

        pin = pin_for_planning(manifest, live=live)
    except Exception:  # noqa: BLE001 - knowledge never blocks planning
        return {}
    if pin.state == "disabled":
        return {}

    def check(ctx: KnowledgeContext) -> str | None:
        return presentation_check(ctx, manifest, resolve=lambda: resolve_canonical(manifest)[0])

    return {
        "knowledge": pin.context,
        "knowledge_state": pin.state,
        "knowledge_check": check,
        "knowledge_refresh": pin.refresh,
    }


def run_weekly_planning(
    *,
    projects_dir: Path,
    store: DecisionStore,
    notifier: Notifier,
    api_key: str | None = None,
    dry_run: bool = True,
    open_github_client: Callable[[Manifest], GitHubClient | None] | None = None,
    cost_log_path: Path | None = None,
    budget_notifications_path: Path | None = None,
    portfolio: PortfolioConfig | None = None,
    projects: list[str] | None = None,
    rotate: bool = False,
    agile_store: AgileStoreLike | None = None,
    activity_log_path: Path | None = None,
    sprints_path: Path | None = None,
    memory_store: AgentMemoryStoreLike | None = None,
    dossier_store: DossierStoreLike | None = None,
    source_job_id: str | None = None,
    question_outcomes: Callable[[Manifest], list[QuestionRecord]] | None = None,
    engineer_runs_store: EngineerRunStoreLike | None = None,
    baseline_store: BaselineStoreLike | None = None,
    direction_store: DirectionStoreLike | None = None,
    run_store: RunStoreLike | None = None,
    settings_store: Any = None,
    sprint_audit_store: Any = None,
    sprint_lifecycle_store: Any = None,
    settle_goal: Callable[[Manifest, int], Any] | None = None,
    clone_health_store: CloneHealthStoreLike | None = None,
) -> WeeklyPlanningReport:
    """Run the planning crew for every active project, fan out to approvals.

    `open_github_client` is an optional injection point for the CLI's existing
    `_open_github_client` helper; the entrypoint stays free of CLI imports so
    it remains importable from a runtime host.
    """
    import uuid
    from datetime import UTC, datetime  # local import keeps top of file lean

    started_dt = datetime.now(tz=UTC)
    started = started_dt.isoformat()
    manifests = load_active_manifests(projects_dir)
    if projects:
        wanted = {p.lower() for p in projects}
        manifests = {
            name: manifest for name, manifest in manifests.items() if name.lower() in wanted
        }
    elif rotate:
        # Budget mode: plan exactly one project per run, cycling through the
        # portfolio by ISO week number so each project is planned once every
        # N weeks. Pairs with a once-a-week cron to cap both Actions minutes
        # and LLM spend.
        ordered = sorted(manifests)
        if ordered:
            iso_week = started_dt.isocalendar().week
            pick = ordered[iso_week % len(ordered)]
            manifests = {pick: manifests[pick]}
    else:
        # Stagger-by-day filter: when a manifest sets ``planning_day``, only
        # run it on the matching UTC weekday. Explicit --project overrides
        # this (manual sweeps run regardless of the day). Manifests without
        # planning_day always run — preserves the legacy single-cron behavior
        # for projects the operator hasn't migrated yet.
        today = _weekday_name(started_dt.weekday())
        manifests = {
            name: m
            for name, m in manifests.items()
            if m.planning_day is None or m.planning_day == today
        }

    outcomes: list[PlanningOutcome] = []
    for name, manifest in sorted(manifests.items()):
        within_budget: bool | None = None
        try:
            # §6.5 throttle — skip non-critical planning when project is at ≥80%.
            # Dry-run sweeps cost $0, so let them through unconditionally.
            if not dry_run:
                bstate = evaluate_budget(manifest, cost_log_path=cost_log_path)
                if bstate.is_throttled:
                    if budget_notifications_path is not None:
                        maybe_notify(
                            bstate,
                            notifier=notifier,
                            notifications_path=budget_notifications_path,
                        )
                    outcomes.append(
                        PlanningOutcome(
                            project=name,
                            status="throttled",
                            error=f"budget {bstate.state} ({bstate.describe()})",
                            budget_fraction=bstate.fraction,
                        )
                    )
                    continue
                within_budget = True

            # #518: a project whose repo cannot be read backs off instead of
            # retrying the clone (and re-recording the identical failure)
            # every sweep. In cooldown the project simply stays in its
            # repo-unreadable blocked state — no clone attempt, no new
            # Activity entry. A store outage must not stop planning, so a
            # failed read is treated as "no state".
            health_tenant = resolve_tenant(manifest.tenant_id) or ""
            health_state = None
            if clone_health_store is not None and not dry_run:
                try:
                    health_state = clone_health_store.get(health_tenant, manifest.name)
                except Exception:  # noqa: BLE001 — a store outage is not a planning outage
                    logger.warning("clone-health read failed for %s", manifest.name, exc_info=True)
                    health_state = None
                if in_cooldown(health_state, datetime.now(tz=UTC)):
                    assert health_state is not None  # in_cooldown implies a state
                    outcomes.append(
                        PlanningOutcome(
                            project=name,
                            status="skipped",
                            error=(
                                "repo still unreadable — planning is backing off "
                                f"after {health_state.failures} failed clone "
                                "attempt(s); next attempt after "
                                f"{health_state.next_attempt_at.isoformat()}: "
                                f"{health_state.last_error}"
                            ),
                            retry_after=health_state.next_attempt_at,
                        )
                    )
                    continue

            gh = None
            if open_github_client is not None and manifest.source.kind == "github":
                gh = open_github_client(manifest)
            profile = None
            profile_error: str | None = None
            try:
                profile = build_profile(manifest, github_client=gh, dossier_store=dossier_store)
            except Exception as e:  # noqa: BLE001
                profile = None
                profile_error = f"{type(e).__name__}: {e}"[:300]
            if profile is None and not dry_run:
                # #415: a plan written without the repo's facts is a guess, and the
                # owner cannot tell. Say the repo could not be read and plan nothing.
                # #518: record that failure once per distinct error — identical
                # repeats only advance the clone-health counter and cooldown.
                record_event = True
                backoff_note = ""
                if clone_health_store is not None:
                    try:
                        new_state, record_event = clone_health_store.record_failure(
                            health_tenant,
                            manifest.name,
                            profile_error,
                            now=datetime.now(tz=UTC),
                        )
                        backoff_note = (
                            f" (clone failure #{new_state.failures}; next attempt "
                            f"after {new_state.next_attempt_at.isoformat()})"
                        )
                    except Exception:  # noqa: BLE001 — the loud failure still stands
                        logger.warning(
                            "clone-health write failed for %s", manifest.name, exc_info=True
                        )
                        record_event = True
                if record_event:
                    with suppress(Exception):
                        append(
                            ActivityEntry(
                                timestamp=datetime.now(tz=UTC),
                                event="sprint_skipped",
                                run_id=f"sprint-planning-{name}-{uuid.uuid4().hex}",
                                crew="weekly_planning",
                                project=manifest.name,
                                decision_id="",
                                agents=("product_owner",),
                                tenant_id=manifest.tenant_id,
                                extra={"reason": "repo_unreadable", "detail": profile_error},
                            ),
                            path=activity_log_path,
                        )
                outcomes.append(
                    PlanningOutcome(
                        project=name,
                        status="error",
                        error=(
                            "could not read the repo, so no sprint was planned "
                            f"(planning without its files and issues would be a guess): "
                            f"{profile_error or 'no profile'}{backoff_note}"
                        ),
                    )
                )
                continue
            if profile is not None and clone_health_store is not None and health_state is not None:
                # #518: the repo read fine again — the blocked state is over.
                with suppress(Exception):
                    clone_health_store.clear(health_tenant, manifest.name)

            # Launch projects are classified once, before the first plan
            # (always-busy-crew task 4). A no-op for everyone else.
            from minions.launch.onboard import (
                MISSING_BRIEF_CHECKED_REASON,
                MISSING_BRIEF_REASON,
                REPO_GROUNDED_GUIDANCE,
                brief_guidance,
                ensure_stage,
                needs_brief,
                repo_can_ground_first_plan,
            )
            from minions.sprint_delivery.policy import reliable_sprint_delivery_enabled

            manifest = ensure_stage(manifest, gh=gh)
            if baseline_store is not None and profile is not None and not dry_run:
                # project-direction A1: the first profile is the project's
                # starting point. Written once; a no-op on every later run.
                from minions.baseline.capture import capture_from_profile

                capture_from_profile(baseline_store, manifest, profile)
            brief_missing = needs_brief(manifest)
            sprint_delivery = reliable_sprint_delivery_enabled(manifest.tenant_id)
            pilot_first_draft = sprint_delivery and not _has_real_sprint_proposal(store, manifest)
            repo_grounded = (
                brief_missing and pilot_first_draft and repo_can_ground_first_plan(profile)
            )
            if brief_missing and not repo_grounded:
                # A fresh repo has nothing to ground a plan in but the owner's
                # words. Ask, rather than invent the goal.
                with suppress(Exception):
                    append(
                        ActivityEntry(
                            timestamp=datetime.now(tz=UTC),
                            event="sprint_skipped",
                            run_id=f"sprint-planning-{name}-{uuid.uuid4().hex}",
                            crew="weekly_planning",
                            project=manifest.name,
                            decision_id="",
                            agents=("product_owner",),
                            tenant_id=manifest.tenant_id,
                            extra={"reason": "needs_launch_brief"},
                        ),
                        path=activity_log_path,
                    )
                outcomes.append(
                    PlanningOutcome(
                        project=name,
                        status="skipped",
                        error=MISSING_BRIEF_CHECKED_REASON
                        if sprint_delivery
                        else MISSING_BRIEF_REASON,
                        profile_summary=_summarize_profile(profile),
                    )
                )
                continue

            # Bump the per-project sprint counter — first call returns 0
            # (Sprint 0), subsequent calls 1, 2, 3, … Failures here are
            # non-fatal; the Decision just lands without a sprint number.
            sprint_number: int | None = None
            if sprints_path is not None:
                try:
                    from minions.sprints.store_factory import make_sprint_counter_store

                    counter = make_sprint_counter_store(sprints_path)
                    sprint_number = counter.bump(manifest.name)
                except Exception:  # noqa: BLE001
                    sprint_number = None

            planning_manifest = manifest
            if question_outcomes is not None:
                # question-deadlines D5b: answers, crew decisions and drops
                # reach the plan as guidance, behind the normal approval gate.
                try:
                    notes = planning_notes(
                        question_outcomes(manifest), manifest.name, datetime.now(UTC)
                    )
                except Exception:  # noqa: BLE001 - planning goes ahead without them
                    notes = ""
                if notes:
                    merged = "\n\n".join(x for x in (manifest.planning_guidance, notes) if x)
                    planning_manifest = manifest.model_copy(update={"planning_guidance": merged})
            brief = REPO_GROUNDED_GUIDANCE if repo_grounded else brief_guidance(manifest)
            launch = None
            if manifest.launch_eligible:
                from minions.launch.mode import planning_directive, settings_for_manifest

                with suppress(Exception):
                    launch = settings_for_manifest(manifest, store.list_all())
                if launch is not None:
                    directive = planning_directive(
                        launch, stage=None if repo_grounded else manifest.stage
                    )
                    brief = "\n\n".join(x for x in (directive, brief) if x)
            if brief:
                merged = "\n\n".join(x for x in (planning_manifest.planning_guidance, brief) if x)
                planning_manifest = planning_manifest.model_copy(
                    update={"planning_guidance": merged}
                )
            # run-records task 4: the plan is a run, so its LLM spend and its
            # outcome are on one record. Dry runs record nothing.
            plan_run = (
                None
                if dry_run or run_store is None
                else start_run(
                    "plan",
                    f"Sprint {sprint_number} plan for {name}"
                    if sprint_number
                    else f"Plan for {name}",
                    tenant_id=manifest.tenant_id,
                    project=manifest.name,
                    actor=f"manager@{manifest.name}",
                    subject={"sprint_number": sprint_number},
                    store=run_store,
                )
            )
            # ten-sprint-plan D6: the sprint's settled goal (the owner's, their
            # confirmation, or the CTO, PO and PE's). Never blocks planning.
            goal = None
            if settle_goal is not None and sprint_number is not None:
                try:
                    goal = settle_goal(manifest, sprint_number)
                except Exception:  # noqa: BLE001 - plan without a settled goal
                    logger.warning("sprint goal for %s not settled", name, exc_info=True)
            last_audit, audit_unavailable = last_audit_for(
                sprint_audit_store,
                resolve_tenant(manifest.tenant_id),
                manifest.name,
                gave_up=_audit_gave_up(store, manifest),
            )
            # delivery-floor-owner-feedback D7: KPI targets steer the plan.
            # Never blocks planning (kpi_statuses_for returns [] on failure).
            kpi_statuses: list[Any] = []
            with suppress(Exception):
                from minions.kpis.steering import kpi_statuses_for
                from minions.kpis.store_factory import make_kpi_store

                kpi_statuses = kpi_statuses_for(
                    make_kpi_store(), resolve_tenant(manifest.tenant_id), manifest.name
                )
            # delivery-floor-owner-feedback D8: the planner reads the
            # project's learning rows (both project keys, sprint-close
            # rows first). Never blocks planning (learning_note_for
            # returns "" on failure).
            learning_note = ""
            with suppress(Exception):
                from minions.learning.sprint_close import learning_note_for
                from minions.learning.store_factory import make_agent_learning_store

                learning_note = learning_note_for(
                    make_agent_learning_store(
                        Path(__file__).resolve().parents[3]
                        / "data"
                        / "local"
                        / "agent_learning.json"
                    ),
                    manifest.tenant_id,
                    manifest.name,
                )
            # delivery-floor-owner-feedback D6: the plan must consume the
            # owner's feedback from the latest answered sprint_review.
            # Never blocks planning (feedback_items_for returns [] on
            # failure).
            feedback_items: list[Any] = []
            with suppress(Exception):
                from minions.questions import make_question_store
                from minions.questions.feedback import feedback_items_for

                feedback_items = feedback_items_for(
                    make_question_store(
                        Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
                    ),
                    manifest.name,
                )
            # crew-lead-loop D2: the plan must consume the prior sprint's
            # floor result. The close evidence is assembled from records
            # only — the sprint_floor record, the sprint_lead record
            # (KPI deltas from the close report, sprint_review state, the
            # lead close assessment) and the Decisions themselves (for
            # the D16 response-only chain). Never blocks planning
            # (close_evidence_for returns None on failure).
            close_evidence = None
            with suppress(Exception):
                from minions import activity as _activity
                from minions.questions import make_question_store
                from minions.sprint_audit.value_check import close_evidence_for

                _questions = make_question_store(
                    Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
                ).list_all()

                def _kpi_deltas_for(d: Any) -> list[Any]:
                    tenant = resolve_tenant(d.tenant_id)
                    if tenant is None or sprint_audit_store is None:
                        return []
                    with suppress(Exception):
                        audit = sprint_audit_store.for_decision(tenant, str(d.id))
                        return list(audit.kpi_changes) if audit is not None else []
                    return []

                def _fulfillments_for(d: Any, _project: str = manifest.name) -> list[Any]:
                    # PR-D3 (b): the predecessor value check READs the
                    # original decision's late-merge fulfillments, so a
                    # late merge credits the original sprint.
                    with suppress(Exception):
                        from minions.scheduled.sprint_close import make_close_stores

                        return list(
                            make_close_stores()[2].fulfillments_for(
                                tenant_id=d.tenant_id or "",
                                project=_project,
                                decision_id=str(d.id),
                            )
                        )
                    return []

                close_evidence = close_evidence_for(
                    decisions=store.list_all(),
                    floor_entries=_activity.read_events(["sprint_floor"], project=manifest.name),
                    lead_entries=_activity.read_events(["sprint_lead"], project=manifest.name),
                    questions=_questions,
                    kpi_deltas_for=_kpi_deltas_for,
                    current_sprint_number=sprint_number,
                    project=manifest.name,
                    tenant_id=manifest.tenant_id,
                    fulfillments_for=_fulfillments_for,
                )
            # company-knowledge K-3 (shadow): a cohort project's plan reads its
            # pinned baseline; every other project plans exactly as before
            # (no keyword is passed, so injected planners are unaffected).
            knowledge_kw = _knowledge_for(manifest, live=not dry_run)
            first_draft: dict[str, Any] = {"grounded_first_draft": True} if repo_grounded else {}
            try:
                with activate(plan_run) if plan_run is not None else nullcontext():
                    decision = run_planning_crew(
                        planning_manifest,
                        dry_run=dry_run,
                        api_key=api_key,
                        profile=profile,
                        sprint_number=sprint_number,
                        recent_sprints=recent_approved_sprints(
                            store, manifest, runs=engineer_runs_store
                        ),
                        ref_lookup=_ref_lookup(gh),
                        max_items=launch.max_plan_items if launch is not None else None,
                        **first_draft,
                        **knowledge_kw,
                        exempt_small=launch is not None
                        and manifest.stage == "fresh"
                        and not repo_grounded,
                        # #328: premises are checked against what prior sprints
                        # came to and what the repo's files say.
                        plan_facts=PlanFacts(
                            sprints=sprint_facts(store, manifest, engineer_runs_store),
                            read_file=_file_lookup(gh, manifest.source.default_branch),
                        ),
                        # work-orders-plan-gate D2: the symbol gate reads
                        # the same default branch through the same client.
                        symbol_lookup=_symbol_lookup(gh, manifest.source.default_branch),
                        # #178: a live war room on this project steers the plan.
                        war_room=live_room_for(manifest.name, manifest.tenant_id),
                        # project-direction B5: items trace to a milestone.
                        direction=direction_in_use(direction_store, manifest),
                        # sprint-audit D6: the last verdict and its reasons.
                        last_audit=last_audit,
                        audit_unavailable=audit_unavailable,
                        kpi_statuses=kpi_statuses,
                        learning_note=learning_note,
                        feedback=feedback_items,
                        close_evidence=close_evidence,
                        goal=goal,
                        architecture_note=_architecture_note(manifest)
                        + _owner_intent_note(
                            manifest, settings_store, dossier_store, sprint_number
                        ),
                    )
                if repo_grounded and (
                    decision.structured_plan is None or decision.structured_plan.features
                ):
                    raise PlanningNothingGroundedError(
                        project=name,
                        dropped=[
                            "Without an owner brief, the first draft must contain only structured non-feature work."
                        ],
                    )
                decision.tenant_id = manifest.tenant_id
                decision.source_job_id = source_job_id
                decision.__pydantic_extra__ = {
                    **(decision.__pydantic_extra__ or {}),
                    "planner_version": PLANNER_VERSION,
                    # #807: the knowledge baseline this plan read, on the
                    # record itself (the plan's own stamp keeps the detail).
                    **_knowledge_record_stamp(decision.structured_plan),
                }
                # PR-C item 5: a plan whose predecessor has no VERIFIED
                # terminal receipt is stamped "prior close unverified"
                # on the plan AND the decision record — never
                # indistinguishable from a first sprint. Records only;
                # a read failure stamps nothing and blocks nothing.
                if decision.structured_plan is not None:
                    with suppress(Exception):
                        from minions.questions import make_question_store as _mqs
                        from minions.scheduled.sprint_close import make_close_stores
                        from minions.sprint_audit.gate_release import (
                            PlanningFacts,
                            may_plan_next,
                            stamp_prior_close,
                        )

                        _pred = None
                        for _d in store.list_all():
                            if (
                                _d.project == manifest.name
                                and isinstance(_d.sprint_number, int)
                                and sprint_number is not None
                                and _d.sprint_number < sprint_number
                                and getattr(_d.status, "value", _d.status)
                                in ("approved", "executed")
                                and (_pred is None or _d.sprint_number > _pred.sprint_number)
                            ):
                                _pred = _d
                        if _pred is not None:
                            _terminal = make_close_stores()[2].terminal_for(
                                tenant_id=manifest.tenant_id or "",
                                project=manifest.name,
                                decision_id=str(_pred.id),
                            )
                            _tenant = resolve_tenant(_pred.tenant_id)
                            _audit = (
                                sprint_audit_store is not None
                                and _tenant is not None
                                and sprint_audit_store.for_decision(_tenant, str(_pred.id))
                                is not None
                            )
                            _lead_id = (
                                close_evidence.terminal_receipt_id
                                if close_evidence is not None
                                and close_evidence.decision_id == str(_pred.id)
                                # PR-D3 (a): the release requires the
                                # matched lead snapshot id on the
                                # evidence — a lead record must exist.
                                and close_evidence.lead_snapshot_id is not None
                                else None
                            )
                            _qs = _mqs(
                                Path(__file__).resolve().parents[3]
                                / "data"
                                / "local"
                                / "questions.json"
                            ).list_all()
                            from minions.sprint_audit.gate_release import (
                                owner_answer_releases as _oar,
                            )

                            _verdict = may_plan_next(
                                PlanningFacts(
                                    tenant_id=manifest.tenant_id or "",
                                    project=manifest.name,
                                    predecessor=_pred,
                                    in_flight=False,
                                    terminal=_terminal,
                                    audit_exists=bool(_audit),
                                    lead_receipt_id=_lead_id,
                                    owner_released=_oar(_qs, _pred.id, project=manifest.name),
                                )
                            )
                            decision.structured_plan = stamp_prior_close(
                                decision.structured_plan, _verdict
                            )
                            if _verdict.stamp is not None:
                                decision.__pydantic_extra__ = {
                                    **(decision.__pydantic_extra__ or {}),
                                    "prior_close_unverified": True,
                                    "prior_close_stamp": _verdict.stamp,
                                }
            except PlanningNothingGroundedError as nothing:
                if plan_run is not None:
                    plan_run.fail(
                        "grounding", "work",
                        "nothing grounded to plan: " + "; ".join(nothing.dropped)[:260],
                    )  # fmt: skip
                # #299 D3: say why there's no sprint, rather than propose
                # work the engineer can't build.
                with suppress(Exception):
                    append(
                        ActivityEntry(
                            timestamp=datetime.now(tz=UTC),
                            event="sprint_skipped",
                            run_id=f"sprint-planning-{name}-{uuid.uuid4().hex}",
                            crew="weekly_planning",
                            project=manifest.name,
                            decision_id="",
                            agents=("product_owner", "principal_engineer", "manager"),
                            tenant_id=manifest.tenant_id,
                            extra={
                                "sprint_number": sprint_number,
                                **({"reason": "needs_launch_brief"} if repo_grounded else {}),
                                # #488: the per-item verdicts are the record's
                                # point — carry them whole (item + its named
                                # contradiction) so the feed can list them
                                # instead of guessing at bundled causes.
                                "dropped": [d[:500] for d in nothing.dropped[:20]],
                                "dropped_total": len(nothing.dropped),
                            },
                        ),
                        path=activity_log_path,
                    )
                outcomes.append(
                    PlanningOutcome(
                        project=name,
                        status="skipped",
                        error=(
                            MISSING_BRIEF_CHECKED_REASON
                            if repo_grounded
                            else "nothing grounded to plan: " + "; ".join(nothing.dropped)[:500]
                        ),
                        profile_summary=_summarize_profile(profile),
                    )
                )
                continue
            except PlanningRefusedStaleError as refused:
                if plan_run is not None:
                    plan_run.fail(
                        "freshness", "policy", "the dossier is very stale; discovery queued"
                    )
                # Plant the queued-discovery decision so the next cron-discovery
                # sweep picks it up; record an outcome and move on.
                refused.queued.tenant_id = manifest.tenant_id
                with suppress(Exception):
                    store.save(refused.queued)
                outcomes.append(
                    PlanningOutcome(
                        project=name,
                        status="dossier_very_stale",
                        decision_id=str(refused.queued.id),
                        error=str(refused),
                    )
                )
                continue
            except Exception as e:
                if plan_run is not None:
                    plan_run.fail("planning", "machinery", f"{type(e).__name__}: {e}"[:300])
                raise
            # §9.3 — risk≥medium decisions get a Devil's Advocate critique
            # attached before notification. Non-fatal on failure.
            if should_critique(decision) and api_key is not None:
                with suppress(Exception):
                    attach_critique(
                        decision,
                        api_key=api_key,
                        portfolio=portfolio,
                        memory_store=memory_store,
                    )
            # §9.4 — security review on risk>=medium. Same gate as DA, runs
            # independently so a parse failure doesn't drop the critique too.
            if should_security_review(decision) and api_key is not None:
                with suppress(Exception):
                    attach_security_review(decision, api_key=api_key, portfolio=portfolio)
            notify_error: str | None = None
            permit = _plan_permit(decision, manifest, settings_store, within_budget)
            # The pilot's first draft still waits for approval, even if the brief
            # was saved and the tenant normally permits within-policy starts.
            auto_approved = (
                not pilot_first_draft
                and permit.allowed
                and not _hold_first_draft_for_owner(store, manifest)
            )
            try:
                if auto_approved:
                    # The owner's settings let plans within policy run without
                    # approval: record it as approved, and tell the owner.
                    decision.status = DecisionStatus.PENDING
                    store.save(decision)
                    resolve(
                        decision.id, store=store, notifier=notifier,
                        action="approve", reason=f"Within your settings: {permit.reason}",
                    )  # fmt: skip
                else:
                    submit_for_approval(decision, store=store, notifier=notifier)
            except NotificationError as e:
                # #226: the proposal is saved and waiting; only the owner's
                # notification failed (after retries). Finish as submitted,
                # and make the failure loud instead of failing the run.
                notify_error = f"owner notification FAILED: {e.cause}"
                append(
                    ActivityEntry(
                        timestamp=datetime.now(tz=UTC),
                        event="notification_failed",
                        run_id=f"notify-{decision.id}",
                        crew="weekly_planning",
                        project=manifest.name,
                        decision_id=str(decision.id),
                        agents=("manager",),
                        error=str(e.cause)[:500],
                        tenant_id=manifest.tenant_id,
                        extra={"sprint_number": decision.sprint_number},
                    ),
                    path=activity_log_path,
                )
            except Exception as e:
                if plan_run is not None:
                    plan_run.fail("submit", "machinery", f"{type(e).__name__}: {e}"[:300])
                raise
            # ten-sprint-plan D1: this sprint's goal is planned; it leaves the
            # intent section (the settings history keeps it).
            plan_tenant = resolve_tenant(manifest.tenant_id)
            if (
                settings_store is not None
                and plan_tenant
                and sprint_number is not None
                and not dry_run
            ):
                from minions.settings.intent import drop_planned_goals

                with suppress(Exception):
                    drop_planned_goals(settings_store, plan_tenant, manifest.name, sprint_number)
            if plan_run is not None:
                plan_run.note(
                    ("approved within policy: " + permit.reason + "; " if auto_approved else "")
                    + f"submitted proposal {decision.id}"
                    + (f"; {notify_error}" if notify_error else "")
                )
                plan_run.succeed()
            if memory_store is not None:
                with suppress(Exception):
                    for role in ("product_owner", "principal_engineer", "manager"):
                        memory_store.record(
                            agent_id=f"{role}@{name}",
                            sprint_number=decision.sprint_number,
                            decision_id=decision.id,
                            event="sprint_planned",
                            summary=(
                                f"Planned Sprint {decision.sprint_number} for {name}: "
                                f"{decision.summary}."
                            ),
                            details=decision.structured_plan.goal
                            if decision.structured_plan
                            else decision.diff_or_plan,
                        )
            if agile_store is not None:
                ritual = AgileRitualRecord(
                    project=name,
                    ritual="sprint_planning",
                    period_start=started_dt,
                    period_end=datetime.now(tz=UTC),
                    summary=decision.summary,
                    blockers=[],
                    next_actions=[
                        "Operator reviews the proposed sprint Decision",
                        "Engineer crew executes after approval",
                    ],
                    related_decision_ids=[str(decision.id)],
                    related_pr_urls=[],
                )
                agile_store.save_ritual(ritual)
                append(
                    ActivityEntry(
                        timestamp=datetime.now(tz=UTC),
                        event="sprint_planned",
                        run_id=f"sprint-planning-{name}-{uuid.uuid4().hex}",
                        crew="weekly_planning",
                        project=manifest.name,
                        decision_id=str(ritual.id),
                        agents=("product_owner", "principal_engineer", "manager"),
                        tenant_id=manifest.tenant_id,
                    ),
                    path=activity_log_path,
                )
            # R8 shadow wiring: mirror this planning-path transition into
            # SprintLifecycle (shadow only — the legacy counter + decision
            # above remain the live behavior) and emit the structured
            # shadow-comparison record as an activity entry an operator
            # can read. Best-effort: a shadow failure never fails planning.
            if sprint_lifecycle_store is not None and not dry_run:
                try:
                    from minions.sprints.planning_shadow import record_planning_shadow

                    shadow_record = record_planning_shadow(
                        sprint_store=sprint_lifecycle_store,
                        decision_store=store,
                        manifest=manifest,
                        decision=decision,
                        engineer_runs_store=engineer_runs_store,
                    )
                    append(
                        ActivityEntry(
                            timestamp=datetime.now(tz=UTC),
                            event="sprint_shadow_compared",
                            run_id=f"sprint-shadow-{decision.id}",
                            crew="weekly_planning",
                            project=manifest.name,
                            decision_id=str(decision.id),
                            agents=("manager",),
                            tenant_id=manifest.tenant_id,
                            extra=shadow_record.to_dict(),
                        ),
                        path=activity_log_path,
                    )
                except Exception:  # noqa: BLE001 — shadow is an observer, not a gate
                    logger.warning(
                        "sprint shadow comparison failed for %s", manifest.name, exc_info=True
                    )
            outcomes.append(
                PlanningOutcome(
                    project=name,
                    status="submitted",
                    decision_id=str(decision.id),
                    error=notify_error,
                    profile_summary=_summarize_profile(profile),
                )
            )
        except Exception as e:  # noqa: BLE001 — per-project isolation
            outcomes.append(PlanningOutcome(project=name, status="error", error=str(e)))

    finished = datetime.now(tz=UTC).isoformat()
    return WeeklyPlanningReport(started_at=started, finished_at=finished, outcomes=outcomes)


def _ref_lookup(gh: object | None) -> RefLookup | None:
    """``#N`` -> its state on GitHub, for the plan's grounding check (#299)."""
    state = getattr(gh, "ref_state", None)
    if state is None:
        return None
    return cast("RefLookup", state)


def _summarize_profile(profile: ProjectProfile | None) -> str | None:
    if profile is None:
        return None
    bits: list[str] = []
    if profile.tasks_md is not None:
        bits.append(f"tasks.md remaining={profile.tasks_md.remaining}")
    if profile.open_issues:
        bits.append(f"issues={len(profile.open_issues)}")
    if profile.todo_count:
        bits.append(f"todos={profile.todo_count}")
    return ", ".join(bits) if bits else None


def direction_in_use(
    store: DirectionStoreLike | None, manifest: Manifest
) -> DirectionRecord | None:
    """The direction planning works to; None (plan without one) on any error.

    Planning never waits for a direction, and a store outage must not stop a
    sprint from being planned.
    """
    if store is None:
        return None
    from minions.baseline.capture import baseline_tenant
    from minions.direction.store import in_use

    tenant = baseline_tenant(manifest)
    if tenant is None:
        return None
    try:
        return in_use(store.history(tenant, manifest.name))
    except Exception:  # noqa: BLE001
        logger.warning("direction lookup failed for %s", manifest.name, exc_info=True)
        return None


def _owner_intent_note(
    manifest: Manifest,
    settings_store: Any,
    dossier_store: DossierStoreLike | None,
    sprint_number: int | None,
) -> str:
    """The owner's later-sprint goals and non-goals, for the planning prompt
    (first-user test M2). Never blocks planning."""
    from minions.crews.plan_goal import non_goals_from_answers, owner_intent_note

    later: list[tuple[int, str]] = []
    non_goals = ""
    try:
        if settings_store is not None and sprint_number is not None:
            loaded = load_settings(settings_store, resolve_tenant(manifest.tenant_id), manifest)
            later = [
                (g.sprint, g.text)
                for g in loaded.settings.intent.sprint_goals
                if g.sprint > sprint_number
            ]
    except Exception:  # noqa: BLE001
        logger.warning("owner goals unavailable for %s", manifest.name, exc_info=True)
    try:
        if dossier_store is not None:
            from minions.dossiers.analysis import owner_answers_for

            non_goals = non_goals_from_answers(
                owner_answers_for(dossier_store.list_for_project(manifest.name))
            )
    except Exception:  # noqa: BLE001
        logger.warning("owner non-goals unavailable for %s", manifest.name, exc_info=True)
    return owner_intent_note(later, non_goals)


def _architecture_note(manifest: Manifest) -> str:
    """Architecture suggestions the owner accepted, for the planning prompt
    (leadership-kpis D4). Never blocks planning."""
    try:
        from datetime import UTC, datetime

        from minions.questions import make_question_store
        from minions.suggestions.run import accepted_note

        path = Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
        return accepted_note(make_question_store(path), manifest.name, datetime.now(tz=UTC))
    except Exception:  # noqa: BLE001
        logger.warning("accepted architecture suggestions unavailable", exc_info=True)
        return ""


def _knowledge_record_stamp(plan: Any) -> dict[str, object]:
    """#807: the baseline id and generation a minted plan read, for the
    decision record. Nothing when knowledge was off or missing."""
    k = getattr(plan, "knowledge", None) or {}
    if not isinstance(k, dict) or k.get("enabled") is not True:
        return {}
    return {
        "knowledge_baseline_id": k.get("baseline_id"),
        "knowledge_generation": k.get("generation"),
    }
