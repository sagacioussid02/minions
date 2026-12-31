"""After an autonomous merge: watch CI on the merge commit (always-busy-crew task 8c).

A crew merge is not finished when GitHub says "merged". This looks at the CI
on the merge commit of each crew merge from the last day, once it has finished:

* **green**: written to the ledger as ``post_merge_check``, nothing else.
* **red**: autonomy for the project freezes (``autonomy_frozen_at``), a
  **draft** revert PR is opened (never merged by the crew), the ledger records
  both, and the owner is told. Only the owner lifts the freeze.
* **still running**: looked at again on the next pass.
* **no CI at all, or the PR was never merged, or a day has passed**: recorded
  as ``unknown`` so it stops being waited on, and nothing is frozen on a guess.

The freeze is written before the revert is attempted, so a failed revert can
not leave autonomy running after a red merge.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from minions.activity import ActivityEntry

logger = logging.getLogger(__name__)

WATCH_WINDOW = timedelta(hours=24)
ACTION = "post_merge_check"


def _extra(e: ActivityEntry) -> dict[str, Any]:
    return e.extra or {}


def merges_to_check(events: Sequence[ActivityEntry], now: datetime) -> list[ActivityEntry]:
    """Crew merges inside the window with no post-merge result yet, oldest first."""
    checked = {e.decision_id for e in events if _extra(e).get("action") == ACTION}
    out = [
        e
        for e in events
        if e.event == "autonomous_action"
        and _extra(e).get("action") == "merge"
        and _extra(e).get("outcome") == "merge"
        and not _extra(e).get("shadow")
        and e.decision_id not in checked
        and now - e.timestamp <= WATCH_WINDOW
    ]
    return sorted(out, key=lambda e: e.timestamp)


def _entry(
    merge: ActivityEntry, outcome: str, extra: dict[str, Any], now: datetime
) -> ActivityEntry:
    return ActivityEntry(
        timestamp=now,
        event="autonomous_action",
        run_id=f"postmerge-{merge.decision_id}-{str(_extra(merge).get('head_sha') or '')[:12]}",
        crew="autonomy",
        project=merge.project,
        decision_id=merge.decision_id,
        agents=(),
        tenant_id=merge.tenant_id,
        extra={
            "action": ACTION,
            "outcome": outcome,
            "shadow": False,
            "pr_number": _extra(merge).get("pr_number"),
            "pr_url": _extra(merge).get("pr_url"),
            "head_sha": _extra(merge).get("head_sha"),
            **extra,
        },
    )


def watch_merges(
    *,
    events: Sequence[ActivityEntry],
    open_github: Callable[[str], Any],
    record_activity: Callable[[ActivityEntry], None],
    freeze: Callable[[str, str], Any],
    notify: Callable[[str, str], None],
    set_notify_failed: Callable[[bool], Any],
    now: datetime | None = None,
) -> dict[str, int]:
    """Check every crew merge still waiting on its CI result. Returns counts."""
    now = now or datetime.now(tz=UTC)
    counts = {"green": 0, "red": 0, "waiting": 0, "unknown": 0}
    for merge in merges_to_check(events, now):
        number = _extra(merge).get("pr_number")
        gh = None
        try:
            gh = open_github(merge.project)
            if gh is None or not isinstance(number, int):
                raise RuntimeError("no GitHub client or PR number")
            with gh:
                pr = gh.get_pull_request(number)
                if not pr.merged or not pr.merge_commit_sha:
                    record_activity(
                        _entry(merge, "unknown", {"detail": "the PR was not merged"}, now)
                    )
                    counts["unknown"] += 1
                    continue
                ci, details = gh.get_commit_check_status(pr.merge_commit_sha)
                if ci == "success":
                    record_activity(
                        _entry(merge, "ci_green", {"merge_commit": pr.merge_commit_sha}, now)
                    )
                    counts["green"] += 1
                elif ci == "failure":
                    _handle_red(
                        merge, pr, details, gh, record_activity, freeze, notify,
                        set_notify_failed, now,
                    )  # fmt: skip
                    counts["red"] += 1
                elif now - merge.timestamp > WATCH_WINDOW - timedelta(minutes=1):
                    record_activity(_entry(merge, "unknown", {"detail": "no CI result"}, now))
                    counts["unknown"] += 1
                else:
                    counts["waiting"] += 1  # pending or not reported yet: look again
        except Exception:  # noqa: BLE001 - an unreadable merge is looked at again next pass
            logger.warning("post-merge check failed for %s", merge.decision_id, exc_info=True)
            counts["waiting"] += 1
    return counts


def _handle_red(
    merge: ActivityEntry,
    pr: Any,
    details: str | None,
    gh: Any,
    record_activity: Callable[[ActivityEntry], None],
    freeze: Callable[[str, str], Any],
    notify: Callable[[str, str], None],
    set_notify_failed: Callable[[bool], Any],
    now: datetime,
) -> None:
    number = pr.number
    reason = f"CI went red on the merge commit of PR #{number}"
    # Freeze first: nothing below may leave autonomy running.
    freeze(merge.project, reason)

    revert_url: str | None = None
    revert_error: str | None = None
    try:
        if not pr.node_id:
            raise RuntimeError("GitHub gave no node id for the PR")
        revert_url = gh.open_draft_revert(
            pull_request_node_id=pr.node_id,
            title=f"Revert #{number}: CI went red after the crew merged it",
            body=(
                f"Minions: CI failed on the merge commit of #{number}, which the crew merged "
                "on its own. This draft reverts it. It is not merged automatically: merge it "
                "if you want the previous version back, or close it and fix forward."
                + (f"\n\nFailing check: {details}" if details else "")
            ),
        )
    except Exception as e:  # noqa: BLE001 - recorded; the freeze already stands
        revert_error = f"{type(e).__name__}: {e}"[:200]

    record_activity(
        _entry(
            merge,
            "ci_red",
            {
                "merge_commit": pr.merge_commit_sha,
                "details_url": details,
                "frozen": True,
                "revert_pr_url": revert_url,
                "revert_error": revert_error,
                "undo": revert_url or "Press Revert on the merged PR on GitHub.",
            },
            now,
        )
    )
    body = (
        f"CI went red on the merge commit of PR #{number} in {merge.project}, which the crew "
        "merged on its own.\n\n"
        "Autonomy for this project is frozen: the crew still reviews and reports, and will not "
        "merge until you lift the freeze on Home.\n\n"
        + (
            f"A draft revert PR is open for you to merge or close: {revert_url}"
            if revert_url
            else f"The draft revert PR could not be opened ({revert_error}). "
            "Press Revert on the merged PR on GitHub if you want it undone."
        )
        + (f"\n\nFailing check: {details}" if details else "")
    )
    try:
        notify(f"[minions] CI went red after the crew merged PR #{number}: autonomy frozen", body)
    except Exception:  # noqa: BLE001
        logger.warning("could not notify the owner of a red merge", exc_info=True)
        set_notify_failed(True)
