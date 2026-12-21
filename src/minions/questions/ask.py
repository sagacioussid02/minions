"""The one way to file a question (question-overlays D1).

Every question can reach the owner: the sweep asks the owner about any
question its first recipient leaves open. So each one says why it matters,
what the crew does if nobody answers (as the code does it, never a wish),
and which work waits on it. Nothing else does (D2).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from minions.models.question import QuestionRecord, QuestionStatus

if TYPE_CHECKING:
    from minions.models.question import Authority

NOTHING = "nothing"


def blocks_pr(url: str) -> str:
    return f"pr:{url}"


def blocks_decision(decision_id: UUID | str) -> str:
    return f"decision:{decision_id}"


def blocks_sprint_goal(sprint: int) -> str:
    return f"sprint_goal:{sprint}"


def blocks_direction(direction_id: UUID | str) -> str:
    return f"direction:{direction_id}"


_KINDS = ("pr:", "decision:", "sprint_goal:", "direction:")


def valid_blocks(blocks: str) -> bool:
    return blocks == NOTHING or any(blocks.startswith(k) and len(blocks) > len(k) for k in _KINDS)


def blocks_of(q: QuestionRecord) -> str:
    """What ``q`` holds up: its stored scope, else derived from its links
    (questions filed before the field existed)."""
    if q.blocks:
        return q.blocks
    if q.kind == "sprint_goal" and q.goal_sprint is not None:
        return blocks_sprint_goal(q.goal_sprint)
    if q.direction_id:
        return blocks_direction(q.direction_id)
    if q.related_pr_url:
        return blocks_pr(q.related_pr_url)
    if q.related_decision_id:
        return blocks_decision(q.related_decision_id)
    return NOTHING


def ask(
    *,
    project: str,
    asker_role: str,
    question: str,
    why: str,
    default: str,
    blocks: str,
    target_role: str = "operator",
    asker_agent_id: str | None = None,
    context: str | None = None,
    related_decision_id: UUID | str | None = None,
    related_pr_url: str | None = None,
    escalate: str | None = None,
    authority: Authority | None = None,
    created_at: datetime | None = None,
    **extra: Any,
) -> QuestionRecord:
    """A question with everything the owner needs to answer it, or not.

    ``escalate`` files it straight to the owner with that reason."""
    if not why.strip() or not default.strip():
        raise ValueError("a question needs a why and a default")
    if not valid_blocks(blocks):
        raise ValueError(f"unknown blocks scope: {blocks!r}")
    now = created_at or datetime.now(tz=UTC)
    fields: dict[str, Any] = {
        "project": project,
        "asker_role": asker_role,
        "asker_agent_id": asker_agent_id or f"{asker_role}@{project}",
        "target_role": target_role,
        "question": question,
        "why": why,
        "default_answer": default,
        "blocks": blocks,
        "context": context,
        "related_decision_id": related_decision_id,
        "related_pr_url": related_pr_url,
        "authority": authority,
        "created_at": now,
        **extra,
    }
    if escalate:
        fields.update(status=QuestionStatus.ESCALATED, escalated_at=now, escalation_reason=escalate)
    return QuestionRecord(**fields)
