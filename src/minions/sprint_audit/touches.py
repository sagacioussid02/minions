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

An owner touch is a question put to the owner that still stands:

* it was put to the owner (``target_role`` operator or owner), or the owner
  answered it;
* it was not withdrawn or cancelled (a withdrawn ask reported an approval
  that no longer holds, and the lead already excluded it);
* it is not the sprint review, which asks the owner about the sprint after
  it closes and is reported on its own (``sprint_review_state``).

A question the crew put to itself and answered (Principal Engineer, Product
Owner) is crew work, never an owner touch.
"""

from __future__ import annotations

from minions.models.question import QuestionRecord, QuestionStatus

OWNER_ROLES = frozenset({"operator", "owner"})
NOT_A_TOUCH = frozenset({QuestionStatus.WITHDRAWN, QuestionStatus.CANCELLED})


def answered_by_owner(q: QuestionRecord) -> bool:
    return (q.answered_by or "").strip().lower() in OWNER_ROLES


def is_owner_touch(q: QuestionRecord) -> bool:
    """True when ``q`` is a question put to the owner that still stands."""
    if q.status in NOT_A_TOUCH:
        return False
    if (getattr(q, "kind", None) or "") == "sprint_review":
        return False
    return (q.target_role or "").strip().lower() in OWNER_ROLES or answered_by_owner(q)


__all__ = ["NOT_A_TOUCH", "OWNER_ROLES", "answered_by_owner", "is_owner_touch"]
