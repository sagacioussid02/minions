"""Site Sentry incidents: a failing health check becomes crew work (#532).

Site Sentry already *detected* failures: probes land in
``site_health_samples`` every ~10 minutes, tenant projects get an alert
state machine (``site_alerts`` — owner emails on open/close), and the HQ
Sentry page renders the latest sample as "Failing". Then nothing
happened: no work was created, no crew member was dispatched, and a
check could sit at "Failing · 404" forever. Detection without response.

This module is the response. It keeps one incident record per
(tenant, project, check_path) and steps it with every probe outcome,
using the same sustained-failure thresholds as the alert machine
(``alerts.OPEN_AFTER`` / ``CLOSE_AFTER`` = 2 consecutive probes, so a
single flap never opens anything):

* **Open** — at 2 consecutive failed probes, the incident files its own
  work: a ``bug`` Decision, auto-approved under the same convention as
  crew-initiative's auto tier (machine-verified, small, checkable work;
  the owner is *notified*, never blocked), plus the Task refinement
  would have produced for it, so the execute sweeps pick it up exactly
  like sprint work. The owner gets one email: the site is down and the
  crew is dispatched.
* **Dedup** — while the incident is open, further failures only update
  the record (last-seen, failure count, latest actual). Never a second
  Decision, Task, or email (the #518 discipline).
* **Auto-resolve** — at 2 consecutive passing probes the incident
  closes itself and records the resolution (including the fixing PR
  when the crew's Task carries one). A still-queued fix Task is
  cancelled — there is nothing left to fix.
* **Removed check** — a check dropped from the manifest is never probed
  again, so its open incident can neither pass nor fail its way closed
  (twin's ``/health`` sat "Failing" in HQ forever after the manifest
  dropped it). When a sync carries the manifest's declared set, open
  incidents for checks outside it resolve themselves the same way.
* **Escalation** — an incident still open 24h after it opened hands its
  Task to the blocker-aging sweep (#519): the Task is stamped
  ``blocked`` with ``blocked_since`` = the incident's open time, so
  #519's question to the owner carries the incident's full age. No
  escalation logic is duplicated here; #519 owns the owner question.

Both probe paths feed this module: the tenant worker job (via
``run_tenant_site_sentry``'s ``on_incident``) and the founder cron
sweep (via ``run_site_sentry``'s ``incident_sync``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from minions.activity import ActivityEntry
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.task import Task
from minions.scheduled.site_sentry import ProbeSample, SiteSentryOutcome
from minions.sentry.alerts import CLOSE_AFTER, OPEN_AFTER

if TYPE_CHECKING:
    from minions.approval.store_factory import DecisionStoreLike
    from minions.sentry.incident_store import SiteIncidentStoreLike
    from minions.tasks.store_factory import TaskStoreLike

logger = logging.getLogger(__name__)

KIND = "site_health_incident"
AUTO_REASON = (
    "site-sentry: auto-approved incident — machine-verified failure; "
    "the owner was notified, not blocked"
)
# The blocked_reason the escalation stamp writes. Deliberately different
# from execute_approved's machinery marker: #519 skips machinery blocks
# (the operator was already told) and escalates everything else — an
# unresolved site incident is owner work, so it must not match.
BLOCKED_REASON_PREFIX = "Site health incident unresolved:"
# Same first threshold as blocker_escalation.ESCALATE_AFTER (#519): a
# full day of crew time before the owner is asked to weigh in.
ESCALATE_AFTER = timedelta(hours=24)

Send = Callable[[str, str], None]
RecordActivity = Callable[[ActivityEntry], None]

IncidentStatus = Literal["tracking", "open", "resolved"]


class SiteIncident(BaseModel):
    """One (tenant, project, check) incident cycle and its probe streak.

    The row survives resolution (it is the check's incident memory);
    a new failure streak after resolution starts a new cycle on the
    same row with a fresh ``incident_id``.
    """

    tenant_id: str  # sentry tenant key: tenant UUID string, founder id for the founder
    project: str
    check_path: str
    url: str = ""
    status: IncidentStatus = "tracking"
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    incident_id: UUID | None = None
    decision_id: str | None = None
    task_id: str | None = None
    expected: str = "HTTP 200"
    actual: str | None = None  # latest failure: the probe error, else "HTTP <code>"
    first_failed_at: datetime | None = None  # first failure of the current streak
    opened_at: datetime | None = None
    last_failed_at: datetime | None = None
    last_seen_at: datetime | None = None
    failure_count: int = 0  # failed probes in the open cycle, opening ones included
    escalated_at: datetime | None = None
    resolved_at: datetime | None = None
    resolution: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


def _actual_of(sample: ProbeSample) -> str:
    return sample.error or f"HTTP {sample.status_code}"


def step_incident(
    state: SiteIncident, sample: ProbeSample, now: datetime
) -> tuple[SiteIncident, Literal["open", "resolve"] | None]:
    """Advance one check's incident by one probe result. Pure: no I/O.

    Returns the new state and the lifecycle transition this probe caused
    (the caller performs the transition's side effects: filing work on
    "open", recording the resolution on "resolve").
    """
    state = state.model_copy()
    state.last_seen_at = now
    state.updated_at = now
    if sample.ok:
        state.consecutive_successes += 1
        state.consecutive_failures = 0
        if state.status == "open" and state.consecutive_successes >= CLOSE_AFTER:
            return state, "resolve"
        return state, None

    if state.consecutive_failures == 0 and state.status != "open":
        state.first_failed_at = now
    state.consecutive_failures += 1
    state.consecutive_successes = 0
    state.last_failed_at = now
    state.actual = _actual_of(sample)
    if state.status == "open":
        state.failure_count += 1
        return state, None
    if state.consecutive_failures >= OPEN_AFTER:
        state.status = "open"
        state.incident_id = uuid4()
        state.opened_at = now
        state.failure_count = state.consecutive_failures
        state.decision_id = None
        state.task_id = None
        state.escalated_at = None
        state.resolved_at = None
        state.resolution = None
        return state, "open"
    state.status = "tracking"
    return state, None


# ---- filing the work ------------------------------------------------------------


def _plan_text(incident: SiteIncident) -> str:
    lines = [
        f"## Site health incident — {incident.project}",
        "",
        f"Site Sentry recorded {incident.failure_count} consecutive failed "
        f"probe(s) of `{incident.check_path}` on {incident.url}.",
        "",
        f"- check: `{incident.check_path}`",
        f"- production URL: {incident.url}",
        f"- expected: {incident.expected}",
        f"- actual: {incident.actual}",
        f"- first failed: {incident.first_failed_at:%Y-%m-%d %H:%M} UTC"
        if incident.first_failed_at
        else "- first failed: (not recorded)",
        "",
        "### What the crew should do",
        "",
        "1. Reproduce the failure against the production URL and confirm it.",
        "2. Diagnose which side is wrong:",
        "   - If the deployed app should serve this check, add or repair the "
        "endpoint so it returns the expected status, with a test.",
        "   - If the check itself is wrong for this app (the path was never a "
        "real route), correct the project's declared health checks instead — "
        "and say so in the PR.",
        "3. Ship the fix as a PR through the normal gates. Site Sentry "
        "resolves this incident on its own once the check passes twice in a "
        "row; do not close it by hand.",
    ]
    return "\n".join(lines)


def file_incident_work(
    incident: SiteIncident,
    *,
    decision_tenant_id: str | None,
    decision_store: DecisionStoreLike,
    task_store: TaskStoreLike,
    now: datetime,
) -> tuple[Decision, Task]:
    """File the incident's work: one auto-approved Decision + its Task.

    The Decision is the unit the execute sweeps run; the Task is created
    directly (the same record refinement produces for a plan item) so
    the engineer crew picks the incident up like any sprint bug, and so
    the blocker-aging sweep (#519) has a Task to escalate if the fix
    stalls. The owner hears about it from the caller — approval is not
    awaited, per the auto-tier convention.
    """
    from minions.crews.refinement import _resolve_owner
    from minions.models.sprint_plan import PlanItem

    title = (
        f"Fix failing health check {incident.check_path} on {incident.project} "
        f"({incident.actual}, expected {incident.expected})"
    )
    decision = Decision(
        project=incident.project,
        type=DecisionType.BUG,
        summary=f"Site health incident: {incident.project} {incident.check_path} is failing",
        rationale=(
            f"Site Sentry has recorded {incident.failure_count} consecutive failed "
            f"probes of {incident.check_path} on {incident.url} "
            f"({incident.actual}, expected {incident.expected}) since "
            f"{incident.first_failed_at:%Y-%m-%d %H:%M} UTC. A failing health "
            "check is an incident: the crew is dispatched to diagnose and fix "
            "it now, and Site Sentry resolves the incident when the check "
            "passes twice in a row."
            if incident.first_failed_at
            else (
                f"Site Sentry has recorded {incident.failure_count} consecutive "
                f"failed probes of {incident.check_path} on {incident.url} "
                f"({incident.actual}, expected {incident.expected})."
            )
        ),
        diff_or_plan=_plan_text(incident),
        risk="low",
        proposer_role="ui_healthchecker",
        proposer_agent_id=f"site_sentry@{incident.project}",
        requested_by_role="ui_healthchecker",
        priority="p1",
        expedited=True,
        tenant_id=decision_tenant_id,
        status=DecisionStatus.APPROVED,
        resolved_at=now,
        resolved_reason=AUTO_REASON,
    )
    decision.__pydantic_extra__ = {
        "kind": KIND,
        "incident_id": str(incident.incident_id),
        "check_path": incident.check_path,
        "url": incident.url,
    }
    decision_store.save(decision)

    item = PlanItem(
        title=title,
        rationale=(
            f"Site Sentry incident: {incident.check_path} on {incident.url} "
            f"returns {incident.actual}, expected {incident.expected}. Diagnose "
            "which side is wrong (missing/broken endpoint vs wrong check) and fix it."
        ),
        acceptance_criteria=(
            f"The {incident.check_path} check passes on the production URL and "
            "Site Sentry records two consecutive passing probes."
        ),
        estimated_effort="s",
    )
    role, agent_id, display = _resolve_owner(
        item=item,
        category="bug",
        project=incident.project,
        open_load=task_store.count_open_by_owner(),
    )
    task = Task(
        decision_id=decision.id,
        project=incident.project,
        category="bug",
        title=title,
        description=item.rationale,
        acceptance_criteria=item.acceptance_criteria,
        owner_role=role,
        owner_agent_id=agent_id,
        owner_display_name=display,
        estimated_effort="s",
        status="queued" if agent_id is not None else "unassigned",
        payload={
            "site_incident_id": str(incident.incident_id),
            "check_path": incident.check_path,
            "url": incident.url,
        },
    )
    task_store.save(task)
    return decision, task


def compose_open_email(incident: SiteIncident, decision: Decision) -> tuple[str, str]:
    """The one owner email for an incident: it's down, the crew is on it."""
    subject = f"{incident.project}: crew dispatched on the {incident.check_path} failure"
    body = (
        f"{incident.url} has failed {incident.failure_count} checks in a row.\n\n"
        f"  {incident.check_path}: {incident.actual} (expected {incident.expected})\n\n"
        "Minions opened a site health incident and dispatched the crew to "
        "diagnose and fix it — the work is already approved and queued, you "
        "don't need to do anything. You'll get one email when the check is "
        "back, and if the incident is still open in 24 hours it escalates to "
        "you as a question.\n\n"
        "See it in HQ: Sentry.\n"
    )
    return subject, body


# ---- applying probes -------------------------------------------------------------


@dataclass
class IncidentDeps:
    """Everything ``sync_site_incident`` needs, injected (alerts-style)."""

    store: SiteIncidentStoreLike
    decision_store: DecisionStoreLike
    task_store: TaskStoreLike
    send: Send
    record: RecordActivity
    decision_tenant_id: str | None  # None = founder project


def _entry(
    tenant_id: str,
    project: str,
    event: str,
    now: datetime,
    *,
    decision_id: str = "",
    error: str | None,
    extra: dict[str, object],
) -> ActivityEntry:
    return ActivityEntry(
        timestamp=now,
        event=event,  # type: ignore[arg-type]
        run_id=f"site-incident-{project}-{now.isoformat()}",
        crew="site_sentry",
        project=project,
        decision_id=decision_id,
        agents=(),
        error=error,
        tenant_id=tenant_id,
        extra=dict(extra),
    )


def _maybe_escalate(state: SiteIncident, *, deps: IncidentDeps, now: datetime) -> str | None:
    """Hand a 24h-old open incident's Task to the blocker-aging sweep.

    The stamp is exactly the one execute_approved writes (status +
    blocked_reason + blocked_since), with blocked_since = the incident's
    open time so #519's owner question carries the incident's full age.
    #519 then owns reminders, re-escalation, and withdrawal.
    """
    if state.escalated_at is not None or state.opened_at is None or state.task_id is None:
        return None
    if now - state.opened_at < ESCALATE_AFTER:
        return None
    task = deps.task_store.get(state.task_id)
    if task is None:
        state.escalated_at = now
        return "incident task missing; noted as aged out"
    if task.status == "blocked":
        # Already in #519's world (the crew blocked it, or we stamped it).
        state.escalated_at = now
        return None
    if task.status in ("queued", "unassigned", "in_progress", "review"):
        blocked = deps.task_store.update_status(task.id, "blocked")
        blocked.payload["blocked_reason"] = (
            f"{BLOCKED_REASON_PREFIX} {state.project} {state.check_path} still "
            f"failing ({state.actual}, expected {state.expected}) since "
            f"{state.opened_at:%Y-%m-%d %H:%M} UTC"
        )
        blocked.payload["blocked_since"] = state.opened_at.isoformat()
        deps.task_store.save(blocked)
        state.escalated_at = now
        return "escalated to the blocker-aging sweep (#519)"
    # done / cancelled but the site is still down: the crew's attempt is
    # over and the incident is unresolved. Record it once; re-filing is a
    # follow-up, not something to loop on every probe.
    state.escalated_at = now
    deps.record(
        _entry(
            state.tenant_id,
            state.project,
            "site_incident_opened",
            now,
            decision_id=state.decision_id or "",
            error=(
                f"incident unresolved after {ESCALATE_AFTER.days} day(s); "
                f"the crew task ended ({task.status}) with the check still failing"
            ),
            extra={"url": state.url, "check_path": state.check_path, "aged_out": True},
        )
    )
    return "incident aged out unresolved (crew task ended, check still failing)"


def _cancel_unshipped_fix(state: SiteIncident, *, deps: IncidentDeps) -> str:
    """Cancel an incident's fix Task if it never shipped; return its PR suffix.

    A fix that never shipped is moot once the incident closes — cancel it
    so the crew doesn't pick it up later. Only our own blocked stamp is
    ours to clear; a crew-blocked task stays with #519/#410's flow.
    """
    task = deps.task_store.get(state.task_id) if state.task_id else None
    if task is None:
        return ""
    fix = f" Crew fix: {task.pr_url}." if task.pr_url else ""
    ours = str(task.payload.get("blocked_reason") or "").startswith(BLOCKED_REASON_PREFIX)
    if task.status in ("queued", "unassigned") or (task.status == "blocked" and ours):
        deps.task_store.update_status(task.id, "cancelled")
    return fix


def _resolve(state: SiteIncident, *, deps: IncidentDeps, now: datetime) -> str:
    """Close an incident whose check passes again; record the resolution."""
    state.status = "resolved"
    state.resolved_at = now
    fix = _cancel_unshipped_fix(state, deps=deps)
    state.resolution = (
        f"check passed {CLOSE_AFTER} probes in a row after "
        f"{state.failure_count} failed probe(s).{fix}"
    )
    deps.record(
        _entry(
            state.tenant_id,
            state.project,
            "site_incident_resolved",
            now,
            decision_id=state.decision_id or "",
            error=None,
            extra={
                "url": state.url,
                "check_path": state.check_path,
                "resolution": state.resolution,
            },
        )
    )
    return f"incident resolved for {state.check_path}"


def _resolve_undeclared(state: SiteIncident, *, deps: IncidentDeps, now: datetime) -> str:
    """Close an open incident whose check left the manifest's declared set.

    A removed check is never probed again, so the incident could neither
    pass (auto-resolve) nor fail (update) — it would sit open forever,
    which is how twin's removed ``/health`` check stayed "Failing" in HQ
    after the manifest dropped it. The check no longer exists; there is
    nothing left to fix.
    """
    state.status = "resolved"
    state.resolved_at = now
    fix = _cancel_unshipped_fix(state, deps=deps)
    state.resolution = (
        "check removed from the manifest's declared health checks — "
        "it is no longer probed, so the incident closes itself "
        f"after {state.failure_count} failed probe(s).{fix}"
    )
    deps.record(
        _entry(
            state.tenant_id,
            state.project,
            "site_incident_resolved",
            now,
            decision_id=state.decision_id or "",
            error=None,
            extra={
                "url": state.url,
                "check_path": state.check_path,
                "resolution": state.resolution,
                "undeclared": True,
            },
        )
    )
    return f"incident auto-resolved for {state.check_path} (check no longer declared)"


def _open(state: SiteIncident, *, deps: IncidentDeps, now: datetime) -> str:
    """File an opened incident's work, email the owner, record it."""
    decision, task = file_incident_work(
        state,
        decision_tenant_id=deps.decision_tenant_id,
        decision_store=deps.decision_store,
        task_store=deps.task_store,
        now=now,
    )
    state.decision_id = str(decision.id)
    state.task_id = str(task.id)
    subject, body = compose_open_email(state, decision)
    emailed = True
    try:
        deps.send(subject, body)
    except Exception as e:  # noqa: BLE001 - a notifier problem never fails the sweep
        emailed = False
        logger.warning("site incident email for %s failed: %s", state.project, e)
    deps.record(
        _entry(
            state.tenant_id,
            state.project,
            "site_incident_opened",
            now,
            decision_id=str(decision.id),
            error=state.actual,
            extra={
                "url": state.url,
                "check_path": state.check_path,
                "task_id": str(task.id),
                "emailed": emailed,
            },
        )
    )
    return f"incident opened for {state.check_path} (decision {str(decision.id)[:8]})"


def sync_site_incident(
    tenant_id: str,
    project: str,
    url: str,
    outcome: SiteSentryOutcome,
    now: datetime,
    *,
    deps: IncidentDeps,
    declared_paths: Collection[str] | None = None,
) -> str | None:
    """Apply one probe outcome to every check's incident lifecycle.

    ``declared_paths`` is the manifest's declared health-check set, passed
    only when the caller actually loaded the manifest: open incidents for
    checks outside it belong to checks that no longer exist and resolve
    themselves here. ``None`` (no manifest in hand) leaves them alone —
    absence of evidence is never a resolution.

    Returns a note for the job's outcome line when something happened,
    else None. Never raises for a notifier problem.
    """
    notes: list[str] = []
    for sample in outcome.samples:
        state = deps.store.get(tenant_id, project, sample.check_path) or SiteIncident(
            tenant_id=tenant_id,
            project=project,
            check_path=sample.check_path,
            url=url,
            created_at=now,
            updated_at=now,
        )
        state.url = url
        state, transition = step_incident(state, sample, now)
        if transition == "open":
            notes.append(_open(state, deps=deps, now=now))
        elif transition == "resolve":
            notes.append(_resolve(state, deps=deps, now=now))
        if state.status == "open":
            note = _maybe_escalate(state, deps=deps, now=now)
            if note:
                notes.append(note)
        deps.store.save(state)
    if declared_paths is not None:
        declared = set(declared_paths)
        for state in deps.store.list_all():
            if (
                state.tenant_id == tenant_id
                and state.project == project
                and state.status == "open"
                and state.check_path not in declared
            ):
                notes.append(_resolve_undeclared(state, deps=deps, now=now))
                deps.store.save(state)
    return "; ".join(notes) or None
