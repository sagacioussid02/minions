"""The one place the crew merges a PR on its own (always-busy-crew task 8b).

Called only when every gate passed on the PR's current head SHA, in
``MINIONS_AUTONOMY=on``, for a project whose owner consented. The order is
fixed and is the point:

1. **Merge**, pinned to the reviewed head SHA, through the GitHub client's
   ``merge_pull_request``. That call does not bypass branch protection; if
   GitHub refuses, the PR is handed to the owner and the ledger says why.
   (With the D2 reservation store, the attempt is persisted in the store —
   ``mark_attempted`` — before the merge request is sent; that reservation
   record, not the ledger, is the write-ahead record.)
2. **Record the outcome in the ledger, from GitHub's state.** The ledger
   is a record, never a gate (ledger-truth fix): ``merge`` is written only
   after one inline re-read shows the PR merged, with the merge commit
   sha as evidence. A merge GitHub accepted but the re-read cannot
   confirm is recorded as ``merge_unverified`` with the reason — visible,
   and the merge machinery is never stalled by it. A refused merge is
   recorded once, as ``left_for_owner``, with the error. (This module
   previously wrote the ``merge`` row *before* merging, so a refused merge
   stood in the ledger as done — production row for ts-tally #3, which
   GitHub never merged.)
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


def _is_ambiguous(error: GitHubError) -> bool:
    """A lost/ambiguous merge response: no status (transport) or 5xx —
    GitHub may have accepted the merge while the response was lost."""
    return error.status_code is None or error.status_code >= 500


def reconcile_attempted_reservation(
    *,
    store: Any,
    github: Any,
    reservation: Any,
    settle_reads: int = 5,
    now: Callable[[], datetime] = lambda: datetime.now(tz=UTC),
) -> str:
    """Settle an attempted-but-unproven reservation from GitHub's state.

    Merged → the slot is consumed; proven unmerged (closed without
    merging) → released; still open/unreadable after the settling reads
    → the slot stays charged (``attempted``) and no contender can take
    it. An open read is never treated as proof the merge failed (D2)."""
    from minions.github.reconcile import settled_merge_state

    current = store.get(reservation.reservation_id) or reservation
    if current.state != "attempted":
        return str(current.state)
    reservation = current
    state = settled_merge_state(github, number=reservation.pr_number, reads=settle_reads)
    if state == "merged":
        store.consume(reservation.reservation_id, now=now())
        return "consumed"
    if state == "unmerged":
        store.release(
            reservation.reservation_id,
            reason="GitHub shows the PR closed without merging; the attempted merge did not land",
            now=now(),
        )
        return "released"
    return "attempted"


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
    # Task 6 (D2, blocker B2): the two-write protocol. All optional so
    # the pre-protocol call shape keeps working; the live caller in
    # __main__ passes the reservation store and the re-read callbacks.
    reservation_store: Any = None,
    daily_cap: int = 10,
    worker_token: str | None = None,
    stop_check: Callable[[str], str | None] | None = None,
    recheck: Callable[[], tuple[bool, str | None]] | None = None,
    settle_reads: int = 5,
) -> str:
    """Merge one PR that passed every gate. Returns ``merged`` or ``handed_to_owner``.

    With a ``reservation_store`` this runs the D2 two-write protocol:
    reserve the day's slot → mark ready → recheck → merge pinned to the
    reviewed SHA, with the attempt persisted before the merge request
    (write-ahead) and stop states re-read before each GitHub write.
    """
    sha = pr.head_sha
    number = rec.pr_number or 0
    undo = undo_line(rec.pr_url, rec.pr_number)
    reservation: Any = None

    def _handed(reason: str, *, release: bool = True) -> str:
        if reservation is not None and release:
            reservation_store.release(reservation.reservation_id, reason=reason, now=now())
        rec.owner_must_merge = True
        rec.owner_must_merge_escalation_id = (
            None  # PR-A3: an independent hold, not the escalation's
        )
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

    def _record_merge_verified(*, settled: bool = False) -> None:
        """Write the merge's ledger row from ONE inline re-read of the PR.

        GitHub showing the PR merged → outcome ``merge`` with the merge
        commit sha and the verification time as evidence. Anything else
        on the main path (the re-read failed, or it does not show the PR
        merged) → outcome ``merge_unverified`` with the reason: the merge
        machinery already acted on GitHub's answer and is never stalled
        by this record — the ledger states what was proven, nothing more.
        On the recovery path (``settled``) the merge was already proven
        by ``settled_merge_state``'s repeated reads, so the row is a
        merge row either way and the single re-read only fetches the
        commit sha. Never raises.
        """
        verified_at = now().isoformat()
        fresh: Any = None
        read_error: str | None = None
        try:
            fresh = github.get_pull_request(number)
        except Exception as e:  # noqa: BLE001 - an unreadable PR proves nothing
            read_error = f"{type(e).__name__}: {e}"[:200]
        if fresh is not None and getattr(fresh, "merged", False):
            record_activity(
                ledger_entry(
                    tenant_id=tenant_id, project=rec.project, decision_id=rec.decision_id,
                    pr_number=rec.pr_number, pr_url=rec.pr_url, head_sha=sha,
                    verdict=verdict, shadow=False, undo=undo, now=now(),
                    evidence={
                        "merge_commit_sha": getattr(fresh, "merge_commit_sha", None),
                        "verified_at": verified_at,
                    },
                )
            )  # fmt: skip
            return
        if settled:
            record_activity(
                ledger_entry(
                    tenant_id=tenant_id, project=rec.project, decision_id=rec.decision_id,
                    pr_number=rec.pr_number, pr_url=rec.pr_url, head_sha=sha,
                    verdict=verdict, shadow=False, undo=undo, now=now(),
                    evidence={
                        "merge_commit_sha": None,
                        "verified_at": verified_at,
                        "verified_via": "settled_merge_state",
                    },
                )
            )  # fmt: skip
            return
        detail = (
            f"the verification re-read failed ({read_error})"
            if read_error is not None
            else "the verification re-read does not show the PR merged "
            f"(state={getattr(fresh, 'state', None)!r})"
        )
        record_activity(
            ledger_entry(
                tenant_id=tenant_id, project=rec.project, decision_id=rec.decision_id,
                pr_number=rec.pr_number, pr_url=rec.pr_url, head_sha=sha,
                verdict=verdict, shadow=False, undo=undo, now=now(),
                outcome="merge_unverified",
                error=f"GitHub accepted the merge of PR #{number} but {detail}",
            )
        )  # fmt: skip

    def _stop_before(write: str) -> str | None:
        return stop_check(write) if stop_check is not None else None

    def _default_recheck() -> tuple[bool, str | None]:
        try:
            fresh = github.get_pull_request(number)
        except Exception:  # noqa: BLE001 - unreadable recheck fails closed
            return False, "the PR could not be re-read at the recheck after marking ready"
        if getattr(fresh, "merged", False) or str(getattr(fresh, "state", "")) == "closed":
            return False, "the PR is no longer open at the recheck after marking ready"
        if getattr(fresh, "head_sha", None) != sha:
            return False, (
                f"PR head moved after marking ready: reviewed {sha}, "
                f"current {getattr(fresh, 'head_sha', None)}"
            )
        check = getattr(github, "get_pr_check_status", None)
        if check is not None:
            try:
                conclusion, _ = check(number)
            except Exception:  # noqa: BLE001 - unreadable CI fails the recheck
                return False, "required CI could not be read at the recheck"
            if conclusion != "success":
                return (
                    False,
                    f"required CI at the head SHA is {conclusion or 'unknown'} at the recheck",
                )
        review_state = getattr(github, "get_pull_request_review_state", None)
        if review_state is not None:
            try:
                state = review_state(number)
            except Exception:  # noqa: BLE001 - unreadable approval fails closed
                return False, "the approval state could not be read at the recheck"
            if state == "changes_requested":
                return False, "a reviewer requested changes at the recheck after marking ready"
        if rec.reviewers and not all(r.status == "approved" for r in rec.reviewers):
            return False, "not every assigned reviewer still approves at the recheck"
        return True, None

    if reservation_store is not None:
        # D2 step 1: reserve the day's slot. The reservation record
        # decides the cap — not the after-the-fact merges-today count.
        token = worker_token or f"merge-{rec.decision_id}"
        claim = reservation_store.claim(
            project=rec.project,
            pr_number=number,
            holder_token=token,
            daily_cap=daily_cap,
            reviewed_head_sha=sha,
            now=now(),
        )
        if not claim.acquired:
            # The loser is NOT marked ready speculatively (D2).
            return _handed(claim.reason or "daily merge cap reached", release=False)
        reservation = claim.reservation
        if reservation.state == "attempted":
            # Recovery of a crashed/lost attempt: settle from GitHub
            # before any new write; never double-merge, never release
            # an unproven slot.
            settled = reconcile_attempted_reservation(
                store=reservation_store, github=github, reservation=reservation,
                settle_reads=settle_reads, now=now,
            )  # fmt: skip
            if settled == "consumed":
                pass  # fall through to the merged bookkeeping below
            elif settled == "attempted":
                return _handed(
                    "a previous merge attempt's outcome is still unproven; "
                    "the reserved slot stays charged until GitHub proves it",
                    release=False,
                )
            else:  # released: proven unmerged — start the protocol over
                claim = reservation_store.claim(
                    project=rec.project,
                    pr_number=number,
                    holder_token=token,
                    daily_cap=daily_cap,
                    reviewed_head_sha=sha,
                    now=now(),
                )
                if not claim.acquired:
                    return _handed(claim.reason or "daily merge cap reached", release=False)
                reservation = claim.reservation
                settled = ""
            if settled == "consumed":
                rec.pr_state = "merged"
                rec.merged_at = now()
                _record_merge_verified(settled=True)
                try:
                    notify(
                        f"[minions] The crew merged PR #{number} in {rec.project}",
                        _body(rec, verdict, sha),
                    )
                    set_notify_failed(False)
                except Exception:  # noqa: BLE001 - recorded, merges pause
                    logger.warning(
                        "autonomy notification failed for %s", rec.decision_id, exc_info=True
                    )
                    try:
                        set_notify_failed(True)
                    except Exception:  # noqa: BLE001
                        logger.warning("could not record the failed notification", exc_info=True)
                return "merged"

    # No ledger row yet: the ledger records the merge's outcome after the
    # fact, from GitHub's state (step 2 in the module docstring). The
    # write-ahead record for the attempt is the reservation store's
    # mark_attempted below; a refused merge is recorded once by _handed.

    if reservation_store is not None:
        # D2 step 2: mark ready — a separate GitHub write, gated by a
        # fresh stop-state read (D1: re-read before EACH write).
        stop = _stop_before("ready")
        if stop is not None:
            return _handed(stop)
        if getattr(pr, "draft", False):
            try:
                github.mark_pull_request_ready(number=number)
            except GitHubError as e:
                return _handed(f"marking PR #{number} ready failed: {str(e)[:240]}")
        # D2 step 3: recheck after ready — required CI + approval at the
        # head SHA, head still the reviewed SHA. Marking ready can start
        # new required checks; anything changed aborts and releases.
        ok, why = (recheck or _default_recheck)()
        if not ok:
            return _handed(why or "the recheck after marking ready failed")
        # D1: stop states are re-read immediately before the merge write.
        stop = _stop_before("merge")
        if stop is not None:
            return _handed(stop)
        # D2 step 4 (write-ahead): the attempt is persisted BEFORE the
        # merge request is sent. From here the slot stays charged until
        # GitHub proves the outcome; TTL no longer releases it.
        reservation_store.mark_attempted(reservation.reservation_id, now=now())

    # 1. Merge, pinned to the commit the crew reviewed.
    rec.merge_attempted_at = now()
    reason: str | None = None
    keep_slot_charged = False
    try:
        merged = github.merge_pull_request(
            number=number,
            commit_title=f"Merge PR #{number} (crew, all gates passed)",
            sha=sha,
        )
        if not merged:
            reason = "GitHub did not merge the PR"
    except GitHubError as e:
        # D4/D2 lost-response reconciliation, extended across the pair:
        # GitHub's state is read until it settles — an open read right
        # after the timeout is not proof the merge failed, and the
        # reservation stays charged throughout the settling reads.
        from minions.github.reconcile import settled_merge_state

        if reservation_store is not None:
            state = settled_merge_state(github, number=number, reads=settle_reads)
            if state == "merged":
                merged = True
            elif state == "unmerged":
                reason = str(e)[:300]
            elif _is_ambiguous(e):
                reason = (
                    f"merge response lost ({str(e)[:160]}); the outcome is unproven — "
                    "the reserved slot stays charged until GitHub proves it"
                )
                keep_slot_charged = True
            else:
                reason = str(e)[:300]
        else:
            from minions.github.reconcile import adopted_merge

            if adopted_merge(github, number=number):
                merged = True
            else:
                reason = str(e)[:300]
    if reason is not None:
        if reservation_store is not None:
            # A completed merge consumes the slot; an abort/refusal
            # releases it; an unproven attempt keeps it charged.
            return _handed(reason, release=not keep_slot_charged)
        # (pre-protocol path keeps its original bookkeeping below)
        rec.owner_must_merge = True
        rec.owner_must_merge_escalation_id = (
            None  # PR-A3: an independent hold, not the escalation's
        )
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

    if reservation_store is not None and reservation is not None:
        reservation_store.consume(reservation.reservation_id, now=now())
    rec.pr_state = "merged"
    rec.merged_at = now()

    # 2. Record the outcome in the ledger, verified by one inline re-read.
    #    An unverifiable merge still lands here as merge_unverified — the
    #    record never stalls the machinery above or below.
    _record_merge_verified()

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
