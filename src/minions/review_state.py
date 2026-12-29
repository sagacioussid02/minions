"""GitHub's standing review state, computed one way everywhere.

First-user test follow-up (review of #602): review state had to be derived
from the full, ordered list of a PR's reviews, never from one webhook
delivery. A delayed or replayed delivery, a reviewer reversing themselves,
a second reviewer still asking for changes, a dismissal and a new head are
all only answerable from the whole list. Every writer of ``gh_review_state``
(the PR sync, the tenant repair queue) reads it through this module.

Pure functions over ``GitHubClient.list_pull_request_reviews`` rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DECISIVE = ("APPROVED", "CHANGES_REQUESTED")


def is_person(review: dict[str, Any]) -> bool:
    login = str(review.get("user") or "")
    return not (str(review.get("user_type") or "").lower() == "bot" or login.endswith("[bot]"))


@dataclass(frozen=True)
class ReviewSummary:
    """Each reviewer's standing review, and what it adds up to."""

    # "changes_requested" | "approved" | "commented" | None (no reviews)
    state: str | None
    # Standing change requests, oldest first (each reviewer's latest decisive
    # review, where that is CHANGES_REQUESTED and was not dismissed).
    change_requests: list[dict[str, Any]] = field(default_factory=list)

    @property
    def latest_request(self) -> dict[str, Any] | None:
        return self.change_requests[-1] if self.change_requests else None

    @property
    def requested_at(self) -> str | None:
        r = self.latest_request
        return str(r.get("submitted_at") or "") or None if r else None

    @property
    def requested_on_commit(self) -> str | None:
        r = self.latest_request
        return str(r.get("commit_id") or "") or None if r else None


def summarize_reviews(reviews: list[dict[str, Any]]) -> ReviewSummary:
    """Replay the reviews in submission order.

    * APPROVED / CHANGES_REQUESTED set the reviewer's standing review, so a
      reviewer who reverses themselves counts only by their latest;
    * DISMISSED clears that reviewer's standing review (a dismissed request
      no longer blocks, as on GitHub);
    * COMMENTED counts only for a reviewer with nothing decisive standing;
    * one reviewer's approval never hides another's standing request.
    """
    ordered = sorted(
        (r for r in reviews if str(r.get("state") or "").upper() != "PENDING"),
        key=lambda r: (str(r.get("submitted_at") or ""), str(r.get("id") or "")),
    )
    standing: dict[str, dict[str, Any]] = {}
    commented: set[str] = set()
    for r in ordered:
        state = str(r.get("state") or "").upper()
        user = str(r.get("user") or "")
        if state in DECISIVE:
            standing[user] = {**r, "state": state}
        elif state == "DISMISSED":
            # The dismissed review is this reviewer's latest decisive one.
            standing.pop(user, None)
        elif state == "COMMENTED":
            commented.add(user)
    requests = sorted(
        (r for r in standing.values() if r["state"] == "CHANGES_REQUESTED"),
        key=lambda r: str(r.get("submitted_at") or ""),
    )
    if requests:
        overall: str | None = "changes_requested"
    elif any(r["state"] == "APPROVED" for r in standing.values()):
        overall = "approved"
    elif commented:
        overall = "commented"
    else:
        overall = None
    return ReviewSummary(state=overall, change_requests=requests)


__all__ = ["ReviewSummary", "is_person", "summarize_reviews"]
