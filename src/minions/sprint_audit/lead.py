"""The crew-lead record (crew-lead-loop task 1, design D1 + D18).

One activity record, event ``sprint_lead``, per (project, sprint): the
PO's accountable account of the sprint, in the floor record's shape
(``sprint_audit/floor.py``) — a pure builder over records, written by
the same sweeps that write ``sprint_floor``, displayed by HQ, never
recomputed web-side.

**Derived only (red-team 1).** The record is assembled from records
only: the floor record (status counts are COPIED from the latest
``sprint_floor`` record, never recomputed, so the two records can
never disagree), the sprint's tasks and questions (replans and PO
judgment rulings are read off the records those paths already write),
the close report's KPI deltas (the sprint audit's ``kpi_changes``),
``sprint_review`` state, post-merge check outcomes (already folded
into the floor counts by the floor computation) and the sprint-close
learning rows (#643). No run writes prose into it. One writer per
fact: learning rows own learned facts (the lead record carries their
facts by reference, as the rows the close sweep wrote for this
sprint's orders); the lead record owns commitment, decisions and the
close assessment.

**Decisions are structured entries with provenance (D18)**: kind,
object (task / PR / question ids), the source records the decision
rests on, and the actor. The deciding code paths also emit their
decision directly — ``crews/replan.py`` on a successful replan and
``questions/judgment.py`` when a ruling lands — as a
``section="decision"`` entry through :func:`append_decision_entry`;
the snapshot builder absorbs those entries into its decisions list
(deduped by identity against the decisions it derives from the source
records, so a decision appears exactly once however it arrived). The
full event-versioning machinery is Phase B task 25 and is NOT built
here.

**Sections and idempotence** mirror the floor record's #665 rule: the
snapshot is compared section by section (commitment, status,
decisions, owner touches, close) against the sprint's LATEST lead
snapshot; an unchanged snapshot writes nothing, and any section
moving writes one fresh snapshot whose run id is the per-sprint
sequence ``sprint-lead-{decision}-{n}`` (``n`` = the count of prior
snapshots for the decision, 0-based). Decision entries have their own
sequence: ``sprint-lead-{decision}-decision-{n}``.

**Owner touches per merged PR**: for each PR in the floor record's
merged list, the count of question records the sprint carries for
that PR (owner asks of every kind — merge asks, crew questions,
waiver/review asks for the sprint are counted on the sprint, not a
PR). Holds and GitHub labels are NOT derivable from the records this
sweep reads (label state lives on GitHub, not in a record), so they
are not counted here; the count is questions only, and says so.

**Close assessment** is a TEMPLATE rendered from the floor verdict
and the KPI deltas (D18) — deterministic from the records, never
authored prose. A below-floor close names the product owner as the
owner of the result.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from minions.activity import ActivityEntry
from minions.models.decision import DecisionStatus
from minions.models.question import QuestionRecord, QuestionStatus
from minions.sprint_audit.close import approved_by_owner
from minions.sprint_audit.floor import FloorResult

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord
    from minions.models.decision import Decision
    from minions.models.task import Task

logger = logging.getLogger(__name__)

EVENT = "sprint_lead"
SECTION_SNAPSHOT = "snapshot"
SECTION_DECISION = "decision"

# The PO role name as records stamp it (judgment meetings land with
# decided_by = "product_owner"; replans are the PO's path in crews/).
PO_ACTOR = "product_owner"
OWNER_ACTORS = frozenset({"operator", "owner"})


# ---- structured decisions (D18) ----------------------------------------------


@dataclass(frozen=True)
class LeadDecision:
    """One structured decision on the lead record, with provenance."""

    kind: str
    object: dict[str, Any]
    source_records: tuple[str, ...]
    actor: str

    @property
    def identity(self) -> tuple[str, str, str]:
        """Dedupe identity: kind + object + actor (source records are
        provenance, not identity — the same decision re-derived from a
        fuller record set is still the same decision)."""
        return (self.kind, json.dumps(self.object, sort_keys=True), self.actor)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "object": self.object,
            "source_records": list(self.source_records),
            "actor": self.actor,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> LeadDecision | None:
        if not isinstance(raw, dict):
            return None
        kind, actor = raw.get("kind"), raw.get("actor")
        obj, sources = raw.get("object"), raw.get("source_records")
        if not isinstance(kind, str) or not kind or not isinstance(actor, str) or not actor:
            return None
        return cls(
            kind=kind,
            object=dict(obj) if isinstance(obj, dict) else {},
            source_records=tuple(str(s) for s in sources) if isinstance(sources, list) else (),
            actor=actor,
        )


def lead_decision_for_replan(
    *, original_task_id: str, replacement_task_id: str, project: str
) -> LeadDecision:
    """The decision the replan path (crews/replan.py, #645) emits when
    it replaces a blocked order."""
    return LeadDecision(
        kind="replan",
        object={
            "original_task_id": original_task_id,
            "replacement_task_id": replacement_task_id,
        },
        source_records=(f"task:{original_task_id}", f"task:{replacement_task_id}"),
        actor=PO_ACTOR,
    )


def lead_decision_for_steering(*, task_id: str, source: str, source_ref: str = "") -> LeadDecision:
    """The decision the steering pass (sprint_audit/steering.py, D3)
    emits when it appends its one steering order. The object matches
    what :func:`decisions_from_records` derives from the appended
    task's ``steering`` payload stamps, so the two routes dedupe."""
    obj: dict[str, Any] = {"task_id": task_id, "source": source}
    if source_ref:
        obj["source_ref"] = source_ref
    return LeadDecision(
        kind="steering_addition",
        object=obj,
        source_records=(f"task:{task_id}",),
        actor=PO_ACTOR,
    )


def lead_decision_for_steering_declined(*, reason: str) -> LeadDecision:
    """The steering pass's declined decision (D3): the trigger fired
    but no steering order was appended, with the reason."""
    return LeadDecision(
        kind="steering_declined",
        object={"reason": reason[:500]},
        source_records=(),
        actor=PO_ACTOR,
    )


def lead_decision_for_trend_exception(
    *, reason: str, basis: str, basis_count: int, target: int
) -> LeadDecision:
    """The below-floor-trend exception (D3): the sprint is trending
    below its floor at midpoint and no steering action was available.
    A lead-record entry, visible immediately — never an owner question
    mid-window."""
    return LeadDecision(
        kind="below_floor_trend_exception",
        object={
            "reason": reason[:500],
            "basis": basis,
            "basis_count": basis_count,
            "target": target,
        },
        source_records=(),
        actor=PO_ACTOR,
    )


def _ruling_action(question: QuestionRecord) -> str:
    """The ruling's action: the typed ``pr_action`` where present, else
    the ruling outcome read from the decision text, else ``decided``."""
    from minions.questions.rulings import normalize_pr_action, ruling_of

    typed = normalize_pr_action(question.pr_action)
    if typed:
        return str(typed)
    action, _who = ruling_of(question)
    return str(action) if action else "decided"


def lead_decision_for_ruling(
    *, question: QuestionRecord, run: EngineerRunRecord | None = None
) -> LeadDecision:
    """The decision the PO judgment path (questions/judgment.py) emits
    when its ruling lands on a question.

    A PR-bound ruling carries its action, the exact PR (repo + number)
    and the head it was escalated at; with the PR's exactly-bound run
    record it is completed with how ``apply_pr_rulings`` left it
    (PR-E (b)): ``applied`` only on the run's exact application receipt
    for this question at this head (see :func:`_applied_outcome`),
    ``waiting`` while no receipt names it, and ``unverified`` when
    there is no bound run or the receipt contradicts the ruling."""
    actor = question.decided_by or question.answered_by or PO_ACTOR
    obj: dict[str, Any] = {
        "question_id": str(question.id),
        "question_kind": question.kind,
    }
    if question.related_pr_number is not None:
        obj["pr_number"] = question.related_pr_number
        obj["action"] = _ruling_action(question)
        if question.related_pr_repo:
            obj["pr_repo"] = question.related_pr_repo
        if run is None:
            # No exactly-bound run: there is no evidence this ruling was
            # ever carried out. Missing evidence reads ``unverified`` —
            # never ``applied``, and no consent is inferred from it.
            obj["outcome"] = "unverified"
        else:
            # PR-A3b residuals: the APPEND-ONLY per-question receipt is
            # the authority — a receipt keyed to THIS question resolves
            # this question, even when a later question's application
            # has since overwritten the legacy single-slot fields.
            own_receipt = next(
                (r for r in run.ruling_receipts if str(r.question_id) == str(question.id)),
                None,
            )
            # PR-A3b: the immutable application receipt is the head
            # evidence — a successful route clears
            # ``escalated_at_head``, so the mutable field alone would
            # read unverified for a ruling that WAS carried out.
            receipt_head = (
                own_receipt.head
                if own_receipt is not None
                else (
                    run.ruling_receipt_head
                    if str(run.ruling_receipt_question_id or "") == str(question.id)
                    else None
                )
            )
            if receipt_head:
                obj["head"] = receipt_head
            elif run.escalated_at_head:
                obj["head"] = run.escalated_at_head
            obj["outcome"] = _applied_outcome(question, run)
            if own_receipt is not None:
                # A routed merge ruling is shown as routed — accepted
                # into the crew-merge path — never as a verified
                # merge; actual merge evidence stays separate.
                obj["receipt_result"] = own_receipt.result
                if own_receipt.result == "routed":
                    obj["merge_verified"] = False
            if obj["outcome"] == "applied":
                applied_action = (
                    own_receipt.action
                    if own_receipt is not None and own_receipt.action
                    else (
                        run.ruling_receipt_action
                        if str(run.ruling_receipt_question_id or "") == str(question.id)
                        and run.ruling_receipt_action
                        else run.ruling_applied_action
                    )
                )
                if applied_action:
                    obj["applied_action"] = applied_action
    return LeadDecision(
        kind="ruling",
        object=obj,
        source_records=(f"question:{question.id}",)
        + ((f"engineer_run:{run.decision_id}",) if run is not None else ()),
        actor=str(actor),
    )


def _applied_outcome(question: QuestionRecord, run: EngineerRunRecord) -> str:
    """How a bound run leaves this ruling: ``applied``, ``waiting`` or
    ``unverified`` (#712 attribution binding).

    ``applied`` requires the exact application receipt for THIS
    question at THIS revision: the run stamps this question's id as the
    ruling it carried out, the stamped action agrees with the action
    the question actually decided, and the head the ruling was
    escalated at (the revision) is recorded. A receipt stamped for this
    question that disagrees on action, or that carries no head, is
    contradictory evidence — ``unverified``, never ``applied``. A run
    whose receipt names another question (or none) has simply not
    applied this ruling: ``waiting``."""
    # PR-A3b residuals: an append-only receipt keyed to THIS question
    # decides for this question — a later question's receipt (which
    # overwrites the legacy single slot below) never changes an older
    # question's outcome, and a denied/waiting receipt never promotes.
    own_receipt = next(
        (r for r in run.ruling_receipts if str(r.question_id) == str(question.id)), None
    )
    if own_receipt is not None:
        if own_receipt.result in ("waiting", "denied"):
            return own_receipt.result
        if own_receipt.result not in ("routed", "applied", "merged"):
            return "unverified"
        if not own_receipt.head:
            return "unverified"
        if not own_receipt.action or str(own_receipt.action) != _ruling_action(question):
            return "unverified"
        return "applied"
    # PR-A3b: the immutable application receipt, when one names this
    # question, decides — it was written before the escalation fields
    # were cleared, so a routed ruling still proves its head, and a
    # waiting/denied receipt can NEVER promote to applied when a
    # later escalation re-sets the mutable ``escalated_at_head``.
    if run.ruling_receipt_question_id is not None and str(run.ruling_receipt_question_id) == str(
        question.id
    ):
        result = run.ruling_receipt_result
        if result in ("waiting", "denied"):
            return result
        if result not in ("routed", "applied", "merged"):
            return "unverified"
        if not run.ruling_receipt_head:
            return "unverified"
        if not run.ruling_receipt_action or str(run.ruling_receipt_action) != _ruling_action(
            question
        ):
            return "unverified"
        return "applied"
    applied_qid = run.ruling_applied_question_id
    if applied_qid is None or str(applied_qid) != str(question.id):
        return "waiting"
    if not run.escalated_at_head:
        return "unverified"
    if not run.ruling_applied_action or str(run.ruling_applied_action) != _ruling_action(question):
        return "unverified"
    return "applied"


_PR_URL_RE = re.compile(r"github\.com/([^/]+/[^/]+)/pull/(\d+)")


def _pr_ref_of(url: str | None) -> tuple[str, int] | None:
    """(repo, number) parsed from a GitHub PR URL, else None."""
    if not url:
        return None
    m = _PR_URL_RE.search(url)
    return (m.group(1), int(m.group(2))) if m is not None else None


def _sprint_task_for_question(
    question: QuestionRecord, *, decision: Decision, tasks: Sequence[Task]
) -> Task | None:
    """The sprint task that opened this question's PR, on an EXACT PR
    identity: the task belongs to this decision and project, and its
    repo + number + URL all agree with the question's stamped repo +
    number + URL. Every field must be present on the question — an
    absent repo, number or URL is never guessed into a match."""
    if (
        question.related_pr_number is None
        or not question.related_pr_repo
        or not question.related_pr_url
    ):
        return None
    for t in tasks:
        if str(t.decision_id) != str(decision.id) or t.project != decision.project:
            continue
        if t.pr_number != question.related_pr_number or t.pr_url != question.related_pr_url:
            continue
        if _pr_ref_of(t.pr_url) == (question.related_pr_repo, question.related_pr_number):
            return t
    return None


def _question_scoped_to_sprint(
    question: QuestionRecord, *, decision: Decision, tasks: Sequence[Task]
) -> bool:
    """Exact sprint binding for a question record (#712): the full
    identity chain — project, and either the original decision (a
    stamped ``related_decision_id`` must be THIS sprint's decision; a
    question stamped with another sprint's decision never rebinds by
    PR number) or, with no decision stamp, an exact PR identity match
    against one of the sprint's own tasks (see
    :func:`_sprint_task_for_question`). A bare PR number never binds."""
    if not question.project or question.project != decision.project:
        return False
    if question.related_decision_id is not None:
        return str(question.related_decision_id) == str(decision.id)
    return _sprint_task_for_question(question, decision=decision, tasks=tasks) is not None


def ruling_bound_to_sprint(
    question: QuestionRecord, *, decision: Decision, tasks: Sequence[Task]
) -> bool:
    """A ruling belongs on this sprint's lead record only when its
    question is bound to the sprint by the exact identity chain
    (:func:`_question_scoped_to_sprint`). A ruling on a direction
    question is never a sprint decision."""
    if (question.blocks or "").startswith("direction:"):
        return False
    return _question_scoped_to_sprint(question, decision=decision, tasks=tasks)


def _run_for(
    question: QuestionRecord,
    runs: Sequence[EngineerRunRecord],
    *,
    decision: Decision | None = None,
    tasks: Sequence[Task] = (),
) -> EngineerRunRecord | None:
    """The engineer run that owns this question's PR, on an EXACT
    identity chain (#712): tenant, project, the original decision, the
    sprint task that opened the PR, and repo + number + URL must all
    agree with the sprint and the question. A run stamped with another
    decision's / project's / task's identity never binds, however its
    PR number matches; a field the binding needs and the run does not
    carry (its decision, its tenant when the sprint has one, its PR
    URL) means the run does not bind — it is never guessed."""
    if question.related_pr_number is None:
        return None
    for r in runs:
        if r.pr_number != question.related_pr_number:
            continue
        if decision is not None:
            if str(r.decision_id) != str(decision.id):
                continue
            if r.tenant_id != decision.tenant_id:
                continue
            if tasks:
                task = _sprint_task_for_question(question, decision=decision, tasks=tasks)
                if task is not None:
                    if r.task_id is not None and str(r.task_id) != str(task.id):
                        continue
                    if task.pr_url != r.pr_url:
                        continue
                elif question.related_decision_id is None:
                    # The question itself has no exact task binding, so
                    # no run can complete the chain for it either.
                    continue
        if r.project != question.project:
            continue
        if decision is not None and r.project != decision.project:
            continue
        ref = _pr_ref_of(r.pr_url)
        if ref is None or ref[1] != question.related_pr_number:
            continue
        if question.related_pr_repo and ref[0] != question.related_pr_repo:
            continue
        if question.related_pr_url and r.pr_url != question.related_pr_url:
            continue
        return r
    return None


# ---- commitment ----------------------------------------------------------------


def commitment_approver(decision: Decision) -> str | None:
    """Who approved the sprint's plan, from the Decision's own records.

    An explicit approver stamp in the payload extras wins (the owner's
    stamps read ``owner``); the within-policy path's approval reason
    (``resolve(..., reason="Within your settings: …")`` in
    weekly_planning) reads ``within_policy``; an approved/executed
    Decision the close audit attributes to the owner
    (:func:`approved_by_owner`) reads ``owner``; any other
    crew/autopilot approval reads ``crew_auto_approval``. A plan not
    yet approved has no approver (None). A mandate approver (Phase B)
    will land here as another reason marker when task 5 builds it."""
    if decision.status not in (DecisionStatus.APPROVED, DecisionStatus.EXECUTED):
        return None
    extra = decision.__pydantic_extra__ or {}
    for key in ("approved_by", "resolved_by", "answered_by", "decided_by"):
        who = extra.get(key)
        if isinstance(who, str) and who.strip():
            return "owner" if who.strip().lower() in OWNER_ACTORS else who.strip()
    reason = (decision.resolved_reason or "").lower()
    if "within your settings" in reason:
        return "within_policy"
    if approved_by_owner(decision):
        return "owner"
    return "crew_auto_approval"


# ---- derivation from records ---------------------------------------------------


def decisions_from_records(
    *,
    decision: Decision,
    tasks: Sequence[Task],
    questions: Sequence[QuestionRecord],
    approver: str | None,
    runs: Sequence[EngineerRunRecord] = (),
) -> list[LeadDecision]:
    """The sprint's decisions, derived from the records that hold them:
    replans from the tasks' ``replan_of`` stamps, rulings from the
    sprint's DECIDED questions, and the plan's auto-approval from the
    Decision's approval attribution."""
    out: list[LeadDecision] = []
    if approver is not None and approver != "owner":
        out.append(
            LeadDecision(
                kind="plan_auto_approval",
                object={"decision_id": str(decision.id)},
                source_records=(f"decision:{decision.id}",),
                actor=approver,
            )
        )
    for t in tasks:
        original = t.payload.get("replan_of")
        if original:
            out.append(
                lead_decision_for_replan(
                    original_task_id=str(original),
                    replacement_task_id=str(t.id),
                    project=decision.project,
                )
            )
        if t.payload.get("steering"):
            out.append(
                lead_decision_for_steering(
                    task_id=str(t.id),
                    source=str(t.payload.get("steering_source") or ""),
                    source_ref=str(t.payload.get("steering_source_ref") or ""),
                )
            )
    for q in questions:
        if not ruling_bound_to_sprint(q, decision=decision, tasks=tasks):
            continue
        if q.status is not QuestionStatus.DECIDED:
            continue
        actor = q.decided_by or q.answered_by or ""
        if actor in OWNER_ACTORS:
            continue  # the owner's own call is not a PO decision
        out.append(
            lead_decision_for_ruling(
                question=q, run=_run_for(q, runs, decision=decision, tasks=tasks)
            )
        )
    return out


def owner_touches(
    *, floor: FloorResult, questions: Sequence[QuestionRecord], tasks: Sequence[Task] | None = None
) -> dict[str, Any]:
    """Owner touches per merged PR, from question records only.

    A question record about a merged PR counts once when it is an owner
    touch (``touches.is_owner_touch``: put to the owner or answered by
    them, not withdrawn or cancelled, not the sprint review), the same
    definition the floor receipt uses. Holds and labels are not in these
    records and are not counted (see the module docstring)."""
    from minions.sprint_audit.touches import is_owner_touch

    per_pr: dict[str, int] = {}
    for pr in floor.merged_prs:
        # #826 r3 (Dot): the PR is this sprint's own task's PR, repo included.
        refs = (
            {r for t in tasks if t.pr_number == pr and (r := _pr_ref_of(t.pr_url)) is not None}
            if tasks is not None
            else None
        )
        count = 0
        for q in questions:
            # #826 r2 (Dot): the canonical PR URL only; /pull/7 never
            # matches /pull/70, and a stamped number must agree with it.
            ref = _pr_ref_of(q.related_pr_url)
            if ref is None or ref[1] != pr or (refs is not None and ref not in refs):
                continue
            # #826 r4 (Dot): a stamped repo must agree with the URL's.
            if q.related_pr_repo and q.related_pr_repo.strip().lower() != ref[0].lower():
                continue
            if q.related_pr_number is not None and q.related_pr_number != pr:
                continue
            if not is_owner_touch(q):
                continue
            count += 1
        per_pr[str(pr)] = count
    total = sum(per_pr.values())
    return {
        "total": total,
        "per_pr": per_pr,
        "per_merged_pr": (total / len(per_pr)) if per_pr else None,
        "counted": "question_records",
    }


def sprint_review_state(*, decision: Decision, questions: Sequence[QuestionRecord]) -> str | None:
    """The sprint's ``sprint_review`` state from its question record
    (#826 r2): ``answered`` only when the owner answered it; ``open`` while
    it waits (open, asked or escalated); otherwise its terminal reality,
    ``withdrawn``, ``cancelled``, ``decided``, ``dropped``, or
    ``answered_not_by_owner``. None when no review ask exists."""
    for q in questions:
        if q.kind != "sprint_review" or str(q.related_decision_id) != str(decision.id):
            continue
        if q.status is QuestionStatus.ANSWERED:
            from minions.sprint_audit.touches import answered_by_owner

            return "answered" if answered_by_owner(q) else "answered_not_by_owner"
        if q.status in (QuestionStatus.OPEN, QuestionStatus.ASKED, QuestionStatus.ESCALATED):
            return "open"
        return str(q.status.value)
    return None


# ---- the close assessment template (D18) ---------------------------------------


def _fmt_value(value: Any) -> str:
    if value is None:
        return "unmeasured"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def render_close_assessment(
    *,
    sprint_number: int | None,
    floor: FloorResult,
    kpi_deltas: Sequence[dict[str, Any]],
) -> str:
    """The close assessment, rendered from the floor verdict + KPI
    deltas only. Deterministic: the same records render the same text.
    A below-floor close names the product owner as the owner of the
    result."""
    which = f"Sprint {sprint_number}" if sprint_number is not None else "The sprint"
    basis_count = floor.merged if floor.basis == "merged" else floor.crew_ready
    unit = "merged" if floor.basis == "merged" else "crew-ready"
    verdict_text = {
        "met": "met its delivery floor",
        "below_floor": "closed below its delivery floor",
        "waived": "closed below its delivery floor, waived by the owner",
    }[floor.verdict]
    text = (
        f"{which} {verdict_text}: {basis_count} {unit} of a target of "
        f"{floor.target} ({floor.crew_ready} ready, {floor.merged} merged, "
        f"{floor.waiting_on_owner} waiting on the owner)."
    )
    if kpi_deltas:
        bits = "; ".join(
            f"{d.get('kpi')}: {_fmt_value(d.get('start'))} -> {_fmt_value(d.get('latest'))}"
            for d in kpi_deltas
        )
        text += f" KPI deltas: {bits}."
    else:
        text += " No KPI deltas were recorded for its shipped orders."
    if floor.verdict == "below_floor":
        text += " The product owner owns this below-floor result."
    if floor.verdict == "waived" and floor.waiver_reason:
        text += f" Waiver reason: {floor.waiver_reason}"
    return text


# ---- the snapshot ----------------------------------------------------------------


@dataclass(frozen=True)
class LeadSnapshot:
    """One sprint's lead record, assembled from records only."""

    commitment: dict[str, Any] | None
    status: dict[str, Any]
    decisions: tuple[LeadDecision, ...]
    owner_touches: dict[str, Any]
    close_assessment: str | None
    kpi_deltas: tuple[dict[str, Any], ...]
    sprint_review: str | None
    learning_facts: tuple[str, ...]

    def sections(self) -> dict[str, Any]:
        """The snapshot as stored sections (JSON-shaped)."""
        return {
            "commitment": self.commitment,
            "status": self.status,
            "decisions": [d.to_dict() for d in self.decisions],
            "owner_touches": self.owner_touches,
            "close_assessment": self.close_assessment,
            "kpi_deltas": [dict(d) for d in self.kpi_deltas],
            "sprint_review": self.sprint_review,
            "learning_facts": list(self.learning_facts),
        }


def build_lead_snapshot(
    *,
    decision: Decision,
    floor: FloorResult,
    closed: bool,
    tasks: Sequence[Task],
    questions: Sequence[QuestionRecord],
    kpi_deltas: Sequence[dict[str, Any]] = (),
    learning_facts: Sequence[str] = (),
    extra_decisions: Sequence[LeadDecision] = (),
    runs: Sequence[EngineerRunRecord] = (),
) -> LeadSnapshot:
    """Assemble one sprint's lead record from records only. Pure.

    ``floor`` is the sprint's floor result AS READ FROM its latest
    ``sprint_floor`` record — the status section copies its counts
    verbatim. ``extra_decisions`` are the structured decisions the
    deciding code paths emitted directly (decision-section entries);
    they join the derived decisions, deduped by identity."""
    approver = commitment_approver(decision)
    commitment = (
        {"target": floor.target, "basis": floor.basis, "approver": approver}
        if approver is not None
        or decision.status in (DecisionStatus.APPROVED, DecisionStatus.EXECUTED)
        else None
    )
    decisions: list[LeadDecision] = []
    seen: set[tuple[str, str, str]] = set()
    # One entry per ruling question: the entry derived from the records
    # (the fuller one, with its apply outcome) wins over the one the
    # judgment path emitted at ruling time, and an emitted ruling whose
    # question is not bound to this sprint is not promoted (PR-E (b)).
    by_id = {str(q.id): q for q in questions}
    ruled: set[str] = set()
    for d in (
        *decisions_from_records(
            decision=decision, tasks=tasks, questions=questions, approver=approver, runs=runs
        ),
        *extra_decisions,
    ):
        if d.kind == "ruling":
            qid = str(d.object.get("question_id") or "")
            if qid in ruled:
                continue
            q = by_id.get(qid)
            if q is None:
                continue  # an emitted ruling with no corresponding question is not promoted
            if not ruling_bound_to_sprint(q, decision=decision, tasks=tasks):
                continue
            ruled.add(qid)
        if d.identity not in seen:
            seen.add(d.identity)
            decisions.append(d)
    decisions.sort(key=lambda d: (d.kind, d.identity[1], d.actor))
    # The question list the caller passes is unscoped (every project's
    # questions): only this sprint's exactly-bound questions may feed
    # the owner-touch counts or the review state (#712).
    scoped_questions = [
        q for q in questions if _question_scoped_to_sprint(q, decision=decision, tasks=tasks)
    ]
    deltas = tuple(dict(d) for d in kpi_deltas) if closed else ()
    return LeadSnapshot(
        commitment=commitment,
        status={
            "crew_ready": floor.crew_ready,
            "merged": floor.merged,
            "waiting_on_owner": floor.waiting_on_owner,
            "target": floor.target,
            "basis": floor.basis,
            "verdict": floor.verdict,
            "closed": closed,
        },
        decisions=tuple(decisions),
        owner_touches=owner_touches(floor=floor, questions=scoped_questions, tasks=tasks),
        close_assessment=(
            render_close_assessment(
                sprint_number=decision.sprint_number, floor=floor, kpi_deltas=deltas
            )
            if closed
            else None
        ),
        kpi_deltas=deltas,
        sprint_review=sprint_review_state(decision=decision, questions=scoped_questions),
        learning_facts=tuple(learning_facts),
    )


# ---- records: ids, tuples, entries ----------------------------------------------

LeadTuple = tuple[Any, ...]


def lead_tuple(snapshot: LeadSnapshot) -> LeadTuple:
    """The per-section comparison tuple for a fresh snapshot: each
    section contributes its own slot, so any one section moving —
    commitment, status, decisions, touches, close — moves the tuple."""
    s = snapshot.sections()
    return (
        json.dumps(s["commitment"], sort_keys=True),
        json.dumps(s["status"], sort_keys=True),
        json.dumps(s["decisions"], sort_keys=True),
        json.dumps(s["owner_touches"], sort_keys=True),
        s["close_assessment"],
        json.dumps(s["kpi_deltas"], sort_keys=True),
        s["sprint_review"],
        json.dumps(s["learning_facts"]),
    )


def lead_tuple_of(entry: ActivityEntry) -> LeadTuple:
    """The comparison tuple of a stored lead snapshot, from its extra."""
    extra = entry.extra or {}
    return (
        json.dumps(extra.get("commitment"), sort_keys=True),
        json.dumps(
            {
                k: extra.get(k)
                for k in (
                    "crew_ready",
                    "merged",
                    "waiting_on_owner",
                    "target",
                    "basis",
                    "verdict",
                    "closed",
                )
            },
            sort_keys=True,
        ),
        json.dumps(extra.get("decisions") or [], sort_keys=True),
        json.dumps(extra.get("owner_touches") or {}, sort_keys=True),
        extra.get("close_assessment"),
        json.dumps(extra.get("kpi_deltas") or [], sort_keys=True),
        extra.get("sprint_review"),
        json.dumps(extra.get("learning_facts") or []),
    )


def _status_from_sections(sections: dict[str, Any]) -> dict[str, Any]:
    """The status slot of a sections dict, in stored-extra shape."""
    status = sections["status"]
    return {k: status[k] for k in (
        "crew_ready", "merged", "waiting_on_owner", "target", "basis", "verdict", "closed"
    )}  # fmt: skip


def run_id_for(decision_id: object, sequence: int) -> str:
    """The id of a sprint's ``sequence``-th lead snapshot (0-based)."""
    return f"sprint-lead-{decision_id}-{sequence}"


def decision_run_id_for(decision_id: object, sequence: int) -> str:
    """The id of a sprint's ``sequence``-th emitted decision entry."""
    return f"sprint-lead-{decision_id}-decision-{sequence}"


def lead_entry(
    snapshot: LeadSnapshot,
    *,
    tenant_id: str | None,
    project: str,
    decision_id: object,
    sprint_number: int | None,
    sequence: int,
    now: datetime | None = None,
) -> ActivityEntry:
    sections = snapshot.sections()
    extra: dict[str, Any] = {
        "section": SECTION_SNAPSHOT,
        "sprint_number": sprint_number,
        "commitment": sections["commitment"],
        **_status_from_sections(sections),
        "decisions": sections["decisions"],
        "owner_touches": sections["owner_touches"],
        "kpi_deltas": sections["kpi_deltas"],
        "sprint_review": sections["sprint_review"],
        "learning_facts": sections["learning_facts"],
    }
    if sections["close_assessment"] is not None:
        extra["close_assessment"] = sections["close_assessment"]
    return ActivityEntry(
        timestamp=now or datetime.now(tz=UTC),
        event=EVENT,
        run_id=run_id_for(decision_id, sequence),
        crew="sprint_lead",
        project=project,
        decision_id=str(decision_id),
        agents=("product_owner",),
        tenant_id=tenant_id,
        extra=extra,
    )


def snapshots_of(entries: Sequence[ActivityEntry]) -> list[ActivityEntry]:
    return [e for e in entries if (e.extra or {}).get("section") == SECTION_SNAPSHOT]


def decision_entries_of(entries: Sequence[ActivityEntry]) -> list[ActivityEntry]:
    return [e for e in entries if (e.extra or {}).get("section") == SECTION_DECISION]


def emitted_decisions(entries: Sequence[ActivityEntry]) -> list[LeadDecision]:
    """The structured decisions carried by decision-section entries."""
    out: list[LeadDecision] = []
    for e in decision_entries_of(entries):
        d = LeadDecision.from_dict((e.extra or {}).get("decision"))
        if d is not None:
            out.append(d)
    return out


def append_decision_entry(
    *,
    record: Callable[[ActivityEntry], Any],
    history: Sequence[ActivityEntry],
    tenant_id: str | None,
    project: str,
    decision_id: object,
    sprint_number: int | None,
    decision_event: LeadDecision,
    now: datetime | None = None,
) -> ActivityEntry | None:
    """Emit one structured decision onto the sprint's lead record, from
    the code path that made it (D18). Deduped: a decision whose
    identity is already on the record — as an emitted entry or inside
    the latest snapshot — writes nothing and returns None."""
    known = {d.identity for d in emitted_decisions(list(history))}
    snaps = snapshots_of(list(history))
    if snaps:
        for raw in (snaps[-1].extra or {}).get("decisions") or []:
            d = LeadDecision.from_dict(raw)
            if d is not None:
                known.add(d.identity)
    if decision_event.identity in known:
        return None
    entry = ActivityEntry(
        timestamp=now or datetime.now(tz=UTC),
        event=EVENT,
        run_id=decision_run_id_for(decision_id, len(decision_entries_of(list(history)))),
        crew="sprint_lead",
        project=project,
        decision_id=str(decision_id),
        agents=("product_owner",),
        tenant_id=tenant_id,
        extra={
            "section": SECTION_DECISION,
            "sprint_number": sprint_number,
            "decision": decision_event.to_dict(),
        },
    )
    record(entry)
    return entry


# ---- reading the floor record back ------------------------------------------------


def floor_result_from_entry(entry: ActivityEntry) -> FloorResult | None:
    """A FloorResult read from a stored ``sprint_floor`` record — the
    lead record's status source. The counts are the record's, copied;
    nothing is recomputed. None when the record is malformed."""
    extra = entry.extra or {}
    try:
        return FloorResult(
            crew_ready=int(extra["crew_ready"]),
            merged=int(extra["merged"]),
            waiting_on_owner=int(extra["waiting_on_owner"]),
            target=int(extra["target"]),
            basis=extra["basis"],
            verdict=extra["verdict"],
            waiver_reason=extra.get("waiver_reason"),
            ready_prs=tuple(int(n) for n in extra.get("ready_prs") or []),
            merged_prs=tuple(int(n) for n in extra.get("merged_prs") or []),
        )
    except (KeyError, TypeError, ValueError):
        return None


# ---- the sweep ---------------------------------------------------------------------


def evaluate_leads(
    *,
    decisions: Iterable[Decision],
    tasks_for: Callable[[Decision], Sequence[Task]],
    floor_for: Callable[[Decision], FloorResult | None],
    questions: Sequence[QuestionRecord],
    is_closed: Callable[[Decision, Sequence[Task]], bool],
    lead_history: Callable[[object], Sequence[ActivityEntry]] | None = None,
    kpi_deltas_for: Callable[[Decision], Sequence[dict[str, Any]]] | None = None,
    learning_facts_for: Callable[[Decision, Sequence[Task]], Sequence[str]] | None = None,
    record: Callable[[ActivityEntry], Any],
    now: datetime | None = None,
    runs: Sequence[EngineerRunRecord] = (),
) -> list[LeadSnapshot]:
    """Write the lead record for every sprint the floor sweep visited
    (the sprint audit's candidate set, with a floor record to copy).
    Never raises: a lead failure must not fail the sweep.

    A snapshot is written only when it differs from the sprint's
    latest existing snapshot (see :func:`lead_tuple`); decision
    entries emitted during this sweep join the history, like the
    floor sweep's records. Returns the snapshots built, in candidate
    order."""
    from minions.sprint_audit.close import candidates

    now = now or datetime.now(tz=UTC)
    histories: dict[str, list[ActivityEntry]] = {}

    def prior_for(decision_id: object) -> list[ActivityEntry]:
        key = str(decision_id)
        if key not in histories:
            histories[key] = list(lead_history(decision_id)) if lead_history is not None else []
        return histories[key]

    out: list[LeadSnapshot] = []
    for c in candidates(list(decisions)):
        d = c.decision
        try:
            floor = floor_for(d)
            if floor is None:
                continue  # no floor record yet: the lead follows the floor
            tasks = tasks_for(d)
            closed = is_closed(d, tasks)
            snapshot = build_lead_snapshot(
                decision=d,
                floor=floor,
                closed=closed,
                tasks=tasks,
                questions=questions,
                kpi_deltas=kpi_deltas_for(d) if closed and kpi_deltas_for is not None else (),
                learning_facts=learning_facts_for(d, tasks) if learning_facts_for else (),
                extra_decisions=emitted_decisions(prior_for(d.id)),
                runs=runs,
            )
            out.append(snapshot)
            prior = snapshots_of(prior_for(d.id))
            if not prior or lead_tuple_of(prior[-1]) != lead_tuple(snapshot):
                entry = lead_entry(
                    snapshot,
                    tenant_id=d.tenant_id,
                    project=d.project,
                    decision_id=d.id,
                    sprint_number=d.sprint_number,
                    sequence=len(prior),
                    now=now,
                )
                record(entry)
                histories[str(d.id)] = [*prior_for(d.id), entry]
        except Exception:  # noqa: BLE001 - a lead failure never fails the sweep
            logger.warning("lead evaluation failed for sprint %s", d.id, exc_info=True)
            continue
    return out
