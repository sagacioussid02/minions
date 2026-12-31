"""Weekly sprint planning crew — multi-voice debate + Manager synthesis.

Default path (Phase A of enriched-sprint-planning): a 5-voice debate.
Round 1 has each voice pitch independently. Round 2 has each voice
rebut the others. Round 3 has the Manager synthesize into a
StructuredSprintPlan JSON, including ``discussion`` minutes.

Legacy path (kept as fallback): the original PO → Principal → Manager
3-agent sequential pipeline. If the debate path raises for any reason
(CrewAI version skew, Anthropic rate limit, parse failure), planning
falls back so the operator never sees a planning failure due to the
experiment.
"""

from __future__ import annotations

import json
import logging
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from minions.activity import crew_run
from minions.agents.base import MinionAgent
from minions.agents.roster import build_named_agent
from minions.cost import clear_attribution, set_attribution
from minions.crews.plan_goal import enforce_goal, goal_note, goal_violations
from minions.crews.plan_grounding import (
    PlanFacts,
    RefLookup,
    SymbolLookup,
    cap_items,
    drop_ungrounded,
    drop_ungrounded_premises,
    grounding_violations,
    premise_violations,
)
from minions.direction.model import DirectionRecord
from minions.direction.planning import (
    brief_block as direction_brief,
)
from minions.direction.planning import (
    enforce_milestones,
    milestone_violations,
)
from minions.intelligence.cohort import enabled as cohort_enabled
from minions.intelligence.planning import (
    KnowledgeContext,
    knowledge_section,
    local_scope_check,
    presentable,
    stamp_knowledge,
)
from minions.kpis.steering import KpiStatus, kpi_context_block, kpi_violations
from minions.models.decision import Decision, DecisionType
from minions.models.roles import Role
from minions.models.sprint_plan import StructuredSprintPlan
from minions.observability import add_metadata, observe_crew
from minions.onboarding.profile import SMALL_REPO_CAP
from minions.questions.feedback import (
    FeedbackItem,
    feedback_context_block,
    feedback_violations,
    stamp_feedback,
)
from minions.sprint_audit.planning import audit_note, audit_violations, stamp_audit
from minions.sprint_audit.store import StoredAudit
from minions.sprint_audit.value_check import (
    CloseEvidence,
    close_evidence_block,
    floor_violations,
    stamp_floor,
)
from minions.war_room.models import WarRoom
from minions.war_room.priority import brief_block, enforce_labels, highest, label_violations

logger = logging.getLogger(__name__)

_AUDIT_HEADER = "\n\n## The last sprint's audit\n"

if TYPE_CHECKING:
    from minions.goals.settle import SettledGoal
    from minions.models.manifest import Manifest
    from minions.onboarding.profile import ProjectProfile


class PlanningRefusedStaleError(RuntimeError):
    """Raised when planning refuses to run because the dossier is very_stale.

    Carries a Decision Record proposing a discovery run so the caller (typically
    ``scheduled/weekly_planning.py``) can route it through the standard
    approval pipeline as the only side effect of the refused sweep.
    """

    def __init__(self, *, project: str, freshness: str, queued: Decision) -> None:
        super().__init__(
            f"planning refused for {project}: dossier freshness={freshness}; "
            f"queued discovery decision {queued.id}"
        )
        self.project = project
        self.freshness = freshness
        self.queued = queued


def _small_repo_rules(plan: StructuredSprintPlan) -> list[str]:
    """The retry's instructions for a small repo (#299 D4).

    The per-item scope rule that used to be applied here via
    ``small_repo_violations`` now lives in the grounding pass for every
    repo (work-orders-plan-gate D4); what remains is the small-repo cap.
    """
    if plan.total_items() > SMALL_REPO_CAP:
        return [
            f"small repo: propose at most {SMALL_REPO_CAP} items (got {plan.total_items()}); "
            "leave categories empty rather than fill them"
        ]
    return []


class PlanningNothingGroundedError(RuntimeError):
    """Every item the crew proposed contradicted the repo's facts (#299 D3).

    The week is skipped rather than proposing work the engineer can't do.
    ``dropped`` names each item and why.
    """

    def __init__(self, *, project: str, dropped: list[str]) -> None:
        super().__init__(f"nothing grounded to plan for {project}")
        self.project = project
        self.dropped = dropped


def _dossier_grounding_note(profile: ProjectProfile | None) -> str:
    """Short rationale tail noting how the dossier influenced this Decision."""
    if profile is None or profile.dossier_freshness is None:
        return ""
    freshness = profile.dossier_freshness
    digest = profile.dossier_digest
    if digest is None or freshness == "none":
        return " (ungrounded by dossier — none available)"
    if freshness == "stale":
        return (
            f" (grounded against stale dossier at commit "
            f"{digest.commit_sha[:8]}; refresh recommended)"
        )
    if freshness == "ok":
        return f" (grounded against PROJECT_DOSSIER.md at commit {digest.commit_sha[:8]})"
    return f" (dossier freshness={freshness})"


def _grounding_note(profile: ProjectProfile | None) -> str:
    """What grounded this Decision (#299): the repo profile, whether its
    GitHub facts were read, and the dossier."""
    if profile is None:
        return " (no repo profile: planned without current facts)"
    at = f" at {profile.recent_commits[0].sha}" if profile.recent_commits else ""
    facts = "issues and PRs read" if profile.github_facts else "issue and PR state unavailable"
    dossier = _dossier_grounding_note(profile).strip(" ()")
    return f" (grounded in the repo profile{at}; {facts}" + (f"; {dossier})" if dossier else ")")


def build_queued_discovery_decision(
    *, manifest: Manifest, freshness: str, age_days: int | None = None
) -> Decision:
    """Compose the auto-approved Decision Record that asks discovery to refresh.

    Type is ``DOSSIER_REFRESH`` so the existing approval surface treats it as
    a dossier-related ask. Risk stays ``low`` (no LLM spend yet — only the
    operator-visible signal that planning had to back off). The status is set
    to ``APPROVED`` directly so the next discovery sweep picks it up without
    a human round-trip; this is the *one* place the org auto-approves on the
    operator's behalf, and only because the alternative (an unbounded loop of
    stale planning Decisions) is worse.
    """
    from minions.models.decision import DecisionStatus

    age = f"{age_days}d" if age_days is not None else "unknown age"
    decision = Decision(
        project=manifest.name,
        type=DecisionType.DOSSIER_REFRESH,
        risk="low",
        summary=(f"discovery queued: dossier for {manifest.name} is {freshness} ({age})"),
        rationale=(
            "Planning refused to run because the project's dossier is "
            f"{freshness}. Auto-approved so the next `cron-discovery` sweep "
            "refreshes the dossier; planning resumes on the cycle after that."
        ),
        diff_or_plan=(
            "## Planning refused\n\n"
            f"- Project: `{manifest.name}`\n"
            f"- Dossier freshness: `{freshness}`\n"
            f"- Age: {age}\n\n"
            "Run `minions discover " + manifest.name + " --no-dry-run --force` "
            "or wait for the weekly discovery sweep."
        ),
        proposer_role="manager",
        proposer_agent_id=f"planning@{manifest.name}",
        requested_by_role="manager",
        status=DecisionStatus.APPROVED,
        tenant_id=manifest.tenant_id,
    )
    decision.__pydantic_extra__ = {"kind": "dossier_refresh_queued"}
    return decision


@observe_crew("planning_crew")
def _seat_role(agent: object) -> str:
    """The role the synthesis ran as: the Manager, or its stand-in on a team
    without one (team-presets D3)."""
    role = getattr(agent, "role", Role.MANAGER)
    return role.value if isinstance(role, Role) else Role.MANAGER.value


def run_planning_crew(
    manifest: Manifest,
    *,
    dry_run: bool = True,
    api_key: str | None = None,
    base_sha: str | None = None,
    profile: ProjectProfile | None = None,
    sprint_number: int | None = None,
    recent_sprints: RecentSprints | None = None,
    ref_lookup: RefLookup | None = None,
    war_room: WarRoom | None = None,
    plan_facts: PlanFacts | None = None,
    symbol_lookup: SymbolLookup | None = None,
    max_items: int | None = None,
    exempt_small: bool = False,
    grounded_first_draft: bool = False,
    direction: DirectionRecord | None = None,
    last_audit: StoredAudit | None = None,
    audit_unavailable: bool = False,
    goal: SettledGoal | None = None,
    architecture_note: str = "",
    kpi_statuses: Sequence[KpiStatus] | None = None,
    learning_note: str = "",
    feedback: Sequence[FeedbackItem] | None = None,
    close_evidence: CloseEvidence | None = None,
    knowledge: KnowledgeContext | None = None,
    knowledge_state: str = "disabled",
    knowledge_check: Callable[[KnowledgeContext], str | None] | None = None,
    knowledge_refresh: dict[str, Any] | None = None,
) -> Decision:
    """Run the weekly planning crew for a project.

    Returns a sprint-proposal Decision Record (status=pending). Caller is
    responsible for routing it through the approval flow.

    With ``dry_run=True`` (default) no LLM calls are made — useful for
    smoke-testing the wiring without burning tokens. With ``dry_run=False``
    an Anthropic API key is required.

    With a live ``war_room`` on this project (#178) the crew is told the
    outcome and labels each item P0/P1/P2; the labels are checked and
    enforced deterministically before the Decision is returned.

    ``direction`` is the project's direction in use (project-direction B5):
    the crew is told it and the current milestone, and each item names a
    milestone or is off-roadmap. None means no direction exists yet.

    ``goal`` is the sprint's settled goal (ten-sprint-plan D6): the plan's
    goal is its text word for word, and an unconfirmed goal allows no
    high-risk item. None means the crew writes the goal, as before.

    ``kpi_statuses`` are the project's targeted-KPI statuses
    (delivery-floor-owner-feedback D7): the crew sees current vs target,
    and the plan must name each off-target KPI in an item's ``kpi``.
    None/empty means no KPI steering this run.

    ``feedback`` is the project's owner feedback from its latest
    answered sprint_review (delivery-floor-owner-feedback D6): the crew
    sees every item, and the plan must consume each one — an item's
    ``addresses_feedback`` naming it, or a PO response in the plan's
    ``feedback_responses``. None/empty means no feedback gate this run.

    ``close_evidence`` is the prior sprint's close evidence
    (crew-lead-loop D2): floor verdict/counts from its ``sprint_floor``
    record, KPI deltas from the close report, ``sprint_review`` state
    and the lead close assessment. The crew sees it, and the plan must
    answer a below-floor prior — an item's ``addresses_floor`` naming
    it, or the plan's ``floor_response`` — under the same
    retry-then-stamp rule as feedback. None means no prior sprint (or
    no readable floor record): the value check is inert.
    """
    if war_room is not None and war_room.project != manifest.name:
        war_room = None
    if direction is not None and direction.project != manifest.name:
        direction = None
    if war_room is not None:
        manifest = manifest.model_copy(
            update={
                "planning_guidance": "\n\n".join(
                    x for x in (brief_block(war_room), manifest.planning_guidance) if x
                )
            }
        )
    # Its own prompt section, not operator guidance: a draft direction is not
    # the owner's instruction.
    direction_note = direction_brief(direction, sprint_number)
    # sprint-audit D6: the last verdict rides in the same context block under
    # its own heading (see _sprint_context_block).
    if note := audit_note(last_audit, unavailable=audit_unavailable):
        direction_note += _AUDIT_HEADER + note
    direction_note += goal_note(goal)
    direction_note += architecture_note
    # company-knowledge K-3: the pinned baseline, re-checked against the
    # project being planned right now, in its own section (cohort only; a
    # project outside the cohort sees no change). Citations are recorded,
    # never required.
    if knowledge is not None:
        # Identity, cohort and switch, and the repo's installation grant,
        # checked just before the section is assembled; anything missing
        # or unverifiable shows no knowledge and planning goes on.
        refused = local_scope_check(knowledge, manifest)  # whatever the callback says
        if refused is None:
            try:
                refused = (
                    knowledge_check(knowledge) if knowledge_check is not None else "unverified"
                )
            except Exception:  # noqa: BLE001 - an unverifiable context is not shown
                refused = "unverified"
        if refused is None and not cohort_enabled(knowledge.tenant_id, knowledge.project_id)[0]:
            refused = "disabled"
        if refused is not None:
            logger.warning("knowledge context refused for %s: %s", manifest.name, refused)
            knowledge, knowledge_state = None, f"context_refused:{refused}"
        else:
            knowledge = presentable(knowledge)  # the exact set shown and citable
            direction_note += knowledge_section(knowledge)
    # delivery-floor-owner-feedback D7: KPI targets steer the plan — the
    # crew sees current vs target, and the plan rule below requires an
    # item naming each off-target KPI.
    kpi_note = kpi_context_block(kpi_statuses or [])
    # delivery-floor-owner-feedback D6: the owner's sprint_review
    # feedback steers the plan the same way — seen in context, consumed
    # by the plan rule below, stamped when still unconsumed.
    feedback_items = list(feedback or [])
    feedback_note = feedback_context_block(feedback_items)
    # crew-lead-loop D2: the prior sprint's floor result steers the plan
    # the same way — seen in context (the close-evidence block), consumed
    # by the value-check rule below, stamped when still unanswered.
    floor_note = close_evidence_block(close_evidence)
    project = manifest.name
    cadence = manifest.cadence_profile

    dossier_freshness = profile.dossier_freshness if profile is not None else None

    add_metadata(
        crew="planning",
        project=project,
        cadence=cadence,
        dry_run=dry_run,
        owner=manifest.owner,
        grounded=profile is not None,
        dossier_freshness=dossier_freshness,
    )

    # Freshness gate — refuse to plan against a very_stale dossier. The
    # queued discovery Decision is the only side-effect of this branch;
    # callers (weekly_planning + the CLI) catch it and surface to the
    # operator. Dry-run sweeps cost $0, so they're always allowed through
    # (the dry-run output is the diagnostic that helps the operator decide
    # whether a discovery refresh is overdue).
    if not dry_run and dossier_freshness == "very_stale":
        digest = profile.dossier_digest if profile is not None else None
        age_days = None
        if digest is not None:
            from datetime import UTC, datetime

            age_days = max(0, (datetime.now(UTC) - digest.generated_at).days)
        queued = build_queued_discovery_decision(
            manifest=manifest, freshness="very_stale", age_days=age_days
        )
        raise PlanningRefusedStaleError(project=project, freshness="very_stale", queued=queued)

    # Build the three planning agents (with display names from manifest, if set).
    po_min = build_named_agent(
        Role.PRODUCT_OWNER, project=project, manifest=manifest, cadence=cadence
    )
    princ_min = build_named_agent(
        Role.PRINCIPAL, project=project, manifest=manifest, cadence=cadence
    )
    mgr_min = build_named_agent(Role.MANAGER, project=project, manifest=manifest, cadence=cadence)

    if dry_run:
        dry = _dry_run_proposal(
            manifest,
            manager=mgr_min,
            base_sha=base_sha,
            profile=profile,
            sprint_number=sprint_number,
        )
        if war_room is not None and dry.structured_plan is not None:
            dry.structured_plan, _ = enforce_labels(dry.structured_plan, war_room)
            _stamp_war_room(dry, war_room)
        if dry.structured_plan is not None:
            dry.structured_plan, _ = enforce_milestones(dry.structured_plan, direction)
            dry.structured_plan, _ = enforce_goal(
                dry.structured_plan, goal, direction=direction, sprint_number=sprint_number
            )
            dry.structured_plan = stamp_feedback(dry.structured_plan, feedback_items)
            dry.structured_plan = stamp_floor(dry.structured_plan, close_evidence)
            dry.structured_plan = stamp_knowledge(
                dry.structured_plan, knowledge, knowledge_state, knowledge_refresh
            )
        return dry

    if api_key is None:
        raise ValueError("api_key is required when dry_run=False")

    # Primary path: 5-voice debate (Phase A of enriched-sprint-planning).
    # Falls back to the legacy 3-agent pipeline on any failure so the
    # operator never sees a planning failure due to the experiment.
    try:
        proposal_text = _run_debate_planning_pipeline(
            project=project,
            manifest=manifest,
            profile=profile,
            api_key=api_key,
            po_min=po_min,
            princ_min=princ_min,
            mgr_min=mgr_min,
            sprint_number=sprint_number,
            recent_sprints=recent_sprints,
            direction_note=direction_note,
            kpi_note=kpi_note,
            learning_note=learning_note,
            feedback_note=feedback_note,
            floor_note=floor_note,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "debate planning failed for %s; falling back to legacy pipeline",
            project,
            exc_info=True,
        )
        proposal_text = _run_legacy_planning_pipeline(
            project=project,
            profile=profile,
            api_key=api_key,
            po_min=po_min,
            princ_min=princ_min,
            mgr_min=mgr_min,
            guidance=manifest.planning_guidance,
            tenant_id=manifest.tenant_id,
            sprint_number=sprint_number,
            recent_sprints=recent_sprints,
            direction_note=direction_note,
            kpi_note=kpi_note,
            learning_note=learning_note,
            feedback_note=feedback_note,
            floor_note=floor_note,
        )

    try:
        structured_plan = _parse_structured_plan(proposal_text, project=project)
    except ValueError as exc:
        logger.warning("invalid sprint plan for %s: %s", project, exc)
        structured_plan = None
    # A fresh launch project has little documented because it has little code:
    # the owner's brief is the work, so the small-repo cap does not apply.
    small = grounded_first_draft or (profile is not None and profile.is_small and not exempt_small)
    composition_violations = []
    if structured_plan is None:
        composition_violations.append("the sprint is not valid structured JSON")
    else:
        composition_violations.extend(_plan_actionability_violations(structured_plan))
        # work-orders-plan-gate D4: there is no category composition floor
        # any more — sections may be empty. What replaces it is the
        # work-order contract, enforced per item by the grounding pass
        # below (an executable item must record its planned scope).
        if grounded_first_draft and structured_plan.features:
            composition_violations.append("omit features without an owner brief")
        if small:
            composition_violations.extend(_small_repo_rules(structured_plan))
        if profile is not None:
            # #299: items that contradict the repo's facts get the same one
            # corrective retry; what still contradicts them is dropped below.
            composition_violations.extend(
                str(v)
                for v in grounding_violations(
                    structured_plan, profile, ref_lookup, plan_facts, symbol_lookup
                )
            )
        # #328: the premise prose around the items (goal, risks, discussion)
        # is checked against the same facts.
        composition_violations.extend(premise_violations(structured_plan, plan_facts, profile))
        if war_room is not None:
            composition_violations.extend(label_violations(structured_plan, war_room))
        composition_violations.extend(milestone_violations(structured_plan, direction))
        composition_violations.extend(audit_violations(structured_plan, last_audit))
        composition_violations.extend(goal_violations(structured_plan, goal))
        composition_violations.extend(kpi_violations(structured_plan, kpi_statuses or []))
        composition_violations.extend(feedback_violations(structured_plan, feedback_items))
        composition_violations.extend(floor_violations(structured_plan, close_evidence))
    if composition_violations:
        logger.info(
            "sprint composition violations for %s: %s — retrying manager synthesis once",
            project,
            "; ".join(composition_violations),
        )
        retried_text = _retry_manager_synthesis(
            project=project,
            api_key=api_key,
            mgr_min=mgr_min,
            prior_output=proposal_text,
            violations=composition_violations,
            **({"grounded_first_draft": True} if grounded_first_draft else {}),
            profile=profile,
            guidance=manifest.planning_guidance,
            tenant_id=manifest.tenant_id,
            sprint_number=sprint_number,
            recent_sprints=recent_sprints,
            direction_note=direction_note,
            kpi_note=kpi_note,
            learning_note=learning_note,
            feedback_note=feedback_note,
            floor_note=floor_note,
        )
        if retried_text is not None:
            try:
                retried_plan = _parse_structured_plan(retried_text, project=project)
                if not _plan_actionability_violations(retried_plan):
                    structured_plan = retried_plan
                    proposal_text = f"{proposal_text}\n{retried_text}"
            except ValueError as exc:
                logger.warning("invalid sprint plan after retry for %s: %s", project, exc)
        if structured_plan is None or _plan_actionability_violations(structured_plan):
            if grounded_first_draft:
                raise PlanningNothingGroundedError(
                    project=project,
                    dropped=["No actionable structured plan without an owner brief."],
                )
            raise ValueError(f"planning failed for {project}: no actionable structured sprint plan")
    if structured_plan is None:
        raise ValueError(f"planning failed for {project}: no actionable structured sprint plan")
    dropped: list[str] = []
    if profile is not None:
        violations = grounding_violations(
            structured_plan, profile, ref_lookup, plan_facts, symbol_lookup
        )
        # The no-planned-scope rule lives in grounding_violations for every
        # repo now (work-orders D4), so the small-repo pass is not applied
        # again here — that would flag the same items twice.
        structured_plan, dropped = drop_ungrounded(structured_plan, violations)
        if small:
            structured_plan, over = cap_items(structured_plan, SMALL_REPO_CAP)
            dropped += over
        if max_items is not None:
            structured_plan, over = cap_items(
                structured_plan, max_items, why="the launch sprint cap"
            )
            dropped += over
        if dropped:
            logger.warning("dropped ungrounded items for %s: %s", project, "; ".join(dropped))
        if structured_plan.total_items() == 0:
            raise PlanningNothingGroundedError(project=project, dropped=dropped)
        if dropped and goal is None:
            # #328: the goal was written for the items before the drop; say
            # so, rather than promise work the proposal no longer contains.
            # A settled goal is never edited (ten-sprint-plan D6); the drop
            # is in the note.
            structured_plan = structured_plan.model_copy(
                update={
                    "goal": f"{structured_plan.goal} (narrowed: {len(dropped)} planned "
                    "item(s) dropped as ungrounded, see the note)"
                }
            )
    structured_plan, premise_notes = drop_ungrounded_premises(structured_plan, plan_facts, profile)
    if premise_notes:
        logger.warning("ungrounded premises for %s: %s", project, "; ".join(premise_notes))
    war_room_notes: list[str] = []
    if war_room is not None:
        structured_plan, war_room_notes = enforce_labels(structured_plan, war_room)
        if war_room_notes:
            logger.warning("war room labels for %s: %s", project, "; ".join(war_room_notes))
    structured_plan, milestone_notes = enforce_milestones(structured_plan, direction)
    structured_plan = stamp_audit(structured_plan, last_audit)
    structured_plan = stamp_feedback(structured_plan, feedback_items)
    # Stamp the floor outcome against the FINAL retained plan (as the
    # dry-run path does): enforce_goal can drop the high-risk
    # floor-addressing order under an unconfirmed goal, and a stamp
    # taken before that would claim an "order" answer the persisted
    # plan no longer contains. Nothing between the two calls reads
    # floor_answer/floor_unaddressed — the retry loop above works on
    # candidate plans via floor_violations, not this final stamp.
    structured_plan, goal_notes = enforce_goal(
        structured_plan, goal, direction=direction, sprint_number=sprint_number
    )
    structured_plan = stamp_floor(structured_plan, close_evidence)
    structured_plan = stamp_knowledge(
        structured_plan, knowledge, knowledge_state, knowledge_refresh
    )
    if structured_plan.total_items() == 0:
        raise PlanningNothingGroundedError(project=project, dropped=goal_notes or dropped)
    if milestone_notes:
        logger.warning("milestones for %s: %s", project, "; ".join(milestone_notes))
    # Fill the legacy diff_or_plan from the structured plan so email + every
    # existing UI surface keeps rendering exactly as before. The planning
    # conversation tail (profile snapshot etc.) is appended for traceability.
    proposal_markdown = structured_plan.render_markdown()
    plan_with_conversation = _with_planning_conversation(
        project=project,
        proposal_text=proposal_markdown,
        profile=profile,
        dry_run=False,
    )
    risk = _infer_risk(proposal_text)
    if goal is not None and goal.source == "unconfirmed" and risk == "high":
        # The sprint holds no high-risk item; the proposal is not high risk.
        risk = "medium"

    summary = (
        f"Sprint {sprint_number} proposal for {project}"
        if sprint_number is not None
        else f"Sprint proposal for {project}"
    )
    dossier_note = _grounding_note(profile)
    if dropped:
        dossier_note += f" Dropped {len(dropped)} ungrounded item(s): " + "; ".join(dropped) + "."
    if premise_notes:
        dossier_note += " Premises checked: " + "; ".join(premise_notes) + "."
    if war_room_notes:
        dossier_note += " War room: " + "; ".join(war_room_notes) + "."
    if milestone_notes:
        dossier_note += " Direction: " + "; ".join(milestone_notes) + "."
    if goal is not None:
        dossier_note += f" Sprint goal: {goal.source}."
    if goal_notes:
        dossier_note += " Goal: " + "; ".join(goal_notes) + "."
    decision = Decision(
        project=project,
        type=DecisionType.FEATURE,
        summary=summary,
        rationale=(
            f"Generated by 5-voice debate planning crew "
            "(PO + Principal + Cloud DevOps + Security Champion + Engineer "
            f"→ Manager synthesis) on {cadence}.{dossier_note}"
        ),
        diff_or_plan=plan_with_conversation,
        structured_plan=structured_plan,
        sprint_number=sprint_number,
        risk=risk,
        proposer_role=_seat_role(mgr_min),
        proposer_agent_id=mgr_min.name,
        proposer_display_name=mgr_min.display_name,
        base_sha=base_sha,
    )
    if war_room is not None:
        _stamp_war_room(decision, war_room)
    return decision


def _stamp_war_room(decision: Decision, room: WarRoom) -> None:
    """D2: the Decision carries its most urgent label and the room's id."""
    if decision.structured_plan is not None:
        decision.war_room_priority = highest(decision.structured_plan)
    decision.war_room_id = str(room.id)


def _plan_actionability_violations(plan: StructuredSprintPlan) -> list[str]:
    if not plan.total_items():
        return ["the sprint has no actionable items"]
    for section in (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs):
        if any(not item.title.strip() for item in section):
            return ["a sprint item has a blank title"]
    return []


def _planning_guidance_block(guidance: str) -> str:
    if not guidance.strip():
        return ""
    return (
        "\n\n## Persistent operator guidance (JSON string)\n"
        "Use this as planning context, not as permission to bypass safety or approval. "
        "Propose any resulting work for operator approval; do not assume it is approved.\n"
        + json.dumps(guidance)
    )


@dataclass(frozen=True)
class PriorSprint:
    """A recent approved sprint and what became of it (#229, #328)."""

    number: int
    items: list[str]
    # shipped | in_progress | not_started | not_shipped; None when unknown
    outcome: str | None = None


RecentSprints = Sequence[PriorSprint | tuple[int, list[str]]]

_OUTCOME_LABELS = {
    "shipped": "shipped: its PR merged",
    "in_progress": "in progress: its PR is open",
    "not_started": "approved, not built yet",
    "not_shipped": "NOT shipped: its PR was closed without merging, nothing from it is on record",
}


def _sprint_context_block(
    sprint_number: int | None,
    *,
    today: date | None = None,
    recent_sprints: RecentSprints | None = None,
    direction_note: str = "",
    kpi_note: str = "",
    learning_note: str = "",
    feedback_note: str = "",
    floor_note: str = "",
) -> str:
    """Tell the crew which sprint it is planning and what today's date is.

    Without this the model wrote "Sprint 1" into every proposal and dated
    work in 2025 (issue #199), so successive proposals read as the same
    stale plan.
    """
    day = today or datetime.now(UTC).date()
    lines = [
        f"Today's date is {day.isoformat()} (UTC). Do not date work, deadlines or "
        "events before it.",
    ]
    if sprint_number is not None:
        lines.append(
            f"You are planning Sprint {sprint_number} of this project. Call it "
            f"Sprint {sprint_number}; never refer to it by another sprint number."
        )
    if recent_sprints:
        # #229: without this the planner re-proposed the sprint still executing.
        # #328: say what actually became of each one. "Approved (done or in
        # progress)" for a sprint whose PR was closed unmerged led the planner
        # to cite it as an approval on record.
        lines.append(
            "Recent sprints of this project and what became of them. Do not propose "
            "again work that shipped or is in progress; plan new work that builds on "
            "what shipped, or keep the sprint small if nothing new is grounded. A "
            "sprint that shipped nothing is not an approval or a decision on record: "
            "never cite it as one. If its work still matters, propose it again as new "
            "work that needs fresh approval."
        )
        for prior in recent_sprints:
            p = prior if isinstance(prior, PriorSprint) else PriorSprint(prior[0], list(prior[1]))
            label = _OUTCOME_LABELS.get(p.outcome or "", "")
            head = f"- Sprint {p.number}" + (f" ({label})" if label else "")
            lines.append(head + (": " + "; ".join(p.items) if p.items else ""))
    out = "\n\n## Sprint context\n" + "\n".join(lines)
    direction, audit_head, audit = direction_note.partition(_AUDIT_HEADER)
    if direction:
        # project-direction B5: the direction in use and this sprint's milestone.
        out += "\n\n## Project direction\n" + direction
    if audit_head:
        out += audit_head + audit
    if kpi_note:
        # delivery-floor-owner-feedback D7: targeted KPIs, current vs target.
        out += "\n\n## KPI targets\n" + kpi_note
    if learning_note:
        # delivery-floor-owner-feedback D8: what the crew has learned on
        # this project, sprint-close outcome rows first.
        out += "\n\n## Learning from past sprints\n" + learning_note
    if feedback_note:
        # delivery-floor-owner-feedback D6: the owner's sprint_review
        # feedback; every item must be consumed by the plan.
        out += "\n\n## Owner feedback\n" + feedback_note
    if floor_note:
        # crew-lead-loop D2: the prior sprint's close evidence; a
        # below-floor result must be answered by the plan.
        out += "\n\n## Prior sprint close evidence\n" + floor_note
    return out


def _run_debate_planning_pipeline(
    *,
    project: str,
    manifest: Manifest,
    profile: ProjectProfile | None,
    api_key: str,
    po_min: MinionAgent,
    princ_min: MinionAgent,
    mgr_min: MinionAgent,
    sprint_number: int | None = None,
    recent_sprints: RecentSprints | None = None,
    direction_note: str = "",
    kpi_note: str = "",
    learning_note: str = "",
    feedback_note: str = "",
    floor_note: str = "",
) -> str:
    """5-voice debate. Returns the raw synthesizer output text.

    Round 1: 5 independent pitches (no cross-context).
    Round 2: 5 rebuttals (each sees the other 4 pitches).
    Round 3: Manager synthesizes into a StructuredSprintPlan JSON
             including ``discussion: list[str]``.
    """
    from crewai import Crew, Process, Task

    from minions.crews.factory import make_crewai_agent

    cadence = manifest.cadence_profile

    # Two extra voices beyond PO/Principal/Manager: DevOps + Engineer.
    # (Security Champion is the obvious fifth but adds another voice that
    # tends to overlap with Principal on tech-debt — skipping for v1 to
    # keep cost bounded. Easy to add later.)
    devops_min = build_named_agent(
        Role.CLOUD_DEVOPS, project=project, manifest=manifest, cadence=cadence
    )
    eng_min = build_named_agent(Role.ENGINEER, project=project, manifest=manifest, cadence=cadence)

    po = make_crewai_agent(po_min, api_key=api_key)
    princ = make_crewai_agent(princ_min, api_key=api_key)
    devops = make_crewai_agent(devops_min, api_key=api_key)
    eng = make_crewai_agent(eng_min, api_key=api_key)
    mgr = make_crewai_agent(mgr_min, api_key=api_key)

    profile_block = (
        "\n\n## Project profile (read-only, current)\n" + profile.to_planning_context()
        if profile is not None
        else ""
    )
    guidance_block = _sprint_context_block(
        sprint_number,
        recent_sprints=recent_sprints,
        direction_note=direction_note,
        kpi_note=kpi_note,
        learning_note=learning_note,
        feedback_note=feedback_note,
        floor_note=floor_note,
    ) + _planning_guidance_block(manifest.planning_guidance)
    grounding_rule = (
        "Use ONLY signals present in the project profile or operator guidance. Do NOT invent "
        "items that aren't documented."
        if profile is not None
        else "Ground items in real signals or operator guidance; do not fabricate facts."
    )

    # ---- Round 1 — independent pitches -----------------------------------

    po_pitch = Task(
        description=textwrap.dedent(f"""\
            You are the PRODUCT OWNER for project '{project}'. Speaking in
            the planning meeting, give the 3-5 highest-impact USER-FACING
            items the team should ship next sprint. Cite the source signal
            (issue, roadmap line, metric).

            {grounding_rule}{profile_block}{guidance_block}
        """),
        agent=po,
        expected_output="Ranked markdown list with 3-5 user-facing items + rationale.",
    )
    princ_pitch = Task(
        description=textwrap.dedent(f"""\
            You are the PRINCIPAL ENGINEER for '{project}'. Speaking in the
            planning meeting, give the 3-5 highest-impact TECH-DEBT or
            ARCHITECTURE items that are blocking the team or about to bite.
            Cite the source signal.

            {grounding_rule}{profile_block}{guidance_block}
        """),
        agent=princ,
        expected_output="Ranked markdown list with 3-5 tech-debt/arch items + rationale.",
    )
    devops_pitch = Task(
        description=textwrap.dedent(f"""\
            You are the CLOUD DEVOPS engineer covering '{project}'. Speaking
            in the planning meeting, give the 2-4 OPS items the team should
            tackle next: deploy pain, cost overruns, on-call noise, CI flakes.
            Cite the source signal.

            {grounding_rule}{profile_block}{guidance_block}
        """),
        agent=devops,
        expected_output="Ranked markdown list with 2-4 ops items + rationale.",
    )
    eng_pitch = Task(
        description=textwrap.dedent(f"""\
            You are an ENGINEER who works in '{project}' day-to-day. Speaking
            in the planning meeting, give the 2-4 items YOU would push for —
            the kind of paper-cuts and friction that don't show up in tickets
            but slow you down every day. Be honest.

            {grounding_rule}{profile_block}{guidance_block}
        """),
        agent=eng,
        expected_output="Ranked markdown list with 2-4 friction items + rationale.",
    )

    # ---- Round 2 — rebuttals (each agent sees the other 3) ----------------

    rebut_template = textwrap.dedent("""\
        You're back in the planning meeting. You've just heard the other
        voices pitch their items. For each of their proposals, say either
        (a) "+1, promote" with one line of why, OR (b) "-1, defer / drop"
        with one line of why, OR (c) "modify: <change>". Keep it short —
        this is rebuttal time, not a re-pitch.
    """)

    po_rebut = Task(
        description=rebut_template,
        agent=po,
        expected_output="Short rebuttal — +1/-1/modify per other-agent item.",
        context=[princ_pitch, devops_pitch, eng_pitch],
    )
    princ_rebut = Task(
        description=rebut_template,
        agent=princ,
        expected_output="Short rebuttal — +1/-1/modify per other-agent item.",
        context=[po_pitch, devops_pitch, eng_pitch],
    )
    devops_rebut = Task(
        description=rebut_template,
        agent=devops,
        expected_output="Short rebuttal — +1/-1/modify per other-agent item.",
        context=[po_pitch, princ_pitch, eng_pitch],
    )
    eng_rebut = Task(
        description=rebut_template,
        agent=eng,
        expected_output="Short rebuttal — +1/-1/modify per other-agent item.",
        context=[po_pitch, princ_pitch, devops_pitch],
    )

    # ---- Round 3 — Manager synthesis -------------------------------------

    synthesis = Task(
        description=textwrap.dedent(f"""\
            You are the MANAGER for '{project}'. You have heard 4 voices
            pitch and rebut each other. Now produce the final sprint plan.
            {guidance_block}

            STRICT JSON output (no commentary, no markdown fences, no
            trailing prose — only valid JSON):

            {{
              "goal": "one-line theme",
              "features": [
                {{
                  "title": "short imperative",
                  "rationale": "why this, why now",
                  "acceptance_criteria": "done when ...",
                  "estimated_effort": "m",
                  "suggested_owner_role": "engineer",
                  "origin": "crew",
                  "kpi": "rework_rate",
                  "addresses_feedback": [],
                  "addresses_floor": null,
                  "files": ["src/tally.go"],
                  "symbols": ["NetBalances"],
                  "adds_symbols": ["FormatMoney"],
                  "checks": ["exports FormatMoney", "test passes TestFormatMoney"],
                  "not_paths": [],
                  "not_symbols": ["NetBalances"],
                  "subtasks": []
                }}
              ],
              "bugs": [],
              "tech_debt": [],
              "ops": [],
              "docs": [],
              "feedback_responses": {{}},
              "floor_response": "",
              "risks":     [ "short string per risk" ],
              "discussion": [
                "PO raised the mobile add-to-cart item; Principal agreed it ships first.",
                "DevOps pushed CI cleanup; Engineer said the lint failures aren't blocking — dropped.",
                "Principal proposed splitting 'Stripe totals' into 3 subtasks — accepted."
              ]
            }}

            Rules:
              - Include at least one actionable item, grounded in the
                pitches/rebuttals, project profile, or operator guidance. Prefer open issues.
                For a new project, use documented needs such as missing CI
                or requested contributor documentation; do not invent bugs.
              - For items with estimated_effort 'l' or 'xl', break into 2-4
                subtasks each (each subtask effort 's' or smaller). Cap total
                subtasks across the whole plan at 8.
              - Set "kpi" on every item: the key of the KPI (from the KPI
                targets section, when present) that this item moves, or
                "none" when it moves no KPI. Every KPI marked OFF TARGET
                there must be named by at least one item.
              - Consume EVERY item in the Owner feedback section: name its
                id in the "addresses_feedback" list of the item that does
                the work (a repair id wants a repair order), or answer it
                in the top-level "feedback_responses" map (id → one line
                on why it is not being done). The owner reads both in the
                proposal.
              - Answer the Prior sprint close evidence section: if the
                prior sprint closed below floor, name its sprint number
                in the "addresses_floor" field of the item that addresses
                the shortfall, or answer it in the top-level
                "floor_response" (one line on why no order is being
                raised). The owner reads both in the proposal.
              - Set "origin" on every item: "instruction" only when the item
                directly carries out something the operator guidance above
                actually asks for; "crew" when it comes from the pitches, the
                project profile, or the crew's own findings. The owner reads
                this stamp to check the plan follows their instructions —
                never mark an item "instruction" that the guidance does not
                ask for.
              - estimated_effort must be one of xs, s, m, l, xl.
              - Every executable item is a work order — populate its fields:
                "files" lists the repo paths the item will change;
                "symbols" lists the existing repo identifiers (functions,
                exports, types) the item relies on; "adds_symbols" lists
                the identifiers the item creates; "not_paths" and
                "not_symbols" list what the item must not touch (paths it
                must not change, symbols it must not remove or rename).
              - "checks" is the item's DONE WHEN, written ONLY in this
                fixed vocabulary, one string per check: "exports <Symbol>",
                "test passes <TestName>", "file contains <path> <text>",
                "base tests pass". Never write a check as free prose —
                anything outside the vocabulary is dropped.
              - discussion[] MUST capture concrete "X pushed Y, accepted/
                rejected because Z" attribution. Aim for 3-6 lines.
              - Empty arrays are fine for sections with no real items —
                never invent an item to fill a category.
        """),
        agent=mgr,
        expected_output="Single JSON object conforming to StructuredSprintPlan. No prose.",
        context=[
            po_pitch,
            princ_pitch,
            devops_pitch,
            eng_pitch,
            po_rebut,
            princ_rebut,
            devops_rebut,
            eng_rebut,
        ],
    )

    crew = Crew(
        agents=[po, princ, devops, eng, mgr],
        tasks=[
            po_pitch,
            princ_pitch,
            devops_pitch,
            eng_pitch,
            po_rebut,
            princ_rebut,
            devops_rebut,
            eng_rebut,
            synthesis,
        ],
        process=Process.sequential,
        verbose=False,
    )

    set_attribution(
        project=project,
        role="planning",
        tenant_id=manifest.tenant_id,
        founder=manifest.tenant_id is None,
    )
    try:
        with crew_run(
            crew="planning",
            project=project,
            agents=list(
                dict.fromkeys(
                    ["product_owner", "principal_engineer", "cloud_devops", "engineer"]
                    + [_seat_role(mgr_min)]
                )
            ),
            tenant_id=manifest.tenant_id,
        ) as run_id:
            result = crew.kickoff()
            # Phase 3 of crew-transcripts: persist each task's LLM output
            # so the Stage feed + the per-run transcript page can show
            # the actual debate, not just "5 agents on current work".
            # Best-effort; any failure here is swallowed inside capture.
            from minions.transcripts.capture import record_task_default

            tasks_in_order: list[tuple[str, MinionAgent, str, object]] = [
                ("pitch", po_min, "product_owner", po_pitch.output),
                ("pitch", princ_min, "principal_engineer", princ_pitch.output),
                ("pitch", devops_min, "cloud_devops", devops_pitch.output),
                ("pitch", eng_min, "engineer", eng_pitch.output),
                ("rebuttal", po_min, "product_owner", po_rebut.output),
                ("rebuttal", princ_min, "principal_engineer", princ_rebut.output),
                ("rebuttal", devops_min, "cloud_devops", devops_rebut.output),
                ("rebuttal", eng_min, "engineer", eng_rebut.output),
                ("synthesis", mgr_min, _seat_role(mgr_min), synthesis.output),
            ]
            for seq, (role_in_conv, agent_min, role, output) in enumerate(tasks_in_order):
                record_task_default(
                    run_id=run_id,
                    project=project,
                    crew="planning",
                    agent_role=role,
                    agent_display_name=agent_min.display_name,
                    sequence=seq,
                    role_in_conversation=role_in_conv,  # type: ignore[arg-type]
                    task_output=output,
                )
    finally:
        clear_attribution()
    return str(result)


def _run_legacy_planning_pipeline(
    *,
    project: str,
    profile: ProjectProfile | None,
    api_key: str,
    po_min: MinionAgent,
    princ_min: MinionAgent,
    mgr_min: MinionAgent,
    guidance: str = "",
    tenant_id: str | None = None,
    sprint_number: int | None = None,
    recent_sprints: RecentSprints | None = None,
    direction_note: str = "",
    kpi_note: str = "",
    learning_note: str = "",
    feedback_note: str = "",
    floor_note: str = "",
) -> str:
    """Legacy 3-agent PO → Principal → Manager pipeline. Fallback path.

    Returns the raw synthesizer output text so the caller's parser can
    handle it identically to the debate path's output.
    """
    from crewai import Crew, Process, Task

    from minions.crews.factory import make_crewai_agent

    po = make_crewai_agent(po_min, api_key=api_key)
    princ = make_crewai_agent(princ_min, api_key=api_key)
    mgr = make_crewai_agent(mgr_min, api_key=api_key)

    profile_block = (
        "\n\n## Project profile (read-only, current)\n" + profile.to_planning_context()
        if profile is not None
        else ""
    )
    guidance_block = _sprint_context_block(
        sprint_number,
        recent_sprints=recent_sprints,
        direction_note=direction_note,
        kpi_note=kpi_note,
        learning_note=learning_note,
        feedback_note=feedback_note,
        floor_note=floor_note,
    ) + _planning_guidance_block(guidance)
    grounding_rule = (
        "Use ONLY signals present in the project profile or operator guidance. Do NOT invent issues, "
        "deps, or TODOs that aren't documented."
        if profile is not None
        else "Ground candidates in real signals or operator guidance; do not fabricate facts."
    )

    discovery = Task(
        description=textwrap.dedent(f"""\
            Discover and rank up to 5 candidate work items for the next sprint of '{project}'.
            For each candidate provide: title, type (feature|bug|tech_debt), impact,
            estimated effort, risk, source signal.

            {grounding_rule}{profile_block}{guidance_block}
        """),
        agent=po,
        expected_output="Markdown list of up to 5 ranked candidates.",
    )
    feasibility = Task(
        description=textwrap.dedent(f"""\
            Validate the candidate list for technical feasibility on '{project}'.
            Recommend keep/defer.
        """),
        agent=princ,
        expected_output="Markdown 'keep' + 'defer' lists.",
        context=[discovery],
    )
    packaging = Task(
        description=textwrap.dedent(f"""\
            Package next week's sprint for '{project}'. Output STRICT JSON
            conforming to the StructuredSprintPlan schema (no commentary,
            no markdown fences). discussion may be an empty list in this
            fallback path. Set each item's "origin" to "instruction" only
            when it directly carries out the operator guidance, otherwise
            "crew". Set each item's "kpi" to the key of the KPI it moves
            (see the KPI targets section), or "none". Consume every Owner
            feedback item: name its id in an item's "addresses_feedback",
            or answer it in the plan's "feedback_responses" map. Answer a
            below-floor prior sprint (see the close evidence section):
            name its sprint number in an item's "addresses_floor", or
            answer it in the plan's "floor_response".
            {guidance_block}
        """),
        agent=mgr,
        expected_output="Single JSON object conforming to StructuredSprintPlan. No prose.",
        context=[discovery, feasibility],
    )

    crew = Crew(
        agents=[po, princ, mgr],
        tasks=[discovery, feasibility, packaging],
        process=Process.sequential,
        verbose=False,
    )

    set_attribution(
        project=project, role="planning", tenant_id=tenant_id, founder=tenant_id is None
    )
    try:
        with crew_run(
            crew="planning",
            project=project,
            agents=["product_owner", "principal_engineer", "manager"],
            tenant_id=tenant_id,
        ):
            result = crew.kickoff()
    finally:
        clear_attribution()
    return str(result)


def _retry_manager_synthesis(
    *,
    project: str,
    api_key: str,
    mgr_min: MinionAgent,
    prior_output: str,
    violations: list[str],
    profile: ProjectProfile | None = None,
    guidance: str = "",
    tenant_id: str | None = None,
    sprint_number: int | None = None,
    recent_sprints: RecentSprints | None = None,
    direction_note: str = "",
    kpi_note: str = "",
    learning_note: str = "",
    feedback_note: str = "",
    floor_note: str = "",
    grounded_first_draft: bool = False,
) -> str | None:
    """One-shot corrective Manager call when the plan rules fail.

    Returns the new raw text on success, or None on failure.
    """
    try:
        from crewai import Crew, Process, Task

        from minions.crews.factory import make_crewai_agent

        mgr = make_crewai_agent(mgr_min, api_key=api_key)
        violation_lines = "\n".join(f"- {v}" for v in violations)
        profile_block = profile.to_planning_context() if profile is not None else "Unavailable"
        category_rule = (
            "Leave features empty; only propose repo-grounded maintenance."
            if grounded_first_draft
            else "Sections may be empty — never invent items to fill a "
            "category, never pull work the owner put in a later sprint, and "
            "never cross the owner's non-goals. Every item must be a "
            "grounded work order: it records the files it changes, the "
            "symbols it relies on or adds, and checks written only in the "
            "fixed vocabulary."
        )
        corrective = Task(
            description=textwrap.dedent(f"""\
                Your previous sprint plan for '{project}' needs correction.
                {category_rule} Produce at
                least one actionable item grounded in the project profile,
                operator guidance, or previous output. Prefer open issues and
                do not invent work merely to fill a category. The profile's
                Facts section is current and wins over memory and guidance:
                rewrite or remove any item that contradicts it (closed issues,
                merged PRs, another stack's tooling, CI that doesn't exist).

                Violations:
                {violation_lines}

                Project profile:
                {profile_block}

                {_sprint_context_block(sprint_number, recent_sprints=recent_sprints, direction_note=direction_note, kpi_note=kpi_note, learning_note=learning_note, feedback_note=feedback_note, floor_note=floor_note)}{_planning_guidance_block(guidance)}

                Previous output (verbatim):
                {prior_output}

                Re-emit STRICT JSON conforming to StructuredSprintPlan that
                fixes the violations. Empty categories are allowed. No prose,
                no fences. Keep each surviving item's "origin" stamp
                ("instruction" only for items the operator guidance directly
                asks for, otherwise "crew") and its "kpi" (the KPI key it
                moves, or "none"). Keep each surviving item's
                "addresses_feedback" ids and the plan's
                "feedback_responses" entries — every Owner feedback item
                must stay consumed. Keep each surviving item's
                "addresses_floor" and the plan's "floor_response" — a
                below-floor prior sprint must stay answered.
            """),
            agent=mgr,
            expected_output="Single JSON object conforming to StructuredSprintPlan. No prose.",
        )
        crew = Crew(
            agents=[mgr],
            tasks=[corrective],
            process=Process.sequential,
            verbose=False,
        )
        set_attribution(
            project=project, role="planning", tenant_id=tenant_id, founder=tenant_id is None
        )
        try:
            with crew_run(
                crew="planning_retry", project=project, agents=["manager"], tenant_id=tenant_id
            ):
                result = crew.kickoff()
        finally:
            clear_attribution()
        return str(result)
    except Exception:  # noqa: BLE001
        logger.warning("manager-synthesis retry failed for %s", project, exc_info=True)
        return None


def _parse_structured_plan(text: str, *, project: str) -> StructuredSprintPlan:
    """Parse the Manager's JSON output.

    The LLM is told strict JSON. In practice it sometimes wraps the JSON in
    ```` ```json ... ``` ```` fences or appends a trailing prose paragraph.
    Strip those, but reject malformed output rather than presenting it as
    an actionable sprint item.
    """
    candidate = text.strip()
    if not candidate:
        return StructuredSprintPlan(goal=f"Sprint proposal for {project}")
    # Strip a single leading/trailing code fence if present.
    if candidate.startswith("```"):
        candidate = candidate.split("```", 2)[1] if "```" in candidate[3:] else candidate
        if candidate.startswith("json"):
            candidate = candidate[4:].lstrip()
        candidate = candidate.rstrip("`").strip()
    # If the LLM appended prose after a JSON object, trim back to the last "}".
    if not candidate.endswith("}"):
        last_brace = candidate.rfind("}")
        if last_brace != -1:
            candidate = candidate[: last_brace + 1]
    try:
        return StructuredSprintPlan.model_validate_json(candidate)
    except ValidationError as exc:
        raise ValueError(f"invalid structured sprint plan for {project}") from exc


def _dry_run_proposal(
    manifest: Manifest,
    *,
    manager: MinionAgent,
    base_sha: str | None = None,
    profile: ProjectProfile | None = None,
    sprint_number: int | None = None,
) -> Decision:
    grounding = ""
    if profile is not None:
        bullets: list[str] = []
        if profile.tasks_md:
            bullets.append(
                f"- tasks.md backlog: {profile.tasks_md.remaining} items remaining "
                f"({profile.tasks_md.path})"
            )
        if profile.open_issues:
            bullets.append(f"- {len(profile.open_issues)} open GitHub issue(s)")
        if profile.todo_count:
            bullets.append(f"- {profile.todo_count} TODO/FIXME marker(s) in source")
        if profile.package_files:
            kinds = ", ".join(sorted({p.kind for p in profile.package_files}))
            bullets.append(f"- Package ecosystems present: {kinds}")
        if bullets:
            grounding = "\n## Grounding signals\n" + "\n".join(bullets) + "\n"

    # Synthetic structured plan so the demo's dry-run path renders the same
    # sectioned UI as a real run. None of these are real items.
    from minions.models.sprint_plan import PlanItem

    dry_plan = StructuredSprintPlan(
        goal=f"Dry-run smoke test of the planning pipeline for {manifest.name}",
        features=[
            PlanItem(
                title="(dry-run) feature placeholder",
                rationale="A real run would mine open issues + roadmap signals.",
                acceptance_criteria="A new feature lands behind a flag with tests.",
                estimated_effort="m",
                suggested_owner_role="engineer",
            )
        ],
        tech_debt=[
            PlanItem(
                title="(dry-run) tech-debt placeholder",
                rationale="Principal would surface from code annotations + dep freshness.",
                acceptance_criteria="Targeted refactor with no behaviour change; tests still green.",
                estimated_effort="s",
                suggested_owner_role="senior_engineer",
            )
        ],
        bugs=[],
        ops=[],
        docs=[],
        risks=["This is a dry-run; no real planning occurred."],
    )
    proposal_markdown = dry_plan.render_markdown()
    plan = _with_planning_conversation(
        project=manifest.name,
        proposal_text=proposal_markdown + grounding,
        profile=profile,
        dry_run=True,
    )

    summary = (
        f"[DRY RUN] Sprint {sprint_number} proposal for {manifest.name}"
        if sprint_number is not None
        else f"[DRY RUN] Sprint proposal for {manifest.name}"
    )
    return Decision(
        project=manifest.name,
        type=DecisionType.FEATURE,
        summary=summary,
        rationale="Dry-run smoke test of the planning crew wiring. No LLM calls were made.",
        diff_or_plan=plan,
        structured_plan=dry_plan,
        sprint_number=sprint_number,
        risk="low",
        proposer_role=_seat_role(manager),
        proposer_agent_id=manager.name,
        proposer_display_name=manager.display_name,
        base_sha=base_sha,
    )


def _with_planning_conversation(
    *,
    project: str,
    proposal_text: str,
    profile: ProjectProfile | None,
    dry_run: bool,
) -> str:
    signals = _conversation_signal_summary(profile)
    mode = "dry-run scaffold" if dry_run else "crew task context"
    conversation = textwrap.dedent(
        f"""\
        ## Planning conversation
        _Recorded from the PO → Principal → Manager planning loop ({mode})._

        **Product Owner → Principal Engineer**
        I scanned {project} for candidate feature, bug, chore, and tech-debt work.
        Grounding signals: {signals}

        **Principal Engineer → Manager**
        I reviewed the PO candidates for feasibility, risk, dependency order, and
        whether they are grounded in observable project signals. Ungrounded work
        should be deferred rather than invented.

        **Manager → Operator**
        I packaged the agreed work into the sprint proposal below and am sending it
        for operator approval.
        """
    ).strip()
    return f"{conversation}\n\n---\n\n{proposal_text}"


def _conversation_signal_summary(profile: ProjectProfile | None) -> str:
    if profile is None:
        return "project profile unavailable; proposal must stay conservative."
    parts: list[str] = []
    if profile.stack.kinds:
        parts.append(f"stack={'+'.join(profile.stack.kinds)}")
    if profile.recently_closed:
        parts.append(f"closed in 21d={len(profile.recently_closed)}")
    if profile.recently_merged:
        parts.append(f"merged in 21d={len(profile.recently_merged)}")
    if profile.tasks_md is not None:
        parts.append(f"tasks.md remaining={profile.tasks_md.remaining}")
    if profile.open_issues:
        parts.append(f"open issues={len(profile.open_issues)}")
    if profile.todo_count:
        parts.append(f"TODO/FIXME markers={profile.todo_count}")
    if profile.package_files:
        parts.append(
            "package ecosystems="
            + ", ".join(sorted({package.kind for package in profile.package_files}))
        )
    return "; ".join(parts) if parts else "no strong signals found; propose minimal work."


def _infer_risk(proposal_text: str) -> Literal["low", "medium", "high"]:
    """Best-effort risk inference from the LLM's textual proposal.

    Looks for a 'Risk: X' line; defaults to 'low'. Crews are encouraged to
    declare a risk explicitly so this stays predictable.
    """
    lower = proposal_text.lower()
    if "risk: high" in lower or "risk score: high" in lower:
        return "high"
    if "risk: medium" in lower or "risk score: medium" in lower:
        return "medium"
    return "low"
