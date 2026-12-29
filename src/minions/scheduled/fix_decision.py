"""Tenant-path fix decisions for changes-requested crew PRs (D3, R2).

The founder pattern (``pr_followup`` / ``pr_review_loop``) files a
distinct, auditable Decision Record when a PR needs fixing. The tenant
path had no equivalent: ``execute_approved`` terminals a sprint decision
on its existing engineer run ("engineer run already exists"), so a
changes-requested review on a tenant crew PR — the ts-tally PR #3 shape
— dead-ended. This module is that equivalent, with one deliberate
difference from the founder CI-failure pattern: the fix decision targets
the PR's *existing branch* (``existing_pr_number`` /
``existing_pr_branch`` extras, the in-place shape ``execute_approved``
already executes), because the acceptance cycle is the *same PR*
reaching merge — the review conversation, the requested changes, and
the fix belong on one PR.

Every repair here runs under the one repair lease per (repo, PR)
(``crews/repair_lease.py``), shared with ``pr_owner_sweep``'s in-place
repair:

* a dispatcher that finds the lease held stands down, records the
  holder, and files nothing;
* each fix decision counts as a review round toward
  ``MAX_REVIEW_ROUNDS_PER_PR`` (2) and toward
  ``max_retries_per_pr`` (3) — whichever cap is reached first ends the
  loop and escalates to the owner with the round history;
* a repair that would materially change scope (files outside the
  reviewed change, or a protected path) or raise the PR's risk parks
  the PR for re-approval (``minions:needs-approval``) instead of pushing
  under the old review;
* a pushed new head is unreviewed: ``note_repair_pushed`` clears the
  reviewed head / approval state so the PR needs fresh review + CI
  before any merge.

This module builds the decision + lease machinery only. It does not
enable live merge or autonomy anywhere.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydantic import BaseModel

from minions.approval.store import DecisionStore
from minions.autonomy.risk import RISK_ORDER, protected_hits
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.crews.repair_lease import (
    DEFAULT_REPAIR_LEASE_TTL_SECONDS,
    RepairLeaseStore,
)
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.scheduled.pr_owner_sweep import MAX_REVIEW_ROUNDS_PER_PR

if TYPE_CHECKING:
    from minions.github.client import GitHubClient
    from minions.models.manifest import Manifest
    from minions.notify.base import Notifier
    from minions.questions.store_factory import QuestionStoreLike

logger = logging.getLogger(__name__)

FIX_DECISION_ROLE = "fix_decision"
LEASE_HOLDER = "fix_decision"

FixDecisionStatus = Literal["dispatched", "leased", "escalated", "parked", "skipped"]


class FixDecisionOutcome(BaseModel):
    decision_id: str  # the original sprint decision's id
    project: str
    pr_number: int | None = None
    pr_url: str | None = None
    status: FixDecisionStatus
    reason: str | None = None
    fix_decision_id: str | None = None
    lease_holder: str | None = None
    lease_id: str | None = None
    took_over_lease: bool = False
    question_id: str | None = None
    review_round: int | None = None


def _is_changes_requested(record: EngineerRunRecord) -> bool:
    return (
        record.review_status == "changes_requested" or record.gh_review_state == "changes_requested"
    )


def _repo_from_pr_url(pr_url: str | None) -> str | None:
    if not pr_url or "github.com/" not in pr_url:
        return None
    tail = pr_url.split("github.com/", 1)[1]
    parts = [p for p in tail.split("/") if p]
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return None


def _existing_fix_decision(
    store: DecisionStore, *, record: EngineerRunRecord, review_id: str | None
) -> Decision | None:
    """A fix decision already filed for this PR (optionally this review)."""
    for d in store.list_all():
        if d.project != record.project or d.proposer_role != FIX_DECISION_ROLE:
            continue
        if d.status not in (DecisionStatus.PENDING, DecisionStatus.APPROVED):
            continue
        extras = getattr(d, "model_extra", None) or {}
        if extras.get("existing_pr_number") != record.pr_number:
            continue
        if review_id is not None and extras.get("triggering_review_id") not in (None, review_id):
            continue
        return d
    return None


def _scope_or_risk_park_reason(
    *,
    record: EngineerRunRecord,
    repair_files: list[str] | None,
    repair_risk: str | None,
    reviewed_risk: str,
) -> str | None:
    """Why this repair exceeds the reviewed scope/risk, or None.

    A changes-requested review authorizes repairing what it asked for,
    at the reviewed scope and risk — not blanket approval.
    """
    if repair_risk is not None and RISK_ORDER.get(repair_risk, 2) > RISK_ORDER.get(
        reviewed_risk, 0
    ):
        return f"repair raises the PR's risk from {reviewed_risk} to {repair_risk}"
    if repair_files:
        hits = protected_hits([{"filename": f} for f in repair_files])
        if hits:
            return f"repair touches a protected path: {hits[0]}"
        reviewed = set(record.files_changed or [])
        if reviewed:
            outside = [f for f in repair_files if f not in reviewed]
            if outside:
                return "repair touches files outside the reviewed change: " + ", ".join(
                    sorted(outside)
                )
    return None


def dispatch_fix_decision(
    *,
    record: EngineerRunRecord,
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    lease_store: RepairLeaseStore,
    repo: str | None = None,
    github: GitHubClient | None = None,
    questions_store: QuestionStoreLike | None = None,
    notifier: Notifier | None = None,
    review_id: str | None = None,
    reviewed_head_sha: str | None = None,
    current_head_sha: str | None = None,
    repair_files: list[str] | None = None,
    repair_risk: str | None = None,
    reviewed_risk: str = "low",
    max_retries_per_pr: int = 3,
    holder_token: str | None = None,
    now: datetime | None = None,
    ttl_seconds: int = DEFAULT_REPAIR_LEASE_TTL_SECONDS,
    dry_run: bool = False,
) -> FixDecisionOutcome:
    """File the fix decision for a changes-requested crew PR, under the lease.

    ``current_head_sha`` is the PR head the caller just re-read from
    GitHub; it is what a takeover of a lapsed lease binds to, and what a
    fresh lease binds to when it differs from the reviewed head.
    """
    now = now or datetime.now(tz=UTC)
    repo = repo or _repo_from_pr_url(record.pr_url) or record.project
    reviewed_head_sha = reviewed_head_sha or record.reviewed_head_sha

    def outcome(status: FixDecisionStatus, reason: str | None, **kw: object) -> FixDecisionOutcome:
        return FixDecisionOutcome(
            decision_id=record.decision_id,
            project=record.project,
            pr_number=record.pr_number,
            pr_url=record.pr_url,
            status=status,
            reason=reason,
            review_round=record.review_round,
            **kw,  # type: ignore[arg-type]
        )

    if record.pr_number is None or record.branch_name is None:
        return outcome("skipped", "record has no PR or branch to repair")
    if record.pr_state in ("merged", "closed"):
        return outcome("skipped", f"PR is {record.pr_state}")
    if not _is_changes_requested(record):
        return outcome("skipped", "no changes-requested review on this PR")

    # The fix loop is capped by repair attempts, the only thing it spends
    # on. ``review_round`` also counts review passes (the owner sweep bumps
    # it), so capping on it ended wordtally #5's loop after one repair.
    attempt_cap = min(MAX_REVIEW_ROUNDS_PER_PR, max_retries_per_pr)
    if record.followup_attempts >= attempt_cap:
        cap = f"{record.followup_attempts} repair attempts (cap {attempt_cap})"
        # Beta design rule 5: the ruling on this escalation is pinned to the
        # head it was asked about.
        record.escalated_at_head = current_head_sha
        question_id = _escalate(
            record=record,
            cap=cap,
            github=github,
            questions_store=questions_store,
            notifier=notifier,
            dry_run=dry_run,
        )
        return outcome(
            "escalated",
            f"fix loop cap reached ({cap}); escalated to the owner",
            question_id=question_id,
        )

    # One fix decision per triggering review: a repeat of the same
    # review files nothing new.
    if review_id is not None:
        existing = _existing_fix_decision(store, record=record, review_id=review_id)
        if existing is not None:
            return outcome(
                "leased",
                f"fix decision already filed for review {review_id}",
                fix_decision_id=str(existing.id),
            )

    # Take the one repair lease for this PR. A live holder — from either
    # dispatcher — means this path stands down and files nothing.
    token = holder_token or f"{LEASE_HOLDER}:{uuid4().hex}"
    acquisition = lease_store.acquire(
        repo=repo,
        pr_number=record.pr_number,
        holder=LEASE_HOLDER,
        holder_token=token,
        triggering_review_id=review_id,
        reviewed_head_sha=reviewed_head_sha,
        current_head_sha=current_head_sha,
        now=now,
        ttl_seconds=ttl_seconds,
    )
    if not acquisition.acquired or acquisition.lease is None:
        holder = acquisition.held_by or (acquisition.lease.holder if acquisition.lease else None)
        record.repair_lease_holder = holder
        with suppress(Exception):
            engineer_runs_store.update(record)
        return outcome(
            "leased",
            f"repair already leased by {holder}",
            lease_holder=holder,
            lease_id=acquisition.lease.lease_id if acquisition.lease else None,
        )
    lease = acquisition.lease
    record.repair_lease_holder = LEASE_HOLDER

    # Scope / risk: the review is not blanket approval. A repair beyond
    # the reviewed scope or risk parks for re-approval; nothing is filed
    # or pushed under the old review, and the lease is released.
    park_reason = _scope_or_risk_park_reason(
        record=record,
        repair_files=repair_files,
        repair_risk=repair_risk,
        reviewed_risk=reviewed_risk,
    )
    if park_reason is not None:
        lease_store.release(repo, record.pr_number, holder_token=token)
        record.repair_lease_holder = None
        with suppress(Exception):
            engineer_runs_store.update(record)
        if github is not None and not dry_run:
            with suppress(Exception):
                github.add_labels(number=record.pr_number, labels=["minions:needs-approval"])
            with suppress(Exception):
                github.comment_on_pull_request(
                    number=record.pr_number,
                    body=(
                        "🅿️ **Repair parked for re-approval**\n\n"
                        f"{park_reason}. A changes-requested review authorizes "
                        "repairing what it asked for at the reviewed scope and "
                        "risk only, so nothing was pushed under the old review."
                    ),
                )
        return outcome("parked", park_reason, lease_id=lease.lease_id)

    # File the distinct fix decision against the PR's existing branch.
    record.review_round += 1
    record.followup_attempts += 1
    fix = Decision(
        project=record.project,
        type=DecisionType.BUG,
        summary=f"Fix changes requested on PR #{record.pr_number} ({record.project})",
        rationale=(
            f"A reviewer requested changes on {record.pr_url}. The fix runs "
            "in place on the PR's existing branch under its repair lease; "
            "no sibling PR is opened."
        ),
        diff_or_plan=_fix_decision_plan(record, review_id=review_id),
        risk=reviewed_risk,
        proposer_role=FIX_DECISION_ROLE,
        proposer_agent_id=f"fix_decision@{record.project}",
        proposer_display_name="Fix decision (tenant repair path)",
        status=DecisionStatus.APPROVED,
        priority="p2",
        expedited=True,
        requested_by_role=FIX_DECISION_ROLE,
        resolved_reason="auto-approved: changes-requested repair under the repair lease",
        resolved_at=now,
        tenant_id=record.tenant_id,
        existing_pr_number=record.pr_number,
        existing_pr_branch=record.branch_name,
        retry_attempt=record.review_round,
        triggering_review_id=review_id,
        reviewed_head_sha=reviewed_head_sha,
        repair_lease_id=lease.lease_id,
        original_decision_id=record.decision_id,
    )
    if not dry_run:
        store.save(fix)
        with suppress(Exception):
            engineer_runs_store.update(record)
        if github is not None:
            with suppress(Exception):
                github.comment_on_pull_request(
                    number=record.pr_number,
                    body=(
                        "🤖 **Fix decision filed**\n\n"
                        f"A changes-requested review landed on this PR, so a fix "
                        f"decision (`{fix.id}`) is dispatched against this PR's "
                        f"existing branch (`{record.branch_name}`) under the "
                        f"repair lease (round {record.review_round}/"
                        f"{MAX_REVIEW_ROUNDS_PER_PR}). The outcome will be "
                        "posted here. A pushed new head will need fresh review "
                        "+ CI before merge."
                    ),
                )
    return outcome(
        "dispatched",
        "fix decision filed against the PR's existing branch",
        fix_decision_id=str(fix.id),
        lease_holder=LEASE_HOLDER,
        lease_id=lease.lease_id,
        took_over_lease=acquisition.took_over,
    )


def _fix_decision_plan(record: EngineerRunRecord, *, review_id: str | None) -> str:
    file_lines = (
        [f"- `{f}`" for f in record.files_changed]
        if record.files_changed
        else ["- (none recorded)"]
    )
    lines = [
        f"## Changes requested on {record.pr_url or 'the PR'}",
        "",
        f"Triggering review: {review_id or '(unspecified)'}",
        f"Reviewed head: {record.reviewed_head_sha or '(unspecified)'}",
        "",
        "**Files in the reviewed change (the authorized repair scope):**",
        *file_lines,
        "",
        "## Requested change",
        "",
        "Address the reviewer's requested changes with commits on the PR's "
        "existing branch. Stay inside the reviewed scope and risk; if the "
        "only viable fix exceeds them, stop and park the PR for re-approval "
        "instead of pushing. The pushed new head needs fresh review + CI "
        "before merge.",
    ]
    if record.owner_feedback:
        quoted = "\n".join(f"> {line}" for line in record.owner_feedback.strip().splitlines())
        lines += [
            "",
            "## The owner's answer (binding)",
            "",
            "The owner answered the merge ask with this. Address every point, or say "
            "in the PR body exactly which point you could not address and why.",
            "",
            quoted,
        ]
    return "\n".join(lines)


def _escalate(
    *,
    record: EngineerRunRecord,
    cap: str,
    github: GitHubClient | None,
    questions_store: QuestionStoreLike | None,
    notifier: Notifier | None,
    dry_run: bool,
) -> str | None:
    """Escalate a capped fix loop to the owner with the round history."""
    from minions.questions.ask import ask, blocks_pr

    question = ask(
        project=record.project,
        asker_role=FIX_DECISION_ROLE,
        why=(
            "The fix loop has used its review rounds; another automatic "
            "fix is unlikely to converge and the caps exist to stop it."
        ),
        default=(
            "Nothing merges. The PR stays open, the Product Owner decides at the deadline "
            "what to do with it, and you're told."
        ),
        blocks=blocks_pr(record.pr_url or ""),
        question=(
            f"PR {record.pr_url} — changes requested again after "
            f"{record.review_round} fix round(s) and {record.followup_attempts} "
            f"repair attempt(s) ({cap}). Operator action required."
        ),
        context=(
            f"Branch: {record.branch_name}\n"
            f"Repair attempts used: {record.followup_attempts}/{MAX_REVIEW_ROUNDS_PER_PR}\n"
            f"Review passes so far: {record.review_round}\n\n"
            "Reply with one of:\n"
            "  - another round: reset the repair counters for one more automatic fix\n"
            "  - close it: close the PR and let the next sprint replan\n"
            "  - leave it: keep it open; you merge or fix it yourself"
        ),
        related_decision_id=record.decision_id,
        related_pr_url=record.pr_url,
        escalate=f"fix loop cap reached ({cap})",
    )
    if dry_run:
        return str(question.id)
    if questions_store is not None:
        with suppress(Exception):
            questions_store.save(question)
    if github is not None:
        with suppress(Exception):
            github.comment_on_pull_request(
                number=record.pr_number or 0,
                body=(
                    "🚨 **Fix loop escalated to the owner**\n\n"
                    f"This PR has consumed its fix rounds ({cap}); no further "
                    "fix decision will be dispatched. Question Record "
                    f"`{str(question.id)[:8]}` carries the round history."
                ),
            )
    if notifier is not None:
        with suppress(Exception):
            notifier.notify_text(
                subject=f"[minions] Fix loop escalation: {record.project} PR #{record.pr_number}",
                body=question.question + "\n\n" + (question.context or ""),
            )
    if questions_store is not None:
        record.escalated_question_id = str(question.id)
        # PR-A3b: stamp the hold marker ONLY when this escalation
        # actually creates an escalation-owned hold — a pre-existing
        # independent hold (e.g. "merge response lost; outcome
        # unproven") keeps its own provenance and is never relabeled.
        from minions.crews.engineer_runs_store import stamp_escalation_hold

        stamp_escalation_hold(record, str(question.id))
    return str(question.id)


def note_repair_pushed(record: EngineerRunRecord, *, new_head_sha: str | None) -> None:
    """Mark a PR unreviewed at its new head after a repair push (D3).

    The original approval never carries to a new head: the reviewed-head
    stamp and crew approval clear, so the PR needs a fresh review and
    fresh CI at ``new_head_sha`` before the merge protocol will merge it.
    """
    record.reviewed_head_sha = None
    record.review_status = "not_started"
    record.reviewers = []
    record.crew_approved_at = None
    record.merge_attempted_at = None
    record.creator_response_posted_at = datetime.now(tz=UTC)
    record.last_followup_at = record.creator_response_posted_at
    # The repair this lease was taken for is done.
    record.repair_lease_holder = None
    # The owner's feedback was this repair's to answer; the new head asks the owner again.
    record.owner_feedback = None


def note_repair_held(
    engineer_runs_store: EngineerRunStore,
    *,
    repair: EngineerRunRecord | None,
    pr_number: int,
) -> EngineerRunRecord | None:
    """An in-place repair ran and pushed nothing (its checks were red, or
    the branch moved): release the PR's repair hold so the loop can file
    another attempt, which the attempt cap in ``dispatch_fix_decision``
    bounds. The PR keeps its review state; nothing on it changed.
    """
    if repair is None:
        return None
    for r in engineer_runs_store.list_all():
        if (
            r.decision_id != repair.decision_id
            and r.tenant_id == repair.tenant_id
            and r.project == repair.project
            and r.pr_number == pr_number
            and r.repair_of_decision_id is None
        ):
            r.repair_lease_holder = None
            engineer_runs_store.update(r)
            repair.repair_of_decision_id = r.decision_id
            with suppress(Exception):
                engineer_runs_store.update(repair)
            return r
    return None


def gh_review_state_of(reviews: list[dict[str, object]]) -> str | None:
    """GitHub's standing review state from a review list (see review_state)."""
    from minions.review_state import summarize_reviews

    return summarize_reviews(reviews).state  # type: ignore[arg-type]


def repair_triggers(
    record: EngineerRunRecord,
    reviews: list[dict[str, object]],
    head_sha: str | None,
) -> list[str]:
    """What asks for a repair on this PR now, the owner's ask first.

    * ``review:<id>``: a person's standing review is "Request changes"
      (replayed in order: a later approval by the same person, or a
      dismissal, withdraws it; another person's approval does not);
    * ``crew:<head>``: the crew's reviewers requested changes on this head.

    Each trigger is answered by at most one successful repair.
    """
    from minions.review_state import is_person, summarize_reviews

    summary = summarize_reviews(reviews)  # type: ignore[arg-type]
    triggers = [
        f"review:{r.get('id')}" for r in summary.change_requests if is_person(r) and r.get("id")
    ]
    if record.review_status == "changes_requested":
        head = record.reviewed_head_sha or head_sha
        if head:
            triggers.append(f"crew:{head}")
    return triggers


def _trigger_answered(
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    *,
    record: EngineerRunRecord,
    trigger: str,
) -> str | None:
    """Why ``trigger`` needs no new repair, or None when it does.

    A fix decision for it that is still waiting to run, or that ran and
    pushed, answers it. One whose run was skipped (the engineer produced
    nothing) does not: the trigger is retried, and the retry cap in
    ``dispatch_fix_decision`` bounds it.
    """
    for d in store.list_all():
        if d.project != record.project or d.proposer_role != FIX_DECISION_ROLE:
            continue
        extras = getattr(d, "model_extra", None) or {}
        if extras.get("existing_pr_number") != record.pr_number:
            continue
        if d.status in (DecisionStatus.PENDING, DecisionStatus.APPROVED):
            return f"repair {str(d.id)[:8]} is queued"
        if extras.get("triggering_review_id") != trigger:
            continue
        run = None
        with suppress(Exception):
            run = engineer_runs_store.get(str(d.id))
        if run is not None and not run.skipped:
            return f"repair {str(d.id)[:8]} already answered it"
    return None


def queue_tenant_repairs(
    *,
    tenant_id: str,
    records: list[EngineerRunRecord],
    manifests_by_name: dict[str, Manifest],
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    lease_store: RepairLeaseStore,
    open_github: Callable[[Manifest], GitHubClient | None],
    questions_store: QuestionStoreLike | None = None,
    notifier: Notifier | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> list[FixDecisionOutcome]:
    """The hosted repair loop: answer every changes-requested PR (B3).

    Runs in the tenant ``pr_review`` job, after the crew's review pass. For
    each of the tenant's open crew PRs it reads GitHub's reviews, finds what
    asks for a repair (the owner's "Request changes" first, then the crew's
    verdict on the current head), and files one in-place fix decision per
    unanswered ask through ``dispatch_fix_decision`` (lease, round cap,
    escalation to the owner at the cap). The approved fix decision is run by
    the tenant's ``execute_approved`` job like any other approved work.
    """
    outcomes: list[FixDecisionOutcome] = []
    for record in records:
        if record.tenant_id != tenant_id or record.repair_of_decision_id is not None:
            continue
        if record.pr_number is None or record.pr_state not in (None, "open"):
            continue
        if record.dry_run or record.skipped:
            continue
        # Repair B round 4 (Dot #760): the same bounded recovery the founder
        # owner sweep uses. A denied escalation is cleared once so a fresh,
        # pinned, scoped question can be asked; past the bound the PR is
        # handed to the owner instead. A live escalation still waits.
        if record.escalated_question_id is not None and not dry_run:
            from minions.crews.engineer_runs_store import recover_denied_escalation

            if recover_denied_escalation(record, now=now) != "none":
                with suppress(Exception):
                    engineer_runs_store.update(record)
        if record.escalated_question_id is not None:
            continue
        manifest = manifests_by_name.get(record.project)
        if manifest is None:
            continue
        github = open_github(manifest)
        if github is None:
            continue
        try:
            with github:
                head_sha: str | None = None
                with suppress(Exception):
                    head_sha = github.get_pull_request(record.pr_number).head_sha
                reviews: list[dict[str, object]] = []
                with suppress(Exception):
                    reviews = list(github.list_pull_request_reviews(record.pr_number))
                state = gh_review_state_of(reviews)
                if state is not None:
                    record.gh_review_state = state
                if record.owner_action_handoff:
                    # Round 4 (Dot): an owner-only handoff stands at this
                    # head; nothing is asked or queued until the PR moves.
                    from minions.crews.engineer_runs_store import owner_handoff_state

                    handoff = owner_handoff_state(record, head_sha)
                    if not dry_run:
                        with suppress(Exception):
                            engineer_runs_store.update(record)
                    if handoff == "active":
                        outcomes.append(
                            FixDecisionOutcome(
                                decision_id=record.decision_id,
                                project=record.project,
                                pr_number=record.pr_number,
                                pr_url=record.pr_url,
                                status="parked",
                                reason=str(
                                    record.owner_action_handoff.get("reason") or "left to you"
                                ),
                                review_round=record.review_round,
                            )
                        )
                        continue
                for trigger in repair_triggers(record, reviews, head_sha):
                    answered = _trigger_answered(
                        store, engineer_runs_store, record=record, trigger=trigger
                    )
                    if answered is not None:
                        if "queued" in answered:
                            outcomes.append(
                                FixDecisionOutcome(
                                    decision_id=record.decision_id,
                                    project=record.project,
                                    pr_number=record.pr_number,
                                    pr_url=record.pr_url,
                                    status="leased",
                                    reason=answered,
                                    review_round=record.review_round,
                                )
                            )
                            break
                        continue
                    outcomes.append(
                        dispatch_fix_decision(
                            record=record,
                            store=store,
                            engineer_runs_store=engineer_runs_store,
                            lease_store=lease_store,
                            repo=manifest.source.repo,
                            github=github,
                            questions_store=questions_store,
                            notifier=notifier,
                            review_id=trigger,
                            current_head_sha=head_sha,
                            max_retries_per_pr=manifest.flow_control.max_retries_per_pr,
                            now=now,
                            dry_run=dry_run,
                        )
                    )
                    break
        except Exception as e:  # noqa: BLE001 - one PR never stops the sweep
            logger.warning("repair queue failed for %s: %s", record.pr_url, e)
            outcomes.append(
                FixDecisionOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_number=record.pr_number,
                    pr_url=record.pr_url,
                    status="skipped",
                    reason=f"error: {type(e).__name__}: {e}"[:300],
                )
            )
            continue
        if not dry_run:
            with suppress(Exception):
                engineer_runs_store.update(record)
    return outcomes


def mark_in_place_repair(
    engineer_runs_store: EngineerRunStore,
    *,
    repair: EngineerRunRecord,
    new_head_sha: str | None = None,
) -> EngineerRunRecord | None:
    """Tie an in-place repair's run row to the PR's original run (B3).

    The repair row is marked as a commit on the original PR, so no sweep or
    HQ count treats it as a second PR, and the original row is reset to
    unreviewed at its new head (``note_repair_pushed``). Returns the
    original row, or None when none is found.
    """
    if repair.pr_number is None or repair.skipped:
        return None
    original: EngineerRunRecord | None = None
    for r in engineer_runs_store.list_all():
        if (
            r.decision_id != repair.decision_id
            and r.tenant_id == repair.tenant_id
            and r.project == repair.project
            and r.pr_number == repair.pr_number
            and r.repair_of_decision_id is None
        ):
            original = r
            break
    if original is None:
        return None
    repair.repair_of_decision_id = original.decision_id
    # The repair row stops being a PR row: HQ's PR lists, counts and the PR
    # sync all key on an engineer run's pr_url / pr_number, and a second
    # row for PR #5 would show it twice. The original row owns the PR.
    repair.pr_url = None
    repair.pr_number = None
    engineer_runs_store.update(repair)
    note_repair_pushed(original, new_head_sha=new_head_sha)
    engineer_runs_store.update(original)
    return original


__all__ = [
    "FIX_DECISION_ROLE",
    "FixDecisionOutcome",
    "dispatch_fix_decision",
    "gh_review_state_of",
    "mark_in_place_repair",
    "note_repair_held",
    "note_repair_pushed",
    "queue_tenant_repairs",
    "repair_triggers",
]
