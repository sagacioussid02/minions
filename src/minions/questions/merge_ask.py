"""A merge-ready PR left for the owner is an ask, not a ledger row (beta design rule 4).

Dec 17-24: four crew-approved PRs with green CI waited on owners who were
never told. The autonomy pass wrote one ``autonomous_action`` row with
outcome ``left_for_owner`` and stopped: no PR comment, no email, nothing in
HQ's "needs you".

Now the review pass opens one owner question per PR head, of kind
``merge_pr``. The question sweep already does everything a wait on the owner
needs: it emails the owner at once (batched per workspace), reminds at 24h
and 72h, shows the question in HQ, and withdraws it when the PR merges or
closes. A merge ask is never judged by the PO or dropped at a deadline:
merging is the owner's call. A new head withdraws the old ask, because the
approval it reported no longer holds.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any, Protocol

from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.models.question import LIVE_STATUSES, QuestionRecord, QuestionStatus
from minions.questions.ask import NOTHING, ask

logger = logging.getLogger(__name__)

MERGE_ASK = "merge_pr"
CONTEXT_PREFIX = "merge-ready:"
# Gates that must pass for a PR to be ready for the owner to merge. The rest
# (autonomy mode, consent, settings, risk, budget, ...) are reasons the crew
# may not merge it itself, which is exactly when the owner is asked.
READY_GATES = frozenset({"ci", "reviewers_on_sha", "secret_scan"})


class _QuestionStore(Protocol):
    def list_all(self) -> list[QuestionRecord]: ...

    def save(self, record: QuestionRecord) -> Any: ...


def ready_for_owner(verdict: Any) -> bool:
    """True when the PR is built, reviewed on its head and green, and only
    the owner's own choices keep the crew from merging it."""
    gates = {g.name: g for g in getattr(verdict, "gates", [])}
    return all(name in gates and gates[name].passed for name in READY_GATES)


def changes_requested(rec: EngineerRunRecord, head_sha: str | None) -> bool:
    """A "Request changes" review on GitHub that this head hasn't answered.

    A PR someone asked to change isn't ready for the owner to merge, however
    green it is: the repair loop answers the review first. Once a commit is
    pushed after the request, the ask goes out, so the reviewer is told the
    changes are in.
    """
    if (getattr(rec, "gh_review_state", None) or "").lower() != "changes_requested":
        return False
    asked_on = getattr(rec, "gh_changes_requested_commit", None)
    if not asked_on or not head_sha:
        return True  # can't tell what the request covers: hold
    head = str(head_sha)
    return head.startswith(asked_on) or asked_on.startswith(head)


def merge_ask_blocker(rec: EngineerRunRecord, pr: Any, verdict: Any) -> str | None:
    """The precise prerequisite that keeps this PR from being merge-ready
    for the owner, or None when it is ready (PR-A3).

    Mirrors the checks the ordinary path (``__main__._ask_owner``) runs
    before filing a merge ask — changes requested on GitHub first, then
    the ready gates — and names the failed prerequisite from the checks'
    own outcomes: the gate's name and its recorded detail, never a
    generic "not ready"."""
    if changes_requested(rec, getattr(pr, "head_sha", None)):
        return "changes were requested on GitHub; the repair answers them first"
    if ready_for_owner(verdict):
        return None
    gates = {g.name: g for g in getattr(verdict, "gates", [])}
    failed: list[str] = []
    for name in sorted(READY_GATES):
        gate = gates.get(name)
        if gate is None:
            failed.append(f"{name} (no result recorded)")
        elif not gate.passed:
            detail = str(getattr(gate, "detail", "") or "").strip()
            failed.append(f"{name}: {detail}" if detail else name)
    return f"the PR is no longer ready to merge ({', '.join(failed)})"


def surface_merge_ask(
    rec: EngineerRunRecord,
    pr: Any,
    verdict: Any,
    *,
    store: _QuestionStore,
    comment: Callable[[int, str], None] | None = None,
    why_not_crew: str | None = None,
    now: datetime | None = None,
) -> QuestionRecord | None:
    """The ordinary path's merge-ask surface, with its prerequisites.

    Ready: the one merge ask is filed (``ensure_merge_ask``). Not ready:
    no "ready" ask is filed or left standing — any live ask is withdrawn
    with the failed prerequisite as its reason, and the same precise
    reason is written on the run record (``merge_blocked_reason``), the
    record the owner and crew read, so a PR the crew cleared but cannot
    hand over never goes silently unasked (PR-A3)."""
    blocker = merge_ask_blocker(rec, pr, verdict)
    if blocker is not None:
        withdraw_merge_asks(rec, store=store, reason=blocker)
        rec.merge_blocked_reason = blocker
        return None
    return ensure_merge_ask(
        rec, pr, store=store, comment=comment, why_not_crew=why_not_crew, now=now
    )


def withdraw_merge_asks(rec: EngineerRunRecord, *, store: _QuestionStore, reason: str) -> int:
    """Withdraw the live merge asks for ``rec``'s PR; it is no longer ready.

    A PR can stop being ready at the same head, for example when the crew
    reviews it again with newer checks. The owner should not be asked to
    merge what the crew no longer stands behind.
    """
    withdrawn = 0
    for q in store.list_all():
        if q.kind != MERGE_ASK or q.related_pr_url != rec.pr_url or q.status not in LIVE_STATUSES:
            continue
        q.status = QuestionStatus.WITHDRAWN
        q.withdrawn_reason = reason
        with suppress(Exception):
            store.save(q)
            withdrawn += 1
    return withdrawn


def ensure_merge_ask(
    rec: EngineerRunRecord,
    pr: Any,
    *,
    store: _QuestionStore,
    comment: Callable[[int, str], None] | None = None,
    why_not_crew: str | None = None,
    now: datetime | None = None,
) -> QuestionRecord | None:
    """Open (or keep) the one merge ask for ``rec``'s PR at ``pr.head_sha``.

    Idempotent: a live ask for the same head is returned as is. Live asks for
    an older head are withdrawn. Returns None when there is nothing to ask.
    """
    if rec.pr_url is None or rec.pr_number is None or not getattr(pr, "head_sha", None):
        return None
    head = str(pr.head_sha)
    now = now or datetime.now(tz=UTC)
    current: QuestionRecord | None = None
    for q in store.list_all():
        if q.kind != MERGE_ASK or q.related_pr_url != rec.pr_url or q.status not in LIVE_STATUSES:
            continue
        if q.context == f"{CONTEXT_PREFIX}{head}" and current is None:
            current = q
            continue
        q.status = QuestionStatus.WITHDRAWN
        q.withdrawn_reason = "the PR has a new head; the approval it reported no longer holds"
        with suppress(Exception):
            store.save(q)
    if current is not None:
        return current

    title = getattr(pr, "title", None) or f"PR #{rec.pr_number}"
    reason = why_not_crew or "your settings say you merge pull requests yourself"
    q = ask(
        project=rec.project,
        asker_role="crew",
        asker_agent_id=rec.owner_agent_id or f"crew@{rec.project}",
        question=(
            f'PR #{rec.pr_number} "{title}" is ready for you to merge. '
            f"The crew approved it at {head[:7]} and CI is green."
        ),
        why=(
            f"The crew can't merge it itself because {reason}. "
            "Until it merges, this work isn't shipped."
        ),
        default="It stays open, and the crew keeps working on other tasks.",
        blocks=NOTHING,
        context=f"{CONTEXT_PREFIX}{head}",
        related_pr_url=rec.pr_url,
        related_decision_id=rec.decision_id,
        authority="owner",
        created_at=now,
        kind=MERGE_ASK,
    )
    store.save(q)
    if comment is not None:
        try:
            comment(
                rec.pr_number,
                "✅ **Ready for you to merge**\n\n"
                f"The crew approved this PR at `{head[:12]}` and CI is green. "
                f"The crew can't merge it itself because {reason}. "
                "Merge it here or from HQ; a new push asks again.",
            )
            rec.human_handoff_posted_at = now
        except Exception:  # noqa: BLE001 - the question still reaches the owner
            logger.warning("could not post the ready-to-merge comment on %s", rec.pr_url)
    return q
