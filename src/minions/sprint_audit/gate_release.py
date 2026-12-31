"""Planning gate release + carry-over + dispatch claims (PR-C, D-C).

One shared predicate — :func:`may_plan_next` — decides whether a
project may plan sprint N+1, and both the scheduler
(``scheduled/scheduler.py:planning_blocker``) and the worker precheck
(``scheduled/worker.py:in_flight_sprint``) call it. It is pure over
stored records (decisions, terminal receipts, stage receipts, audit
rows, owner answers, already-synced PR state): **no GitHub calls, no
new reads on the happy path** — a clean run reads records that
already exist, so the added latency is a dict lookup.

Release (D-C1 as amended by A7): a COMMITTED TERMINAL RECEIPT for the
exact (tenant, project, decision) — kind ``floor``,
``releases_planning`` true, an audit row of ANY ``rules_version``,
and the lead stage linked to that same receipt id (the lead binds
via ``terminal_receipt_id`` / the terminal-phase lead stage receipt).
A partial close (floor written, lead dead) is NOT a release. After a
verified receipt, an old open PR alone is NOT a planning blocker.

Steering fallbacks (Sidd, Dec 26 — "gates should not hamper speed and
progress"; flagged as deviations from a literal spec reading in the
PR report): where a receipt cannot be established (unverified
give-up receipt, legacy UNKNOWN backfill, or a drained sprint with
no receipt at all), planning proceeds under the PRE-EXISTING
in-flight predicate (an in-flight sprint still blocks; a drained one
does not), the gap is visibly stamped ``prior close unverified`` on
the new plan, and the owner's affirmative answer to the PR-D release
question releases immediately. An unverified receipt never counts
as a verified close: the value check still sees no verified
predecessor (item 5 of the brief).

Dot's refinement (Dec 26): missing DELIVERY evidence may fall back;
missing EXCLUSIVE EXECUTION AUTHORITY may not. A dispatch-claim
failure holds ONLY that work identity, is recorded visibly, and is
retried with bounded backoff — there is NO unfenced/legacy dispatch
fallback for that identity, ever, and unrelated work proceeds.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from minions.models.decision import Decision, DecisionStatus
from minions.models.question import QuestionRecord
from minions.models.sprint_plan import StructuredSprintPlan
from minions.models.task import Task
from minions.sprint_audit.close_pass import (
    LEGACY_QUESTION_MARKER,
    RELEASE_QUESTION_MARKER,
    Fulfillment,
    TerminalReceipt,
    TerminalStore,
)
from minions.sprints.window import SprintWindow, sprint_window

#: The visible stamp for a plan whose predecessor has no VERIFIED
#: terminal receipt (D-D5's third state, steering form).
PRIOR_CLOSE_UNVERIFIED = "prior close unverified"

_LIVE = (DecisionStatus.APPROVED, DecisionStatus.EXECUTED)

# ---- the shared planning predicate (items 1, 2, 3, 5) -------------------------


@dataclass(frozen=True)
class PlanningFacts:
    """Stored-record facts the shared predicate reads. Pure data."""

    tenant_id: str = ""
    project: str = ""
    predecessor: Decision | None = None
    # Record-only callers (the scheduler's ProjectInput) name the
    # predecessor by number/id instead of carrying the Decision.
    predecessor_sprint: int | None = None
    predecessor_decision_id: str | None = None
    # Set by a caller that already resolved the receipt linkage from
    # stored records (e.g. the scheduler loader's SQL read).
    verified_release: bool = False
    # The PRE-EXISTING in-flight fact: predecessor approved, or
    # executed with an open PR (IN_FLIGHT_SPRINTS_SQL's shape).
    in_flight: bool = False
    terminal: TerminalReceipt | None = None
    # An audit row exists for the predecessor, of ANY rules_version.
    audit_exists: bool = False
    # The lead record/stage's linked terminal receipt id, if any.
    lead_receipt_id: str | None = None
    # The owner answered PR-D's release question affirmatively.
    owner_released: bool = False
    # A scoped owner answer exists but did not establish unconditional authority.
    owner_answer_not_released: bool = False


@dataclass(frozen=True)
class PlanningVerdict:
    allowed: bool
    state: Literal["first_sprint", "released", "prior_close_unverified", "blocked_in_flight"]
    reason: str = ""
    released_by_receipt: bool = False
    released_by_owner: bool = False
    # The stamp a plan produced under this verdict must carry, or None.
    stamp: str | None = None
    predecessor_decision_id: str | None = None
    predecessor_sprint: int | None = None


def is_verified_release(facts: PlanningFacts) -> bool:
    """Whether the predecessor's terminal receipt is a VERIFIED,
    linked release: floor + audit + lead in ONE committed receipt."""
    if facts.verified_release:
        return True
    t = facts.terminal
    return bool(
        t is not None
        and t.kind == "floor"
        and t.releases_planning
        and facts.audit_exists
        and facts.lead_receipt_id is not None
        and facts.lead_receipt_id == t.id
    )


def may_plan_next(facts: PlanningFacts) -> PlanningVerdict:
    """THE shared predicate: may planning for the next sprint proceed?

    Scheduler planning and the worker precheck both call this — there
    is no second copy of the rule."""
    pred = facts.predecessor
    sprint_no = pred.sprint_number if pred is not None else facts.predecessor_sprint
    if pred is None and sprint_no is None:
        return PlanningVerdict(allowed=True, state="first_sprint", reason="no predecessor sprint")
    base = {
        "predecessor_decision_id": str(pred.id)
        if pred is not None
        else facts.predecessor_decision_id,
        "predecessor_sprint": sprint_no,
    }
    if is_verified_release(facts):
        # After the receipt, an old open PR alone is NOT a blocker.
        return PlanningVerdict(
            allowed=True,
            state="released",
            reason="committed terminal receipt (floor + audit + lead linked)",
            released_by_receipt=True,
            **base,  # type: ignore[arg-type]
        )
    # No verified receipt: the unverified gap is always named.
    if facts.owner_released:
        return PlanningVerdict(
            allowed=True,
            state="prior_close_unverified",
            reason="owner released planning despite the unverified prior close",
            released_by_owner=True,
            stamp=PRIOR_CLOSE_UNVERIFIED,
            **base,  # type: ignore[arg-type]
        )
    if facts.in_flight:
        reason = (
            f"waiting on Sprint {sprint_no} to finish (in flight); "
            "no verified terminal close receipt yet"
        )
        if facts.owner_answer_not_released:
            reason = (
                f"owner answer did not establish an unconditional release for Sprint {sprint_no}; "
                "planning remains blocked until a verified close or an explicit owner release"
            )
        return PlanningVerdict(
            allowed=False,
            state="blocked_in_flight",
            reason=reason,
            stamp=PRIOR_CLOSE_UNVERIFIED,
            **base,  # type: ignore[arg-type]
        )
    # Fallback (steering): the predecessor drained under the
    # pre-existing predicate, so planning proceeds — visibly stamped,
    # never indistinguishable from a verified close or a first sprint.
    return PlanningVerdict(
        allowed=True,
        state="prior_close_unverified",
        reason=(
            "prior sprint drained under the pre-existing in-flight predicate; "
            "its close is unverified (fallback release, gap recorded)"
        ),
        stamp=PRIOR_CLOSE_UNVERIFIED,
        **base,  # type: ignore[arg-type]
    )


# A release question is a yes/no authorization, not an instruction parser.
# Accept only a small, documented grammar for affirmative legacy answers.
# Arbitrary suffixes (including conditions we do not know how to evaluate)
# must never become unconditional permission. No LLM or proof lookup here.
_RELEASE_PHRASE = r"(?:release(?: (?:it|planning))?(?: anyway)?|released|approve(?: it)?|approved|go ahead|proceed)"
_AFFIRMATIVE = re.compile(
    rf"(?:(?:yes|y|ok|okay)(?:(?:, ?| [-–—] | )(?:please|(?:please )?{_RELEASE_PHRASE}(?: please)?))?|"
    rf"(?:please )?{_RELEASE_PHRASE}(?: please)?)[.!]?",
    re.IGNORECASE,
)


def release_questions_by_scope(
    rows: Iterable[Sequence[Any]],
) -> dict[tuple[str, str], list[QuestionRecord]]:
    """Use authoritative question columns, not an unscoped JSON payload.

    The scheduler reads all tenant rows; the worker reads one tenant/project.
    Both use the same scope and row-consistency checks. A bad row conveys
    no permission and never blocks an unrelated tenant's independent release.
    """
    scoped: dict[tuple[str, str], list[QuestionRecord]] = {}
    for row in rows:
        try:
            tenant, project, question_id, status, payload = row
            if tenant is None or not isinstance(project, str) or not project:
                continue
            data = payload if isinstance(payload, dict) else json.loads(payload)
            q = QuestionRecord.model_validate(data)
            if str(q.id) == str(question_id) and q.project == project and q.status == status:
                scoped.setdefault((str(tenant), project), []).append(q)
        except (TypeError, ValueError):  # malformed payload/row is not evidence
            continue
    return scoped


OwnerReleaseStatus = Literal["absent", "released", "not_released"]


def _decision_uuid(value: object) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def owner_release_answer_status(
    questions: Iterable[QuestionRecord], decision_id: object, *, project: str
) -> OwnerReleaseStatus:
    """Read-only interpretation of a scoped owner response, never an effect receipt.

    A conditional, negative or ambiguous response grants nothing. Distinguish
    such a response from no current owner answer so the scheduler can report
    its blocker honestly; a stale or foreign record proves no current answer.
    """
    expected = _decision_uuid(decision_id)
    if expected is None:
        return "absent"
    candidates = []
    for q in questions:
        if q.project != project or q.related_decision_id != expected:
            continue
        snap = q.filed_snapshot or {}
        if not isinstance(snap, dict) or not (
            snap.get(RELEASE_QUESTION_MARKER) is True or snap.get(LEGACY_QUESTION_MARKER) is True
        ):
            continue
        candidates.append(q)
    answered = [
        q
        for q in candidates
        if _decision_uuid((q.filed_snapshot or {}).get("decision_id")) == expected
        and q.target_role == "operator"
        and q.owner_answer_episode is None  # typed authority must use its exact ledger
        and q.status == "answered"
        and q.answered_by in ("operator", "owner")
        and not q.approval_stale_reason
        and (q.answer or "").strip()
    ]
    if not answered:
        return "absent"
    if len(candidates) != 1:
        return "not_released"
    # Whitespace is not semantics; only the complete explicit phrase counts.
    # A suffix/condition survives normalization and fails the whole match.
    answer = " ".join((answered[0].answer or "").split())
    return "released" if _AFFIRMATIVE.fullmatch(answer) else "not_released"


def owner_answer_releases(
    questions: Iterable[QuestionRecord], decision_id: object, *, project: str
) -> bool:
    """Whether the scoped owner gave one explicit unconditional release."""
    return owner_release_answer_status(questions, decision_id, project=project) == "released"


def predecessor_of(
    decisions: Sequence[Decision],
    *,
    project: str,
    tenant_id: str | None = None,
    current_sprint_number: int | None = None,
) -> Decision | None:
    """The immediate predecessor sprint: highest approved/executed
    sprint below the one being planned. Never an older fallback."""
    candidates = [
        d
        for d in decisions
        if d.status in _LIVE
        and isinstance(d.sprint_number, int)
        and d.project == project
        and (tenant_id is None or (d.tenant_id or "") == tenant_id)
        and (current_sprint_number is None or d.sprint_number < current_sprint_number)
    ]
    candidates.sort(key=lambda d: d.sprint_number or 0)
    return candidates[-1] if candidates else None


def planning_facts(
    *,
    decisions: Sequence[Decision],
    project: str,
    tenant_id: str | None = None,
    current_sprint_number: int | None = None,
    in_flight_sprint: int | None = None,
    terminal: TerminalReceipt | None = None,
    audit_decision_ids: Iterable[object] = (),
    lead_receipt_ids: Mapping[object, str | None] | None = None,
    questions: Iterable[QuestionRecord] = (),
) -> PlanningFacts:
    """Assemble :class:`PlanningFacts` from stored records."""
    pred = predecessor_of(
        decisions,
        project=project,
        tenant_id=tenant_id,
        current_sprint_number=current_sprint_number,
    )
    if pred is None:
        return PlanningFacts(tenant_id=tenant_id or "", project=project)
    audit_ids = {str(x) for x in audit_decision_ids}
    lead = (lead_receipt_ids or {}).get(pred.id) or (lead_receipt_ids or {}).get(str(pred.id))
    release_status = owner_release_answer_status(questions, pred.id, project=pred.project)
    return PlanningFacts(
        tenant_id=tenant_id or pred.tenant_id or "",
        project=project,
        predecessor=pred,
        in_flight=in_flight_sprint is not None and in_flight_sprint == pred.sprint_number,
        terminal=terminal,
        audit_exists=str(pred.id) in audit_ids,
        lead_receipt_id=lead,
        owner_released=release_status == "released",
        owner_answer_not_released=release_status == "not_released",
    )


def stamp_prior_close(plan: StructuredSprintPlan, verdict: PlanningVerdict) -> StructuredSprintPlan:
    """Stamp a plan with its verdict's visible state (item 5).

    A fallback/owner-released plan is stamped ``prior close
    unverified`` — in the same family as ``stamp_floor``'s stamps,
    on the plan record itself. A receipt-released plan and a
    first-sprint plan carry no stamp."""
    if verdict.stamp is None:
        if plan.prior_close_unverified or plan.prior_close_stamp:
            return plan.model_copy(
                update={"prior_close_unverified": False, "prior_close_stamp": ""}
            )
        return plan
    return plan.model_copy(
        update={"prior_close_unverified": True, "prior_close_stamp": verdict.stamp}
    )


def planning_context_state(verdict: PlanningVerdict) -> str:
    """The planning-context label for a verdict: the third state
    alongside evidence / no-prior (D-D5)."""
    if verdict.state == "first_sprint":
        return "first sprint: no predecessor"
    if verdict.state == "released":
        return "prior close verified (terminal receipt)"
    return PRIOR_CLOSE_UNVERIFIED


def effective_window(decision: Decision, cadence_hours: int) -> SprintWindow:
    """The sprint's window for planning/close reads: the window
    FROZEN at approval (PR-D) when one exists — a cadence change
    after approval never moves an open sprint's end — else the
    window derived from the given (current) cadence, which is how
    the NEXT plan picks up a new cadence."""
    from minions.sprint_audit.close_pass import frozen_window

    return frozen_window(decision) or sprint_window(decision, cadence_hours)


# ---- carry-over (item 4) --------------------------------------------------------


class CarryOver(BaseModel):
    """A READ-ONLY reference to work that survived a close (D-C2).

    It names the original work; it never adopts it. Nothing here
    mutates the original task/PR/run, and an owner-gated PR is never
    superseded or closed to free a slot — freeing a slot is the
    owner's act."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str = ""
    project: str = ""
    original_decision_id: str
    original_sprint_number: int | None = None
    work_id: str  # the original task id (immutable)
    task_id: str
    title: str = ""
    repo: str = ""
    pr_number: int | None = None
    pr_url: str | None = None
    head_at_close: str = ""
    # owner_gated | blocked | claimed | open
    state: str = "open"
    blocker_reason: str = ""
    claim_holder: str = ""
    # Duplicate-guard identity of the original work (D-C3): the repo
    # issue it traces to and its recorded files/scope, when known.
    issue_number: int | None = None
    files: tuple[str, ...] = ()


def build_carry_overs(
    *,
    decision: Decision,
    tasks: Sequence[Task],
    pr_states: Mapping[int, str] | None = None,
    pr_heads: Mapping[int, str] | None = None,
    repo: str = "",
    owner_gated_prs: Iterable[int] = (),
    claim_holders: Mapping[str, str] | None = None,
) -> list[CarryOver]:
    """Carry-over references for a closing sprint, from its records.

    A task carries over when its PR is still open (per the synced
    ``pr_states``), it is blocked, or it is claimed. Merged/closed
    work does not carry. This only READS the originals."""
    states = pr_states or {}
    heads = pr_heads or {}
    gated = set(owner_gated_prs)
    holders = claim_holders or {}
    out: list[CarryOver] = []
    for t in tasks:
        holder = holders.get(str(t.id), "")
        pr_open = t.pr_number is not None and states.get(t.pr_number) == "open"
        blocked = t.status == "blocked"
        if not (pr_open or blocked or holder):
            continue
        if t.pr_number is not None and t.pr_number in gated:
            state, reason = "owner_gated", "waiting on the owner (merge_pr ask / hold)"
        elif holder:
            state, reason = "claimed", ""
        elif blocked:
            from minions.learning.sprint_close import blocked_reason_code

            state, reason = "blocked", blocked_reason_code(t) or ""
        else:
            state, reason = "open", ""
        out.append(
            CarryOver(
                tenant_id=decision.tenant_id or "",
                project=decision.project,
                original_decision_id=str(decision.id),
                original_sprint_number=decision.sprint_number,
                work_id=str(t.id),
                task_id=str(t.id),
                title=t.title,
                repo=repo,
                pr_number=t.pr_number,
                pr_url=t.pr_url,
                head_at_close=heads.get(t.pr_number, "") if t.pr_number is not None else "",
                state=state,
                blocker_reason=reason,
                claim_holder=holder,
                issue_number=(
                    t.payload.get("issue_number")
                    if isinstance(t.payload.get("issue_number"), int)
                    else None
                ),
                files=tuple(str(f) for f in (t.payload.get("files") or ())),
            )
        )
    return out


def carried_capacity_spent(carry_overs: Sequence[CarryOver]) -> int:
    """Capacity ALREADY SPENT in the new sprint's plan (D-C4): each
    live carry-over occupies one dispatch slot until it merges or
    the owner disposes of it."""
    return len(carry_overs)


def credit_carried_merge(
    *,
    terminal: TerminalStore,
    carry: CarryOver,
    head_at_merge: str,
    merge_sha: str = "",
    merged_at: datetime | None = None,
) -> Fulfillment | None:
    """Credit a carried PR's merge to its ORIGINAL decision (A9 —
    never N-1 arithmetic), exactly once: the fulfillment identity is
    (original decision, PR, head at merge), so a re-observation
    appends nothing. Returns the record, or None when it already
    existed. The current sprint's floor counts 0 from it — the
    credit is a Fulfillment on the original decision, never a floor
    record on the new sprint."""
    if carry.pr_number is None:
        return None
    receipt = terminal.terminal_for(
        tenant_id=carry.tenant_id, project=carry.project, decision_id=carry.original_decision_id
    )
    record = Fulfillment(
        tenant_id=carry.tenant_id,
        project=carry.project,
        decision_id=carry.original_decision_id,
        pr_number=carry.pr_number,
        head_at_merge=head_at_merge,
        merge_sha=merge_sha,
        merged_at=merged_at,
        terminal_receipt_id=receipt.id if receipt is not None else "",
    )
    return terminal.put_fulfillment(record)


# ---- dispatch claims (item 6, as refined by Dot) ---------------------------------


@dataclass(frozen=True)
class WorkIdentity:
    """What a dispatch claims: one work identity per dispatch."""

    tenant_id: str
    project: str
    plan_decision_id: str
    task_id: str
    title: str = ""
    repo: str = ""
    issue_number: int | None = None
    files: tuple[str, ...] = ()

    @property
    def issue_key(self) -> str | None:
        if self.issue_number is None:
            return None
        return f"{self.repo}#{self.issue_number}" if self.repo else f"#{self.issue_number}"

    @property
    def scope_key(self) -> str | None:
        if not self.files:
            return None
        scope = ",".join(sorted(self.files))
        return f"{self.repo}:{scope}" if self.repo else scope

    def duplicate_of(self, other: WorkIdentity) -> str | None:
        """Why ``other`` duplicates this identity, or None: same task
        id, or a new-title duplicate — same repo issue, or same
        recorded files/scope — whatever the title says."""
        if (self.tenant_id, self.project) != (other.tenant_id, other.project):
            return None
        if self.task_id == other.task_id:
            return "same task id"
        if self.issue_key is not None and self.issue_key == other.issue_key:
            return "same issue under a new title"
        if self.scope_key is not None and self.scope_key == other.scope_key:
            return "same scope/files under a new title"
        return None


@dataclass
class DispatchClaim:
    identity: WorkIdentity
    holder: str
    fencing: int
    touched: bool = False
    acquired_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))
    expires_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))


#: Bounded backoff for a held identity (Dot's refinement): 30s,
#: doubling, capped at 15 minutes — a retry is scheduled, never a
#: silent stall and never an unfenced fallback.
BACKOFF_BASE = timedelta(seconds=30)
BACKOFF_CAP = timedelta(minutes=15)
DISPATCH_CLAIM_TTL = timedelta(minutes=30)


def retry_delay(attempt: int) -> timedelta:
    return min(BACKOFF_BASE * (2 ** max(0, attempt)), BACKOFF_CAP)


@dataclass(frozen=True)
class ClaimRefusal:
    """A VISIBLE refusal record for one work identity: it lands on
    the plan/task record; nothing else stalls (narrow degradation)."""

    tenant_id: str
    project: str
    plan_decision_id: str
    task_id: str
    title: str
    reason: str
    attempt: int = 0
    recorded_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))
    retry_at: datetime | None = None

    def as_stamp(self) -> dict[str, Any]:
        return {
            "dispatch_refused_task_id": self.task_id,
            "dispatch_refused_reason": self.reason,
            "dispatch_refused_attempt": self.attempt,
            "dispatch_retry_at": self.retry_at.isoformat() if self.retry_at else None,
        }


class DispatchClaimStore(Protocol):
    def acquire(
        self,
        *,
        identity: WorkIdentity,
        holder: str,
        now: datetime,
        capacity_limit: int | None = None,
        carried_spent: int = 0,
        ttl: timedelta = DISPATCH_CLAIM_TTL,
    ) -> DispatchClaim | None: ...

    def active_identities(
        self, *, tenant_id: str, project: str, plan_decision_id: str
    ) -> list[WorkIdentity]: ...

    def active_claims(
        self, *, tenant_id: str, project: str, plan_decision_id: str
    ) -> list[DispatchClaim]: ...

    def assert_holder(self, claim: DispatchClaim) -> bool: ...

    def mark_touched(self, claim: DispatchClaim) -> bool: ...

    def release(self, claim: DispatchClaim) -> bool: ...


class InMemoryDispatchClaimStore:
    """Transactional claim semantics in-process: one lock; duplicate
    and capacity checks and the claim insert are one atomic step, so
    the final capacity slot cannot be taken twice across DISTINCT
    identities either (A8). TTL frees only untouched claims."""

    def __init__(self) -> None:
        self._claims: list[DispatchClaim] = []
        self._lock = threading.Lock()
        self._fencing = 0

    def _live(self, now: datetime) -> list[DispatchClaim]:
        # An expired UNTOUCHED claim is free; a touched claim's
        # external writes must be reconciled before reacquire.
        return [c for c in self._claims if c.touched or c.expires_at > now]

    def acquire(
        self,
        *,
        identity: WorkIdentity,
        holder: str,
        now: datetime,
        capacity_limit: int | None = None,
        carried_spent: int = 0,
        ttl: timedelta = DISPATCH_CLAIM_TTL,
    ) -> DispatchClaim | None:
        with self._lock:
            live = self._live(now)
            for c in live:
                if c.identity.duplicate_of(identity) is not None:
                    if c.holder == holder and c.identity.task_id == identity.task_id:
                        return c  # same holder re-claiming its own work: idempotent
                    return None
            if capacity_limit is not None:
                distinct = {
                    c.identity.task_id
                    for c in live
                    if (c.identity.tenant_id, c.identity.project, c.identity.plan_decision_id)
                    == (identity.tenant_id, identity.project, identity.plan_decision_id)
                }
                if carried_spent + len(distinct) >= capacity_limit:
                    return None
            self._fencing += 1
            claim = DispatchClaim(
                identity=identity,
                holder=holder,
                fencing=self._fencing,
                acquired_at=now,
                expires_at=now + ttl,
            )
            self._claims = live + [claim]
            return claim

    def active_identities(
        self, *, tenant_id: str, project: str, plan_decision_id: str
    ) -> list[WorkIdentity]:
        return [
            c.identity
            for c in self.active_claims(
                tenant_id=tenant_id, project=project, plan_decision_id=plan_decision_id
            )
        ]

    def active_claims(
        self, *, tenant_id: str, project: str, plan_decision_id: str
    ) -> list[DispatchClaim]:
        with self._lock:
            return [
                c
                for c in self._claims
                if (c.identity.tenant_id, c.identity.project, c.identity.plan_decision_id)
                == (tenant_id, project, plan_decision_id)
            ]

    def _held(self, claim: DispatchClaim) -> bool:
        return any(
            c.identity.task_id == claim.identity.task_id
            and c.holder == claim.holder
            and c.fencing == claim.fencing
            for c in self._claims
        )

    def assert_holder(self, claim: DispatchClaim) -> bool:
        with self._lock:
            return self._held(claim)

    def mark_touched(self, claim: DispatchClaim) -> bool:
        with self._lock:
            for c in self._claims:
                if (
                    c.identity.task_id == claim.identity.task_id
                    and c.holder == claim.holder
                    and c.fencing == claim.fencing
                ):
                    c.touched = True
                    return True
            return False

    def release(self, claim: DispatchClaim) -> bool:
        with self._lock:
            before = len(self._claims)
            self._claims = [
                c
                for c in self._claims
                if not (
                    c.identity.task_id == claim.identity.task_id
                    and c.holder == claim.holder
                    and c.fencing == claim.fencing
                )
            ]
            return len(self._claims) != before


class PostgresDispatchClaimStore:
    """The dispatch claim against a real DB (migration 0060).

    Acquire runs in ONE transaction under a per-(tenant, project,
    plan) advisory lock: duplicate + capacity checks and the insert
    are atomic across distinct identities too. Holder + fencing are
    checked at side effects and at commit. Unreadable ⇒ acquire
    raises (never "empty"), the opposite of ``MergeSlotStore``."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self) -> Any:
        import psycopg

        return psycopg.connect(self._dsn)

    def acquire(
        self,
        *,
        identity: WorkIdentity,
        holder: str,
        now: datetime,
        capacity_limit: int | None = None,
        carried_spent: int = 0,
        ttl: timedelta = DISPATCH_CLAIM_TTL,
    ) -> DispatchClaim | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{identity.tenant_id}:{identity.project}:{identity.plan_decision_id}",),
            )
            cur.execute(
                "DELETE FROM dispatch_claims WHERE tenant_id=%s AND project=%s "
                "AND touched = FALSE AND expires_at <= %s",
                (identity.tenant_id, identity.project, now),
            )
            cur.execute(
                "SELECT task_id, issue_key, scope_key, holder, fencing, touched, "
                "acquired_at, expires_at FROM dispatch_claims "
                "WHERE tenant_id=%s AND project=%s",
                (identity.tenant_id, identity.project),
            )
            rows = cur.fetchall()
            for task_id, issue_key, scope_key, held_by, fencing, *_rest in rows:
                dup = (
                    task_id == identity.task_id
                    or (issue_key is not None and issue_key == identity.issue_key)
                    or (scope_key is not None and scope_key == identity.scope_key)
                )
                if dup:
                    if held_by == holder and task_id == identity.task_id:
                        return DispatchClaim(identity=identity, holder=holder, fencing=int(fencing))
                    return None
            if capacity_limit is not None:
                cur.execute(
                    "SELECT COUNT(DISTINCT task_id) FROM dispatch_claims "
                    "WHERE tenant_id=%s AND project=%s AND plan_decision_id=%s",
                    (identity.tenant_id, identity.project, identity.plan_decision_id),
                )
                count = int(cur.fetchone()[0])
                if carried_spent + count >= capacity_limit:
                    return None
            cur.execute(
                "SELECT COALESCE(MAX(fencing), 0) + 1 FROM dispatch_claims "
                "WHERE tenant_id=%s AND project=%s AND task_id=%s",
                (identity.tenant_id, identity.project, identity.task_id),
            )
            fencing = int(cur.fetchone()[0])
            expires = now + ttl
            cur.execute(
                "INSERT INTO dispatch_claims (tenant_id, project, plan_decision_id, "
                "task_id, issue_key, scope_key, holder, fencing, touched, "
                "acquired_at, expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,FALSE,%s,%s)",
                (
                    identity.tenant_id,
                    identity.project,
                    identity.plan_decision_id,
                    identity.task_id,
                    identity.issue_key,
                    identity.scope_key,
                    holder,
                    fencing,
                    now,
                    expires,
                ),
            )
        return DispatchClaim(
            identity=identity, holder=holder, fencing=fencing, acquired_at=now, expires_at=expires
        )

    def active_claims(
        self, *, tenant_id: str, project: str, plan_decision_id: str
    ) -> list[DispatchClaim]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT task_id, holder, fencing FROM dispatch_claims "
                "WHERE tenant_id=%s AND project=%s AND plan_decision_id=%s",
                (tenant_id, project, plan_decision_id),
            )
            rows = cur.fetchall()
        identities = {
            i.task_id: i
            for i in self.active_identities(
                tenant_id=tenant_id, project=project, plan_decision_id=plan_decision_id
            )
        }
        return [
            DispatchClaim(identity=identities[task_id], holder=holder, fencing=int(fencing))
            for task_id, holder, fencing in rows
            if task_id in identities
        ]

    def active_identities(
        self, *, tenant_id: str, project: str, plan_decision_id: str
    ) -> list[WorkIdentity]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT task_id, issue_key, scope_key FROM dispatch_claims "
                "WHERE tenant_id=%s AND project=%s AND plan_decision_id=%s",
                (tenant_id, project, plan_decision_id),
            )
            rows = cur.fetchall()
        out: list[WorkIdentity] = []
        for task_id, issue_key, scope_key in rows:
            issue = None
            if issue_key and "#" in issue_key:
                try:
                    issue = int(issue_key.rsplit("#", 1)[1])
                except ValueError:
                    issue = None
            files: tuple[str, ...] = ()
            if scope_key:
                body = scope_key.split(":", 1)[1] if ":" in scope_key else scope_key
                files = tuple(body.split(",")) if body else ()
            out.append(
                WorkIdentity(
                    tenant_id=tenant_id,
                    project=project,
                    plan_decision_id=plan_decision_id,
                    task_id=task_id,
                    issue_number=issue,
                    files=files,
                )
            )
        return out

    def assert_holder(self, claim: DispatchClaim) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM dispatch_claims WHERE tenant_id=%s AND project=%s "
                "AND task_id=%s AND holder=%s AND fencing=%s",
                (
                    claim.identity.tenant_id,
                    claim.identity.project,
                    claim.identity.task_id,
                    claim.holder,
                    claim.fencing,
                ),
            )
            return cur.fetchone() is not None

    def mark_touched(self, claim: DispatchClaim) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE dispatch_claims SET touched = TRUE WHERE tenant_id=%s "
                "AND project=%s AND task_id=%s AND holder=%s AND fencing=%s",
                (
                    claim.identity.tenant_id,
                    claim.identity.project,
                    claim.identity.task_id,
                    claim.holder,
                    claim.fencing,
                ),
            )
            return cur.rowcount == 1

    def release(self, claim: DispatchClaim) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM dispatch_claims WHERE tenant_id=%s AND project=%s "
                "AND task_id=%s AND holder=%s AND fencing=%s",
                (
                    claim.identity.tenant_id,
                    claim.identity.project,
                    claim.identity.task_id,
                    claim.holder,
                    claim.fencing,
                ),
            )
            return cur.rowcount == 1


# ---- the shared dispatch predicate + attempt (item 6) ----------------------------


@dataclass(frozen=True)
class DispatchVerdict:
    allowed: bool
    reasons: tuple[str, ...] = ()


def may_dispatch(
    *,
    identity: WorkIdentity,
    plan_approved: bool,
    capacity_limit: int | None,
    carried_spent: int,
    active: Sequence[WorkIdentity],
    carried: Sequence[CarryOver] = (),
) -> DispatchVerdict:
    """THE shared dispatch predicate (scheduler + worker call this
    same function): the plan's OWN approval, capacity with carried
    work counted spent, and no duplicate of claimed/carried work."""
    reasons: list[str] = []
    if not plan_approved:
        reasons.append("the new plan is not approved")
    for other in active:
        dup = identity.duplicate_of(other)
        if dup is not None:
            reasons.append(f"duplicate of claimed work ({dup})")
    for c in carried:
        probe = WorkIdentity(
            tenant_id=identity.tenant_id,
            project=identity.project,
            plan_decision_id=identity.plan_decision_id,
            task_id=c.task_id,
            repo=c.repo,
            issue_number=c.issue_number,
            files=c.files,
        )
        dup = identity.duplicate_of(probe)
        if dup is not None:
            reasons.append(f"duplicate of carried work ({dup})")
    if capacity_limit is not None:
        distinct = {i.task_id for i in active}
        if identity.task_id not in distinct and carried_spent + len(distinct) >= capacity_limit:
            reasons.append("no dispatch capacity (carried work counts as spent)")
    return DispatchVerdict(allowed=not reasons, reasons=tuple(dict.fromkeys(reasons)))


@dataclass
class DispatchOutcome:
    allowed: bool
    claim: DispatchClaim | None = None
    refusal: ClaimRefusal | None = None
    verdict: DispatchVerdict | None = None
    effect_result: Any = None


def _refusal(
    identity: WorkIdentity, reason: str, now: datetime, attempt: int, *, retry: bool
) -> ClaimRefusal:
    return ClaimRefusal(
        tenant_id=identity.tenant_id,
        project=identity.project,
        plan_decision_id=identity.plan_decision_id,
        task_id=identity.task_id,
        title=identity.title,
        reason=reason,
        attempt=attempt,
        recorded_at=now,
        retry_at=now + retry_delay(attempt) if retry else None,
    )


def attempt_dispatch(
    *,
    store: DispatchClaimStore,
    identity: WorkIdentity,
    holder: str,
    now: datetime,
    plan_approved: bool,
    capacity_limit: int | None = None,
    carried: Sequence[CarryOver] = (),
    attempt: int = 0,
    effect: Callable[[DispatchClaim], Any] | None = None,
) -> DispatchOutcome:
    """One dispatch attempt under the shared predicate + the claim.

    NO UNFENCED FALLBACK (Dot's refinement): if the claim cannot be
    established — store down, claim lost, capacity raced — this
    identity does NOT dispatch, by any path. The refusal is recorded
    visibly with a bounded-backoff ``retry_at``; unrelated identities
    and projects are untouched. The external ``effect`` runs only
    after the claim is held AND re-checked (fencing at side effects);
    the caller re-checks at commit via ``store.assert_holder``."""
    carried_spent = carried_capacity_spent(carried)
    try:
        claims = store.active_claims(
            tenant_id=identity.tenant_id,
            project=identity.project,
            plan_decision_id=identity.plan_decision_id,
        )
        # A restarted worker re-claiming its OWN task is the same
        # dispatch, not a duplicate: exempt exactly that pair from
        # the predicate's duplicate check (the store's acquire is
        # likewise idempotent for it).
        active = [
            c.identity
            for c in claims
            if not (c.holder == holder and c.identity.task_id == identity.task_id)
        ]
    except Exception as exc:  # noqa: BLE001 - claim authority unknown: hold THIS identity only
        return DispatchOutcome(
            allowed=False,
            refusal=_refusal(
                identity,
                f"claim store unavailable: {type(exc).__name__}: {exc}",
                now,
                attempt,
                retry=True,
            ),
        )
    verdict = may_dispatch(
        identity=identity,
        plan_approved=plan_approved,
        capacity_limit=capacity_limit,
        carried_spent=carried_spent,
        active=active,
        carried=carried,
    )
    if not verdict.allowed:
        # Approval/duplicate/capacity refusals are decisions, not
        # claim failures: recorded visibly, no backoff retry stamp.
        return DispatchOutcome(
            allowed=False,
            verdict=verdict,
            refusal=_refusal(identity, "; ".join(verdict.reasons), now, attempt, retry=False),
        )
    try:
        claim = store.acquire(
            identity=identity,
            holder=holder,
            now=now,
            capacity_limit=capacity_limit,
            carried_spent=carried_spent,
        )
    except Exception as exc:  # noqa: BLE001 - ditto: hold this identity, retry with backoff
        return DispatchOutcome(
            allowed=False,
            verdict=verdict,
            refusal=_refusal(
                identity,
                f"claim could not be established: {type(exc).__name__}: {exc}",
                now,
                attempt,
                retry=True,
            ),
        )
    if claim is None:
        return DispatchOutcome(
            allowed=False,
            verdict=verdict,
            refusal=_refusal(
                identity,
                "claim lost (duplicate or final capacity slot taken)",
                now,
                attempt,
                retry=True,
            ),
        )
    if effect is not None:
        # Fencing check at the side effect itself (A8).
        if not store.assert_holder(claim):
            return DispatchOutcome(
                allowed=False,
                verdict=verdict,
                refusal=_refusal(
                    identity, "claim fencing lost before side effect", now, attempt, retry=True
                ),
            )
        store.mark_touched(claim)
        result = effect(claim)
        return DispatchOutcome(allowed=True, claim=claim, verdict=verdict, effect_result=result)
    return DispatchOutcome(allowed=True, claim=claim, verdict=verdict)


__all__ = [
    "BACKOFF_CAP",
    "PRIOR_CLOSE_UNVERIFIED",
    "CarryOver",
    "ClaimRefusal",
    "DispatchClaim",
    "DispatchClaimStore",
    "DispatchOutcome",
    "DispatchVerdict",
    "InMemoryDispatchClaimStore",
    "PlanningFacts",
    "PlanningVerdict",
    "PostgresDispatchClaimStore",
    "WorkIdentity",
    "attempt_dispatch",
    "build_carry_overs",
    "carried_capacity_spent",
    "credit_carried_merge",
    "effective_window",
    "is_verified_release",
    "may_dispatch",
    "may_plan_next",
    "owner_answer_releases",
    "owner_release_answer_status",
    "planning_context_state",
    "planning_facts",
    "predecessor_of",
    "retry_delay",
    "stamp_prior_close",
]
