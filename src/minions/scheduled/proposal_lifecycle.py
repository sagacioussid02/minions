"""Pending sprint proposals have a lifecycle (#389).

A pending proposal parks planning for its project. Left alone it never dies,
and nobody is told it is parked. This re-checks each one against the repo
with the same deterministic grounding checks planning uses (no model call):

* one that no longer holds is withdrawn by the system, with the reason on its
  record, and the owner is told once, which unblocks planning;
* one that holds is left byte-identical;
* one that has waited past ``NUDGE_AFTER`` gets exactly one nudge to the owner.

The crew never approves or rejects its own proposals; withdrawing is closing a
proposal the repo contradicts, recorded as an expiry whose reason starts with
``WITHDRAWN_PREFIX``. Anything it cannot read is unknown, and unknown is never a
reason to withdraw.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from minions.crews.already_on_main import (
    DUPLICATE_MARKER,
    PinnedEvidence,
    PinnedTree,
    Proof,
    order_count,
    proven_duplicates,
)
from minions.crews.plan_grounding import (
    PLANNER_VERSION,
    PlanFacts,
    RefLookup,
    grounding_violations,
    premise_violations,
)
from minions.models.decision import Decision, DecisionStatus
from minions.onboarding.profile import ProjectProfile

NUDGE_AFTER = timedelta(hours=48)
NUDGE_REPEAT = timedelta(hours=72)
WITHDRAWN_PREFIX = "withdrawn by the system"


@dataclass
class ProposalContext:
    """What a proposal is re-checked against. ``profile`` None = unreadable."""

    profile: ProjectProfile | None
    ref_lookup: RefLookup | None = None
    facts: PlanFacts | None = None
    # #808: company knowledge is on for this project right now (cohort and
    # switch, read for this sweep). False when off or unknown.
    knowledge_on: bool = False
    # #807 strict: the repo read at one pinned commit, and test receipts
    # bound to it. None (the default, and production until an evidence
    # source is wired) means no proof, so nothing is withdrawn as a duplicate.
    pinned: PinnedTree | None = None
    evidence: PinnedEvidence | None = None


# #808: the reason a pre-knowledge proposal is superseded. A pending proposal
# parks planning, and only a fresh plan pins the knowledge baseline, so one
# minted before knowledge was on would park the project forever.
# The versioned mark a superseded proposal carries (record and activity), so
# a later reader can tell this supersession from any other withdrawal.
SUPERSEDED_MARKER = "pre-knowledge/k3-v1"

PRE_KNOWLEDGE = (
    "it was planned before company knowledge was on for this project, so it "
    "carries no knowledge baseline; a fresh plan pins one and can cite its facts"
)


@dataclass
class LifecycleResult:
    checked: int = 0
    withdrawn: list[Decision] = field(default_factory=list)
    nudged: list[Decision] = field(default_factory=list)
    # Delivered, but the proposal was resolved before the stamp was written.
    stale_nudges: list[Decision] = field(default_factory=list)
    # A proposal the owner resolved during the re-check: left as they set it.
    skipped: list[Decision] = field(default_factory=list)

    def line(self) -> str:
        return f"checked {self.checked}, withdrew {len(self.withdrawn)}, nudged {len(self.nudged)}"


def revalidation_reasons(
    d: Decision, ctx: ProposalContext, proofs: list[Proof] | None = None
) -> list[str]:
    """Why the proposal no longer holds, [] when it does or cannot be checked.
    ``proofs`` are this decision's ``duplicate_proofs``, computed once."""
    plan = d.structured_plan
    if plan is None:
        return []
    # #808: superseded, whatever the repo says. Every plan minted since K-3
    # carries a knowledge stamp (even {"enabled": false}), so this fires at
    # most once per pre-knowledge proposal and never on its re-mint.
    reasons = [PRE_KNOWLEDGE] if ctx.knowledge_on and not plan.knowledge else []
    # #807 strict: a proof rests on its own pinned read, not on the profile.
    proven = [p.reason() for p in (duplicate_proofs(d, ctx) if proofs is None else proofs)]
    if ctx.profile is None:
        return reasons + proven
    reasons.extend(
        f'"{v.title}": {v.reason}'
        for v in grounding_violations(plan, ctx.profile, ctx.ref_lookup, ctx.facts)
        if not v.advisory  # #807 r2: advice never withdraws a proposal
    )
    reasons.extend(premise_violations(plan, ctx.facts))
    reasons.extend(proven)
    return reasons


def duplicate_proofs(d: Decision, ctx: ProposalContext) -> list[Proof]:
    """#807 strict: the orders proven to be on main, only when EVERY order of
    the proposal is proven (valid work is never closed with a duplicate) and
    knowledge is on for this decision's own tenant. [] when unknown."""
    plan = d.structured_plan
    if plan is None or not ctx.knowledge_on or ctx.pinned is None:
        return []
    if d.tenant_id != ctx.pinned.tenant_id or d.project != ctx.pinned.project:
        return []  # the pinned read was selected for another decision scope
    proofs = proven_duplicates(plan, ctx.pinned, ctx.evidence)
    return proofs if proofs and len(proofs) == order_count(plan) else []


def is_sprint_proposal(d: Decision) -> bool:
    return (
        d.status is DecisionStatus.PENDING
        and d.structured_plan is not None
        and "[DRY RUN]" not in d.summary
    )


def stamp_of(d: Decision) -> str | None:
    value = (d.__pydantic_extra__ or {}).get("planner_version")
    return str(value) if value else None


def withdraw_reason(d: Decision, reasons: list[str]) -> str:
    stamp = stamp_of(d)
    built = (
        f" It was minted by planner build {stamp or 'unstamped'} (current: {PLANNER_VERSION})."
        if stamp != PLANNER_VERSION
        else ""
    )
    if reasons and reasons[0] == PRE_KNOWLEDGE:
        rest = reasons[1:]
        also = ""
        if rest:
            shown = "; ".join(rest[:3]) + (f" (+{len(rest) - 3} more)" if len(rest) > 3 else "")
            also = f" It also no longer holds against the repo: {shown}."
        return f"{WITHDRAWN_PREFIX}: superseded: {PRE_KNOWLEDGE}.{also}{built}"
    shown = "; ".join(reasons[:3]) + (f" (+{len(reasons) - 3} more)" if len(reasons) > 3 else "")
    return f"{WITHDRAWN_PREFIX}: it no longer holds against the repo: {shown}.{built}"


def run_proposal_lifecycle(
    proposals: list[Decision],
    *,
    context_for: Callable[[Decision], ProposalContext | None],
    store: object,
    notify: Callable[[str, str], None],
    record: Callable[[str, Decision, dict[str, object]], None],
    now: datetime | None = None,
) -> LifecycleResult:
    """Re-check each pending proposal. ``store`` is a DecisionStore (get,
    expire_pending, mark_pending); it never saves a whole decision."""
    now = now or datetime.now(tz=UTC)
    result = LifecycleResult()
    claimed: set[str] = set()  # #807: duplicate keys closed in this sweep
    for d in proposals:
        if not is_sprint_proposal(d):
            continue
        result.checked += 1
        ctx = context_for(d)
        proofs = duplicate_proofs(d, ctx) if ctx is not None else []
        key = ctx.pinned.key() if proofs and ctx is not None and ctx.pinned else ""
        if key and key in claimed:
            proofs, key = [], ""  # once per project and commit, this sweep too
        reasons = revalidation_reasons(d, ctx, proofs) if ctx is not None else []
        sprint = f"Sprint {d.sprint_number}" if d.sprint_number is not None else "A proposal"
        if reasons:
            reason = withdraw_reason(d, reasons)
            superseded = reasons[0] == PRE_KNOWLEDGE
            marks: dict[str, object] = (
                {"superseded_marker": SUPERSEDED_MARKER} if superseded else {}
            )
            if proofs:
                marks.update(_duplicate_marks(d, proofs, key))
            # Pending-only (#808, Dot r1): if the owner approved or rejected
            # it while this sweep read the repo, their decision stands and
            # nothing is recorded or sent. #807 strict: a proof holds only
            # for the plan it was made on, and closes at most one proposal
            # per project and commit, so the write also requires the stored
            # plan to be the one checked and claims the key atomically.
            closed = (
                store.expire_pending(  # type: ignore[attr-defined]
                    d.id,
                    reason,
                    marks,
                    expect_plan=_plan_revision(d),
                    expect_scope=(d.tenant_id, d.project),
                    claim=key,
                )
                if proofs
                else store.expire_pending(d.id, reason, marks)  # type: ignore[attr-defined]
            )
            if key:
                claimed.add(key)
            if closed is None:
                result.skipped.append(d)
                continue
            result.withdrawn.append(d)
            record(
                "proposal_withdrawn",
                d,
                {
                    "reasons": reasons[:5],
                    "planner_version": stamp_of(d),
                    **({"superseded_marker": SUPERSEDED_MARKER} if superseded else {}),
                    **(_duplicate_marks(d, proofs, key) if proofs else {}),
                },
            )
            _tell(
                notify,
                f"[minions] {sprint} proposal for {d.project} was withdrawn",
                f"{sprint} for {d.project} "
                + (
                    "was planned before company knowledge was on for it"
                    if superseded
                    else "proposes only work that is already on the default branch"
                    if proofs and len(proofs) == len(reasons)
                    else "no longer held against the repo"
                )
                + ", so the crew "
                f"withdrew it. Nothing was approved or rejected for you.\n\n{reason}\n\n"
                "It no longer holds planning for this project, so the next planning run "
                "can propose a new sprint.",
            )
            continue
        extra = d.__pydantic_extra__ or {}
        if _nudge_due(d.created_at, extra.get("age_nudged_at"), now):
            # #808 r2 (Dot): read it again just before the reminder, and skip
            # one that was withdrawn, approved or rejected meanwhile.
            current = store.get(d.id)  # type: ignore[attr-defined]
            if current is None or current.status is not DecisionStatus.PENDING:
                result.skipped.append(d)
                continue
            hours = int((now - d.created_at).total_seconds() // 3600)
            delivered = _tell(
                notify,
                f"[minions] {sprint} for {d.project} has waited {hours}h for you",
                f"{sprint} for {d.project} is still waiting on your decision after {hours} hours. "
                "While it waits, the crew plans nothing new for this project. "
                "Approve it or reject it in HQ (Decisions).",
            )
            if not delivered:
                record("proposal_aged", d, {"age_hours": hours, "delivered": False})
                continue
            # Beta design rule 4: a reminder counts once it reached the
            # owner, and it repeats while the proposal waits. One nudge at
            # 48h, then silence, left ideate waiting since Dec 20.
            # The stamp is a metadata-only write, made only while the
            # proposal is still pending, never a save of the copy read
            # earlier: that resurrected a withdrawn proposal and undid an
            # owner's approval.
            cur_extra = current.__pydantic_extra__ or {}
            stamped = store.mark_pending(  # type: ignore[attr-defined]
                d.id,
                {
                    "age_nudged_at": now.isoformat(),
                    "age_nudges_sent": int(cur_extra.get("age_nudges_sent") or 0) + 1,
                },
            )
            record(
                "proposal_aged",
                d,
                {"age_hours": hours, "delivered": True, "stale": stamped is None},
            )
            if stamped is None:
                result.stale_nudges.append(d)
            else:
                result.nudged.append(d)
    return result


def _plan_revision(d: Decision) -> dict[str, object]:
    assert d.structured_plan is not None
    return d.structured_plan.model_dump(mode="json")


def _duplicate_marks(d: Decision, proofs: list[Proof], key: str) -> dict[str, object]:
    k = d.structured_plan.knowledge if d.structured_plan is not None else {}
    return {
        "duplicate_marker": DUPLICATE_MARKER,
        "duplicate_key": key,
        "already_on_main": {
            "sha": proofs[0].sha,
            "project_id": k.get("project_id"),
            "orders": [p.title for p in proofs[:10]],
            "baseline_id": k.get("baseline_id"),
            "generation": k.get("generation"),
        },
    }


def _nudge_due(created_at: datetime, last_nudged: object, now: datetime) -> bool:
    """First reminder at ``NUDGE_AFTER``, then every ``NUDGE_REPEAT``."""
    if now - created_at < NUDGE_AFTER:
        return False
    if not last_nudged:
        return True
    try:
        last = datetime.fromisoformat(str(last_nudged))
    except ValueError:
        return True
    return now - last >= NUDGE_REPEAT


def _tell(notify: Callable[[str, str], None], subject: str, body: str) -> bool:
    """True when the message went out. A failure never stops the sweep."""
    try:
        notify(subject, body)
    except Exception:  # noqa: BLE001 - the state change stands; the owner sees it in HQ
        return False
    return True


def new_run_id(project: str) -> str:
    return f"proposal-lifecycle-{project}-{uuid.uuid4().hex}"
