"""PR owner sweep — sticky-owner cron that replaces the fix-Decision loop.

Walks every open minions-authored ``EngineerRunRecord`` and, when the PR
needs attention (CI failure or merge conflict), re-dispatches the
**original owner agent** in-place on the existing branch. No new Decision
Record is filed; ``record.followup_attempts`` is sticky to the PR. After
``manifest.flow_control.max_retries_per_pr`` failed retries the sweep
files exactly ONE Question Record to the operator and stops dispatching
that PR until the operator answers.

Skips burn budget too (crew-ships-end-to-end D4): a skipped retry is
counted by its stable reason code on the record's repair episode —
consecutive identical codes escalate at ``max_retries_per_pr``, and the
episode's total-attempt / elapsed ceilings (``skip_total_attempts_cap``
/ ``skip_elapsed_cap_hours``) escalate even when the reasons alternate.
A permanent refusal can no longer retry silently forever.

This is the durable fix for the runaway-loop class of failures (see the
demo_three incident 2026-05-20). Pairs with engineer preflight (which stops
broken PRs from opening in the first place).

Design parallels ``scheduled/execute_approved.py``:
* No CLI imports inside the entrypoint; ``open_github_client`` is injected.
* Per-record try/except so one bad PR doesn't abort the sweep.
* Hard cap on per-sweep dispatches so cron never blasts the whole queue.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from minions.approval.store import DecisionStore
from minions.budget import BudgetBreachError, assert_can_run_engineer
from minions.budget import evaluate as evaluate_budget
from minions.crews.branch_update import BranchUpdate, llm_resolver, update_branch_with_base
from minions.crews.engineer import EngineerResult, run_engineer_crew
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.crews.repair_lease import (
    DEFAULT_REPAIR_LEASE_TTL_SECONDS,
    RepairLeaseStore,
)
from minions.crews.skip_reasons import (
    AWAITING_OPERATOR,
    CONFLICT_UNCHANGED,
    PROJECT_NOT_ACTIVE,
    REPAIR_HEAD_MOVED,
    REPAIR_LEASED,
    RETRY_CAP_REACHED,
    SWEEP_CAP_REACHED,
    SkipEscalation,
    classify_engineer_skip,
    close_episode,
    note_attempt,
    note_skip,
)
from minions.models.manifest import Manifest, load_active_manifests
from minions.notify.base import Notifier

if TYPE_CHECKING:
    from minions.conflicts.analyze import ConflictAnalysis
    from minions.github.client import GitHubClient
    from minions.questions.store_factory import QuestionStoreLike

logger = logging.getLogger(__name__)


FailureKind = Literal["ci_failure", "merge_conflict", "review_changes_requested"]


# Sprint board PR 2: when crew reviewers request changes, the owner sweep
# now re-dispatches the original engineer on the SAME branch instead of
# the review loop filing a sibling "fix" Decision. This is the cap on
# how many in-place review-response rounds the owner runs before the
# review loop escalates to the operator via a Question Record.
MAX_REVIEW_ROUNDS_PER_PR = 2
OutcomeStatus = Literal["retried", "healthy", "escalated", "skipped", "throttled", "error"]
EngineerRunner = Callable[..., EngineerResult]
BranchUpdater = Callable[..., BranchUpdate]


class OwnerSweepOutcome(BaseModel):
    decision_id: str
    project: str
    pr_url: str | None = None
    owner_agent_id: str | None = None
    status: OutcomeStatus
    attempt: int | None = None
    failure_kind: FailureKind | None = None
    reason: str | None = None
    # crew-ships-end-to-end D5: the stable reason code for a skip
    # (crews/skip_reasons.py) — summaries count by code, never bare.
    reason_code: str | None = None
    question_id: str | None = None


class OwnerSweepReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[OwnerSweepOutcome] = Field(default_factory=list)

    @property
    def retried(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "retried")

    @property
    def escalated(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "escalated")

    @property
    def errored(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "error")

    @property
    def skipped(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "skipped")

    def skips_by_reason(self) -> dict[str, int]:
        """Skipped outcomes counted by stable reason code (D5)."""
        counts: dict[str, int] = {}
        for o in self.outcomes:
            if o.status == "skipped":
                code = o.reason_code or "unspecified"
                counts[code] = counts.get(code, 0) + 1
        return counts

    def skip_breakdown(self) -> str:
        """`` [code ×n, …]`` for summary lines, or "" when nothing skipped."""
        counts = self.skips_by_reason()
        if not counts:
            return ""
        return " [" + ", ".join(f"{code} ×{n}" for code, n in sorted(counts.items())) + "]"


# ---------------------------------------------------------------------------
# Pure helpers — easy to test, no IO.
# ---------------------------------------------------------------------------


def _is_owner_actionable(record: EngineerRunRecord) -> bool:
    """True iff this PR is one the owner sweep is responsible for.

    Closed/merged PRs are out. Records with no ``pr_number`` (skipped or
    pre-PR-open) are out. Branches without names are out (we'd have nothing
    to push onto).
    """
    if record.pr_number is None or record.branch_name is None:
        return False
    if record.dry_run or record.skipped:
        return False
    # An in-place repair's own run row is a commit on the original PR; the
    # original row is the one to act on (first-user test B3).
    if record.repair_of_decision_id is not None:
        return False
    # Tenant PRs are repaired by the tenant pr_review job
    # (fix_decision.queue_tenant_repairs). This sweep is the founder's.
    if record.tenant_id is not None:
        return False
    return record.pr_state not in ("merged", "closed")


def _classify_failure(
    ci_conclusion: str | None,
    merge_state: str | None,
    review_status: str | None = None,
) -> FailureKind | None:
    """Decide whether the PR needs a retry, and why.

    Returns ``None`` when the PR is healthy enough to leave to the standard
    review loop. Priority: merge_conflict > ci_failure > review_changes_requested.
    Reviewer feedback loses to harder failures because the engineer can't
    address feedback meaningfully on a branch that won't even merge or build.
    """
    if merge_state == "dirty":
        return "merge_conflict"
    if ci_conclusion == "failure":
        return "ci_failure"
    if review_status == "changes_requested":
        return "review_changes_requested"
    return None


def _resolve_owner(record: EngineerRunRecord, manifest: Manifest) -> str:
    """Sticky owner — never None. Legacy rows backfill to canonical seat."""
    return record.owner_agent_id or f"engineer@{manifest.name}"


# ---------------------------------------------------------------------------
# Sweep entrypoint.
# ---------------------------------------------------------------------------


def run_pr_owner_sweep(
    *,
    projects_dir: Path,
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    questions_store: QuestionStoreLike,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    notifier: Notifier,
    api_key: str | None = None,
    dry_run: bool = True,
    cost_log_path: Path | None = None,
    max_dispatches_per_sweep: int = 5,
    runner: EngineerRunner | None = None,
    branch_updater: BranchUpdater | None = None,
    repair_lease_store: RepairLeaseStore | None = None,
    repair_lease_ttl_seconds: int = DEFAULT_REPAIR_LEASE_TTL_SECONDS,
) -> OwnerSweepReport:
    """Re-dispatch the original owner against any actionable open PR.

    Never files a new Decision Record. Failures past the per-PR retry cap
    surface as ONE Question Record per PR, then stay quiet.
    """
    started = datetime.now(tz=UTC).isoformat()
    runner = runner or run_engineer_crew
    branch_updater = branch_updater or update_branch_with_base

    manifests = load_active_manifests(projects_dir)
    outcomes: list[OwnerSweepOutcome] = []
    dispatched = 0

    for record in engineer_runs_store.list_all():
        if not _is_owner_actionable(record):
            continue
        if dispatched >= max_dispatches_per_sweep:
            outcomes.append(
                OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="skipped",
                    reason=f"sweep cap reached ({max_dispatches_per_sweep})",
                    reason_code=SWEEP_CAP_REACHED,
                )
            )
            continue

        manifest = manifests.get(record.project)
        if manifest is None or manifest.source.kind != "github":
            outcomes.append(
                OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="skipped",
                    reason="project not active or not github-hosted",
                    reason_code=PROJECT_NOT_ACTIVE,
                )
            )
            continue

        outcome = _process_one(
            record=record,
            manifest=manifest,
            store=store,
            engineer_runs_store=engineer_runs_store,
            questions_store=questions_store,
            open_github_client=open_github_client,
            notifier=notifier,
            api_key=api_key,
            dry_run=dry_run,
            cost_log_path=cost_log_path,
            runner=runner,
            branch_updater=branch_updater,
            repair_lease_store=repair_lease_store,
            repair_lease_ttl_seconds=repair_lease_ttl_seconds,
        )
        outcomes.append(outcome)
        if outcome.status == "retried":
            dispatched += 1

    return OwnerSweepReport(
        started_at=started,
        finished_at=datetime.now(tz=UTC).isoformat(),
        outcomes=outcomes,
    )


def _process_one(
    *,
    record: EngineerRunRecord,
    manifest: Manifest,
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    questions_store: QuestionStoreLike,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    notifier: Notifier,
    api_key: str | None,
    dry_run: bool,
    cost_log_path: Path | None,
    runner: EngineerRunner,
    branch_updater: BranchUpdater,
    repair_lease_store: RepairLeaseStore | None = None,
    repair_lease_ttl_seconds: int = DEFAULT_REPAIR_LEASE_TTL_SECONDS,
) -> OwnerSweepOutcome:
    lease_token: str | None = None
    lease_repo: str | None = None

    def _release_lease() -> None:
        if repair_lease_store is not None and lease_token is not None and lease_repo is not None:
            with suppress(Exception):
                repair_lease_store.release(
                    lease_repo, record.pr_number or 0, holder_token=lease_token
                )

    github = open_github_client(manifest)
    if github is None:
        return OwnerSweepOutcome(
            decision_id=record.decision_id,
            project=record.project,
            pr_url=record.pr_url,
            status="error",
            reason="failed to open GitHub client",
        )

    try:
        with github:
            ci_conclusion, _ = github.get_pr_check_status(record.pr_number or 0)
            merge_state = github.get_pr_merge_state(record.pr_number or 0)
            failure = _classify_failure(ci_conclusion, merge_state, record.review_status)

            # Always persist the fresh CI snapshot so the dashboard sees it.
            record.ci_conclusion = ci_conclusion
            record.ci_last_checked_at = datetime.now(tz=UTC)

            # Round 4/5 (Dot): an owner-only handoff (a close left to the
            # owner, or a PR the crew could not get a usable answer on)
            # stands until the PR moves: nothing is asked again meanwhile,
            # and no conflict work mutates the branch (round 5).
            from minions.crews.engineer_runs_store import owner_handoff_state

            if record.owner_action_handoff:
                handoff = owner_handoff_state(record, _observed_head(github, record))
                with suppress(Exception):
                    engineer_runs_store.update(record)
                if handoff == "active":
                    return OwnerSweepOutcome(
                        decision_id=record.decision_id,
                        project=record.project,
                        pr_url=record.pr_url,
                        status="skipped",
                        reason=str(record.owner_action_handoff.get("reason") or "left to you"),
                        reason_code=AWAITING_OPERATOR,
                    )

            # A conflict is handled even after an escalation: keeping the
            # branch mergeable is useful whatever the owner decides.
            if failure == "merge_conflict":
                record.last_failure_kind = failure
                return _resolve_conflict(
                    record=record,
                    manifest=manifest,
                    github=github,
                    questions_store=questions_store,
                    engineer_runs_store=engineer_runs_store,
                    notifier=notifier,
                    api_key=api_key,
                    dry_run=dry_run,
                    cost_log_path=cost_log_path,
                    branch_updater=branch_updater,
                )

            # Repair B round 3 (Dot): an escalation whose question was
            # denied by the ruling pass (out of scope, stale, unpinned) can
            # never be answered into an action. Clear only the escalation's
            # own fields, once, so this sweep can file a fresh, pinned
            # question; holds, leases and counters stay as they are.
            # Round 4: the one shared, bounded recovery helper (the hosted
            # repair queue uses the same one).
            from minions.crews.engineer_runs_store import (
                owner_handoff_state,
                recover_denied_escalation,
            )

            if record.escalated_question_id is not None and (
                recover_denied_escalation(record) != "none"
            ):
                with suppress(Exception):
                    engineer_runs_store.update(record)
            # Already escalated to the operator — stay quiet until they answer.
            if record.escalated_question_id is not None:
                return OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="skipped",
                    question_id=record.escalated_question_id,
                    reason="awaiting operator answer on escalation",
                    reason_code=AWAITING_OPERATOR,
                )

            if failure is None:
                # Resolution: the PR healed, so the repair episode closes
                # and every skip clock clears (D4).
                close_episode(record)
                with suppress(Exception):
                    engineer_runs_store.update(record)
                return OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    owner_agent_id=_resolve_owner(record, manifest),
                    status="healthy",
                    reason=f"ci={ci_conclusion}, merge_state={merge_state}",
                )

            record.last_failure_kind = failure

            # Hit the cap → escalate to the operator and stop dispatching.
            cap = manifest.flow_control.max_retries_per_pr
            if record.followup_attempts >= cap:
                question_id = _escalate(
                    record=record,
                    manifest=manifest,
                    failure=failure,
                    questions_store=questions_store,
                    notifier=notifier,
                    dry_run=dry_run,
                    github=github,
                )
                if not dry_run:
                    record.escalated_question_id = question_id
                    # Repair B round 3 (Dot): pin the head this escalation
                    # was asked about, with the fresh question.
                    record.escalated_at_head = _observed_head(github, record)
                    # PR-A3b: stamp ONLY if this escalation creates the hold.
                    from minions.crews.engineer_runs_store import stamp_escalation_hold

                    stamp_escalation_hold(record, question_id)
                    with suppress(Exception):
                        engineer_runs_store.update(record)
                return OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    owner_agent_id=_resolve_owner(record, manifest),
                    status="escalated",
                    attempt=record.followup_attempts,
                    failure_kind=failure,
                    question_id=question_id,
                    reason=f"reached max_retries_per_pr={cap}",
                    reason_code=RETRY_CAP_REACHED,
                )

            decision = store.get(record.decision_id)
            if decision is None:
                return OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="error",
                    reason="original Decision not found in store",
                )

            if dry_run:
                return OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    owner_agent_id=_resolve_owner(record, manifest),
                    status="retried",
                    attempt=record.followup_attempts + 1,
                    failure_kind=failure,
                    reason="dry-run — would re-dispatch owner",
                )

            # crew-ships-end-to-end D3: the in-place repair runs under
            # the one repair lease per (repo, PR), shared with the
            # tenant fix-decision path. A live holder means this sweep
            # stands down and records the holder — no second repair,
            # even if the PR's head has moved since the lease was taken.
            if repair_lease_store is not None:
                from uuid import uuid4

                lease_repo = manifest.source.repo or record.project
                current_head: str | None = None
                with suppress(Exception):
                    pr = github.get_pull_request(record.pr_number or 0)
                    current_head = pr.head_sha
                lease_token = f"pr_owner_sweep:{uuid4().hex}"
                acquisition = repair_lease_store.acquire(
                    repo=lease_repo,
                    pr_number=record.pr_number or 0,
                    holder="pr_owner_sweep",
                    holder_token=lease_token,
                    reviewed_head_sha=record.reviewed_head_sha,
                    current_head_sha=current_head,
                    ttl_seconds=repair_lease_ttl_seconds,
                )
                if not acquisition.acquired:
                    holder = acquisition.held_by or "unknown"
                    record.repair_lease_holder = holder
                    with suppress(Exception):
                        engineer_runs_store.update(record)
                    lease_token = None
                    return OwnerSweepOutcome(
                        decision_id=record.decision_id,
                        project=record.project,
                        pr_url=record.pr_url,
                        owner_agent_id=_resolve_owner(record, manifest),
                        status="skipped",
                        attempt=record.followup_attempts,
                        failure_kind=failure,
                        reason=f"repair already leased by {holder}",
                        reason_code=REPAIR_LEASED,
                    )
                record.repair_lease_holder = "pr_owner_sweep"
                # Revalidate before the repair runs: a review-response
                # repair is based on the reviewed head; if the head has
                # moved since, stop and re-evaluate instead of repairing
                # a stale base.
                if (
                    failure == "review_changes_requested"
                    and record.reviewed_head_sha
                    and current_head
                    and current_head != record.reviewed_head_sha
                ):
                    _release_lease()
                    lease_token = None
                    return OwnerSweepOutcome(
                        decision_id=record.decision_id,
                        project=record.project,
                        pr_url=record.pr_url,
                        owner_agent_id=_resolve_owner(record, manifest),
                        status="skipped",
                        attempt=record.followup_attempts,
                        failure_kind=failure,
                        reason=(
                            "PR head moved since the review "
                            f"({record.reviewed_head_sha} -> {current_head}); "
                            "repair stopped for re-evaluation"
                        ),
                        reason_code=REPAIR_HEAD_MOVED,
                    )

            try:
                result = runner(
                    decision,
                    manifest,
                    github=github,
                    dry_run=False,
                    api_key=api_key,
                    cost_log_path=cost_log_path,
                    target_branch=record.branch_name,
                    existing_pr_number=record.pr_number,
                    retry_attempt=record.followup_attempts + 1,
                    is_review_response=(failure == "review_changes_requested"),
                )
            except BudgetBreachError as e:
                _release_lease()
                return OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="throttled",
                    reason=str(e),
                )

            if result.skipped:
                # D4: a skip burns episode budget by reason code. Real
                # attempts still count on followup_attempts alone; skips
                # count on the repair episode, whose ceilings escalate
                # where the old contract retried forever.
                code = classify_engineer_skip(result)
                escalation = note_skip(
                    record,
                    code,
                    now=datetime.now(tz=UTC),
                    max_consecutive=cap,
                    max_total_attempts=manifest.flow_control.skip_total_attempts_cap,
                    max_elapsed=timedelta(hours=manifest.flow_control.skip_elapsed_cap_hours),
                )
                with suppress(Exception):
                    engineer_runs_store.update(record)
                if escalation is not None:
                    question_id = _escalate_skip(
                        record=record,
                        manifest=manifest,
                        failure=failure,
                        escalation=escalation,
                        skip_reason=result.skip_reason,
                        questions_store=questions_store,
                        notifier=notifier,
                        dry_run=dry_run,
                        github=github,
                    )
                    if not dry_run:
                        record.escalated_question_id = question_id
                        # Repair B round 3: pin the observed head as well.
                        record.escalated_at_head = _observed_head(github, record)
                        # PR-A3b: stamp ONLY if this escalation creates the hold.
                        from minions.crews.engineer_runs_store import stamp_escalation_hold

                        stamp_escalation_hold(record, question_id)
                        with suppress(Exception):
                            engineer_runs_store.update(record)
                    _release_lease()
                    return OwnerSweepOutcome(
                        decision_id=record.decision_id,
                        project=record.project,
                        pr_url=record.pr_url,
                        owner_agent_id=_resolve_owner(record, manifest),
                        status="escalated",
                        attempt=record.followup_attempts,
                        failure_kind=failure,
                        question_id=question_id,
                        reason=(
                            f"skip episode escalated ({escalation.trigger}): "
                            f"{result.skip_reason or code}"
                        ),
                        reason_code=code,
                    )
                with suppress(Exception):
                    github.comment_on_pull_request(
                        number=record.pr_number or 0,
                        body=_retry_comment(record, failure, result, cap),
                    )
                _release_lease()
                return OwnerSweepOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    owner_agent_id=_resolve_owner(record, manifest),
                    status="skipped",
                    attempt=record.followup_attempts,
                    failure_kind=failure,
                    reason=result.skip_reason,
                    reason_code=code,
                )

            # Only count REAL attempts on the per-PR retry budget.
            record.followup_attempts += 1
            record.last_followup_at = datetime.now(tz=UTC)
            # A real attempt closes the skip episode (its dedupe and
            # consecutive counter reset) but keeps the episode's total
            # and elapsed clocks (D4).
            note_attempt(record)

            with suppress(Exception):
                engineer_runs_store.update(record)

            with suppress(Exception):
                github.comment_on_pull_request(
                    number=record.pr_number or 0,
                    body=_retry_comment(record, failure, result, cap),
                )

            _release_lease()
            return OwnerSweepOutcome(
                decision_id=record.decision_id,
                project=record.project,
                pr_url=record.pr_url,
                owner_agent_id=_resolve_owner(record, manifest),
                status="retried",
                attempt=record.followup_attempts,
                failure_kind=failure,
            )
    except Exception as e:  # noqa: BLE001 — per-record isolation
        _release_lease()
        return OwnerSweepOutcome(
            decision_id=record.decision_id,
            project=record.project,
            pr_url=record.pr_url,
            status="error",
            reason=f"{type(e).__name__}: {e}",
        )


def _resolve_conflict(
    *,
    record: EngineerRunRecord,
    manifest: Manifest,
    github: GitHubClient,
    engineer_runs_store: EngineerRunStore,
    notifier: Notifier,
    api_key: str | None,
    dry_run: bool,
    cost_log_path: Path | None,
    branch_updater: BranchUpdater,
    questions_store: QuestionStoreLike | None = None,
) -> OwnerSweepOutcome:
    """Merge the default branch into the PR, or tell the owner why not. Either
    way the PR says what conflicted, why, and what resolving it solves
    (engineer-conflicts D2, D3)."""

    def outcome(
        status: OutcomeStatus, reason: str | None, reason_code: str | None = None
    ) -> OwnerSweepOutcome:
        return OwnerSweepOutcome(
            decision_id=record.decision_id,
            project=record.project,
            pr_url=record.pr_url,
            owner_agent_id=_resolve_owner(record, manifest),
            status=status,
            failure_kind="merge_conflict",
            reason=reason,
            reason_code=reason_code,
        )

    branch = record.branch_name or ""
    preview = branch_updater(github, branch=branch, decision_id=record.decision_id, dry_run=True)
    if dry_run:
        return outcome("retried", f"dry-run — would merge {preview.base} into the branch")
    if preview.key == record.conflict_blocked_key:
        return outcome(
            "skipped",
            "could not merge before and nothing has changed since",
            reason_code=CONFLICT_UNCHANGED,
        )

    resolver = None
    if api_key and preview.resolved_files:
        try:
            assert_can_run_engineer(evaluate_budget(manifest, cost_log_path=cost_log_path))
        except BudgetBreachError as e:
            return outcome("throttled", str(e))
        resolver = llm_resolver(record=record, api_key=api_key)

    update = branch_updater(
        github, branch=branch, decision_id=record.decision_id, resolver=resolver
    )
    if update.status == "up_to_date":
        return outcome("healthy", "already up to date; GitHub has not recomputed yet")

    from minions.conflicts.analyze import gather

    analysis = gather(github, update)
    record.conflict_analysis = analysis.render() if analysis else None

    if update.status == "needs_owner":
        record.conflict_blocked_key = update.key
        body = (
            f"🚨 **The crew could not merge `{update.base}` into this PR**\n\n"
            f"{update.reason}.\n\n"
            "Nothing was pushed. Your choices: fix the conflict yourself, or "
            "close this PR and the work goes back into planning."
        )
        if analysis is not None:
            body += "\n\n" + analysis.render()
        if questions_store is not None:
            record.conflict_question_id = _ask_about_conflict(
                record, update.reason, analysis, questions_store
            )
        with suppress(Exception):
            github.comment_on_pull_request(number=record.pr_number or 0, body=body)
        with suppress(Exception):
            notifier.notify_text(
                subject=f"[minions] {record.project}: a PR needs you",
                body=f"{record.pr_url}\n\n{body}",
            )
        engineer_runs_store.update(record)
        return outcome("escalated", update.reason)

    # New commit: earlier reviews were of different code.
    record.conflict_blocked_key = None
    record.conflict_resolution_queued_at = None
    record.reviewers = []
    record.review_status = "not_started"
    record.crew_approved_at = None
    record.merge_attempted_at = None
    record.last_followup_at = datetime.now(tz=UTC)
    engineer_runs_store.update(record)

    body = f"🤖 **Merged `{update.base}` into this PR.** The conflict is gone."
    if analysis is not None:
        record.conflict_resolved_sha = update.commit_sha or update.key
        engineer_runs_store.update(record)
        body += "\n\n" + analysis.render()
    if update.resolved_files:
        # PR-A3b: a conflict hold is independent, with its own provenance.
        from minions.crews.engineer_runs_store import mark_independent_hold

        mark_independent_hold(record, record.merge_blocked_reason)
        engineer_runs_store.update(record)
        files = "\n".join(f"- `{f}`" for f in update.resolved_files)
        body += f"\n\nBoth sides had changed these, so please look them over and merge it yourself:\n{files}"
        with suppress(Exception):
            github.add_labels(number=record.pr_number or 0, labels=["minions:needs-approval"])
    with suppress(Exception):
        github.comment_on_pull_request(number=record.pr_number or 0, body=body)
    return outcome("retried", f"merged {update.base} into the branch")


def _ask_about_conflict(
    record: EngineerRunRecord,
    reason: str | None,
    analysis: ConflictAnalysis | None,
    questions_store: QuestionStoreLike,
) -> str | None:
    """The owner's question for a conflict the crew could not resolve, carrying
    the analysis (engineer-conflicts D3). Never breaks the sweep."""
    from minions.questions.ask import ask, blocks_pr

    why = analysis.what() + " " + analysis.why() if analysis else ""
    try:
        q = ask(
            project=record.project,
            asker_role="pr_owner_sweep",
            asker_agent_id=record.owner_agent_id,
            question=(
                "This PR conflicts with main and the crew could not resolve it safely. "
                "Resolve it yourself, or close it?"
            ),
            why=(why.strip() or "The crew could not merge main into the PR.")
            + (f" It stopped because {reason}." if reason else ""),
            default=(
                "The PR stays open and does not merge; the Product Owner decides at the "
                "deadline whether to close it"
            ),
            blocks=blocks_pr(record.pr_url or ""),
            context=analysis.render() if analysis else reason,
            related_pr_url=record.pr_url,
            related_decision_id=record.decision_id,
        )
        questions_store.save(q)
    except Exception:  # noqa: BLE001
        logger.warning("could not file the conflict question", exc_info=True)
        return None
    return str(q.id)


# ---------------------------------------------------------------------------
# Escalation + PR comments.
# ---------------------------------------------------------------------------


def _escalate(
    *,
    record: EngineerRunRecord,
    manifest: Manifest,
    failure: FailureKind,
    questions_store: QuestionStoreLike,
    notifier: Notifier,
    dry_run: bool,
    github: GitHubClient,
) -> str:
    """File ONE Question Record + post the handoff comment on the PR."""
    owner = _resolve_owner(record, manifest)
    from minions.questions.ask import ask, blocks_pr

    question = ask(
        project=record.project,
        asker_role="pr_owner_sweep",
        why=(
            f"The PR's engineer has used all {manifest.flow_control.max_retries_per_pr} "
            "attempts to fix it; the crew will not try again on its own."
        ),
        default=(
            "Nothing merges. The PR stays open, the Product Owner decides at the deadline "
            "what to do with it, and you're told."
        ),
        blocks=blocks_pr(record.pr_url or ""),
        question=(
            f"PR {record.pr_url} ({failure}) — owner {owner} hit "
            f"max_retries_per_pr={manifest.flow_control.max_retries_per_pr}. "
            "Operator action required."
        ),
        context=(
            f"Branch: {record.branch_name}\n"
            f"Owner: {owner}\n"
            f"Failure kind: {failure}\n"
            f"Last CI conclusion: {record.ci_conclusion}\n"
            f"Followup attempts: {record.followup_attempts}\n"
            f"Last followup at: {record.last_followup_at}\n\n"
            "Reply with one of:\n"
            "  - another round: reset the repair counters for one more automatic fix\n"
            "  - close it: close the PR and let the next sprint replan\n"
            "  - leave it: keep it open; you merge or fix it yourself"
        ),
        related_decision_id=None,
        related_pr_url=record.pr_url,
        escalate=f"reached max_retries_per_pr after {failure}",
    )
    if dry_run:
        # Don't write or notify; report what we WOULD have done.
        return str(question.id)

    with suppress(Exception):
        questions_store.save(question)
    with suppress(Exception):
        github.comment_on_pull_request(
            number=record.pr_number or 0,
            body=_handoff_comment(record, failure, owner, str(question.id)),
        )
    with suppress(Exception):
        notifier.notify_text(
            subject=f"[minions] PR escalation: {record.project} — {failure}",
            body=question.question + "\n\n" + (question.context or ""),
        )
    return str(question.id)


def _escalate_skip(
    *,
    record: EngineerRunRecord,
    manifest: Manifest,
    failure: FailureKind,
    escalation: SkipEscalation,
    skip_reason: str | None,
    questions_store: QuestionStoreLike,
    notifier: Notifier,
    dry_run: bool,
    github: GitHubClient,
) -> str:
    """File ONE Question Record for a skip episode that hit a ceiling (D4).

    The question carries the full reason history, so the operator sees
    WHY the loop stopped — the permanent refusal the old contract would
    have retried silently forever.
    """
    owner = _resolve_owner(record, manifest)
    from minions.questions.ask import ask, blocks_pr

    trigger_text = {
        "identical_cap": (
            f"the same reason code {escalation.code!r} on "
            f"{escalation.consecutive} consecutive sweeps "
            f"(max_retries_per_pr={manifest.flow_control.max_retries_per_pr})"
        ),
        "total_ceiling": (
            f"{escalation.total_attempts} total skips in this repair episode "
            f"(skip_total_attempts_cap="
            f"{manifest.flow_control.skip_total_attempts_cap})"
        ),
        "elapsed_ceiling": (
            f"a repair episode open since {escalation.first_at.isoformat()} "
            f"(skip_elapsed_cap_hours={manifest.flow_control.skip_elapsed_cap_hours})"
        ),
    }[escalation.trigger]
    history = ", ".join(record.skip_episode_reason_history) or escalation.code
    question = ask(
        project=record.project,
        asker_role="pr_owner_sweep",
        why=(
            "The engineer crew keeps skipping this PR's repair instead of "
            "attempting it, and the bounded-retry contract stops the loop "
            "here rather than retrying silently."
        ),
        default=(
            "Nothing merges. The PR stays open, the Product Owner decides at the deadline "
            "what to do with it, and you're told."
        ),
        blocks=blocks_pr(record.pr_url or ""),
        question=(
            f"PR {record.pr_url} ({failure}) — owner {owner}: the repair loop "
            f"escalated after {trigger_text}. Operator action required."
        ),
        context=(
            f"Branch: {record.branch_name}\n"
            f"Owner: {owner}\n"
            f"Failure kind: {failure}\n"
            f"Last skip reason code: {escalation.code}\n"
            f"Last skip reason: {skip_reason}\n"
            f"Consecutive identical skips: {escalation.consecutive}\n"
            f"Episode total skips: {escalation.total_attempts}\n"
            f"Episode first skip at: {escalation.first_at.isoformat()}\n"
            f"Reason history: {history}\n\n"
            "Suggested actions:\n"
            "  - fix the cause named by the reason code, or close the PR\n"
            "  - extend the flow_control skip ceilings and re-run "
            "`minions cron pr-owner-sweep`"
        ),
        related_decision_id=None,
        related_pr_url=record.pr_url,
        escalate=f"skip episode {escalation.trigger} after {escalation.code}",
    )
    if dry_run:
        return str(question.id)

    with suppress(Exception):
        questions_store.save(question)
    with suppress(Exception):
        github.comment_on_pull_request(
            number=record.pr_number or 0,
            body=_handoff_comment(
                record,
                failure,
                owner,
                str(question.id),
                limit_label=f"the skip ceiling ({escalation.trigger})",
            ),
        )
    with suppress(Exception):
        notifier.notify_text(
            subject=f"[minions] PR skip escalation: {record.project} — {escalation.code}",
            body=question.question + "\n\n" + (question.context or ""),
        )
    return str(question.id)


def _retry_comment(
    record: EngineerRunRecord,
    failure: FailureKind,
    result: EngineerResult,
    cap: int,
) -> str:
    n = record.followup_attempts
    head = (
        f"🤖 **PR owner sweep — retry #{n}/{cap}**\n\n"
        f"Owner: `{record.owner_agent_id or 'engineer'}`\n"
        f"Failure: `{failure}`\n"
    )
    if result.skipped:
        code = classify_engineer_skip(result)
        return head + (
            f"\nThe engineer crew skipped this retry: {result.skip_reason} "
            f"(reason code `{code}` — identical-skip "
            f"{record.consecutive_identical_skips}/{cap} in this repair "
            "episode; at the cap the sweep escalates instead of retrying)."
        )
    return head + (
        "\nA fix commit has been pushed to this branch; CI will re-run "
        "on the new commit. No new Decision Record is filed — the same "
        "engineer owns this PR until it merges or escalates."
    )


def _handoff_comment(
    record: EngineerRunRecord,
    failure: FailureKind,
    owner: str,
    question_id: str,
    *,
    limit_label: str = "`max_retries_per_pr`",
) -> str:
    return (
        f"🚨 **Operator handoff required**\n\n"
        f"Owner `{owner}` has reached {limit_label} "
        f"(last failure: `{failure}`). The owner sweep has stopped "
        "dispatching this PR until you answer the linked Question Record.\n\n"
        f"Question id: `{question_id}`\n\n"
        f"Inspect with `minions questions show {question_id[:8]}` and "
        "answer / extend / close as appropriate."
    )


__all__ = [
    "OwnerSweepOutcome",
    "OwnerSweepReport",
    "run_pr_owner_sweep",
]


def _observed_head(github: Any, record: Any) -> str | None:
    """The PR's current head as read now, or None when unreadable."""
    if github is None or getattr(record, "pr_number", None) is None:
        return None
    try:
        return getattr(github.get_pull_request(record.pr_number), "head_sha", None) or None
    except Exception:  # noqa: BLE001 - an unreadable head pins nothing
        return None


def _escalation_denied(record: Any) -> bool:
    """Whether the ruling pass denied this escalation's question."""
    qid = str(getattr(record, "escalated_question_id", "") or "")
    return any(
        str(r.question_id) == qid and r.result == "denied"
        for r in getattr(record, "ruling_receipts", []) or []
    )
