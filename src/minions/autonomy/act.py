"""The one place the crew merges a PR on its own (always-busy-crew task 8b).

Called only when every gate passed on the PR's current head SHA, in
``MINIONS_AUTONOMY=on``, for a project whose owner consented. The order is
fixed and is the point:

1. **Write the ledger event first**, with every gate and how to undo it. A
   merge with no record cannot happen.
2. **Merge**, pinned to the reviewed head SHA, through the GitHub client's
   ``merge_pull_request``. That call does not bypass branch protection; if
   GitHub refuses, the PR is handed to the owner and the ledger says why.
3. **Tell the owner.** If the notification fails, the failure is recorded on
   the project and further merges pause until one is delivered (gate 11).

Nothing here weakens the client's refusal to push to protected branches: this
module never pushes, it asks GitHub to merge an open PR.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from minions.activity import ActivityEntry
from minions.autonomy.gates import Verdict
from minions.autonomy.ledger import ledger_entry
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.github.client import GitHubError

logger = logging.getLogger(__name__)


def undo_line(pr_url: str | None, number: int | None) -> str:
    where = pr_url or (f"PR #{number}" if number else "the merged PR")
    return (
        f"Press Revert on {where} on GitHub, which opens a revert PR for you to merge. "
        "The crew never reverts on its own."
    )


def _body(rec: EngineerRunRecord, verdict: Verdict, sha: str | None) -> str:
    gates = "\n".join(
        f"  - {g.name}: {'passed' if g.passed else 'FAILED'} ({g.detail})" for g in verdict.gates
    )
    return (
        f"The crew merged PR #{rec.pr_number} in {rec.project} on its own.\n\n"
        f"{rec.pr_url or ''}\n"
        f"Risk: {verdict.effective_risk}. Head commit: {(sha or '')[:12]}.\n\n"
        f"Every gate, on that commit:\n{gates}\n\n"
        f"To undo: {undo_line(rec.pr_url, rec.pr_number)}"
    )


def merge_and_tell(
    *,
    tenant_id: str,
    rec: EngineerRunRecord,
    pr: Any,
    verdict: Verdict,
    github: Any,
    record_activity: Callable[[ActivityEntry], None],
    notify: Callable[[str, str], None],
    set_notify_failed: Callable[[bool], Any],
    now: Callable[[], datetime] = lambda: datetime.now(tz=UTC),
) -> str:
    """Merge one PR that passed every gate. Returns ``merged`` or ``handed_to_owner``."""
    sha = pr.head_sha
    number = rec.pr_number or 0
    undo = undo_line(rec.pr_url, rec.pr_number)

    # 1. Ledger first.
    record_activity(
        ledger_entry(
            tenant_id=tenant_id,
            project=rec.project,
            decision_id=rec.decision_id,
            pr_number=rec.pr_number,
            pr_url=rec.pr_url,
            head_sha=sha,
            verdict=verdict,
            shadow=False,
            undo=undo,
            now=now(),
        )
    )

    # 2. Merge, pinned to the commit the crew reviewed.
    rec.merge_attempted_at = now()
    reason: str | None = None
    try:
        merged = github.merge_pull_request(
            number=number,
            commit_title=f"Merge PR #{number} (crew, all gates passed)",
            sha=sha,
        )
        if not merged:
            reason = "GitHub did not merge the PR"
    except GitHubError as e:
        # D4 crash reconciliation (One Source of Truth PR 4): the merge
        # may have landed while its response was lost. GitHub is the
        # origin for PR facts — if it shows the PR merged, adopt that
        # outcome instead of reporting a blocked merge that happened.
        from minions.github.reconcile import adopted_merge

        if adopted_merge(github, number=number):
            merged = True
        else:
            reason = str(e)[:300]
    if reason is not None:
        rec.owner_must_merge = True
        rec.merge_blocked_reason = reason
        rec.review_status = "merge_blocked"
        record_activity(
            ledger_entry(
                tenant_id=tenant_id,
                project=rec.project,
                decision_id=rec.decision_id,
                pr_number=rec.pr_number,
                pr_url=rec.pr_url,
                head_sha=sha,
                verdict=verdict,
                shadow=False,
                run_suffix="-refused",
                error=reason,
                outcome="left_for_owner",
                now=now(),
            )
        )
        return "handed_to_owner"

    rec.pr_state = "merged"
    rec.merged_at = now()

    # 3. Tell the owner. A failure pauses further merges until one lands.
    try:
        notify(f"[minions] The crew merged PR #{number} in {rec.project}", _body(rec, verdict, sha))
        set_notify_failed(False)
    except Exception:  # noqa: BLE001 - recorded on the project, merges pause
        logger.warning("autonomy notification failed for %s", rec.decision_id, exc_info=True)
        try:
            set_notify_failed(True)
        except Exception:  # noqa: BLE001
            logger.warning("could not record the failed notification", exc_info=True)
    return "merged"
