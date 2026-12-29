"""Close sprints and audit them (openspec sprint-audit task 3, design D5).

A sprint closes when every task has ended, when a later sprint's plan for
the same project is approved, or — once the caller supplies the sprint's
window (delivery-floor D1) — when that window ends, whichever comes first.
Inside its window a blocked task does not end a sprint, and inside its
window a later plan closes it early only when the OWNER approved that
plan (red-team hole 5): a plan the PO or the autopilot approved does not
cut the sprint's own window — and its replans — short. Once the window
has ended the later plan's approver no longer matters. Each closed sprint
is audited once. Only a project's two newest
sprints are considered, so turning the audit on does not re-judge history.

The only I/O is GitHub reads (did a PR merge, which files it changed). A
failed read is a machinery failure: the sprint stays unaudited and is tried
again on the next sweep, at most ``MAX_ATTEMPTS`` times, each attempt recorded
on the same run. No model is called, so nothing is spent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from minions.kpis.steering import kpi_changes
from minions.launch.close import is_closable
from minions.models.decision import Decision, DecisionStatus
from minions.runs.api import load_run, resolve_tenant, start_run
from minions.runs.model import Failure
from minions.sprint_audit.rules import (
    PlannedTask,
    PrFile,
    Reason,
    SprintAudit,
    SprintPR,
    audit_sprint,
)
from minions.sprint_audit.store import ClosedBy, SprintAuditStoreLike, StoredAudit

if TYPE_CHECKING:
    from minions.kpis.model import KpiValue
    from minions.models.task import Task
    from minions.runs.api import RunHandle
    from minions.sprints.window import SprintWindow

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_PER_SWEEP = 5
ATTEMPTS_KEY = "sprint_audit_attempts"
# Retained for import compatibility only: no longer a coverage rule.
# ``candidates`` returns every eligible sprint (D-D6).
NEWEST_SPRINTS = 2
_LIVE = (DecisionStatus.APPROVED, DecisionStatus.EXECUTED)


class PullRequests(Protocol):
    """The two GitHub reads the audit needs."""

    def get_pull_request(self, number: int) -> Any: ...

    def list_pull_request_files(
        self, number: int, *, per_page: int = 30
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class Candidate:
    decision: Decision
    later_plan_approved: bool
    later_plan_approved_by_owner: bool = False


# Who counts as the owner when a Decision's approval is attributed, mirroring
# sprint_audit/floor.py's OWNER_ANSWERED_BY for question answers: the owner's
# own actions are recorded as "operator" (the CLI / HQ approval path) or
# "owner". A crew role — the PO ("product_owner"), the autopilot, any agent
# role — is never the owner.
OWNER_APPROVAL_ACTORS = frozenset({"operator", "owner"})

# Payload keys (Decision allows extras, and other writers stamp them) that
# can carry who approved a Decision.
_APPROVER_KEYS = ("approved_by", "resolved_by", "answered_by", "decided_by")

# Markers in ``resolved_reason`` that attribute an approval to machinery,
# never to the owner: every crew/autopilot approval path in the codebase
# stamps one of these (initiative AUTO_REASON / DEFAULT_YES_REASON,
# sentry AUTO_REASON, the PR review loop's and the repair lease's
# "auto-approved …", the conflict resolver's "autonomous: …"). An owner's
# approval through ``decisions approve`` carries no reason or the owner's
# own words — never these markers.
_NON_OWNER_REASON_MARKERS = ("crew:", "auto-approved", "autonomous:", "site-sentry:")


def approved_by_owner(decision: Decision) -> bool:
    """Whether this Decision's approval was the owner's own act. Fail closed.

    Decision has no typed approver field, so the attribution is read from
    what approval paths actually record, in order:

    * an explicit approver stamp in the payload extras
      (``approved_by`` / ``resolved_by`` / ``answered_by`` / ``decided_by``)
      decides outright — only "operator"/"owner" is the owner;
    * a ``resolved_reason`` carrying a crew/autopilot marker (see
      ``_NON_OWNER_REASON_MARKERS``) is a machinery approval, not the owner's;
    * anything else — no stamp, no marker — is the owner's approval path:
      the only remaining way a Decision becomes APPROVED is the operator's
      own ``decisions approve`` / HQ approval, which records no crew marker.

    A record that positively attributes the approval to anyone else, or to
    machinery, is therefore never an owner approval.
    """
    extra = decision.__pydantic_extra__ or {}
    for key in _APPROVER_KEYS:
        who = extra.get(key)
        if isinstance(who, str) and who.strip():
            return who.strip().lower() in OWNER_APPROVAL_ACTORS
    reason = (decision.resolved_reason or "").lower()
    return not any(marker in reason for marker in _NON_OWNER_REASON_MARKERS)


def run_id_for(decision_id: object) -> UUID:
    """One run per sprint audit, so each retry lands on the same run."""
    return uuid5(NAMESPACE_URL, f"minions:sprint-audit:{decision_id}")


def candidates(decisions: Iterable[Decision]) -> list[Candidate]:
    """ALL eligible sprints of each project (D-D6), oldest first.

    The newest-two cap is removed as a coverage rule: every approved /
    executed sprint-numbered decision is a candidate, ordered so a
    backlog drains in sprint order. Callers bound how many they visit
    per sweep (``MAX_PER_SWEEP`` / the close pass's fair per-visit cap);
    that bound is a rate limit, not a coverage limit."""
    by_project: dict[tuple[str | None, str], list[Decision]] = {}
    for d in decisions:
        if isinstance(d.sprint_number, int) and d.status in _LIVE:
            by_project.setdefault((d.tenant_id, d.project), []).append(d)
    out: list[Candidate] = []
    for sprints in by_project.values():
        sprints.sort(key=lambda d: (d.sprint_number, d.created_at))
        top = max(d.sprint_number for d in sprints if d.sprint_number is not None)
        for d in sprints:
            later = [x for x in sprints if (x.sprint_number or 0) > (d.sprint_number or 0)]
            out.append(
                Candidate(
                    d,
                    (d.sprint_number or 0) < top,
                    later_plan_approved_by_owner=any(approved_by_owner(x) for x in later),
                )
            )
    out.sort(key=lambda c: (c.decision.sprint_number or 0, c.decision.created_at))
    return out


def closed_by(
    tasks: Sequence[Task],
    merged: Callable[[Task], bool | None],
    later_plan_approved: bool,
    *,
    window_open: bool | None = None,
    later_plan_approved_by_owner: bool = False,
) -> ClosedBy | None:
    """Why this sprint closed, or None while it is still running.

    With no window (``window_open=None``, the legacy default) the reasons
    are exactly the pre-timebox ones. With a window, a sprint whose tasks
    all ended under the in-window rules is ``all_tasks_ended``; a later
    approved plan still closes it as ``next_plan_approved``; and once the
    window has ended a sprint in any other state closes as
    ``window_ended``.

    While the window is still open, ``next_plan_approved`` additionally
    requires the later plan to have been approved by the owner
    (``later_plan_approved_by_owner``): a PO- or autopilot-approved next
    plan does not close this sprint early. Once the window has ended the
    approver no longer matters — the close is recorded as
    ``next_plan_approved`` exactly as before, ahead of ``window_ended``.
    """
    if window_open is None:
        if is_closable(tasks, merged):
            return "all_tasks_ended"
        if later_plan_approved:
            return "next_plan_approved"
        return None
    if is_closable(tasks, merged, window_open=True):
        return "all_tasks_ended"
    if later_plan_approved and (window_open is False or later_plan_approved_by_owner):
        return "next_plan_approved"
    if window_open is False:
        # An empty sprint past its window closes too (PR-E (a)): a sprint
        # whose orders never reached the queue is missed, not running.
        return "window_ended"
    return None


def plan_titles(d: Decision) -> list[str]:
    """The approved plan's items: the orders this sprint expected."""
    plan = d.structured_plan
    if plan is None:
        return []
    sections = (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs)
    return [i.title for section in sections for i in section if i.title]


def none_dispatched(d: Decision) -> Reason:
    """Why a sprint with no tasks closed missed (PR-E (a)): the plan's
    expected orders and the recorded dispatch skip, if any."""
    titles = plan_titles(d)
    skip = (d.__pydantic_extra__ or {}).get("last_dispatch_skip")
    code = skip.get("code") if isinstance(skip, dict) else None
    expected = (
        f"{len(titles)} planned order{'s' if len(titles) != 1 else ''} "
        f"({'; '.join(titles[:5])}{' …' if len(titles) > 5 else ''})"
        if titles
        else "no planned orders"
    )
    why = f" Dispatch recorded: {code}." if code else ""
    return Reason(
        "none_dispatched",
        f"No order was dispatched: the window ended with {expected} and zero tasks.{why}",
    )


def gather(
    tasks: Sequence[Task], gh: PullRequests, extra_pr: int | None = None
) -> tuple[list[SprintPR], list[PlannedTask]]:
    """Each task's PR (and the decision's own PR, if no task has it) with its files.

    Raises on a GitHub error: the caller records it as a machinery failure."""
    planned = [PlannedTask(str(t.id), t.category, t.status) for t in tasks]
    numbers: dict[int, str | None] = {}
    for t in tasks:
        if t.pr_number is not None:
            numbers.setdefault(t.pr_number, str(t.id))
    if extra_pr is not None and extra_pr not in numbers:
        numbers[extra_pr] = None
    prs: list[SprintPR] = []
    for n, task_id in sorted(numbers.items()):
        merged = bool(gh.get_pull_request(n).merged)
        files: tuple[PrFile, ...] = ()
        if merged:
            files = tuple(
                PrFile(
                    str(f.get("filename", "")),
                    int(f.get("additions", 0) or 0),
                    int(f.get("deletions", 0) or 0),
                    f.get("patch"),
                )
                for f in gh.list_pull_request_files(n, per_page=100)
            )
        prs.append(SprintPR(n, merged, files, task_id))
    return prs, planned


def _attempts(d: Decision, decision_store: Any | None) -> int:
    """Count this attempt on the decision; 1 when nothing can be stored."""
    if decision_store is None:
        return 1
    try:
        persisted = decision_store.get(d.id)
        if persisted is None:
            return 1
        extra = persisted.__pydantic_extra__ or {}
        n = int(extra.get(ATTEMPTS_KEY, 0)) + 1
        persisted.__pydantic_extra__ = {**extra, ATTEMPTS_KEY: n}
        decision_store.save(persisted)
        return n
    except Exception:  # noqa: BLE001
        logger.warning("could not count sprint audit attempts for %s", d.id, exc_info=True)
        return 1


def gave_up(d: Decision) -> bool:
    """True once the audit stopped retrying (planning then reads "audit unavailable")."""
    extra = d.__pydantic_extra__ or {}
    return int(extra.get(ATTEMPTS_KEY, 0)) >= MAX_ATTEMPTS


def _run(tenant: str, d: Decision) -> RunHandle:
    rid = run_id_for(d.id)
    existing = load_run(tenant, rid)
    if existing is not None:
        return existing.start()  # a retry: the same run, one more attempt
    return start_run(
        "analysis", f"Sprint {d.sprint_number} audit", tenant_id=tenant, project=d.project,
        subject={"decision_id": str(d.id), "sprint": d.sprint_number}, actor="auditor",
        run_id=rid,
    )  # fmt: skip


def _shipped_kpi_keys(d: Decision, tasks: Sequence[Task], prs: Sequence[SprintPR]) -> list[str]:
    """KPI keys named by shipped (merged) orders, in task order.

    A task is shipped when its PR merged (per ``prs``) or it is ``done``
    (the Task status for a merged PR). Its KPI comes from
    ``payload["kpi"]`` (stamped by refinement from the plan item), with a
    fallback to the plan item of the same title for tasks created before
    the stamp existed.
    """
    merged_ids = {p.task_id for p in prs if p.merged and p.task_id}
    plan_kpis: dict[str, str] = {}
    if d.structured_plan is not None:
        for section in (
            d.structured_plan.features,
            d.structured_plan.bugs,
            d.structured_plan.tech_debt,
            d.structured_plan.ops,
            d.structured_plan.docs,
        ):
            for item in section:
                if item.kpi:
                    plan_kpis[item.title] = item.kpi
    keys: list[str] = []
    for t in tasks:
        if str(t.id) not in merged_ids and t.status != "done":
            continue
        kpi = t.payload.get("kpi")
        if not isinstance(kpi, str) or not kpi.strip():
            title = t.title.split("] ", 1)[-1] if t.title.startswith("[") else t.title
            kpi = plan_kpis.get(title) or plan_kpis.get(t.title)
        if isinstance(kpi, str) and kpi.strip() and kpi.strip() not in keys:
            keys.append(kpi.strip())
    return keys


def _kpi_changes_for(
    d: Decision,
    tasks: Sequence[Task],
    prs: Sequence[SprintPR],
    kpi_values_for: Callable[[Decision], Sequence[KpiValue]] | None,
) -> list[dict[str, Any]]:
    """The close report's KPI changes (D7); [] when unreadable or unnamed."""
    if kpi_values_for is None:
        return []
    keys = _shipped_kpi_keys(d, tasks, prs)
    if not keys:
        return []
    try:
        values = kpi_values_for(d)
    except Exception:  # noqa: BLE001
        logger.warning("could not read KPI values for sprint %s", d.id, exc_info=True)
        return []
    # Window start (D1/D7): the decision's approval timestamp
    # (resolved_at) when recorded, else its creation time.
    start = (d.resolved_at or d.created_at).date()
    return kpi_changes(keys, list(values), start)


def audit_closed_sprints(
    *,
    decisions: Iterable[Decision],
    tasks_for: Callable[[Decision], Sequence[Task]],
    github_for: Callable[[Decision], PullRequests | None],
    audit_store: SprintAuditStoreLike,
    decision_store: Any | None = None,
    decision_pr: Callable[[Decision], int | None] = lambda _d: None,
    window_for: Callable[[Decision], SprintWindow | None] | None = None,
    max_audits: int = MAX_PER_SWEEP,
    kpi_values_for: Callable[[Decision], Sequence[KpiValue]] | None = None,
) -> list[StoredAudit]:
    """Audit every closed, unaudited sprint among the newest ones. Never raises."""
    written: list[StoredAudit] = []
    for c in candidates(decisions):
        if len(written) >= max_audits:
            break
        d = c.decision
        tenant = resolve_tenant(d.tenant_id)
        if tenant is None or gave_up(d):
            continue
        try:
            if audit_store.for_decision(tenant, str(d.id)) is not None:
                continue
            tasks = tasks_for(d)
            gh = github_for(d)
        except Exception:  # noqa: BLE001
            logger.warning("could not read sprint %s", d.id, exc_info=True)
            continue
        if gh is None:
            continue
        client: PullRequests = gh

        def merged(t: Task, gh: PullRequests = client) -> bool | None:
            if t.pr_number is None:
                return None
            try:
                return bool(gh.get_pull_request(t.pr_number).merged)
            except Exception:  # noqa: BLE001
                return None

        window = window_for(d) if window_for is not None else None
        why = closed_by(
            tasks,
            merged,
            c.later_plan_approved,
            window_open=window.is_open() if window is not None else None,
            later_plan_approved_by_owner=c.later_plan_approved_by_owner,
        )
        if why is None:
            continue
        run = _run(tenant, d)
        try:
            with run.step("read_prs"):
                prs, planned = gather(tasks, gh, decision_pr(d))
        except Exception as e:  # noqa: BLE001
            n = _attempts(d, decision_store)
            failure = Failure(
                step="read_prs", kind="machinery", summary=f"{type(e).__name__}: {e}"[:300]
            )
            if n >= MAX_ATTEMPTS:
                run.fail(
                    "read_prs",
                    "machinery",
                    f"GitHub could not be read {n} times; audit unavailable",
                )
            else:
                with suppress(Exception):
                    run.retried(failure)
            continue
        result = audit_sprint(prs, planned)
        if not tasks and not prs:
            result = SprintAudit(result.verdict, (none_dispatched(d), *result.reasons), result.prs)
        stored = audit_store.insert(
            StoredAudit.of(
                result,
                tenant_id=tenant,
                project=d.project,
                decision_id=str(d.id),
                sprint_number=d.sprint_number,
                closed_by=why,
                kpi_changes=_kpi_changes_for(d, tasks, prs, kpi_values_for),
            )  # fmt: skip
        )
        run.note(f"{result.verdict}: " + " ".join(r.text for r in result.reasons))
        run.succeed()
        written.append(stored)
    return written
