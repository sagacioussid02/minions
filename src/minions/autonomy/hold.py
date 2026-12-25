"""Hold a PR for the owner: the ``minions:needs-approval`` label + a comment.

This is the same hold the assertion guard (#620) applies in
``crews/engineer.py:_hold_for_changed_assertions`` — ensure the label,
add it, and comment naming why — shared here for the autonomy passes
(work-orders D6: a diff that crosses its order's NOT line is held).
Best effort: a failed hold is logged, never raised; the scope verdict
already keeps the PR from merging.
"""

from __future__ import annotations

import logging
from typing import Any

from minions.autonomy.gates import HOLD_LABEL

logger = logging.getLogger(__name__)


def hold_comment(violations: list[str]) -> str:
    lines = "\n".join(f"- `{v}`" for v in violations)
    return (
        "⏸️ **Held for your approval: this PR crosses its work order**\n\n"
        "The diff crosses a NOT line of the task's work order, so this pull "
        "request won't be merged automatically.\n\n"
        f"{lines}\n\n"
        "Merge it if crossing the order is intended, or request changes."
    )


def hold_pr(github: Any, number: int, violations: list[str]) -> None:
    """Label ``number`` with the hold label and comment naming the violations."""
    try:
        github.ensure_label(
            name=HOLD_LABEL, color="d93f0b", description="Waiting for the owner's approval"
        )
        github.add_labels(number=number, labels=[HOLD_LABEL])
        github.comment_on_pull_request(number=number, body=hold_comment(violations))
    except Exception:  # noqa: BLE001 - logged; the scope gate still blocks the merge
        logger.warning(
            "could not hold PR #%s for a work-order NOT violation", number, exc_info=True
        )


__all__ = ["hold_comment", "hold_pr"]
