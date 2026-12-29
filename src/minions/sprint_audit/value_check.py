"""The value check: the next plan must consume the floor result.

Crew-lead-loop task 2, design D2 (+ the Phase A half of D16). The
floor change shipped three consumption instances (the audit rule, the
feedback rule, the KPI rule); what none of them consumed was the
**floor result itself** — the prior sprint's own delivery verdict.
This module is that instance, shaped exactly like the feedback rule
(``questions/feedback.py``): a planning-context block, a violation
function feeding planning's one corrective retry, and a stamp
function that states the failure visibly on the plan after the retry
instead of dropping it.

**Close evidence, from records only.** A :class:`CloseEvidence` is
assembled from records, never recomputed: the floor verdict and
counts from the prior sprint's ``sprint_floor`` record, the KPI
deltas from the close report (carried on the lead record, whose
``kpi_deltas`` the close sweep copied from the audit), the
``sprint_review`` state, and the lead record's close assessment
(``sprint_lead``). :func:`latest_close_evidence` picks the prior
sprint — the project's highest-numbered approved/executed sprint
below the one being planned that carries a floor record — and reads
its latest floor and lead records. Only a **terminal** floor receipt
counts as evidence: the immediate prior sprint must have a floor
record with ``extra["closed"] is True``. An in-window snapshot
(``closed`` false) is provisional — it is never evidence, and it does
not let the check fall back to an older sprint's receipt either; a
prior sprint with no terminal receipt makes the check inert.

**The rule.** A prior sprint that closed ``below_floor`` (and was
not waived — a ``waived`` verdict IS the owner's answer) must be
answered in the new plan: by an order declaring ``addresses_floor``
naming the prior sprint, or by an explicit PO response in the plan's
``floor_response``. Unanswered → one violation → planning's
corrective retry → still unanswered, the plan is stamped
(:data:`UNANSWERED_STAMP` in ``floor_unaddressed``), never dropped.
A ``met`` verdict, a waived verdict, and a first sprint (no prior
record) are all inert.

**D16, Phase A half only.** A ``floor_response`` is an
acknowledgement, not remediation: it counts as green **once**. When
the prior sprint's own plan was itself a response-only answer to a
below-floor close before it (``prior_response_only`` on the
evidence), a new plan that again answers with a response and no
order is a **second consecutive response-only** answer: it is a
violation for the retry (add a real order), and if the retry stays
response-only the plan is stamped ``floor_response_only`` — visibly,
on the plan. Phase A builds NO mandate routing: nothing here sends
such a plan to the owner or blocks auto-approval (that is Phase B
task 23, and no mandate exists yet).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from minions.activity import ActivityEntry
from minions.models.decision import Decision, DecisionStatus
from minions.models.question import QuestionRecord
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.sprint_audit.floor import FloorResult
from minions.sprint_audit.lead import floor_result_from_entry, sprint_review_state

logger = logging.getLogger(__name__)

# The stamp the owner reads on a plan that never answered the prior
# below-floor close (design D2's wording).
UNANSWERED_STAMP = "Prior sprint closed below floor; this plan does not address it"

_LIVE = (DecisionStatus.APPROVED, DecisionStatus.EXECUTED)


@dataclass(frozen=True)
class CloseEvidence:
    """The prior sprint's close evidence, read from its records."""

    sprint_number: int | None
    decision_id: str | None
    floor: FloorResult | None
    kpi_deltas: tuple[dict[str, Any], ...] = ()
    sprint_review: str | None = None
    close_assessment: str | None = None
    # True when the prior sprint's own plan answered ITS below-floor
    # predecessor with a floor_response and no addresses_floor order —
    # i.e. the response-counts-as-green token (D16) is already spent.
    prior_response_only: bool = False
    # The terminal close receipt's id this evidence binds to (D-C1 /
    # D-D4): floor and lead evidence must name the SAME receipt id; a
    # lead record linked to a different revision is not evidence.
    terminal_receipt_id: str | None = None
    # The lead snapshot activity id (run id) this evidence's lead
    # record actually is (PR-D3 (a)): the planning-release readers
    # require this matched lead snapshot id, not a callback success.
    lead_snapshot_id: str | None = None
    # PRs credited to THIS sprint by late-merge fulfillments (PR-D3
    # (b)): merges that landed after the terminal close, appended as
    # fulfillment records on the original decision. PR-D3b (iii):
    # these are the SHA-verified ones only, and they are recorded as
    # delivered late (see below) — the at-close floor counts and the
    # terminal receipt do NOT include them.
    fulfilled_prs: tuple[int, ...] = ()
    # PR-D3b (iii): the same late merges as their own evidence field —
    # delivered, but LATE. The sprint's floor verdict and counts are
    # the at-close ones; a late merge never flips below_floor to met.
    delivered_late: tuple[int, ...] = ()

    @property
    def verdict(self) -> str | None:
        return self.floor.verdict if self.floor is not None else None

    @property
    def needs_answer(self) -> bool:
        """Only an unwaived below-floor close obliges the next plan."""
        return self.floor is not None and self.floor.verdict == "below_floor"


# ---- reading a plan ------------------------------------------------------------


def _walk(items: Iterable[PlanItem]) -> Iterable[PlanItem]:
    for item in items:
        yield item
        yield from _walk(item.subtasks)


def _all_items(plan: StructuredSprintPlan) -> Iterable[PlanItem]:
    for section in (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs):
        yield from _walk(section)


def _names_prior(value: str, evidence: CloseEvidence) -> bool:
    """Whether an ``addresses_floor`` value names the prior sprint.

    A bare declaration (``"prior"``) or a label naming the sprint
    number counts; a value naming a DIFFERENT sprint number does not
    answer this prior result."""
    s = value.strip().lower()
    if not s:
        return False
    if evidence.sprint_number is None:
        return True
    if s == "prior":
        return True
    digits = "".join(ch for ch in s if ch.isdigit())
    if digits:
        return int(digits) == evidence.sprint_number
    return True


def floor_order_items(plan: StructuredSprintPlan, evidence: CloseEvidence | None) -> list[PlanItem]:
    """The plan's orders (subtasks included) that address the prior
    sprint's floor result."""
    if evidence is None:
        return []
    return [
        item
        for item in _all_items(plan)
        if item.addresses_floor and _names_prior(item.addresses_floor, evidence)
    ]


def has_floor_order(plan: StructuredSprintPlan, evidence: CloseEvidence | None) -> bool:
    return bool(floor_order_items(plan, evidence))


def has_floor_response(plan: StructuredSprintPlan) -> bool:
    return bool(plan.floor_response.strip())


def is_response_only(plan: StructuredSprintPlan, evidence: CloseEvidence | None) -> bool:
    """The plan answers with a PO response and no addressing order."""
    return has_floor_response(plan) and not has_floor_order(plan, evidence)


def plan_answers_floor(plan: StructuredSprintPlan, evidence: CloseEvidence | None) -> bool:
    """Whether the plan answers the prior below-floor close at all
    (order or response — the D16 once-only question is separate)."""
    return has_floor_order(plan, evidence) or has_floor_response(plan)


# ---- the rule: violations + stamp (the feedback-rule shape) ---------------------


def _which(evidence: CloseEvidence) -> str:
    return (
        f"sprint {evidence.sprint_number}"
        if evidence.sprint_number is not None
        else "the prior sprint"
    )


def _shortfall(evidence: CloseEvidence) -> str:
    floor = evidence.floor
    assert floor is not None
    unit = "merged" if floor.basis == "merged" else "crew-ready"
    return (
        f"{floor.basis_count} {unit} of a target of {floor.target} "
        f"({floor.crew_ready} ready, {floor.merged} merged, "
        f"{floor.waiting_on_owner} waiting on the owner)"
    )


def floor_violations(plan: StructuredSprintPlan, evidence: CloseEvidence | None) -> list[str]:
    """The value-check violations for a plan, feedback-rule shaped.

    Inert (``[]``) when there is no prior sprint, the prior verdict
    was ``met`` or ``waived``, or the plan answers with an order.
    A first response-only answer also passes (green once, D16); a
    second consecutive one is a violation."""
    if evidence is None or not evidence.needs_answer:
        return []
    if has_floor_order(plan, evidence):
        return []
    if has_floor_response(plan):
        if evidence.prior_response_only:
            return [
                f"prior sprint closed below floor ({_shortfall(evidence)}) and this "
                'plan answers with a "floor_response" only — but a response '
                "already counted as green once (the prior sprint's plan was "
                "also response-only, design D16): add an order with "
                f'"addresses_floor": "{evidence.sprint_number}" that does the '
                "remediation work."
            ]
        return []
    return [
        f"prior sprint closed below floor ({_shortfall(evidence)}) and this plan "
        "does not answer it: add an order with "
        f'"addresses_floor": "{evidence.sprint_number}" that addresses the '
        'shortfall, or answer it in "floor_response" with why no order is '
        "being raised."
    ]


def stamp_floor(plan: StructuredSprintPlan, evidence: CloseEvidence | None) -> StructuredSprintPlan:
    """Stamp the value check's outcome onto the plan, visibly.

    The ``stamp_feedback`` pattern: after the corrective retry, a
    still-unanswered below-floor prior is stated on the plan itself
    (:data:`UNANSWERED_STAMP`), never silently dropped; a second
    consecutive response-only answer is stamped ``floor_response_only``.
    The stamp also records how the plan answered (``floor_answer``:
    ``"order"`` / ``"response"`` / ``"unanswered"``) — a first
    response-only answer records ``"response"`` with no stamp, which
    is the record the NEXT sprint's evidence reads to spend the
    once-only token. Inert cases return the plan unchanged."""
    if evidence is None or not evidence.needs_answer:
        return plan
    if has_floor_order(plan, evidence):
        return plan.model_copy(
            update={"floor_answer": "order", "floor_unaddressed": [], "floor_response_only": False}
        )
    if has_floor_response(plan):
        return plan.model_copy(
            update={
                "floor_answer": "response",
                "floor_unaddressed": [],
                "floor_response_only": evidence.prior_response_only,
            }
        )
    return plan.model_copy(
        update={
            "floor_answer": "unanswered",
            "floor_unaddressed": [UNANSWERED_STAMP],
            "floor_response_only": False,
        }
    )


# ---- the planning-context block ---------------------------------------------------


def _fmt_value(value: Any) -> str:
    if value is None:
        return "unmeasured"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def close_evidence_block(evidence: CloseEvidence | None) -> str:
    """The planning-context close-evidence section; empty when there
    is no prior sprint with a floor record."""
    if evidence is None or evidence.floor is None:
        return ""
    floor = evidence.floor
    lines = [
        f"Close evidence for {_which(evidence)} (from its records — the "
        "sprint_floor record, the close report and the lead record):",
        f"- Floor verdict: {floor.verdict} — {_shortfall(evidence)} (basis: {floor.basis}).",
    ]
    if floor.verdict == "waived" and floor.waiver_reason:
        lines.append(f"- Waived by the owner: {floor.waiver_reason}")
    if evidence.kpi_deltas:
        bits = "; ".join(
            f"{d.get('kpi')}: {_fmt_value(d.get('start'))} -> {_fmt_value(d.get('latest'))}"
            for d in evidence.kpi_deltas
        )
        lines.append(f"- KPI deltas from the close report: {bits}.")
    else:
        lines.append("- KPI deltas from the close report: none recorded.")
    lines.append(
        "- Sprint review: "
        + (evidence.sprint_review if evidence.sprint_review else "no sprint_review ask on record")
        + "."
    )
    if evidence.fulfilled_prs:
        lines.append(
            "- Late merges credited to this sprint by fulfillment: "
            + ", ".join(f"PR #{n}" for n in evidence.fulfilled_prs)
            + " (merged after the terminal close; recorded as delivered late "
            "on this sprint, not the next — the at-close verdict stands)."
        )
    if evidence.close_assessment:
        lines.append(f"- Lead close assessment: {evidence.close_assessment}")
    if evidence.needs_answer:
        lines.append(
            "This plan MUST answer that below-floor close: add an order with "
            f'"addresses_floor": "{evidence.sprint_number}" that addresses the '
            'shortfall, or answer it in the plan\'s top-level "floor_response" '
            "(one line on why no order is being raised). A plan answering "
            "neither is in violation and will be stamped as not addressing it."
        )
        if evidence.prior_response_only:
            lines.append(
                "Note: the prior sprint's plan already answered its own "
                "below-floor predecessor with a response only — a response "
                "counts as green ONCE (D16), so this plan needs an order, "
                "not another response alone."
            )
    return "\n".join(lines)


# Alias matching the brief's name for the block.
floor_context_block = close_evidence_block


# ---- assembling the evidence from records -----------------------------------------


def _latest_terminal_entry(
    entries: Sequence[ActivityEntry], decision_id: object
) -> ActivityEntry | None:
    """The decision's latest TERMINAL floor receipt, or None.

    A floor entry is terminal only when its ``extra["closed"]`` is
    exactly True; an in-window snapshot (``closed`` false or missing)
    is provisional and never counts as close evidence."""
    mine = [
        e
        for e in entries
        if e.decision_id == str(decision_id) and (e.extra or {}).get("closed") is True
    ]
    return mine[-1] if mine else None


def _snapshot_extra(entry: ActivityEntry | None) -> dict[str, Any]:
    """The extra of the latest snapshot-section lead entry, or {}."""
    if entry is None:
        return {}
    return entry.extra or {}


def _credit_fulfillments(
    floor: FloorResult, fulfillments: Sequence[Any]
) -> tuple[FloorResult, tuple[int, ...]]:
    """Record late-merge fulfillments on the ORIGINAL sprint's
    evidence (PR-D3 (b), PR-D3b (iii)).

    A fulfillment is credited as DELIVERED LATE only when it carries
    the merge SHA and the head at merge read back from GitHub; one
    lacking either stays an unverified candidate and is skipped. The
    floor itself is returned UNCHANGED: a late merge does not erase
    the original miss (Sidd's rule) — the at-close counts and verdict
    stand, and the late delivery is reported in its own field
    (``CloseEvidence.delivered_late``), never by flipping a
    below-floor verdict to ``met``. The terminal receipt is immutable
    either way."""
    credited: list[int] = []
    for f in fulfillments:
        pr = getattr(f, "pr_number", None)
        if not isinstance(pr, int) or pr in credited or pr in floor.merged_prs:
            continue
        if not getattr(f, "merge_sha", None) or not getattr(f, "head_at_merge", None):
            continue  # unverified candidate: no SHA/head read back
        credited.append(pr)
    return floor, tuple(credited)


def evidence_from_records(
    *,
    decision: Decision,
    floor_entry: ActivityEntry | None,
    lead_entries: Sequence[ActivityEntry] = (),
    questions: Sequence[QuestionRecord] = (),
    kpi_deltas: Sequence[dict[str, Any]] = (),
    prior_response_only: bool = False,
    fulfillments: Sequence[Any] = (),
) -> CloseEvidence | None:
    """One sprint's close evidence from its records. None when the
    sprint has no readable floor record (nothing to consume).

    ``fulfillments`` are the sprint's late-merge fulfillment records
    (PR-D3 (b)): the predecessor value check READs them here, so a
    late merge is recorded on this original decision — never the
    sprint that happened to be running when the merge landed. PR-D3b
    (iii): only SHA-verified fulfillments count, and they land in
    ``delivered_late`` — the at-close floor verdict stands."""
    floor = floor_result_from_entry(floor_entry) if floor_entry is not None else None
    if floor is None:
        return None
    floor, fulfilled_prs = _credit_fulfillments(floor, fulfillments)
    snapshots = [
        e for e in lead_entries if (e.extra or {}).get("section", "snapshot") == "snapshot"
    ]
    extra = _snapshot_extra(snapshots[-1] if snapshots else None)
    lead_deltas = extra.get("kpi_deltas")
    deltas = (
        tuple(dict(d) for d in lead_deltas if isinstance(d, dict))
        if isinstance(lead_deltas, list) and lead_deltas
        else tuple(dict(d) for d in kpi_deltas)
    )
    receipt_id = (floor_entry.extra or {}).get("terminal_receipt_id") or extra.get(
        "terminal_receipt_id"
    )
    review = extra.get("sprint_review")
    if not isinstance(review, str) or not review:
        review = sprint_review_state(decision=decision, questions=list(questions))
    assessment = extra.get("close_assessment")
    if fulfilled_prs:
        # The lead record's learning facts may still say an order
        # "ended as review" for a PR that later merged: the evidence
        # names the correction explicitly instead of repeating it.
        note = (
            "Late-merge fulfillment: PR "
            + ", PR ".join(f"#{n}" for n in fulfilled_prs)
            + " merged after this sprint's close and is recorded on "
            "this sprint as delivered late (its at-close learning fact "
            "is superseded); the at-close floor verdict stands."
        )
        assessment = f"{assessment} {note}" if assessment else note
    return CloseEvidence(
        sprint_number=decision.sprint_number,
        decision_id=str(decision.id),
        floor=floor,
        kpi_deltas=deltas,
        sprint_review=review,
        close_assessment=assessment if isinstance(assessment, str) and assessment else None,
        prior_response_only=prior_response_only,
        terminal_receipt_id=receipt_id if isinstance(receipt_id, str) else None,
        lead_snapshot_id=(snapshots[-1].run_id if snapshots else None),
        fulfilled_prs=fulfilled_prs,
        delivered_late=fulfilled_prs,
    )


def _plan_was_response_only(
    plan: StructuredSprintPlan | None, *, predecessor_below_floor: bool
) -> bool:
    """Whether a sprint's plan spent the D16 once-only token: it faced
    a below-floor predecessor and answered with a response, no order.
    Read from the plan itself — its stamped ``floor_answer`` when
    planning recorded one, else its raw response/order fields."""
    if plan is None or not predecessor_below_floor:
        return False
    if plan.floor_answer is not None:
        return plan.floor_answer == "response"
    if not plan.floor_response.strip():
        return False
    probe = CloseEvidence(sprint_number=None, decision_id=None, floor=None)
    return not has_floor_order(plan, probe)


def latest_close_evidence(
    *,
    decisions: Sequence[Decision],
    floor_entries: Sequence[ActivityEntry],
    lead_entries: Sequence[ActivityEntry] = (),
    questions: Sequence[QuestionRecord] = (),
    kpi_deltas_for: Callable[[Decision], Sequence[dict[str, Any]]] | None = None,
    current_sprint_number: int | None = None,
    project: str | None = None,
    tenant_id: str | None = None,
    fulfillments_for: Callable[[Decision], Sequence[Any]] | None = None,
) -> CloseEvidence | None:
    """The prior sprint's close evidence for the sprint being planned.

    The prior sprint is the project's highest-numbered approved or
    executed sprint below ``current_sprint_number`` (or the highest
    overall when that is unknown). Evidence exists only when THAT
    sprint carries a terminal floor receipt (``extra["closed"]`` is
    True) that parses: a prior sprint whose floor records are all
    in-window snapshots (pending close), or that has no floor record
    at all (missing close), yields None — the value check is inert
    and never falls back to an older sprint's evidence. None for a
    first sprint too. Never raises on malformed records: an
    unreadable terminal receipt yields no evidence."""
    candidates = [
        d
        for d in decisions
        if d.status in _LIVE
        and isinstance(d.sprint_number, int)
        and (project is None or d.project == project)
        and (tenant_id is None or d.tenant_id == tenant_id)
        and (current_sprint_number is None or d.sprint_number < current_sprint_number)
    ]
    candidates.sort(key=lambda d: d.sprint_number or 0)
    if not candidates:
        return None
    prior = candidates[-1]
    prior_entry = _latest_terminal_entry(floor_entries, prior.id)
    if prior_entry is None or floor_result_from_entry(prior_entry) is None:
        return None
    # D16: the once-only token is spent when the prior sprint's plan
    # was a response-only answer to the sprint before it, and that
    # sprint also closed below floor. The sprint before the prior
    # counts only on ITS terminal receipt; without one there is no
    # spent token.
    prior_response_only = False
    if len(candidates) >= 2:
        before_entry = _latest_terminal_entry(floor_entries, candidates[-2].id)
        before_floor = floor_result_from_entry(before_entry) if before_entry is not None else None
        prior_response_only = _plan_was_response_only(
            prior.structured_plan,
            predecessor_below_floor=bool(
                before_floor is not None and before_floor.verdict == "below_floor"
            ),
        )
    lead_for_prior = [e for e in lead_entries if e.decision_id == str(prior.id)]
    return evidence_from_records(
        decision=prior,
        floor_entry=prior_entry,
        lead_entries=lead_for_prior,
        questions=questions,
        kpi_deltas=kpi_deltas_for(prior) if kpi_deltas_for is not None else (),
        prior_response_only=prior_response_only,
        fulfillments=fulfillments_for(prior) if fulfillments_for is not None else (),
    )


def close_evidence_for(
    *,
    decisions: Sequence[Decision],
    floor_entries: Sequence[ActivityEntry],
    lead_entries: Sequence[ActivityEntry] = (),
    questions: Sequence[QuestionRecord] = (),
    kpi_deltas_for: Callable[[Decision], Sequence[dict[str, Any]]] | None = None,
    current_sprint_number: int | None = None,
    project: str | None = None,
    tenant_id: str | None = None,
    fulfillments_for: Callable[[Decision], Sequence[Any]] | None = None,
) -> CloseEvidence | None:
    """``latest_close_evidence`` that never raises: planning goes ahead
    without the value check when the records can't be read, like the
    audit, KPI and feedback readers."""
    try:
        return latest_close_evidence(
            decisions=decisions,
            floor_entries=floor_entries,
            lead_entries=lead_entries,
            questions=questions,
            kpi_deltas_for=kpi_deltas_for,
            current_sprint_number=current_sprint_number,
            project=project,
            tenant_id=tenant_id,
            fulfillments_for=fulfillments_for,
        )
    except Exception:  # noqa: BLE001
        logger.warning("could not read close evidence for %s", project, exc_info=True)
        return None


__all__ = [
    "UNANSWERED_STAMP",
    "CloseEvidence",
    "close_evidence_block",
    "close_evidence_for",
    "evidence_from_records",
    "floor_context_block",
    "floor_order_items",
    "floor_violations",
    "has_floor_order",
    "has_floor_response",
    "is_response_only",
    "latest_close_evidence",
    "plan_answers_floor",
    "stamp_floor",
]
