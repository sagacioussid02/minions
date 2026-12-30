"""What counts as an owner touch, for both close records.

The floor receipt (``close_pass.owner_touches_for_sprint``) and the lead
snapshot (``lead.owner_touches``) count owner touches over different scopes:
the questions bound to the sprint, and the questions about each merged PR.
They must count the same kind of record, or the two records of one sprint
disagree about how often the owner was needed. wordtally Sprint 0 showed
this: the floor receipt said 4, the lead said 0, and none of the 4 was the
owner's. Two were answered by the Principal Engineer, one was a merge ask
the Product Owner ruled on and was then withdrawn, and one was a withdrawn
merge prompt.

An owner touch is a question that took the owner's attention (#826 r2):

* the owner answered it, or it was put to the owner (``target_role``
  operator or owner) AND delivered (emailed, escalated, or decided after
  their silence); an ask never sent is no owner effort;
* it was not withdrawn, cancelled or dropped (history, counted apart);
* it is not the sprint review, which is reported on its own.

Both records bind questions to a sprint by the same exact identity chain
(``lead._question_scoped_to_sprint``) and match a PR by its canonical URL.

A question the crew put to itself and answered (Principal Engineer, Product
Owner) is crew work, never an owner touch.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from minions.models.question import QuestionRecord, QuestionStatus

OWNER_ROLES = frozenset({"operator", "owner"})
NOT_A_TOUCH = frozenset(
    {QuestionStatus.WITHDRAWN, QuestionStatus.CANCELLED, QuestionStatus.DROPPED}
)

#: #826 r2 (Dot): each question is exactly one of these; the counts are kept
#: apart, never derived by subtraction.
TouchClass = Literal[
    "owner_answered",  # the owner answered it
    "owner_asked",  # put to the owner and delivered (emailed or escalated)
    "owner_undelivered",  # put to the owner but never sent: no owner effort yet
    "withdrawn",  # withdrawn, cancelled or dropped: history, not a touch
    "sprint_review",  # reported on its own
    "crew",  # the crew asked and answered itself
]


def answered_by_owner(q: QuestionRecord) -> bool:
    return (q.answered_by or "").strip().lower() in OWNER_ROLES


def classify(q: QuestionRecord) -> TouchClass:
    if (getattr(q, "kind", None) or "") == "sprint_review":
        return "sprint_review"
    if q.status in NOT_A_TOUCH:
        return "withdrawn"
    if q.status is QuestionStatus.ANSWERED and answered_by_owner(q):
        return "owner_answered"
    if (q.target_role or "").strip().lower() not in OWNER_ROLES:
        return "crew"
    delivered = (
        q.asked_at is not None
        or q.escalated_at is not None
        or q.status
        in (
            QuestionStatus.ASKED,
            QuestionStatus.ESCALATED,
            QuestionStatus.DECIDED,
        )
    )
    return "owner_asked" if delivered else "owner_undelivered"


def is_owner_touch(q: QuestionRecord) -> bool:
    """True when ``q`` took the owner's attention: the owner answered it, or
    it was delivered to them and still stands."""
    return classify(q) in ("owner_answered", "owner_asked")


def touch_counts(questions: Iterable[QuestionRecord]) -> dict[str, int]:
    counts = dict.fromkeys(
        (
            "owner_answered",
            "owner_asked",
            "owner_undelivered",
            "withdrawn",
            "sprint_review",
            "crew",
        ),
        0,
    )
    for q in questions:
        counts[classify(q)] += 1
    return counts


__all__ = [
    "NOT_A_TOUCH",
    "OWNER_ROLES",
    "answered_by_owner",
    "classify",
    "is_owner_touch",
    "touch_counts",
]
