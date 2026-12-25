"""Owner-feedback consumption: the next plan must answer the review.

Delivery-floor-owner-feedback D6 (task 5). Feedback items for a project
come from its latest ANSWERED ``sprint_review`` question (task 4, D5):
every look-into line in the parsed answer, plus one repair item per
thumbs-down on a shipped order. The parsed answer shape is the pinned
one from ``questions/sprint_review.py``::

    approval_revision = {"thumbs": {"<task_id>": "up" | "down"},
                         "look_into": "<text>"}

and the shipped orders are the record's ``filed_snapshot["orders"]``
entries (``task_id`` / ``title`` / ``pr_number``). Consumers read those
stored shapes only, never the raw answer text.

Feedback item ids are stable and derivable from the review record
alone — no new store, nothing to look up later:

- look-into line ``i`` (0-based, in answer order) of review ``<qid>``:
  ``"<qid>:look-into:<i>"``
- repair for the thumbs-downed order ``<task_id>`` of review ``<qid>``:
  ``"<qid>:repair:<task_id>"``

where ``<qid>`` is the sprint_review QuestionRecord's id. A plan
consumes an item in exactly two ways (D6): a plan item (subtasks
included) names the id in ``addresses_feedback``, or the plan's
``feedback_responses`` map carries a PO response for the id.
:func:`feedback_violations` flags every unconsumed item for the
planning pipeline's one corrective retry; :func:`stamp_feedback` —
the ``stamp_audit`` pattern — stamps what is still unconsumed onto the
plan as visible "Not addressed: …" lines, never silently dropped.

One adaptation from the letter of D6: the repair trigger is a
thumbs-down on a *shipped* order (the snapshot's list), not provably a
*merged* one — the snapshot does not record which of its crew-ready
orders later merged, and under a ``merged`` floor basis every shipped
order is merged by definition. Thumbs never feed the floor (D2).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from minions.models.question import QuestionRecord, QuestionStatus
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.questions.sprint_review import SPRINT_REVIEW

logger = logging.getLogger(__name__)

FeedbackKind = Literal["look_into", "repair"]


@dataclass(frozen=True)
class FeedbackItem:
    """One piece of owner feedback the next plan must consume."""

    id: str
    kind: FeedbackKind
    text: str
    task_id: str | None = None


def look_into_id(question_id: object, index: int) -> str:
    return f"{question_id}:look-into:{index}"


def repair_id(question_id: object, task_id: str) -> str:
    return f"{question_id}:repair:{task_id}"


def _look_into_lines(parsed: dict) -> list[str]:
    raw = parsed.get("look_into")
    if not isinstance(raw, str):
        return []
    return [line.strip() for line in raw.splitlines() if line.strip()]


def feedback_items(question: QuestionRecord) -> list[FeedbackItem]:
    """The feedback items carried by one answered sprint_review record.

    Look-into items first (answer order), then repair items (snapshot
    order). ``[]`` for any other record: unanswered, another kind, or a
    record whose parsed answer shape is absent."""
    if question.kind != SPRINT_REVIEW or question.status != QuestionStatus.ANSWERED:
        return []
    parsed = question.approval_revision
    if not isinstance(parsed, dict):
        return []
    qid = str(question.id)
    items = [
        FeedbackItem(id=look_into_id(qid, i), kind="look_into", text=line)
        for i, line in enumerate(_look_into_lines(parsed))
    ]
    thumbs = parsed.get("thumbs")
    if not isinstance(thumbs, dict):
        return items
    snapshot = question.filed_snapshot if isinstance(question.filed_snapshot, dict) else {}
    orders = snapshot.get("orders")
    if not isinstance(orders, list):
        return items
    for order in orders:
        if not isinstance(order, dict):
            continue
        task_id = str(order.get("task_id") or "")
        if not task_id or str(thumbs.get(task_id) or "").strip().lower() != "down":
            continue
        title = str(order.get("title") or "").strip() or task_id
        ref = f" (PR #{order['pr_number']})" if order.get("pr_number") is not None else ""
        items.append(
            FeedbackItem(
                id=repair_id(qid, task_id),
                kind="repair",
                text=f"Repair what the owner thumbed down: '{title}'{ref}",
                task_id=task_id,
            )
        )
    return items


def latest_feedback(questions: Iterable[QuestionRecord], project: str) -> list[FeedbackItem]:
    """The feedback items of a project's latest answered sprint_review.

    Latest = greatest ``answered_at`` (falling back to ``created_at``);
    a later review supersedes an earlier one wholesale — items are
    never merged across reviews."""
    answered = [
        q
        for q in questions
        if q.project == project and q.kind == SPRINT_REVIEW and q.status == QuestionStatus.ANSWERED
    ]
    if not answered:
        return []
    latest = max(answered, key=lambda q: (q.answered_at or q.created_at, q.created_at))
    return feedback_items(latest)


def feedback_items_for(store: object | None, project: str) -> list[FeedbackItem]:
    """Feedback items from a question store. Never raises: planning
    goes ahead without the gate when the store can't be read, like the
    audit and KPI readers."""
    if store is None:
        return []
    try:
        return latest_feedback(store.list_all(), project)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        logger.warning("could not read owner feedback for %s", project, exc_info=True)
        return []


def feedback_context_block(items: Sequence[FeedbackItem]) -> str:
    """The planning-context owner-feedback section; empty when none."""
    if not items:
        return ""
    lines = [
        "Owner feedback from the last sprint review. EVERY item below must be "
        'consumed by this plan: name its id in an item\'s "addresses_feedback" '
        "(a repair item wants a repair order), or answer it in the plan's "
        '"feedback_responses" map (id → why it is not being done). An item '
        "consumed neither way is a plan violation."
    ]
    for item in items:
        lines.append(f"- {item.id}: {item.text}")
    return "\n".join(lines)


def _walk(items: Iterable[PlanItem]) -> Iterable[PlanItem]:
    for item in items:
        yield item
        yield from _walk(item.subtasks)


def consumed_feedback_ids(plan: StructuredSprintPlan) -> set[str]:
    """Every feedback id the plan consumes: named by an item (subtasks
    included) or answered in ``feedback_responses``."""
    ids = set(plan.feedback_responses)
    for section in (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs):
        for item in _walk(section):
            ids.update(x for x in item.addresses_feedback if x.strip())
    return ids


def unconsumed_items(
    plan: StructuredSprintPlan, items: Sequence[FeedbackItem]
) -> list[FeedbackItem]:
    consumed = consumed_feedback_ids(plan)
    return [item for item in items if item.id not in consumed]


def feedback_violations(plan: StructuredSprintPlan, items: Sequence[FeedbackItem]) -> list[str]:
    """One violation per feedback item the plan does not consume."""
    return [
        f'owner feedback item {item.id} ("{item.text}") is not consumed: add an '
        f'item with "addresses_feedback": ["{item.id}"] that does the work, or '
        f'answer it in "feedback_responses" with "{item.id}": "<why not>".'
        for item in unconsumed_items(plan, items)
    ]


def stamp_feedback(
    plan: StructuredSprintPlan, items: Sequence[FeedbackItem]
) -> StructuredSprintPlan:
    """Stamp the still-unconsumed items onto the plan, visibly.

    The ``stamp_audit`` pattern: after the corrective retry, an item
    the plan still does not consume is stated on the plan itself
    ("Not addressed: …") where the owner reads the proposal — never
    silently dropped. A fully consumed plan is returned unchanged."""
    missing = unconsumed_items(plan, items)
    if not missing:
        return plan
    return plan.model_copy(
        update={
            "feedback_unaddressed": [f"Not addressed: {item.text} ({item.id})" for item in missing]
        }
    )
