"""Persistence for ``EngineerResult`` objects.

Today the engineer crew returns results in-memory only; the dashboard's
sprint board can't tell "approved decision waiting for engineer" from
"PR open" because the decision status is the same (``EXECUTED``) once the
PR is opened. This store closes that gap.

Phase 6 swap: replace JSON with the Neon Postgres engineer_runs table.
"""

from __future__ import annotations

import json
import logging
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from minions.crews.engineer import EngineerResult
from minions.crews.skip_reasons import classify_engineer_skip
from minions.crews.suite_counts import SuiteCounts

logger = logging.getLogger(__name__)

ReviewStatus = Literal[
    "not_started",
    "assigned",
    "reviewing",
    "changes_requested",
    "creator_responded",
    "crew_approved",
    "merge_attempted",
    "merge_blocked",
    "merged",
    "conflict_queued",
    "superseded",
]
ReviewerStatus = Literal["assigned", "commented", "approved", "changes_requested"]
ReviewerVerdict = Literal["approve", "request_changes", "comment"]


class PRReviewerAssignment(BaseModel):
    """One internal crew reviewer assigned to a PR."""

    role: str
    agent_id: str
    display_name: str
    status: ReviewerStatus = "assigned"
    verdict: ReviewerVerdict | None = None
    summary: str | None = None
    comment_posted_at: datetime | None = None
    # engineer-loop D2: an advisory pass (the peer, outside ``on`` mode) is
    # posted and recorded but does not count toward the merge.
    advisory: bool = False


class RulingReceipt(BaseModel):
    """One append-only ruling-application receipt (PR-A3b residuals).

    Keyed by the ORIGINAL question id (+ the run it was applied on):
    a later question's application appends a new receipt and NEVER
    overwrites an earlier one, so ``lead_decision_for_ruling`` for an
    older question always resolves to that question's own terminal
    result (routed / applied / waiting / denied), binding the exact
    scope (project, repo, PR number) and head it was decided on. A
    "routed" merge receipt is evidence the ruling was accepted into
    the crew-merge path only — it is NOT verified merge evidence."""

    question_id: str
    action: str | None = None
    head: str | None = None
    result: str
    at: datetime | None = None
    project: str | None = None
    repo: str | None = None
    pr_number: int | None = None


class EngineerRunRecord(BaseModel):
    """One persisted engineer run, keyed by decision_id (last write wins)."""

    decision_id: str
    task_id: str | None = None
    project: str
    # Set for tenant-project runs (from Manifest.tenant_id); None means the
    # founder. Two tenants can independently pick the same project display
    # name, so anything that groups runs by `project` alone (e.g.
    # distinct_open_pr_count) must also match on this.
    tenant_id: str | None = None
    completed_at: datetime
    pr_url: str | None = None
    pr_number: int | None = None
    branch_name: str | None = None
    files_changed: list[str] = Field(default_factory=list)
    files_rejected: list[str] = Field(default_factory=list)
    operator_comment_posted: bool = False
    skipped: bool = False
    skip_reason: str | None = None
    # crew-ships-end-to-end D5: the stable code for skip_reason
    # (crews/skip_reasons.py), so HQ and the sweeps count by code.
    skip_reason_code: str | None = None
    dry_run: bool = False

    # Populated by sync_pr_status — None until the first sync, then either
    # "open" / "merged" / "closed" with merged_at when merged.
    pr_state: str | None = None
    # The PR's real title on GitHub, refreshed by the same sync. HQ's PR
    # list shows this; without it the list fell back to the *decision's*
    # summary, so every PR one sprint decision opened wore the proposal's
    # title ("Sprint 0 proposal for …") instead of its own.
    pr_title: str | None = None
    merged_at: datetime | None = None
    last_synced_at: datetime | None = None
    # Why the last PR-state sync couldn't refresh this run, or None when it
    # did (#233). HQ shows it on the card so a stale PR state never looks
    # current.
    sync_error: str | None = None
    # One Source of Truth PR 5 task 1: GitHub's own review/check state for
    # the PR, refreshed by the same sync that refreshes pr_state (GitHub
    # owns review state; Minions owns approvals — the crew-local
    # review_status below is the crew's workflow state, not GitHub's).
    # None until a sync successfully reads them; HQ renders "No review
    # yet" only from a synced gh_review_state, never from absence.
    gh_review_state: str | None = None  # "approved" | "changes_requested" | "commented"
    gh_check_conclusion: str | None = None  # worst check-run conclusion, or "pending"
    # Review of #602: the standing change request behind gh_review_state, from
    # the same replayed review list: when it was submitted and on which
    # commit, plus the PR's head at sync time. HQ's stall clock and "a fix was
    # pushed since" read these, never a webhook delivery.
    gh_changes_requested_at: datetime | None = None
    gh_changes_requested_commit: str | None = None
    gh_head_sha: str | None = None
    # GitHub's updated_at for the PR as of the last applied sync result —
    # the result's version. A sync result older than this is stale and
    # must not overwrite the recorded state (out-of-order protection).
    pr_github_updated_at: datetime | None = None

    # Populated by the PR follow-up sweep.
    ci_conclusion: str | None = (
        None  # "success" / "failure" / "pending" / "none" (no CI configured, #318) / None
    )
    ci_last_checked_at: datetime | None = None
    followup_attempts: int = 0
    last_followup_at: datetime | None = None

    # crew-ships-end-to-end D4: repair-episode skip accounting, written
    # by the owner sweep via crews/skip_reasons.py. Skips count by stable
    # reason code; the episode's total + elapsed clocks persist across
    # non-skip attempts and clear only on resolution or explicit reset.
    last_skip_reason_code: str | None = None
    consecutive_identical_skips: int = 0
    skip_episode_total_attempts: int = 0
    skip_episode_first_at: datetime | None = None
    skip_episode_escalated_codes: list[str] = Field(default_factory=list)
    skip_episode_reason_history: list[str] = Field(default_factory=list)

    # #428: preflight profile adjustments in play for this run (steps
    # dropped as inapplicable to the project), rendered one per line.
    # Empty for runs that predate the field.
    preflight_adjustments: list[str] = Field(default_factory=list)
    # pr-claims-verification task 5 (D5): suite counts from the run's
    # preflight — base (unpatched tree) and head (patched tree). Either
    # may be None: unrecorded (no parseable summary, or the head counts
    # never parsed so no base pass was attempted). The merge recheck
    # (task 6) reads these; missing counts are a no-op there.
    suite_counts_base: SuiteCounts | None = None
    suite_counts_head: SuiteCounts | None = None
    # pr-claims-verification task 6 (D6): the head SHA those counts were
    # measured on. The merge recheck trusts the counts only when this
    # equals the SHA being merged; None (runs that predate the field)
    # or a mismatch makes the counts read as missing there.
    tested_sha: str | None = None
    # engineer-loop D1: the self-verification of the PR at this head SHA.
    verified_head_sha: str | None = None
    verification_ok: bool | None = None
    verification_contradictions: list[str] = Field(default_factory=list)
    # engineer-loop D5: in shadow mode, what the new gates would have blocked.
    shadow_would_block: str | None = None
    # engineer-loop D2: design questions raised on this PR, filed to the PE.
    design_question_ids: list[str] = Field(default_factory=list)
    design_answered_ids: list[str] = Field(default_factory=list)
    # engineer-loop D3: what the PR needs to merge, and what it waits on.
    requirements: list[dict[str, Any]] = Field(default_factory=list)
    waiting_on: str | None = None
    # engineer-conflicts D2/D3: the last conflict's analysis, and how it ended.
    conflict_analysis: str | None = None
    conflict_resolved_sha: str | None = None
    conflict_question_id: str | None = None

    # Set once the QA crew has posted a review comment on the PR.
    qa_review_posted_at: datetime | None = None

    # Populated by the PR review-loop sweep. This is the explicit state that the
    # Sprint Board should prefer over inferred reviewer status.
    review_status: ReviewStatus = "not_started"
    review_round: int = 0
    reviewers: list[PRReviewerAssignment] = Field(default_factory=list)
    review_started_at: datetime | None = None
    creator_response_posted_at: datetime | None = None
    crew_approved_at: datetime | None = None
    # The PR head SHA every reviewer approved. If the branch moves, the crew
    # reviews again (autonomy gate 5), so an approval never covers new code.
    reviewed_head_sha: str | None = None
    # "<head_sha>:<outcome>" of the last autonomy ledger entry, so an
    # unchanged PR is not written to the ledger on every sweep.
    autonomy_checked_key: str | None = None
    merge_attempted_at: datetime | None = None
    # crew-ships-end-to-end task 5 (D1): the consent read state behind the
    # last posture evaluation, "<source>:<state>" — saved / derived /
    # unreadable are distinct, so a fail-closed stop is auditable.
    consent_read_state: str | None = None
    merge_blocked_reason: str | None = None
    # The settings path that kept the merge for the owner (project-settings D3).
    merge_refused_by: str | None = None
    human_handoff_posted_at: datetime | None = None
    conflict_resolution_queued_at: datetime | None = None
    # "<head>:<base>" of the last merge the crew could not do, so it is not
    # retried (or paid for) until one side moves.
    conflict_blocked_key: str | None = None
    # Set once the model has resolved a conflict here: a person merges it.
    owner_must_merge: bool = False
    # PR-A3: hold provenance for ``owner_must_merge``. Stamped with the
    # escalation's question id when an escalation is created: a hold
    # standing while this marker names the live escalation is treated as
    # escalation-owned, and a routed merge ruling for THAT escalation may
    # clear it. Every independent setter of ``owner_must_merge`` (the
    # autonomy merge protocol's handed-to-owner path, conflict
    # resolution, a permit refusal in the review loop) clears this
    # marker, so an independent hold — uncertain merge outcome, conflict,
    # settings refusal — is never cleared by a ruling it did not come
    # from. None (older rows, independent holds) never clears.
    owner_must_merge_escalation_id: str | None = None
    # PR-A3b: separate durable provenance for an INDEPENDENT
    # ``owner_must_merge`` hold (uncertain merge outcome, conflict
    # resolution, permit refusal). Independent setters set this flag;
    # escalation marker setters never stamp over it (see
    # :func:`stamp_escalation_hold`), and a routed ruling never clears
    # a hold while it stands. It persists with the record, so the
    # provenance survives a restart.
    owner_must_merge_independent: bool = False
    # First-user test B3: an in-place repair (a fix or conflict decision run
    # against an existing PR's branch) saves its own run row with the same
    # pr_number. That row is a commit on the original PR, not a second PR:
    # this names the original run so sweeps and HQ count the PR once.
    repair_of_decision_id: str | None = None
    superseded_by_pr_url: str | None = None
    superseded_at: datetime | None = None

    # #169: why ``pr_url`` is not a PR on the project's manifest repo, when it
    # isn't. Set at save time; HQ neither counts nor trusts a flagged URL.
    pr_url_unverified: str | None = None

    # PR ownership — set at PR-open time, sticky for the PR's life. The
    # owner sweep dispatches THIS exact agent on every retry, so a single
    # accountable engineer ships the PR from open to merge regardless of
    # how many CI failures or conflicts happen in between.
    #
    # Legacy rows (created before this field shipped) default to the
    # canonical engineer seat. The first owner-sweep tick after rollout
    # backfills any None values via the same default.
    owner_agent_id: str | None = None
    # Set once the owner-sweep escalated this PR to the operator after
    # ``flow_control.max_retries_per_pr`` failed retries. Idempotent
    # gate: subsequent ticks see this and skip.
    escalated_question_id: str | None = None
    # Which version of the crew review's deterministic checks (claim check,
    # doc examples) produced ``reviewed_head_sha``'s verdict. An approval made
    # by older checks is reviewed again once (beta design rule 5).
    review_checks_version: int | None = None
    # beta R6: the escalation whose answer (owner's or crew's) the worker
    # has carried out, and how many extra repair rounds rulings granted.
    # The PR head when the fix loop escalated; a ruling is carried out only
    # while the PR is still at this head (beta design rule 5).
    escalated_at_head: str | None = None
    ruling_applied_question_id: str | None = None
    # beta R6: the merge ask whose answer was carried out (questions/
    # merge_answers.py), and the owner's written feedback, which the repair
    # plan quotes as binding.
    merge_answer_applied_question_id: str | None = None
    merge_answer_applied_at: datetime | None = None
    owner_feedback: str | None = None
    ruling_applied_action: str | None = None
    ruling_applied_at: datetime | None = None
    # PR-A3b: the IMMUTABLE application receipt for the last ruling
    # application pass over this run, written by ``apply_pr_rulings``
    # BEFORE it clears the escalation fields (``escalated_at_head`` is
    # mutable and cleared by a successful route, so it can never serve
    # as the receipt — the #716 success fixture had to stamp it by
    # hand). Scoped to one question: its id, the action, the head the
    # ruling was escalated at, and the result — "routed" (a merge
    # ruling routed into the crew-merge path), "applied" (another
    # action carried out), "waiting" / "denied" (cleared without
    # routing). ``lead_decision_for_ruling`` reads THIS receipt; a
    # waiting/denied receipt is never rewritten by a later escalation
    # setting ``escalated_at_head`` again, so a denied ruling can
    # never promote to applied.
    ruling_receipt_question_id: str | None = None
    ruling_receipt_action: str | None = None
    ruling_receipt_head: str | None = None
    ruling_receipt_result: str | None = None
    ruling_receipt_at: datetime | None = None
    # PR-A3b residuals: the APPEND-ONLY receipt log, keyed per original
    # question. The single-slot fields above remain as a legacy mirror
    # of the most recent receipt (pre-receipt rows and #723 tests read
    # them); the log is the authority — a later question's receipt is
    # appended, never written over an earlier question's.
    ruling_receipts: list[RulingReceipt] = Field(default_factory=list)
    rounds_granted_by_crew: int = 0
    # Repair B round 4 (Dot #760): escalation recovery. When the ruling
    # pass denied an escalation's question, the shared recovery helper
    # clears the escalation once so a fresh, pinned, scoped question can
    # be filed, and remembers the denied predecessor so that question may
    # take over the hold the predecessor's escalation created (and only
    # that one). Recoveries are bounded per PR head; past the bound the
    # PR is handed to the owner instead of being asked again.
    escalation_recovered_from: str | None = None
    escalation_recoveries: int = 0
    # Repair B round 4: one persisted owner-only handoff (action, PR URL,
    # head, reason, question, time). While it stands at the same head the
    # repair loops ask nothing more about this PR; a new head (the owner
    # acted) clears it.
    owner_action_handoff: dict[str, Any] | None = None
    # crew-ships-end-to-end D3: the dispatcher that most recently held
    # (or was recorded holding) this PR's repair lease, so a stand-down
    # names the holder on the record, not only in a sweep outcome.
    repair_lease_holder: str | None = None
    # Cached classification of the last failure observed by the owner
    # sweep, used to phrase the next prompt + the operator handoff.
    last_failure_kind: str | None = None  # "ci_failure" | "merge_conflict" | None

    # Work-order check receipts — two SEPARATE evaluations, two fields
    # (test-evidence fix, Dec 28; the post-merge sweep used to overwrite
    # the PR-time lines with its own, so the floor's "PR-time outcome"
    # silently became whichever evaluation ran last):
    # ``work_order_check_results`` is the PR-time evaluation, written
    # once by the engineer run (the claim gate's results, replaced by
    # the post-preflight re-evaluation with head test evidence when
    # preflight ran). ``work_order_post_merge_results`` is the
    # post-merge re-evaluation on main (work-orders-plan-gate task 7),
    # written by the post-deploy sweep. ``work_order_checked_key`` is
    # "<merge_sha>:pass" / "<merge_sha>:failed" once the post-merge
    # evaluation reached a terminal verdict for that merge (a pending
    # evaluation — checks unknown, no main test record yet — leaves it
    # unset so the next sweep re-checks).
    # ``work_order_failure_decision_id`` is the first owner-visible
    # failure Decision filed for this run, when one was (founder runs
    # only; tenant failures are recorded, not filed).
    work_order_check_results: list[str] = Field(default_factory=list)
    # Repair A round 2 (Dot, Dec 28): typed per-check receipts written by
    # the run (never parsed from text): exact check (kind, arg, text),
    # order revision, task and decision, status, tested SHA and tree.
    # The sprint floor credits a test-check pass only from one of these.
    work_order_check_receipts: list[dict[str, Any]] = Field(default_factory=list)
    # Repair A round 3: the run-level stamp written by the same
    # re-evaluation (tested SHA, tree, decision, task, project). The floor
    # binds every receipt to it, never to values inside the receipts.
    work_order_receipts_stamp: dict[str, Any] | None = None
    work_order_post_merge_results: list[str] = Field(default_factory=list)
    work_order_checked_key: str | None = None
    work_order_failure_decision_id: str | None = None
    # Repair A round 2: earlier failure Decision ids, kept as append-only
    # history when a later order revision is evaluated on its own merge.
    work_order_failure_history: list[str] = Field(default_factory=list)
    # Fair-rotation cursor for the post-merge sweep (Dot #747 point 5):
    # how many times this row has been evaluated while unresolved.
    # The sweep orders unresolved rows by fewest attempts, then oldest
    # merge, so no permanently pending row can starve the others.
    work_order_check_attempts: int = 0


def stamp_escalation_hold(record: EngineerRunRecord, question_id: str) -> bool:
    """Stamp the escalation-owned hold marker for ``question_id`` —
    ONLY at the actual creation of an escalation-owned hold (PR-A3b).

    A hold that already stands when the escalation is created is not
    the escalation's: it may be an independent hold (an uncertain
    merge outcome, a conflict, a permit refusal) that predates the
    escalation, and stamping the marker would relabel it so a later
    consent-covered ruling clears a hold it never owned (Dot's #716
    retest P0). So: never stamp while an independent hold stands
    (flag set, or a live ``owner_must_merge`` the marker does not
    already name as this escalation's). Returns whether the marker
    names ``question_id`` after the call."""
    if record.owner_must_merge_independent:
        return record.owner_must_merge_escalation_id == question_id
    if record.owner_must_merge and record.owner_must_merge_escalation_id != question_id:
        # Repair B round 4 (Dot): a fresh question filed after a denied
        # one takes over the hold its denied predecessor's escalation
        # created, and nothing else: the marker must name exactly the
        # recovered predecessor, that question must carry a denied
        # receipt on this run, and no independent hold may stand.
        pred = record.escalation_recovered_from
        if pred and record.owner_must_merge_escalation_id == pred and _denied_on(record, pred):
            record.owner_must_merge_escalation_id = question_id
            record.escalation_recovered_from = None
            return True
        return False
    record.owner_must_merge_escalation_id = question_id
    record.escalation_recovered_from = None
    return True


MAX_ESCALATION_RECOVERIES = 2


def _canonical_pr(url: str | None) -> tuple[str, int] | None:
    """(owner/repo lower-cased, number) of a canonical GitHub PR URL."""
    import re

    m = re.fullmatch(
        r"https://github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/pull/(\d+)/?", (url or "").strip()
    )
    if m is None:
        return None
    return f"{m.group(1)}/{m.group(2)}".lower(), int(m.group(3))


def _denial_proof(record: EngineerRunRecord, question_id: str) -> str:
    """Repair B round 5 (Dot): how a denial of ``question_id`` binds to
    this run. ``"exact"`` when a denied receipt names exactly this run's
    canonical project, repository and PR number (every field present and
    equal); ``"legacy"`` when a denied receipt for it exists but lacks
    that proof; ``"none"`` when there is no denied receipt, or the only
    ones name another project, repository or PR."""
    own = _canonical_pr(record.pr_url)
    found = "none"
    for r in record.ruling_receipts:
        if r.question_id != str(question_id) or r.result != "denied":
            continue
        if r.project is None or r.repo is None or r.pr_number is None or own is None:
            if (
                found == "none"
                and (r.project in (None, record.project))
                and (r.pr_number in (None, record.pr_number))
            ):
                found = "legacy"
            continue
        if (
            r.project == record.project
            and r.repo.strip().lower().removesuffix(".git") == own[0]
            and r.pr_number == own[1] == record.pr_number
        ):
            return "exact"
    return found


def _denied_on(record: EngineerRunRecord, question_id: str) -> bool:
    """Whether a denial of ``question_id`` provably binds to this run."""
    return _denial_proof(record, question_id) == "exact"


def owner_only_held(record: EngineerRunRecord, current_head: str | None = None) -> bool:
    """The one held predicate the crew merge paths read (repair B round 5,
    Dot): True while the owner must act, either through ``owner_must_merge``
    or an owner-only handoff (such as a close left to the owner). A handoff
    stops holding only when ``current_head`` is known and differs from the
    head it was made at; an unreadable head still holds. Read-only."""
    if record.owner_must_merge:
        return True
    handoff = record.owner_action_handoff
    if not handoff:
        return False
    head = handoff.get("head")
    return not (current_head and head and current_head != head)


def recover_denied_escalation(record: EngineerRunRecord, *, now: datetime | None = None) -> str:
    """The one bounded recovery both repair entry paths use (repair B
    round 4, Dot #760): the founder owner sweep and the hosted repair
    queue.

    An escalation whose question the ruling pass denied can never be
    answered into an action, so waiting on it would strand the PR.
    Returns ``"none"`` when the escalation is not denied (nothing
    changes). Otherwise only the escalation's own fields clear, the
    denied question is remembered as the predecessor, and the caller
    persists the record: ``"recovered"`` lets the producer file one
    fresh, pinned, scoped question; past ``MAX_ESCALATION_RECOVERIES``
    it returns ``"handoff"`` and records an owner-only handoff instead,
    so the PR is not asked about again at this head. Holds, leases,
    episodes and counters are never touched."""
    qid = record.escalated_question_id
    proof = _denial_proof(record, str(qid)) if qid else "none"
    if proof == "none":
        return "none"
    head = record.escalated_at_head
    if proof == "legacy":
        # Round 5 (Dot): a denial without proof of this run's exact PR
        # neither recovers into a fresh question nor lets one take over the
        # hold; the PR is left for the owner to resolve.
        record.escalated_question_id = None
        record.escalated_at_head = None
        record.owner_action_handoff = {
            "action": "answer",
            "pr_url": record.pr_url,
            "head": head,
            "question_id": str(qid),
            "reason": (
                f"the earlier question on {record.pr_url} was denied but its record "
                "does not prove which PR it was for; this PR is left for you"
            ),
            "at": (now or datetime.now(tz=UTC)).isoformat(),
        }
        return "handoff"
    record.escalation_recovered_from = str(qid)
    record.escalated_question_id = None
    record.escalated_at_head = None
    if record.escalation_recoveries >= MAX_ESCALATION_RECOVERIES:
        record.owner_action_handoff = {
            "action": "answer",
            "pr_url": record.pr_url,
            "head": head,
            "question_id": str(qid),
            "reason": (
                f"the crew could not get a usable answer after {record.escalation_recoveries} "
                f"fresh questions; {record.pr_url} is left for you"
            ),
            "at": (now or datetime.now(tz=UTC)).isoformat(),
        }
        return "handoff"
    record.escalation_recoveries += 1
    return "recovered"


def owner_handoff_state(record: EngineerRunRecord, current_head: str | None) -> str:
    """``"active"`` while an owner-only handoff stands at ``current_head``
    (or the head is unreadable), ``"cleared"`` when the PR moved since
    (the handoff and the recovery count clear; the caller persists),
    ``"none"`` when there is no handoff."""
    handoff = record.owner_action_handoff
    if not handoff:
        return "none"
    head = handoff.get("head")
    if not head and current_head:
        # A handoff made without a known head is pinned to the first
        # head read after it (the caller persists the record).
        handoff["head"] = current_head
        return "active"
    if current_head and head and current_head != head:
        record.owner_action_handoff = None
        record.escalation_recoveries = 0
        return "cleared"
    return "active"


def mark_independent_hold(record: EngineerRunRecord, reason: str | None) -> None:
    """Record an INDEPENDENT ``owner_must_merge`` hold (PR-A3b): the
    hold is set, its provenance flag stands, and any escalation marker
    is cleared, so no ruling application can clear this hold."""
    record.owner_must_merge = True
    record.owner_must_merge_independent = True
    record.owner_must_merge_escalation_id = None
    record.merge_blocked_reason = reason


def check_pr_url(result: EngineerResult, *, project: str, repo: str | None) -> str | None:
    """Flag a saved run whose PR URL isn't on the project's repo (#169).

    A dry run's ``pr_url`` is a summary, not a URL, so it isn't checked.
    """
    if result.dry_run:
        return None
    from minions.pr_url_check import pr_url_mismatch

    reason = pr_url_mismatch(result.pr_url, repo)
    if reason:
        logger.warning("engineer run for %s: %s", project, reason)
    return reason


class EngineerRunStore:
    """JSON file at ``data/local/engineer_runs.json`` keyed by decision_id."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load_all(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_all(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    def save(
        self,
        result: EngineerResult,
        *,
        project: str,
        tenant_id: str | None = None,
        repo: str | None = None,
    ) -> EngineerRunRecord:
        # Sticky-owner default: prefer the agent the engineer crew reported;
        # fall back to the canonical engineer seat so legacy callsites
        # (older test fixtures, replays) still get a non-None owner.
        owner = getattr(result, "owner_agent_id", None) or f"engineer@{project}"
        record = EngineerRunRecord(
            decision_id=result.decision_id,
            task_id=result.task_id,
            project=project,
            tenant_id=tenant_id,
            completed_at=datetime.now(tz=UTC),
            pr_url=result.pr_url,
            pr_number=result.pr_number,
            branch_name=result.branch_name,
            files_changed=list(result.files_changed),
            files_rejected=list(result.files_rejected),
            operator_comment_posted=result.operator_comment_posted,
            skipped=result.skipped,
            skip_reason=result.skip_reason,
            skip_reason_code=(
                classify_engineer_skip(result) if result.skipped else result.skip_reason_code
            ),
            dry_run=result.dry_run,
            owner_agent_id=owner,
            pr_url_unverified=check_pr_url(result, project=project, repo=repo),
            preflight_adjustments=list(getattr(result, "preflight_adjustments", None) or []),
            suite_counts_base=getattr(result, "suite_counts_base", None),
            suite_counts_head=getattr(result, "suite_counts_head", None),
            tested_sha=getattr(result, "tested_sha", None),
            # The claim gate's PR-time work-order results (work-orders-plan-gate
            # D5). The floor reads them to count a merged PR; without them
            # every merged PR with a work order counted as unchecked.
            work_order_check_results=list(getattr(result, "work_order_checks", None) or []),
            work_order_check_receipts=list(
                getattr(result, "work_order_check_receipts", None) or []
            ),
            work_order_receipts_stamp=getattr(result, "work_order_receipts_stamp", None),
        )
        all_data = self._load_all()
        all_data[result.decision_id] = record.model_dump(mode="json")
        self._save_all(all_data)
        self._capture_learning(record)
        return record

    def get(self, decision_id: str) -> EngineerRunRecord | None:
        raw = self._load_all().get(decision_id)
        if raw is None:
            return None
        return EngineerRunRecord.model_validate(raw)

    def list_all(self) -> list[EngineerRunRecord]:
        return [EngineerRunRecord.model_validate(v) for v in self._load_all().values()]

    def list_by_project(self, project: str) -> list[EngineerRunRecord]:
        return [r for r in self.list_all() if r.project == project]

    def update(self, record: EngineerRunRecord) -> EngineerRunRecord:
        """Replace the record for ``record.decision_id``. Use after sync."""
        all_data = self._load_all()
        all_data[record.decision_id] = record.model_dump(mode="json")
        self._save_all(all_data)
        self._capture_learning(record)
        return record

    def _capture_learning(self, record: EngineerRunRecord) -> None:
        with suppress(Exception):
            from minions.learning.capture import capture_engineer_run
            from minions.learning.store import AgentLearningStore

            capture_engineer_run(
                record,
                AgentLearningStore(self.path.parent / "agent_learning.json"),
            )
