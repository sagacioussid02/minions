"""PR review-loop sweep.

This is the explicit peer-review layer for minions-authored PRs. It assigns a
small internal reviewer set, posts structured reviewer comments, and persists
the resulting crew verdict on the ``EngineerRunRecord`` so the Sprint Board can
show real team motion instead of inferring it from CI alone.

When reviewers request changes, the creator agent gets one response/fix
iteration via a linked auto-approved fix Decision. When reviewers approve and
CI is green, the sweep asks GitHub to merge. Branch protection remains the
final gate; if GitHub blocks the merge, the sweep posts an operator handoff
comment.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from minions.approval.store import DecisionStore
from minions.autonomy.gates import autonomy_mode
from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    PRReviewerAssignment,
    ReviewerVerdict,
    owner_only_held,
)
from minions.github.client import GitHubError
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest, load_active_manifests
from minions.runs.api import resolve_tenant
from minions.settings.derive import consent_read_of, load_settings
from minions.settings.model import TeamSettings
from minions.settings.permit import ActionContext, Permit, may

if TYPE_CHECKING:
    from minions.engineer.peer import DesignAnswerer
    from minions.github.client import GitHubClient
    from minions.questions.store_factory import QuestionStoreLike


logger = logging.getLogger(__name__)

# Bump when the review's deterministic checks change, so approvals made by the
# older checks are reviewed again once. 2: doc examples must import only what
# the project exports (#613); build output isn't a false claim (#618).
# 3: Go doc examples must use only what the package declares.
# 4: review notes are no longer "knowledge", and a prior concern the code
# contradicts doesn't block; escalated change requests are reviewed again too.
REVIEW_CHECKS_VERSION = 4


OutcomeStatus = Literal[
    "assigned",
    "reviewed",
    "creator_responded",
    "conflict_queued",
    "superseded",
    "merged",
    "handoff",
    "skipped",
    "error",
]


class PRReviewLoopOutcome(BaseModel):
    decision_id: str
    project: str
    pr_url: str | None = None
    status: OutcomeStatus
    reason: str | None = None
    assigned_reviewers: list[str] = Field(default_factory=list)
    comments_posted: int = 0
    review_status: str | None = None
    fix_decision_id: str | None = None


class PRReviewLoopReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[PRReviewLoopOutcome] = Field(default_factory=list)
    # Bounded post-merge work-order outcomes from the tenant pass
    # (Dot #747 point 5): WorkOrderCheckOutcome objects, typed as Any
    # to keep this module free of a post_deploy_verify import cycle.
    work_order_outcomes: list[Any] = Field(default_factory=list)

    @property
    def assigned(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "assigned")

    @property
    def reviewed(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "reviewed")

    @property
    def errored(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "error")

    @property
    def creator_responded(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "creator_responded")

    @property
    def merged(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "merged")

    @property
    def handoff(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "handoff")

    @property
    def conflict_queued(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "conflict_queued")

    @property
    def superseded(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "superseded")


class StructuredReview(BaseModel):
    role: str
    verdict: ReviewerVerdict
    summary: str
    body: str
    # engineer-loop D2: a design choice the Principal Engineer should settle.
    design_question: str | None = None


ReviewBuilder = Callable[
    [Decision, EngineerRunRecord, PRReviewerAssignment, str | None, str | None],
    StructuredReview,
]


def _make_llm_review_builder(api_key: str | None) -> ReviewBuilder:
    """Wrap ``crews.pr_reviewer.run_pr_review`` into the ReviewBuilder shape.

    Falls back to the legacy stub when ``api_key`` is None — keeps tests +
    dry-run sweeps deterministic and free.

    The wrapper closes over ``api_key`` only; ``pr_files`` + ``prior_comments``
    are fetched inside the loop body and looked up via per-PR module-level
    caches keyed on ``record.decision_id``. This is uglier than a deeper
    signature change, but preserves the existing ``ReviewBuilder`` Protocol
    so test injection sites keep working unchanged.
    """
    if api_key is None:
        return _default_review_builder

    def _builder(
        decision: Decision,
        record: EngineerRunRecord,
        reviewer: PRReviewerAssignment,
        ci_conclusion: str | None,
        details_url: str | None,
    ) -> StructuredReview:
        from minions.crews.pr_reviewer import run_pr_review

        pr_files = _LLM_CONTEXT.get((record.decision_id, "files"), [])
        prior_comments = _LLM_CONTEXT.get((record.decision_id, "comments"), [])
        repo_files = _LLM_CONTEXT.get((record.decision_id, "repo_files"))
        doc_violations = _LLM_CONTEXT.get((record.decision_id, "doc_violations")) or []
        return run_pr_review(
            role=reviewer.role,
            decision=decision,
            record=record,
            reviewer=reviewer,
            pr_files=pr_files,
            prior_comments=prior_comments,
            ci_conclusion=ci_conclusion,
            ci_details_url=details_url,
            repo_files=repo_files,
            api_key=api_key,
            extra_violations=doc_violations,
        )

    return _builder


def _doc_example_check(github: Any, record: EngineerRunRecord) -> list[str]:
    """Doc-example import violations at the PR's head (beta R7)."""
    from dataclasses import dataclass

    from minions.crews.doc_examples import doc_example_violations

    branch = record.branch_name
    if not branch:
        return []
    files = _LLM_CONTEXT.get((record.decision_id, "files")) or []
    doc_paths = [
        str(f.get("filename"))
        for f in files
        if str(f.get("filename", "")).lower().endswith((".md", ".mdx", ".rst", ".markdown"))
        and f.get("status") != "removed"
    ]
    if not doc_paths:
        return []

    def read(path: str) -> str | None:
        try:
            text = github.get_text_file(path=path, branch=branch)
        except Exception:  # noqa: BLE001 - unreadable is unknown, never a violation
            return None
        return text if isinstance(text, str) else None

    @dataclass
    class _Doc:
        path: str
        content: str

    def list_files() -> list[str] | None:
        try:
            return list(github.list_files(branch=branch))
        except Exception:  # noqa: BLE001 - no file list: Go examples go unchecked
            return None

    docs = [_Doc(p, c) for p in doc_paths if (c := read(p)) is not None]
    return doc_example_violations(docs, read, list_files)


# Per-sweep cache populated inside ``run_pr_review_loop`` before each
# reviewer dispatch — see the ``_LLM_CONTEXT`` writes in that function.
_LLM_CONTEXT: dict[tuple[str, str], list[Any]] = {}


def _is_open(record: EngineerRunRecord) -> bool:
    # An in-place repair's run row shares the original PR's number; the
    # original row owns the review (first-user test B3).
    return (
        record.pr_state in (None, "open")
        and record.pr_number is not None
        and record.repair_of_decision_id is None
    )


def _default_reviewers(
    decision: Decision,
    team: TeamSettings | None = None,
    *,
    author: str | None = None,
    mode: str = "off",
) -> list[PRReviewerAssignment]:
    """The crew reviewers for a PR. With a chosen team (team-presets D3) each
    review pass is assigned to the seat that does it: the Principal Engineer
    leads, QA is the shared seat, and a team with no Security seat has the
    Principal Engineer do the security pass. The passes and the merge gate
    are the same with any team."""
    p = decision.project
    if team is None:
        lead = ("ttl", f"ttl@{p}", "Tech Team Lead")
        qa = ("qa_engineer", f"qa_engineer@{p}", "QA Engineer")
        sec = ("security_champion", f"security_champion@{p}", "Security Champion")
    else:
        lead = ("ttl", f"principal_engineer@{p}", "Principal Engineer")
        qa = ("qa_engineer", "qa_engineer@org", "QA Engineer")
        sec = (
            ("security_champion", "security_champion@org", "Security")
            if team.security
            else (
                "security_champion",
                f"principal_engineer@{p}",
                "Principal Engineer (security pass)",
            )
        )
    passes = [lead, qa]
    if decision.risk in {"medium", "high"} or decision.security_review is not None:
        passes.append(sec)
    out = [
        PRReviewerAssignment(role=role, agent_id=agent_id, display_name=name)
        for role, agent_id, name in passes
    ]
    if team is not None:
        from minions.engineer.peer import peer_reviewer

        peer = peer_reviewer(p, team.engineers, author, mode)
        if peer is not None:
            out.append(peer)
    return out


def _counted(record: EngineerRunRecord) -> list[PRReviewerAssignment]:
    """The reviewers whose verdict counts toward the merge (not advisory)."""
    return [r for r in record.reviewers if not r.advisory]


def _assignment_comment(record: EngineerRunRecord) -> str:
    reviewers = ", ".join(r.display_name for r in record.reviewers)
    return (
        "🤖 **Crew review started**\n\n"
        f"Assigned reviewers: {reviewers}.\n\n"
        "Each reviewer will leave one structured review comment. If anything "
        "blocks merge, the creator agent gets one response/fix iteration."
    )


def _creator_response_comment(
    record: EngineerRunRecord,
    *,
    fix_id: str | None,
) -> str:
    blockers = [r for r in _counted(record) if r.status == "changes_requested"]
    lines = [
        "🤖 **Creator response**",
        "",
        "I read the crew review feedback and found blocking items to address.",
    ]
    if blockers:
        lines += ["", "**Blocking reviewer feedback:**"]
        lines += [f"- {r.display_name}: {r.summary or 'requested changes'}" for r in blockers]
    if fix_id:
        lines += [
            "",
            f"I queued one linked fix attempt as Decision `{fix_id[:8]}`. "
            "The engineer crew will open a follow-up PR and reference this PR.",
        ]
    else:
        lines += [
            "",
            "The one allowed creator-response iteration is already used; this PR "
            "needs operator attention or a manual follow-up.",
        ]
    return "\n".join(lines)


def _human_handoff_comment(record: EngineerRunRecord, reason: str) -> str:
    return (
        "🤖 **Ready for operator merge**\n\n"
        "This PR is reviewed by us and looks good to merge. GitHub branch "
        "protection or repository rules blocked the automated merge attempt, "
        "so it is ready for your review and merge.\n\n"
        f"**GitHub response:** {reason[:500]}"
    )


def _left_for_owner_comment(reason: str) -> str:
    return (
        "🤖 **Left for you to merge**\n\n"
        "The crew approved this PR and CI passed. Your project settings say this "
        "one is yours to merge.\n\n"
        f"**Why:** {reason[:500]}"
    )


def _effective_risk(decision: Decision, files: Any, extra_globs: list[str]) -> str:
    """The planner's risk raised by the risk floor, as the merge gates compute it.
    Unreadable files count as high."""
    from minions.autonomy.risk import max_risk, risk_floor

    if not isinstance(files, list):
        return "high"
    floor, _why = risk_floor(files, extra_globs=extra_globs)
    return max_risk(str(decision.risk), floor)


def _merge_permit(
    *,
    record: EngineerRunRecord,
    decision: Decision,
    manifest: Manifest,
    github: Any,
    settings_store: Any,
    tenant_id: str | None,
) -> Permit:
    """May the crew merge this PR under the project's settings (project-settings D3)?

    Task 5 (D1): the permit is read through the saved/derived/unreadable
    interface and the read state lands on the run record. A live merge
    requires a *saved* record — derived-only (founder manifests derive
    active consent unconditionally) and unreadable both refuse here,
    whatever ``may`` would say about the fallback settings — and a frozen
    project refuses too."""
    files = _LLM_CONTEXT.get((record.decision_id, "files"))
    if files is None:
        try:
            files = github.list_pull_request_files(number=record.pr_number or 0)
        except Exception:  # noqa: BLE001 - unreadable counts as high risk
            files = None
    risk = _effective_risk(decision, files, [])
    loaded = load_settings(settings_store, resolve_tenant(tenant_id), manifest)
    record.consent_read_state = consent_read_of(loaded).record_state
    if manifest.autonomy_frozen_at is not None:
        return Permit(
            False,
            f"Autonomy is frozen for this project: {manifest.autonomy_frozen_reason or 'frozen'}",
            "autonomy.frozen",
            "owner",
        )
    if loaded.source == "unreadable":
        return Permit(
            False,
            "Merges come to you: the project's saved settings could not be read"
            f" ({loaded.read_error or 'store error'})",
            "permissions.consent",
            "owner",
        )
    if loaded.source != "saved":
        return Permit(
            False,
            "Merges come to you: consent must be saved in the project's settings"
            " (derived settings are not an opt-in)",
            "permissions.consent",
            "owner",
        )
    permit = may(loaded.settings, "merge_pr", ActionContext(effective_risk=risk))
    if loaded.note:
        permit = Permit(permit.allowed, permit.reason + loaded.note, permit.setting, permit.needs)
    return permit


def _superseded_comment(record: EngineerRunRecord, followup: EngineerRunRecord) -> str:
    return (
        "🤖 **Original PR superseded**\n\n"
        "A linked follow-up PR from the engineer crew has merged, so this older "
        "PR is no longer the active path to ship this change. I am closing it "
        "to keep the sprint board clean and the audit trail explicit.\n\n"
        f"**Superseding PR:** {followup.pr_url or 'linked follow-up PR'}\n"
        f"**Original PR:** {record.pr_url or f'PR #{record.pr_number}'}"
    )


def _conflict_comment(record: EngineerRunRecord, fix_id: str) -> str:
    return (
        "🤖 **Conflict resolution queued**\n\n"
        "GitHub reports this PR is dirty/conflicting with the base branch. The "
        "creator agent should not leave this for the operator: I queued a "
        f"conflict-resolution Decision `{fix_id[:8]}` for the engineer crew.\n\n"
        "That follow-up will re-evaluate whether the original change is still "
        "needed on current `main`. If it is needed, the crew should open a clean "
        "replacement PR; if it is not needed, the original PR will be closed as "
        "superseded."
    )


def _render_structured_review(
    *,
    reviewer: PRReviewerAssignment,
    verdict: ReviewerVerdict,
    summary: str,
    ci_conclusion: str | None,
    details_url: str | None,
) -> str:
    verdict_label = {
        "approve": "APPROVE",
        "request_changes": "REQUEST_CHANGES",
        "comment": "COMMENT",
    }[verdict]
    lines = [
        f"### {reviewer.display_name} review",
        "",
        f"**Verdict:** {verdict_label}",
        f"**Reviewer:** `{reviewer.agent_id}`",
        f"**CI:** {ci_conclusion or 'unknown'}",
        "",
        "**Summary:**",
        summary,
    ]
    if details_url:
        lines += ["", f"**CI details:** {details_url}"]
    lines += ["", f"— {reviewer.display_name}"]
    return "\n".join(lines)


def _default_review_builder(
    decision: Decision,
    record: EngineerRunRecord,
    reviewer: PRReviewerAssignment,
    ci_conclusion: str | None,
    details_url: str | None,
) -> StructuredReview:
    if ci_conclusion == "failure":
        verdict: ReviewerVerdict = "request_changes"
        summary = (
            "CI is failing, so this PR is not ready to merge. The creator agent "
            "should inspect the failed checks and post a correction before the "
            "crew approves it."
        )
    elif ci_conclusion == "pending":
        verdict = "comment"
        summary = (
            "Checks are still running. I am recording the review pass, but final "
            "approval waits for CI to settle."
        )
    elif reviewer.role == "qa_engineer" and not any(
        "test" in path.lower() for path in record.files_changed
    ):
        verdict = "comment"
        summary = (
            "No changed test files were recorded. This may be acceptable for docs "
            "or configuration work, but the creator should confirm coverage for "
            "behavioral changes."
        )
    else:
        verdict = "approve"
        summary = (
            "The PR is in acceptable shape for this review pass. No blocking "
            "concerns from this reviewer."
        )

    if reviewer.role == "security_champion" and decision.risk == "high":
        verdict = "comment" if verdict == "approve" else verdict
        summary = (
            "High-risk work needs careful operator attention even when no concrete "
            "security blocker is visible in this lightweight pass."
        )

    return StructuredReview(
        role=reviewer.role,
        verdict=verdict,
        summary=summary,
        body=_render_structured_review(
            reviewer=reviewer,
            verdict=verdict,
            summary=summary,
            ci_conclusion=ci_conclusion,
            details_url=details_url,
        ),
    )


def _advance_review_status(record: EngineerRunRecord) -> None:
    if not record.reviewers:
        record.review_status = "not_started"
        return
    counted = _counted(record)
    if any(r.status == "changes_requested" for r in counted):
        record.review_status = "changes_requested"
        return
    if all(r.status == "approved" for r in counted):
        record.review_status = "crew_approved"
        if record.crew_approved_at is None:
            record.crew_approved_at = datetime.now(tz=UTC)
        return
    record.review_status = "reviewing"


def _fix_decision_summary(record: EngineerRunRecord) -> str:
    pr_ref = f"PR #{record.pr_number}" if record.pr_number else "the prior PR"
    return f"Address crew review feedback on {pr_ref} ({record.project})"


def _fix_decision_plan(record: EngineerRunRecord) -> str:
    feedback = [
        f"- {r.display_name}: {r.summary or 'requested changes'}"
        for r in _counted(record)
        if r.status == "changes_requested"
    ]
    if not feedback:
        feedback = ["- CI or crew review requested changes."]
    files = [f"- `{f}`" for f in record.files_changed] or ["- (none recorded)"]
    return "\n".join(
        [
            f"## Crew review requested changes on {record.pr_url or 'prior PR'}",
            "",
            "**Blocking feedback:**",
            *feedback,
            "",
            "**Files in the reviewed PR:**",
            *files,
            "",
            "## Requested change",
            "",
            "Run the engineer crew once more for this project. Address the reviewer "
            "feedback and CI failures, then open a linked follow-up PR that references "
            f"the original PR ({record.pr_url}).",
        ]
    )


def _conflict_decision_summary(record: EngineerRunRecord) -> str:
    pr_ref = f"PR #{record.pr_number}" if record.pr_number else "the prior PR"
    return f"Resolve merge conflict on {pr_ref} ({record.project})"


def _conflict_decision_plan(record: EngineerRunRecord) -> str:
    files = [f"- `{f}`" for f in record.files_changed] or ["- (none recorded)"]
    return "\n".join(
        [
            f"## Merge conflict on {record.pr_url or 'prior PR'}",
            "",
            "GitHub reports the original PR is dirty/conflicting with the base branch.",
            "This is normal engineering work: do not leave the PR stalled.",
            "",
            "**Files in the original PR:**",
            *files,
            "",
            "## Requested change",
            "",
            "Inspect the current `main` branch and the original PR intent. Decide "
            "whether the change is still needed.",
            "",
            "- If the change is still needed, produce a clean corrected change on a "
            "fresh minions branch and open a linked follow-up PR that references the "
            f"original PR ({record.pr_url}).",
            "- If the change is already covered by current `main`, leave a clear "
            "comment explaining that the original PR is superseded so the review "
            "loop can close it.",
        ]
    )


def _decision_mentions_record(decision: Decision, record: EngineerRunRecord) -> bool:
    haystack = "\n".join(
        [
            decision.summary or "",
            decision.rationale or "",
            decision.diff_or_plan or "",
        ]
    )
    return bool(
        (record.pr_url and record.pr_url in haystack)
        or (record.pr_number and f"PR #{record.pr_number}" in haystack)
    )


def _queue_creator_fix_decision(
    *,
    store: DecisionStore,
    record: EngineerRunRecord,
) -> Decision:
    existing = _find_existing_fix_decision(store=store, record=record)
    if existing is not None:
        return existing

    # In-place fields: the creator-response fix commits ONTO the original
    # PR's branch (no new PR opened). See openspec/in-place-pr-fix.
    in_place_extras: dict[str, object] = {}
    if record.pr_number is not None and record.branch_name:
        in_place_extras["existing_pr_number"] = record.pr_number
        in_place_extras["existing_pr_branch"] = record.branch_name
        in_place_extras["retry_attempt"] = record.review_round + 1
    fix = Decision(
        project=record.project,
        type=DecisionType.BUG,
        summary=_fix_decision_summary(record),
        rationale=(
            f"Creator agent is responding to crew review feedback on {record.pr_url}. "
            "Pushing the single allowed linked fix iteration as a commit on the same branch."
        ),
        diff_or_plan=_fix_decision_plan(record),
        risk="low",
        proposer_role="creator_response",
        proposer_agent_id=f"creator_response@{record.project}",
        proposer_display_name="Creator agent",
        status=DecisionStatus.APPROVED,
        priority="p2",
        expedited=True,
        requested_by_role="pr_review_loop",
        resolved_reason="auto-approved by PR review loop",
        resolved_at=datetime.now(tz=UTC),
        **in_place_extras,  # type: ignore[arg-type]
    )
    store.save(fix)
    return fix


def _find_existing_fix_decision(
    *,
    store: DecisionStore,
    record: EngineerRunRecord,
) -> Decision | None:
    pr_url = record.pr_url or ""
    if not pr_url:
        return None
    for decision in store.list_by_status(DecisionStatus.APPROVED):
        if decision.project != record.project:
            continue
        if decision.proposer_role not in {"pr_followup", "creator_response"}:
            continue
        haystack = "\n".join(
            [
                decision.summary or "",
                decision.rationale or "",
                decision.diff_or_plan or "",
            ]
        )
        if pr_url in haystack or f"PR #{record.pr_number}" in haystack:
            return decision
    return None


def _find_existing_conflict_decision(
    *,
    store: DecisionStore,
    record: EngineerRunRecord,
) -> Decision | None:
    for decision in store.list_by_status(DecisionStatus.APPROVED):
        if decision.project != record.project:
            continue
        if decision.proposer_role != "conflict_resolution":
            continue
        if _decision_mentions_record(decision, record):
            return decision
    return None


def _queue_conflict_decision(
    *,
    store: DecisionStore,
    record: EngineerRunRecord,
) -> Decision:
    existing = _find_existing_conflict_decision(store=store, record=record)
    if existing is not None:
        return existing

    # Conflict resolution also commits in-place on the original branch.
    # Engineer crew will fetch + resolve conflict markers against main HEAD.
    in_place_extras: dict[str, object] = {}
    if record.pr_number is not None and record.branch_name:
        in_place_extras["existing_pr_number"] = record.pr_number
        in_place_extras["existing_pr_branch"] = record.branch_name
        in_place_extras["conflict_resolution"] = True
    fix = Decision(
        project=record.project,
        type=DecisionType.BUG,
        summary=_conflict_decision_summary(record),
        rationale=(
            f"PR review-loop observed a merge conflict on {record.pr_url}. "
            "Resolving in-place on the same branch."
        ),
        diff_or_plan=_conflict_decision_plan(record),
        risk="low",
        proposer_role="conflict_resolution",
        proposer_agent_id=f"conflict_resolution@{record.project}",
        proposer_display_name="Conflict resolver",
        status=DecisionStatus.APPROVED,
        priority="p2",
        expedited=True,
        requested_by_role="pr_review_loop",
        resolved_reason="auto-approved by PR review loop",
        resolved_at=datetime.now(tz=UTC),
        **in_place_extras,  # type: ignore[arg-type]
    )
    store.save(fix)
    return fix


def _find_merged_linked_followup(
    *,
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    record: EngineerRunRecord,
    github: GitHubClient,
) -> EngineerRunRecord | None:
    for candidate in engineer_runs_store.list_all():
        if candidate.decision_id == record.decision_id:
            continue
        if candidate.project != record.project or candidate.pr_number is None:
            continue
        decision = store.get(candidate.decision_id)
        if decision is None:
            continue
        if decision.proposer_role not in {
            "pr_followup",
            "creator_response",
            "conflict_resolution",
        }:
            continue
        if not _decision_mentions_record(decision, record):
            continue
        if candidate.pr_state == "merged" or candidate.merged_at is not None:
            return candidate
        try:
            pr = github.get_pull_request(candidate.pr_number)
        except Exception:  # noqa: BLE001
            continue
        if pr.merged:
            candidate.pr_state = "merged"
            candidate.merged_at = datetime.now(tz=UTC)
            if candidate.pr_url is None:
                candidate.pr_url = pr.html_url
            engineer_runs_store.update(candidate)
            return candidate
    return None


MAX_REVIEW_ROUNDS_PER_PR = 2
"""Sprint board PR 2 — cap on in-place review-response rounds. Round 0 is
the initial review pass. Rounds 1 + 2 are engineer responses. At round 2
unresolved, the loop escalates via a Question Record."""


def _engineer_advanced_since_response(record: EngineerRunRecord) -> bool:
    """True iff the owner has committed since the last creator_response was
    posted (i.e. a new round of reviewer feedback is unresolved).

    On a fresh ``changes_requested`` verdict where no response has been
    posted yet, ``creator_response_posted_at`` is None — treat that as
    "advanced" so the first round fires.
    """
    if record.creator_response_posted_at is None:
        return True
    if record.last_followup_at is None:
        return False
    return record.last_followup_at > record.creator_response_posted_at


def _in_place_response_comment(record: EngineerRunRecord) -> str:
    return (
        "🤖 **Addressing review feedback in place**\n\n"
        f"Crew reviewers requested changes (review round {record.review_round} of "
        f"{MAX_REVIEW_ROUNDS_PER_PR}). The owner sweep will re-dispatch the "
        "original engineer against this same branch shortly; no sibling PR is "
        "filed.\n\n"
        f"**Owner agent:** `{record.owner_agent_id or 'unassigned'}`"
    )


def _escalate_review_round(
    *,
    record: EngineerRunRecord,
    questions_store: QuestionStoreLike | None,
    github: GitHubClient,
    dry_run: bool,
) -> str:
    """File ONE Question Record + post a handoff comment when the review-round
    cap is exceeded. Modeled on ``pr_owner_sweep._escalate``.
    """

    feedback_lines = [
        f"- {r.display_name} ({r.role}): {r.summary or '(no summary)'}"
        for r in _counted(record)
        if r.status == "changes_requested"
    ] or ["- (no per-reviewer summaries available)"]

    from minions.questions.ask import ask, blocks_decision, blocks_pr

    question = ask(
        project=record.project,
        asker_role="pr_review_loop",
        why=(
            "The crew's reviewers and the engineer have not converged; another automatic "
            "round is unlikely to help."
        ),
        default=(
            "Nothing merges. The PR stays open, the Product Owner decides at the deadline "
            "what to do with it, and you're told."
        ),
        blocks=(blocks_pr(record.pr_url) if record.pr_url else blocks_decision(record.decision_id)),
        question=(
            f"PR {record.pr_url} — crew reviewers still requesting changes "
            f"after {MAX_REVIEW_ROUNDS_PER_PR} engineer-response rounds. "
            "Operator action required."
        ),
        context=(
            f"Owner: {record.owner_agent_id or 'unassigned'}\n"
            f"Branch: {record.branch_name}\n"
            f"Review rounds used: {record.review_round}/{MAX_REVIEW_ROUNDS_PER_PR}\n\n"
            "Blocking feedback:\n" + "\n".join(feedback_lines) + "\n\n"
            "Suggested actions:\n"
            "  - merge after manual fix\n"
            "  - close the PR and let the next sprint replan\n"
            "  - mark the feedback resolved and reset review_round to retry"
        ),
        related_decision_id=record.decision_id,
        related_pr_url=record.pr_url,
        escalate="review_round cap exceeded",
    )
    if dry_run or questions_store is None:
        return str(question.id)
    with suppress(Exception):
        questions_store.save(question)
    with suppress(Exception):
        github.comment_on_pull_request(
            number=record.pr_number or 0,
            body=(
                "🤖 **Escalating to operator** — review-round cap exceeded\n\n"
                f"This PR has gone through {MAX_REVIEW_ROUNDS_PER_PR} in-place "
                "engineer responses and reviewers are still requesting changes. "
                "The owner sweep will stay quiet on this PR until the operator "
                "answers Question Record "
                f"`{str(question.id)[:8]}`."
            ),
        )
    return str(question.id)


def run_pr_review_loop(
    *,
    projects_dir: Path,
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    dry_run: bool = False,
    review_builder: ReviewBuilder | None = None,
    api_key: str | None = None,
    questions_store: QuestionStoreLike | None = None,
    allow_merge: bool = True,
    tenant_id: str | None = None,
    settings_store: Any = None,
    design_answerer: DesignAnswerer | None = None,
    learning_store: Any = None,
    in_place_dispatch: Literal["owner_sweep", "fix_decision"] = "owner_sweep",
    task_store: Any = None,
    post_merge_limit: int = 5,
) -> PRReviewLoopReport:
    """Assign and run internal crew reviewers for open minions PRs.

    ``in_place_dispatch`` names who repairs a changes-requested PR. The
    founder default, ``"owner_sweep"``, keeps the round counter and the
    "addressing in place" comment here (the owner sweep dispatches). The
    tenant review job passes ``"fix_decision"``: the review loop then only
    reviews, and ``fix_decision.queue_tenant_repairs`` files the repair,
    counts the round and posts what it actually queued. Before, the tenant
    path posted "the owner sweep will re-dispatch the original engineer
    shortly" although no tenant job ever ran the owner sweep, so a PR with
    changes requested sat untouched (first-user test B3).

    When ``api_key`` is provided AND no ``review_builder`` override is
    supplied, reviewers run LLM-driven via ``crews.pr_reviewer.run_pr_review``
    — they actually read the diff + prior comments. Without ``api_key``,
    the legacy deterministic stub is used (kept for tests + dry-runs).

    ``allow_merge=False`` reviews and never merges (the tenant review job: the
    autonomy gates decide, in shadow mode first).

    ``tenant_id`` scopes the sweep: only PRs of that tenant's projects are
    looked at, and a project is found by ``(tenant_id, name)``, never by name
    alone (tenant manifests are keyed ``"<tenant_id>:<project>"``, and two
    tenants can pick the same project name). The default, None, is the
    founder's own portfolio, so the founder cron never touches a tenant's PRs.
    """

    started = datetime.now(tz=UTC).isoformat()
    manifests = {(m.tenant_id, m.name): m for m in load_active_manifests(projects_dir).values()}
    outcomes: list[PRReviewLoopOutcome] = []
    held = held_scopes(questions_store)
    from minions.engineer.loop import engineer_loop_mode

    loop_mode = engineer_loop_mode()
    build_review = review_builder or _make_llm_review_builder(api_key)
    answerer = design_answerer
    if answerer is None and api_key is not None:
        from minions.engineer.peer import llm_answerer

        answerer = llm_answerer(api_key)

    for record in engineer_runs_store.list_all():
        if not _is_open(record) or record.dry_run or record.skipped:
            continue
        if record.tenant_id != tenant_id:
            continue

        decision = store.get(record.decision_id)
        if decision is None:
            outcomes.append(
                PRReviewLoopOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="skipped",
                    reason="source decision not found",
                )
            )
            continue

        manifest = manifests.get((tenant_id, record.project))
        if manifest is None or manifest.source.kind != "github" or not manifest.source.repo:
            continue

        github = open_github_client(manifest)
        if github is None:
            outcomes.append(
                PRReviewLoopOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="error",
                    reason="failed to open GitHub client",
                )
            )
            continue

        try:
            with github:
                linked_followup = _find_merged_linked_followup(
                    store=store,
                    engineer_runs_store=engineer_runs_store,
                    record=record,
                    github=github,
                )
                if linked_followup is not None:
                    record.review_status = "superseded"
                    record.pr_state = "closed"
                    record.superseded_by_pr_url = linked_followup.pr_url
                    record.superseded_at = datetime.now(tz=UTC)
                    if not dry_run:
                        github.comment_on_pull_request(
                            number=record.pr_number or 0,
                            body=_superseded_comment(record, linked_followup),
                        )
                        github.close_pull_request(number=record.pr_number or 0)
                        engineer_runs_store.update(record)

                    outcomes.append(
                        PRReviewLoopOutcome(
                            decision_id=record.decision_id,
                            project=record.project,
                            pr_url=record.pr_url,
                            status="superseded",
                            reason="linked follow-up PR merged",
                            review_status=record.review_status,
                        )
                    )
                    continue

                merge_state = github.get_pr_merge_state(record.pr_number or 0)
                if merge_state == "dirty" and record.conflict_resolution_queued_at is None:
                    # pr-ownership-sweep Phase 4: do NOT file a new
                    # "Resolve merge conflict" Decision Record. The owner
                    # sweep (scheduled/pr_owner_sweep.py) walks this same
                    # record next tick, sees merge_state=dirty, and
                    # re-dispatches the original owner agent in-place on
                    # the existing branch. Sticky followup_attempts on
                    # the record itself bounds retries.
                    if not dry_run:
                        record.review_status = "conflict_queued"
                        record.conflict_resolution_queued_at = datetime.now(tz=UTC)
                        engineer_runs_store.update(record)
                    outcomes.append(
                        PRReviewLoopOutcome(
                            decision_id=record.decision_id,
                            project=record.project,
                            pr_url=record.pr_url,
                            status="conflict_queued",
                            reason="merge_state=dirty (owner sweep will retry)",
                            fix_decision_id=None,
                            review_status="conflict_queued",
                        )
                    )
                    continue

                head_sha: str | None = None
                with suppress(Exception):
                    head_sha = github.get_pull_request(record.pr_number or 0).head_sha
                # An escalated change request was made by the older checks too,
                # and the repair loop has stopped on it, so nothing else would
                # look at it again (ts-tally #6, Dec 25: blocked on a review
                # note about another PR's branch).
                stale_checks = (
                    record.review_status == "crew_approved"
                    or (
                        record.review_status == "changes_requested"
                        and record.escalated_question_id is not None
                    )
                ) and (record.review_checks_version or 0) < REVIEW_CHECKS_VERSION
                if (
                    head_sha
                    and record.reviewed_head_sha
                    and (record.reviewed_head_sha != head_sha or stale_checks)
                    and not dry_run
                ):
                    # The branch moved after approval, or the approval came
                    # from older checks than the crew runs now: either way it
                    # covered something else. Review again from the start.
                    record.reviewers = []
                    record.review_status = "not_started"
                    record.crew_approved_at = None
                    record.reviewed_head_sha = None
                    record.merge_attempted_at = None
                elif (
                    head_sha
                    and not dry_run
                    and record.review_status == "reviewing"
                    and record.reviewers
                    and all(r.comment_posted_at is not None for r in record.reviewers)
                    and (record.review_checks_version or 0) < REVIEW_CHECKS_VERSION
                ):
                    # Every reviewer posted, none approved or asked for
                    # changes, so nothing would ever move this PR. twin #116
                    # and #117 sat like this from Nov 16: the old fleet's
                    # reviewer calls failed and recorded a bare comment. Once
                    # per checks version, review again from the start.
                    record.reviewers = []
                    record.review_status = "not_started"
                    record.merge_attempted_at = None
                    record.review_checks_version = REVIEW_CHECKS_VERSION

                if loop_mode != "off" and head_sha:
                    # engineer-loop D1: verify the pushed code once per head.
                    from minions.engineer.loop import verify_and_post

                    try:
                        verify_and_post(
                            github, record, decision, head_sha=head_sha, dry_run=dry_run
                        )
                    except Exception:  # noqa: BLE001 - unverified, never crashes the sweep
                        logger.warning("verification failed for %s", record.pr_url, exc_info=True)

                ci_conclusion, details_url = github.get_pr_check_status(record.pr_number or 0)
                record.ci_conclusion = ci_conclusion
                record.ci_last_checked_at = datetime.now(tz=UTC)

                assigned_now = False
                if not record.reviewers:
                    record.reviewers = _default_reviewers(
                        decision,
                        manifest.crew_team,
                        author=record.owner_agent_id,
                        mode=loop_mode,
                    )
                    record.review_status = "assigned"
                    record.review_started_at = datetime.now(tz=UTC)
                    assigned_now = True
                    if not dry_run:
                        github.comment_on_pull_request(
                            number=record.pr_number or 0,
                            body=_assignment_comment(record),
                        )

                # Pre-fetch PR context once per PR so each reviewer dispatch
                # below sees the same diff + comment snapshot. Best-effort —
                # failures fall through (LLM reviewer treats missing context
                # as "(no files reported)").
                with suppress(Exception):
                    _LLM_CONTEXT[(record.decision_id, "files")] = github.list_pull_request_files(
                        number=record.pr_number or 0
                    )
                with suppress(Exception):
                    _LLM_CONTEXT[(record.decision_id, "comments")] = github.list_issue_comments(
                        number=record.pr_number or 0
                    )
                # Repo ground truth for the reviewer's claim check (#234).
                # Best-effort like the rest: on failure the reviewer gets
                # repo_files=None and the claim check is skipped.
                with suppress(Exception):
                    _LLM_CONTEXT[(record.decision_id, "repo_files")] = github.list_files(
                        branch=github.get_default_branch()
                    )
                # Beta R7 (ts-tally #4): doc examples may only import what the
                # project exports at the PR head. Deterministic, so a reviewer
                # can't approve past it.
                with suppress(Exception):
                    _LLM_CONTEXT[(record.decision_id, "doc_violations")] = _doc_example_check(
                        github, record
                    )

                comments_posted = 0
                for reviewer in record.reviewers:
                    if reviewer.comment_posted_at is not None:
                        continue
                    review = build_review(decision, record, reviewer, ci_conclusion, details_url)
                    if not dry_run:
                        github.comment_on_pull_request(
                            number=record.pr_number or 0,
                            body=review.body,
                        )
                    reviewer.verdict = review.verdict
                    reviewer.summary = review.summary
                    reviewer.status = (
                        "approved"
                        if review.verdict == "approve"
                        else "changes_requested"
                        if review.verdict == "request_changes"
                        else "commented"
                    )
                    reviewer.comment_posted_at = datetime.now(tz=UTC)
                    comments_posted += 1
                    if learning_store is not None and not dry_run:
                        # engineer-learning D1: the author's seat learns from it.
                        from minions.learning.reviews import capture_review

                        try:
                            capture_review(
                                learning_store,
                                record=record,
                                reviewer=reviewer,
                                verdict=review.verdict,
                                summary=review.summary,
                            )
                        except Exception:  # noqa: BLE001 - learning never breaks the review
                            logger.warning("could not capture the review", exc_info=True)
                    if review.design_question and questions_store is not None and not dry_run:
                        from minions.engineer.peer import file_design_question

                        try:
                            asked = file_design_question(
                                questions_store,
                                record=record,
                                reviewer=reviewer,
                                question=review.design_question,
                                mode=loop_mode,
                            )
                            held.add(asked.blocks or "nothing")
                        except Exception:  # noqa: BLE001 - the review stands without it
                            logger.warning("could not file design question", exc_info=True)

                if (
                    record.design_question_ids
                    and answerer is not None
                    and questions_store is not None
                    and not dry_run
                ):
                    # engineer-loop D2: the PE's pass answers open design questions.
                    from minions.engineer.peer import answer_comment, answer_design_questions

                    settled = answer_design_questions(
                        questions_store, record=record, decision=decision, answerer=answerer
                    )
                    for q in settled:
                        with suppress(Exception):
                            github.comment_on_pull_request(
                                number=record.pr_number or 0, body=answer_comment(q)
                            )
                    if settled:
                        held = held_scopes(questions_store)

                _advance_review_status(record)
                # A verdict covers one head. Stamping it on changes_requested
                # too (not only on approval) is what lets the head-moved
                # reset above re-review a repaired branch: before, a PR whose
                # crew asked for changes kept that verdict forever, whatever
                # was pushed after it (first-user test B3).
                if (
                    record.review_status in ("crew_approved", "changes_requested")
                    and record.reviewed_head_sha is None
                ):
                    record.reviewed_head_sha = head_sha
                    record.review_checks_version = REVIEW_CHECKS_VERSION

                fix_decision_id: str | None = None  # legacy field; always None post-PR-2
                outcome_status: OutcomeStatus = "assigned" if assigned_now else "reviewed"

                # PR 2 (Sprint board redesign): no more sibling fix Decisions.
                # On changes_requested, the engineer's last commit being newer
                # than the prior creator_response_posted_at means a fresh round
                # of feedback is unresolved. Bump review_round; the owner sweep
                # (which now classifies review_changes_requested) re-dispatches
                # the engineer in-place. At MAX_REVIEW_ROUNDS_PER_PR, escalate
                # to the operator via a Question Record.
                if (
                    in_place_dispatch == "owner_sweep"
                    and record.review_status == "changes_requested"
                    and record.escalated_question_id is None
                    and _engineer_advanced_since_response(record)
                ):
                    from minions.crews.engineer_runs_store import owner_handoff_state
                    from minions.scheduled.pr_owner_sweep import _observed_head

                    if record.owner_action_handoff and (
                        owner_handoff_state(record, _observed_head(github, record)) == "active"
                    ):
                        # Repair B round 4 (Dot): left to the owner at this
                        # head; nothing is asked again until the PR moves.
                        outcome_status = "handoff"
                    elif record.review_round < MAX_REVIEW_ROUNDS_PER_PR:
                        record.review_round += 1
                        record.creator_response_posted_at = datetime.now(tz=UTC)
                        if not dry_run:
                            github.comment_on_pull_request(
                                number=record.pr_number or 0,
                                body=_in_place_response_comment(record),
                            )
                        outcome_status = "creator_responded"
                    else:
                        question_id = _escalate_review_round(
                            record=record,
                            questions_store=questions_store,
                            github=github,
                            dry_run=dry_run,
                        )
                        if not dry_run:
                            record.escalated_question_id = question_id
                            # Repair B round 3 (Dot): pin the observed head.
                            from minions.scheduled.pr_owner_sweep import _observed_head

                            record.escalated_at_head = _observed_head(github, record)
                            # PR-A3b: stamp ONLY if this escalation creates the hold.
                            from minions.crews.engineer_runs_store import (
                                stamp_escalation_hold,
                            )

                            stamp_escalation_hold(record, question_id)
                        record.merge_blocked_reason = (
                            f"review_round cap of {MAX_REVIEW_ROUNDS_PER_PR} exceeded; "
                            "operator must intervene"
                        )
                        outcome_status = "handoff"

                permit: Permit | None = None
                # Task 5 census finding (a): this merge sits behind the fleet
                # kill switch like every other crew path (see below).
                kill_off = autonomy_mode() == "off"
                if (
                    record.review_status == "crew_approved"
                    and record.merge_attempted_at is None
                    # Repair B round 5 (Dot): one held predicate, which
                    # also holds an owner-only handoff at this head.
                    and not owner_only_held(record, head_sha)
                    and ci_conclusion == "success"
                    and allow_merge
                    # question-overlays D2: a live question about this PR or
                    # its plan holds its merge until it is settled.
                    and not _held(held, record)
                    # engineer-loop D1/D5: the pushed code must verify (on mode).
                    and not _verification_blocks(record, head_sha, loop_mode)
                ):
                    record.merge_attempted_at = datetime.now(tz=UTC)
                    permit = _merge_permit(
                        record=record, decision=decision, manifest=manifest, github=github,
                        settings_store=settings_store, tenant_id=tenant_id,
                    )  # fmt: skip
                    if kill_off:
                        permit = Permit(
                            False,
                            "Merges come to you: the autonomy kill switch is off"
                            " (MINIONS_AUTONOMY=off)",
                            "autonomy.kill_switch",
                            "owner",
                        )
                    if not permit.allowed:
                        # The settings say the owner merges this one: hand it over.
                        # PR-A3b: a permit hold is independent, with its
                        # own durable provenance.
                        from minions.crews.engineer_runs_store import mark_independent_hold

                        mark_independent_hold(record, permit.reason)
                        record.merge_refused_by = permit.setting
                        if not dry_run and record.human_handoff_posted_at is None:
                            github.comment_on_pull_request(
                                number=record.pr_number or 0,
                                body=_left_for_owner_comment(permit.reason),
                            )
                            record.human_handoff_posted_at = datetime.now(tz=UTC)
                        outcome_status = "handoff"
                    elif not dry_run:
                        try:
                            # Pinned to the head the crew reviewed (task 5
                            # census finding (a)): a head that moved since
                            # review refuses instead of merging unreviewed code.
                            merged = github.merge_pull_request(
                                number=record.pr_number or 0,
                                commit_title=f"Merge PR #{record.pr_number}: {decision.summary}",
                                sha=head_sha or record.reviewed_head_sha,
                            )
                        except GitHubError as e:
                            record.review_status = "merge_blocked"
                            record.merge_blocked_reason = str(e)
                            if record.human_handoff_posted_at is None:
                                github.comment_on_pull_request(
                                    number=record.pr_number or 0,
                                    body=_human_handoff_comment(record, str(e)),
                                )
                                record.human_handoff_posted_at = datetime.now(tz=UTC)
                            outcome_status = "handoff"
                        else:
                            if merged:
                                record.review_status = "merged"
                                record.pr_state = "merged"
                                record.merged_at = datetime.now(tz=UTC)
                                outcome_status = "merged"
                            else:
                                record.review_status = "merge_blocked"
                                record.merge_blocked_reason = (
                                    "GitHub merge endpoint returned merged=false"
                                )
                                outcome_status = "handoff"
                    else:
                        outcome_status = "reviewed"

                _record_requirements(
                    record, head_sha=head_sha, mode=loop_mode, permit=permit,
                    held=_held(held, record),
                )  # fmt: skip

                if not dry_run:
                    engineer_runs_store.update(record)

                outcomes.append(
                    PRReviewLoopOutcome(
                        decision_id=record.decision_id,
                        project=record.project,
                        pr_url=record.pr_url,
                        status=outcome_status,
                        assigned_reviewers=[r.role for r in record.reviewers],
                        comments_posted=comments_posted,
                        review_status=record.review_status,
                        fix_decision_id=fix_decision_id,
                    )
                )
        except Exception as e:  # noqa: BLE001
            outcomes.append(
                PRReviewLoopOutcome(
                    decision_id=record.decision_id,
                    project=record.project,
                    pr_url=record.pr_url,
                    status="error",
                    reason=f"{type(e).__name__}: {e}",
                )
            )

    # Bounded post-merge verification (Dot #747 point 5): the tenant
    # review sweep is where merge evidence arrives, so a tenant's
    # merged work orders are re-checked HERE — bounded per project,
    # isolated per project — instead of waiting for the weekly founder
    # post-deploy workflow. No deploy probes, no new owner Decision
    # from this path (tenant failures are recorded, never filed), and
    # delivery scheduling / owner gates are untouched.
    work_order_outcomes: list[Any] = []
    if tenant_id is not None and task_store is not None and not dry_run:
        from minions.scheduled.post_deploy_verify import (
            run_tenant_post_merge_work_order_checks,
        )

        class _NullNotifier:
            def notify_approval_request(self, decision: Any) -> None:
                pass

            def notify_decision_resolved(self, decision: Any) -> None:
                pass

            def notify_text(self, *, subject: str, body: str) -> None:
                pass

        tenant_manifests = [m for (tid, _n), m in manifests.items() if tid == tenant_id]
        work_order_outcomes = run_tenant_post_merge_work_order_checks(
            manifests=tenant_manifests,
            runs_store=engineer_runs_store,
            task_store=task_store,
            decision_store=store,
            notifier=_NullNotifier(),
            open_github_client=open_github_client,
            limit=post_merge_limit,
        )

    return PRReviewLoopReport(
        started_at=started,
        finished_at=datetime.now(tz=UTC).isoformat(),
        outcomes=outcomes,
        work_order_outcomes=work_order_outcomes,
    )


def held_scopes(questions_store: QuestionStoreLike | None) -> set[str]:
    """What live questions hold up (question-overlays D2). An unreadable
    store holds nothing: a question never stalls work it does not name."""
    if questions_store is None:
        return set()
    from minions.models.question import LIVE_STATUSES
    from minions.questions.ask import NOTHING, blocks_of

    try:
        live = [q for s in LIVE_STATUSES for q in questions_store.list_by_status(s)]
    except Exception:  # noqa: BLE001
        logger.warning("could not read live questions; holding nothing", exc_info=True)
        return set()
    return {b for b in (blocks_of(q) for q in live) if b != NOTHING}


def _verification_blocks(record: EngineerRunRecord, head_sha: str | None, mode: str) -> bool:
    """True when the merge must wait for the self-verification. In shadow
    mode it never waits; what it would have blocked is recorded instead."""
    if mode == "off":
        return False
    current = bool(head_sha) and record.verified_head_sha == head_sha
    if current and record.verification_ok:
        record.shadow_would_block = None
        return False
    reason = (
        "self-verification: " + "; ".join(record.verification_contradictions[:3])
        if current
        else "self-verification has not run on the pushed head"
    )
    if mode == "shadow":
        record.shadow_would_block = reason
        return False
    record.merge_blocked_reason = reason
    return True


def _record_requirements(
    record: EngineerRunRecord,
    *,
    head_sha: str | None,
    mode: str,
    permit: Permit | None,
    held: bool,
) -> None:
    """engineer-loop D3: what the PR needs to merge and what it waits on, on
    the run record. In shadow, what the new gates would block."""
    from minions.engineer import requirements as req

    reqs = req.merge_requirements(
        record,
        head_sha=head_sha,
        mode=mode,
        permit=(permit.allowed, permit.reason) if permit is not None else None,
    )
    record.requirements = [r.as_dict() for r in reqs]
    merged = record.review_status == "merged" or record.pr_state == "merged"
    record.waiting_on = None if merged else req.waiting_on(reqs, held=held)
    if mode == "shadow":
        record.shadow_would_block = req.shadow_would_block(reqs)


def held_pr(held: set[str], record: EngineerRunRecord) -> bool:
    """A live question about this PR itself holds its crew merge.

    Unlike ``_held``, a question about the PR's whole decision (a sprint)
    does not: Dec 25, go-tally #3 passed every gate and sat unmerged because
    the engineer had been stopped on another task of the same sprint, and
    that question's own default says "other work goes on"."""
    from minions.questions.ask import blocks_pr

    return bool(record.pr_url and blocks_pr(record.pr_url) in held)


def _held(held: set[str], record: EngineerRunRecord) -> bool:
    from minions.questions.ask import blocks_decision, blocks_pr

    return bool(
        (record.pr_url and blocks_pr(record.pr_url) in held)
        or blocks_decision(record.decision_id) in held
    )


# ---- the dossier rule (dossier-at-onboarding D5) ------------------------------------
#
# The dossier PR is the crew's write-up of the project, and the owner decides
# whether it merges. This rule lives in the review-loop sweep so the set of
# modules that call ``merge_pull_request`` does not grow. The owner's approval
# stands in for the crew review and the risk gate; three checks still hold
# at merge time, and a project's merge freeze and the client's branch refusal
# still apply:
#
# 1. the decision is approved;
# 2. the PR is open and its head is the one the owner was asked about;
# 3. the PR changes exactly the dossier file.
#
# Task 5 census classification: *owner-approved* — gated by the fleet kill
# switch (``MINIONS_AUTONOMY=off``) and the freeze, NOT by crew consent
# (the owner is the approver, not the crew). See docs/merge-path-census.md.

DossierAction = Literal["merged", "closed", "reasked", "waiting", "blocked", "gone"]


class DossierSweepOutcome(BaseModel):
    decision_id: str
    project: str
    action: DossierAction
    reason: str | None = None


def _dossier_extra(decision: Decision) -> dict[str, Any]:
    return dict(getattr(decision, "model_extra", None) or {})


def _save_extra(store: Any, decision: Decision, **changes: Any) -> None:
    extra = _dossier_extra(decision)
    extra.update(changes)
    decision.__pydantic_extra__ = extra
    store.save(decision)


#: The causes an observing pass may record for a merged dossier PR
#: (#534 r10). The observed outcome — merged — is a fact of the
#: GitHub read. The origin is a separate claim, and it is recorded
#: only when the record carries evidence for it: the crew's cause
#: when a standing attempt proves the crew's effect, and otherwise
#: the unverified cause — never a human inferred from the absence
#: of an attempt, never the crew inferred from a bare intent, and
#: (#534 r11) never the crew inferred from a dispatched request
#: whose response was lost: a sent attempt is only a possible
#: effect, identical in the record whether the merge landed or
#: never happened, so only a confirmed attempt — the merge's own
#: success response, durably recorded — proves the crew's effect.
MERGE_CAUSE_CREW = "merged"
MERGE_CAUSE_UNKNOWN = "merged; origin unverified"
MERGE_CAUSE_UNKNOWN_LONG = "the dossier PR was merged; origin unverified"


def _attempt_attribution(decision: Decision, *, number: int, head_sha: str | None) -> str:
    """What a standing merge attempt proves about a merge observed
    after the fact (#534 r10, narrowed in r11).

    The attempt is a small state machine, and only one state is
    evidence of an effect. ``confirmed`` — the merge call returned
    success and that receipt was recorded on the attempt before
    anything else was written — credits the merge to the crew.
    ``sent`` — the call was dispatched and its response lost —
    proves nothing about who merged (#534 r11): the record it
    leaves is identical for a merge that landed and one that never
    happened, so when an external actor merges the same head while
    a sent attempt stands, crediting the crew asserts an effect
    that may not exist. ``intent`` (claimed, possibly never sent:
    a crash between the claim and the wire leaves exactly that
    record behind while an external actor merges), a legacy attempt
    carrying no state, an attempt for another PR or head, and no
    attempt at all likewise prove nothing: the origin stays
    unverified, and the absence of an attempt is never evidence of
    a human. Only an authoritative receipt bound to the attempt —
    its confirmed state, recorded from the merge's own success
    response — upgrades the origin.
    """
    from minions.dossiers.pr import ATTEMPT_KEY

    attempt = _dossier_extra(decision).get(ATTEMPT_KEY)
    ask_url = getattr(decision, "pr_url", None)
    if (
        isinstance(attempt, dict)
        and attempt.get("pr_number") == number
        and (not ask_url or attempt.get("pr_url") == ask_url)
        and attempt.get("head_sha") == head_sha
        and attempt.get("state") == "confirmed"
    ):
        return MERGE_CAUSE_CREW
    return MERGE_CAUSE_UNKNOWN


def _patch_attempt_state(decision_store: Any, decision: Decision, state: str) -> bool:
    """Advance the standing attempt's state in place (#534 r10).

    The advance is a per-attempt CAS (#534 r11): the write lands
    only while the stored attempt is still exactly the one this
    pass read — its unique ``attempt_id``, or, for a legacy attempt
    carrying no id, the whole attempt value by scoped equality. A
    replacement attempt installed by another writer refuses the
    write, and this pass's stale progression never overwrites it.
    Returns True when the transition landed. A failure is
    logged, never swallowed: the caller degrades honestly (a lost
    ``confirmed`` leaves the attempt at ``intent``, and a later
    observation of the merge then records the origin unverified
    rather than claim a receipt that exists nowhere durable)."""
    from minions.dossiers.pr import ATTEMPT_KEY

    attempt = _dossier_extra(decision).get(ATTEMPT_KEY)
    if not isinstance(attempt, dict) or attempt.get("state") == state:
        return False
    try:
        patched = decision_store.patch_extra(
            decision.id,
            {ATTEMPT_KEY: {**attempt, "state": state}},
            expect_tenant=decision.tenant_id,
            expect_extra={ATTEMPT_KEY: attempt},
        )
    except Exception:  # noqa: BLE001 - logged; the attribution degrades, nothing breaks
        logger.warning(
            "dossier merge attempt for decision %s could not be marked %s",
            decision.id,
            state,
            exc_info=True,
        )
        return False
    return patched is not None


def _clear_attempt_cas(decision_store: Any, decision: Decision) -> bool:
    """Clear this pass's merge attempt, and only this pass's
    (#534 r11).

    The clear is guarded by the exact attempt this pass read — its
    unique id, or scoped equality for a legacy attempt — in the
    same conditional write: a replacement attempt installed by
    another writer is not this pass's to erase, and stands
    preserved. Returns True when the clear landed."""
    from minions.dossiers.pr import ATTEMPT_KEY

    attempt = _dossier_extra(decision).get(ATTEMPT_KEY)
    if not isinstance(attempt, dict):
        return False
    try:
        patched = decision_store.patch_extra(
            decision.id,
            {ATTEMPT_KEY: None},
            expect_tenant=decision.tenant_id,
            expect_extra={ATTEMPT_KEY: attempt},
        )
    except Exception:  # noqa: BLE001 - logged; the attempt stands for a later pass
        logger.warning(
            "dossier merge attempt for decision %s could not be cleared",
            decision.id,
            exc_info=True,
        )
        return False
    return patched is not None


def _mark_attempt_unknown(decision_store: Any, decision: Decision) -> None:
    """Preserve a standing merge attempt as UNKNOWN origin (#534 r10).

    The merge it aimed at has been observed and settled with the
    origin unverified; the attempt stays on the record — state
    ``unknown``, origin ``unknown`` — as the honest trace of the
    crew's unproven intent, instead of being cleared as if consumed
    or upgraded into a cause. Best-effort and never raising: the
    settle that precedes it already recorded the unverified origin,
    so a failed patch loses nothing but the annotation."""
    from minions.dossiers.pr import ATTEMPT_KEY

    attempt = _dossier_extra(decision).get(ATTEMPT_KEY)
    if not isinstance(attempt, dict) or attempt.get("state") == "unknown":
        return
    resolved = {
        **attempt,
        "state": "unknown",
        "origin": "unknown",
        "resolved_at": datetime.now(tz=UTC).isoformat(),
    }
    with suppress(Exception):
        # A per-attempt CAS (#534 r11): the annotation lands only on
        # the exact attempt this pass read, or — when the recovery's
        # finish already cleared that attempt — onto its absence, so
        # the trace is restored without ever overwriting or erasing
        # a replacement attempt another writer installed.
        patched = decision_store.patch_extra(
            decision.id,
            {ATTEMPT_KEY: resolved},
            expect_tenant=decision.tenant_id,
            expect_extra={ATTEMPT_KEY: attempt},
        )
        if patched is None:
            decision_store.patch_extra(
                decision.id,
                {ATTEMPT_KEY: resolved},
                expect_tenant=decision.tenant_id,
                expect_absent=(ATTEMPT_KEY,),
            )


def _transition_draft_lifecycle(
    decision: Decision,
    state: str,
    *,
    dossier_store: Any,
    status: Any,
    merged_at: datetime | None = None,
    pr_url: str | None = None,
) -> bool:
    """Move the linked draft's lifecycle, conditioned on the verified
    record (#534 r5).

    The evidence CAS (``record_terminal_observation``) and the lifecycle
    write used to be a check followed by a full-record save: a
    reassignment landing between them was overwritten with the old PR's
    outcome. The store's ``transition_lifecycle`` is one conditional
    write — it lands only when the stored draft still names this ask's
    project/PR/URL and still holds the terminal receipt (``state``,
    with its observation stamp) the transition is based on. A refused
    transition writes nothing, and a refusal is a quiet False like the
    evidence helpers — but a store FAILURE is not a refusal: it is
    logged, never swallowed, after the r5 Postgres transition failed
    silently on a real database while file-store tests stayed green
    (#534 r6).

    The URL bound into the store's predicate is the verified identity,
    never a value re-derived from a later mutable draft read (#534
    r7): when the caller passes ``pr_url`` — the URL from its own
    verified GitHub read, or the one recorded on the reconciliation
    marker — the stored draft must still name exactly that URL and
    that URL is what the store binds. Without a passed URL the
    draft's own URL is bound, checked against the ask exactly as in
    :func:`_stamp_terminal_observation`, so a legacy ask that carries
    no URL of its own still binds an exact nonnull URL — never a
    wildcard. Either way, a draft reassigned after the evidence CAS —
    even to the same PR number in another repo, carrying its own
    terminal stamp — refuses here instead of being marked with the
    read PR's outcome.
    """
    from minions.dossiers.pr import pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY

    if dossier_store is None or state not in ("merged", "closed"):
        return False
    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    if not draft_id:
        return False
    number, _, _ = pinned(decision)
    if number is None:
        return False
    try:
        draft = dossier_store.get(str(draft_id))
    except Exception:  # noqa: BLE001 - logged, and a refused transition never sinks the sweep
        logger.warning(
            "dossier lifecycle transition for decision %s could not read its draft",
            decision.id,
            exc_info=True,
        )
        return False
    ask_url = getattr(decision, "pr_url", None)
    if (
        draft is None
        or draft.project != decision.project
        or draft.pr_number != number
        or not draft.pr_url
        or (ask_url and draft.pr_url != ask_url)
        or (pr_url is not None and draft.pr_url != pr_url)
    ):
        return False
    try:
        return bool(
            dossier_store.transition_lifecycle(
                str(draft_id),
                project=decision.project,
                pr_number=number,
                pr_url=pr_url if pr_url is not None else draft.pr_url,
                gh_pr_state=state,
                status=status,
                merged_at=merged_at,
            )
        )
    except Exception:  # noqa: BLE001 - surfaced in the log, refused in the return
        logger.warning(
            "dossier lifecycle transition failed for decision %s",
            decision.id,
            exc_info=True,
        )
        return False


def _record_merge_reconcile(
    decision_store: Any,
    decision: Decision,
    *,
    number: int,
    pr_url: str,
    head_sha: str | None,
    merged_at: datetime,
    target_status: DecisionStatus,
    reason: str,
) -> dict[str, Any] | None:
    """Mark an ask whose merge is a fact but whose draft receipt or
    lifecycle did not land, for the sweep's read-only reconciling pass
    (#534 r5/r6).

    Written BEFORE the ask's status settle, so a failure between the
    two writes leaves the marker standing and the next pass routes the
    ask — pending, approved, executed, or timed out — to the
    reconciling pass instead of losing the receipt. Only a linked draft
    has a receipt or lifecycle to reconcile; an ask without one stands
    on its recorded outcome alone.

    The marker carries the settlement the effect still owes (#534
    r7): the ask's status at this moment (``origin_status``), the
    status it must reach (``target_status``) and the cause recorded
    for it (``reason``) — plus the exact PR URL from the verified
    GitHub read. The reconciling pass finishes a still-unsettled ask
    with that recorded cause and binds the draft by that recorded
    URL; it never re-derives either from a later read, so a crew
    merge whose settle was lost is never relabelled "merged by hand"
    by the pass that recovers it, and a draft reassigned since the
    merge is never touched on this marker's say-so.

    The marker also binds the attempt it was recorded under (#534
    r12): the exact merge attempt standing on the record at this
    moment, copied into the marker's ``attempt`` field — or an
    explicit None when no attempt stands, so a recorded absence is
    distinguishable from a legacy marker that names no attempt at
    all. The recovery may clear only the attempt the marker binds:
    an attempt another writer installed after the marker — above
    all a replacement claim on a re-pinned approval — is not the
    recovery's to erase, however it reads at recovery time.

    The write itself is the store's guarded patch (#534 r9): it merges
    the marker into the record as freshly read under the store's lock,
    so it can never write back this pass's stale copy over a
    concurrent owner answer or newer metadata. The install is also
    a CAS on the marker slot itself (#534 r12): it lands only while
    no marker stands, so a marker another writer installed in this
    pass's window is never overwritten by this pass's older effect —
    that writer owns its recovery. Returns the marker written, or
    None when no marker was written (no linked draft, or the
    guarded write refused — the record changed under this pass).
    """
    from minions.dossiers.pr import ATTEMPT_KEY, RECONCILE_KEY
    from minions.dossiers.refresh import DRAFT_ID_KEY

    if not _dossier_extra(decision).get(DRAFT_ID_KEY):
        return None
    standing_attempt = _dossier_extra(decision).get(ATTEMPT_KEY)
    marker: dict[str, Any] = {
        "effect": "merged",
        "pr_number": number,
        "pr_url": pr_url,
        "head_sha": head_sha,
        "merged_at": merged_at.isoformat(),
        "origin_status": decision.status.value,
        "target_status": target_status.value,
        "reason": reason,
        "attempt": dict(standing_attempt) if isinstance(standing_attempt, dict) else None,
    }
    patched = decision_store.patch_extra(
        decision.id,
        {RECONCILE_KEY: marker},
        expect_tenant=decision.tenant_id,
        expect_absent=(RECONCILE_KEY,),
    )
    return marker if patched is not None else None


def merge_dossier_pr(
    decision: Decision,
    *,
    github: Any,
    decision_store: Any,
    dossier_store: Any,
    frozen: bool,
    kill_switch_off: bool = False,
    now: datetime | None = None,
) -> DossierSweepOutcome:
    """Merge an approved dossier PR when all three checks hold (D5 step 3).

    Owner-approved class (task 5 census): the kill switch and the freeze
    gate this merge; crew consent does not."""
    from minions.dossiers.pr import (
        ATTEMPT_KEY,
        BLOCKED_KEY,
        HEAD_SHA_KEY,
        PR_NUMBER_KEY,
        RECONCILE_KEY,
        pinned,
    )
    from minions.models.dossier import DossierStatus

    def out(action: DossierAction, reason: str | None = None) -> DossierSweepOutcome:
        return DossierSweepOutcome(
            decision_id=str(decision.id), project=decision.project, action=action, reason=reason
        )

    def guarded_settle(target: DecisionStatus, reason: str, *, clear_attempt: bool = False) -> Any:
        """Settle this ask from APPROVED in one conditional store
        write (#534 r9): the settle lands only on a record still
        standing at APPROVED, so a terminal owner answer that landed
        mid-pass is preserved exactly as stored — the first-pass
        counterpart of the recovery's marked CAS.

        The settle is also guarded by the exact pin this pass acted
        on (#534 r12): the PR number, head, target path, linked
        draft and PR URL it read, checked in the same locked write.
        A record re-pinned mid-pass — a new head approved in place
        of the one this pass merged or observed — is a different
        approval, and this pass's effect must not close it; the
        write refuses and the caller reports the ask as waiting on
        the standing approval instead.

        When the settle would also clear the merge attempt, the
        clear is a per-attempt CAS (#534 r11): the guarded write
        carries this pass's exact attempt as an expectation, and if
        another writer replaced the attempt mid-pass the write
        refuses — the settle is then retried without the clear (the
        pin guard kept), so the ask still settles and the
        replacement attempt stands preserved for its own writer.
        Returns the settled record, or None when a guard refused."""
        from minions.dossiers.pr import HEAD_SHA_KEY, PR_NUMBER_KEY
        from minions.dossiers.refresh import DRAFT_ID_KEY, TARGET_PATH_KEY

        pin_guard: dict[str, Any] = {
            PR_NUMBER_KEY: number,
            HEAD_SHA_KEY: head_sha,
            TARGET_PATH_KEY: path,
        }
        draft_id_here = _dossier_extra(decision).get(DRAFT_ID_KEY)
        if draft_id_here:
            pin_guard[DRAFT_ID_KEY] = draft_id_here
        attempt_guard: dict[str, Any] | None = None
        if clear_attempt:
            standing = _dossier_extra(decision).get(ATTEMPT_KEY)
            if isinstance(standing, dict):
                attempt_guard = {ATTEMPT_KEY: standing}
        expect: dict[str, Any] = dict(pin_guard)
        if attempt_guard is not None:
            expect.update(attempt_guard)
        done = decision_store.settle_guarded(
            decision.id,
            expect_tenant=decision.tenant_id,
            origin_status=DecisionStatus.APPROVED,
            target_status=target,
            reason=reason,
            clear_keys=(ATTEMPT_KEY,) if clear_attempt else (),
            expect_extra=expect,
            expect_pr_url=decision.pr_url,
        )
        if done is None and attempt_guard is not None:
            done = decision_store.settle_guarded(
                decision.id,
                expect_tenant=decision.tenant_id,
                origin_status=DecisionStatus.APPROVED,
                target_status=target,
                reason=reason,
                expect_extra=pin_guard,
                expect_pr_url=decision.pr_url,
            )
        if done is not None:
            decision.status = done.status
            decision.resolved_at = done.resolved_at
            decision.resolved_reason = done.resolved_reason
        return done

    number, head_sha, path = pinned(decision)
    if decision.status != DecisionStatus.APPROVED:
        return out("waiting", "not approved")
    if number is None or not head_sha or not path:
        return out("blocked", "the ask does not name a PR, head and file")
    pr = github.get_pull_request(number)
    if not _response_bound_to_ask(decision, pr, dossier_store=dossier_store):
        # The merge path re-reads the PR; that read is bound to the ask
        # before anything acts on it (#534 r3) — a same-number response
        # from another repo settles and merges nothing.
        return out("blocked", "the GitHub response did not match the asked-about pull request")
    if pr.merged:
        # The observed outcome and the attribution are recorded
        # separately (#534 r10). The merge is a fact of this read.
        # Its origin is a claim the record must carry evidence for:
        # only a standing attempt CONFIRMED on the merge's own
        # success response credits the crew. A sent attempt — the
        # request dispatched, its response lost — is only a possible
        # effect, identical in the record whether the merge landed
        # or never happened (#534 r11); a bare intent (claimed,
        # possibly never sent) and no attempt at all likewise leave
        # the origin unverified. In r9 any bound attempt settled the
        # ask with the crew's cause and the absence of one asserted
        # "merged by hand": causality inferred from an intent that
        # may never have reached the wire, and a human inferred from
        # missing evidence. Neither inference survives.
        cause = _attempt_attribution(decision, number=number, head_sha=head_sha)
        crew_attempt = cause == MERGE_CAUSE_CREW
        if not _terminal_evidence_recorded(
            decision,
            "merged",
            dossier_store=dossier_store,
            pr_title=getattr(pr, "title", None),
            now=now,
            pr_url=pr.html_url,
        ):
            # Observed, but the evidence did not land: settling would
            # strand the ask over an "open" record (#534 r3). Retryable.
            return out(
                "waiting",
                "the PR was merged, but that terminal observation is not recorded yet",
            )
        if not _transition_draft_lifecycle(
            decision,
            "merged",
            dossier_store=dossier_store,
            status=DossierStatus.MERGED,
            pr_url=pr.html_url,
        ):
            # The merge is a fact and its receipt landed, but the
            # lifecycle write itself was refused — a transient store
            # failure, or the draft changed under the ask. Record the
            # read-only reconciliation BEFORE settling, so a later pass
            # finishes the draft instead of stranding it PR_OPEN under
            # a settled ask (#534 r6). The marker records the cause
            # established above, so the recovering pass never re-derives
            # it (#534 r9).
            _record_merge_reconcile(
                decision_store,
                decision,
                number=number,
                pr_url=pr.html_url,
                head_sha=head_sha,
                merged_at=now or datetime.now(tz=UTC),
                target_status=DecisionStatus.EXECUTED,
                reason=cause,
            )
        guarded_settle(DecisionStatus.EXECUTED, cause, clear_attempt=crew_attempt)
        if not crew_attempt:
            # The attempt (if any) is not consumed by an effect it
            # cannot be credited with: it stays on the record as the
            # unknown-origin trace of the crew's unproven intent
            # (#534 r10).
            _mark_attempt_unknown(decision_store, decision)
        return out("gone", "already merged")
    if pr.state != "open":
        if not _terminal_evidence_recorded(
            decision,
            "closed",
            dossier_store=dossier_store,
            pr_title=getattr(pr, "title", None),
            now=now,
            pr_url=pr.html_url,
        ):
            return out(
                "waiting",
                "the dossier PR was closed, but that terminal observation is not recorded yet",
            )
        guarded_settle(DecisionStatus.TIMED_OUT, "the dossier PR was closed")
        return out("gone", "the PR was closed")
    if pr.head_sha != head_sha:
        return out("reasked", "the PR's head changed after the owner was asked")
    files = {f.get("filename") for f in github.list_pull_request_files(number, per_page=100)}
    if files != {path}:
        reason = f"the PR changes more than {path}: {', '.join(sorted(str(f) for f in files))}"
        if _dossier_extra(decision).get(BLOCKED_KEY) != reason:
            # A guarded patch, not a whole-record save of this pass's
            # copy (#534 r9): the refusal note can never write back a
            # stale status over a concurrent owner answer.
            decision_store.patch_extra(
                decision.id, {BLOCKED_KEY: reason}, expect_tenant=decision.tenant_id
            )
        return out("blocked", reason)
    if kill_switch_off:
        return out("waiting", "the autonomy kill switch is off (MINIONS_AUTONOMY=off)")
    if frozen:
        return out("waiting", "agent merges are frozen for this project")
    # Claim the merge BEFORE the possible external effect (#534
    # r10). The claim is a conditional write, not a note: it lands
    # only while the stored record still stands APPROVED under the
    # exact tenant, project and linked-draft binding this pass read,
    # with no unconsumed attempt already standing — checked against
    # the record in the same locked write that commits the claim.
    # In r9 the fence was a plain guarded patch: it checked the
    # tenant alone, its caller ignored the record it returned, and
    # an owner rejection landing in the claim's own write window
    # left the record REJECTED while the pass merged anyway. A claim
    # that loses its race refuses here, before any external effect;
    # no lock is held across the network call — the claim is the
    # last write before it, and the merge call itself is pinned to
    # the claimed head.
    #
    # The claim also binds the exact approval it sends on (#534
    # r11): every persisted pin field this pass read — the PR
    # number, the head, the target path, the linked draft, and the
    # record's PR URL as a field, an expected None binding a legacy
    # record that carries none exactly — is an expectation of the
    # same CAS. In r10 the pin itself was unguarded: a re-pin
    # landing in the claim's own write window left the claim
    # standing, and the pass merged on its stale copy's head — a
    # different approval than the one currently stored. A stale
    # copy must never merge on a changed pin.
    from minions.dossiers.refresh import DRAFT_ID_KEY, TARGET_PATH_KEY

    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    attempt = {
        "effect": "merge_attempt",
        "attempt_id": uuid4().hex,
        "state": "intent",
        "pr_number": number,
        "pr_url": pr.html_url,
        "head_sha": head_sha,
        "recorded_at": (now or datetime.now(tz=UTC)).isoformat(),
    }
    pin_expectation: dict[str, Any] = {
        PR_NUMBER_KEY: number,
        HEAD_SHA_KEY: head_sha,
        TARGET_PATH_KEY: path,
    }
    if draft_id:
        pin_expectation[DRAFT_ID_KEY] = draft_id
    claimed = decision_store.patch_extra(
        decision.id,
        {ATTEMPT_KEY: attempt},
        expect_tenant=decision.tenant_id,
        expect_status=DecisionStatus.APPROVED,
        expect_project=decision.project,
        expect_extra=pin_expectation,
        expect_pr_url=decision.pr_url,
        expect_absent=(ATTEMPT_KEY,),
    )
    if claimed is None:
        return out(
            "waiting",
            "the merge claim did not land on the approved ask as read; nothing was merged",
        )
    # This pass's copy now carries the claim it just committed, so
    # the state transitions below patch the attempt as claimed.
    decision.__pydantic_extra__ = {
        **_dossier_extra(decision),
        ATTEMPT_KEY: attempt,
    }
    try:
        merged = github.merge_pull_request(
            number=number,
            commit_title=f"dossier: {path} (#{number})",
            sha=head_sha,
        )
    except GitHubError as e:
        if e.status_code is None or e.status_code >= 500:
            # Ambiguous (#534 r10): a 5xx or a lost response is not
            # proof of refusal — the merge may have landed. The
            # attempt is kept and marked SENT (the crew's request is
            # known to have been dispatched at this exact PR and
            # head) for read-only reconciliation: a later pass
            # observes the PR and settles from the record. The
            # uncertain effect is never resent — the claim CAS
            # refuses a second claim while this attempt stands. And
            # the observation settles with the origin UNVERIFIED
            # (#534 r11): sent is only a possible effect, identical
            # in the record whether the merge landed or never
            # happened, so it never credits the crew — only a
            # confirmed success response does.
            _patch_attempt_state(decision_store, decision, "sent")
            reason = (
                f"GitHub's answer to the merge was lost ({e}); "
                "whether it merged is reconciled on a later pass"
            )[:300]
            if _dossier_extra(decision).get(BLOCKED_KEY) != reason:
                decision_store.patch_extra(
                    decision.id, {BLOCKED_KEY: reason}, expect_tenant=decision.tenant_id
                )
            return out("waiting", reason)
        # A definitive refusal — branch protection, a moved head, a
        # conflict: the effect provably did not happen, so the
        # attempt is cleared (it effected nothing) and the refusal is
        # recorded once. The owner merges by hand. The clear is a
        # per-attempt CAS (#534 r11): only this pass's own attempt is
        # erased — a replacement installed by another writer stands.
        reason = f"GitHub refused the merge: {e}"[:300]
        if _dossier_extra(decision).get(BLOCKED_KEY) != reason:
            decision_store.patch_extra(
                decision.id, {BLOCKED_KEY: reason}, expect_tenant=decision.tenant_id
            )
        _clear_attempt_cas(decision_store, decision)
        return out("blocked", reason)
    if not merged:
        _clear_attempt_cas(decision_store, decision)
        return out("blocked", "GitHub did not merge it")
    # The merge call returned success: that response is the receipt,
    # and it is recorded on the attempt BEFORE anything else is
    # written (#534 r10). If the marker write below is the one that
    # is lost, the observing pass still finds a CONFIRMED attempt and
    # credits the crew. A crash in the narrow window before this
    # patch degrades the attribution to unverified — honestly, since
    # the receipt then exists nowhere durable. The recording is a
    # per-attempt CAS (#534 r11): if another writer replaced the
    # attempt while the response was in flight, the confirmation
    # does not land on the replacement — this pass's effect is
    # still settled below from its own response, but the newer
    # attempt is left standing, untouched, for its own writer.
    attempt_confirmed = _patch_attempt_state(decision_store, decision, "confirmed")
    confirmed_attempt = {**attempt, "state": "confirmed"}
    if attempt_confirmed:
        # This pass's copy now carries the attempt as confirmed, so
        # the reconcile marker written below binds the attempt as it
        # stands in the store (#534 r12) — the recovery may clear
        # exactly that attempt, and no other.
        decision.__pydantic_extra__ = {
            **_dossier_extra(decision),
            ATTEMPT_KEY: confirmed_attempt,
        }
    # The merge is executed and irreversible: the effect is recorded on
    # the ask itself (EXECUTED below) and never replayed. The draft is
    # touched only through the identity-bound terminal CAS — the
    # evidence stamp lands there or nowhere — and the lifecycle flip is
    # itself one conditional store write on that recorded evidence
    # (#534 r5): a refusal at either step (a newer verified receipt
    # already on record, the linked draft reassigned to another PR
    # between the CAS and the flip, a transient store failure) leaves
    # the draft exactly as it was for the sweep's reconciling pass to
    # finish from read-only GitHub reads — never a second merge.
    #
    # The causal marker is written for EVERY successful crew effect
    # (#534 r8), before the receipt, the lifecycle and the settle —
    # not only when one of those writes fails. In r7 a merge whose
    # receipt and lifecycle both landed but whose settle alone was
    # lost left no marker, so the next pass took the hand-merge
    # branch below and settled the ask with the cause rewritten to
    # "merged by hand": the crew's effect relabelled as a human's.
    # The marker now stands from the moment the merge lands and
    # clears only once the receipt, the lifecycle AND the settle are
    # all durable. The one window r8 left — the failure between the
    # external success and the marker write itself — is fenced by
    # the attempt claimed before the effect and confirmed on the
    # merge's own response before the marker is attempted (#534
    # r9/r10): an observing pass reads the confirmed attempt and
    # settles with the crew's cause, never an asserted hand merge.
    # An attempt that never got past intent — a crash before the
    # send, a confirmation that was itself lost — settles the same
    # observation with the origin unverified (#534 r10).
    #
    # The finish itself is one conditional store write (#534 r9).
    # When the receipt and the lifecycle are durable, the marked CAS
    # settles the ask and clears the marker and the attempt together,
    # as a patch of the freshly read record — metadata another writer
    # landed during the finish survives, and a marker replaced
    # mid-finish refuses the whole finish. When they are not durable,
    # the settle is the guarded one — it lands only on the matching
    # origin — and the marker stays for the reconciling pass.
    merged_at = now or datetime.now(tz=UTC)
    marker = _record_merge_reconcile(
        decision_store,
        decision,
        number=number,
        pr_url=pr.html_url,
        head_sha=head_sha,
        merged_at=merged_at,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
    )
    reconciled = _terminal_evidence_recorded(
        decision,
        "merged",
        dossier_store=dossier_store,
        pr_title=getattr(pr, "title", None),
        now=now,
        pr_url=pr.html_url,
    ) and _transition_draft_lifecycle(
        decision,
        "merged",
        dossier_store=dossier_store,
        status=DossierStatus.MERGED,
        merged_at=merged_at,
        pr_url=pr.html_url,
    )
    if reconciled and marker is not None:
        # The finish's clear of the attempt is a per-attempt CAS
        # (#534 r11): the marked write carries this pass's confirmed
        # attempt as an expectation, so it settles and clears only
        # while the stored attempt is still this pass's own. If
        # another writer replaced the attempt mid-finish, the write
        # refuses and is retried without the clear — the ask and the
        # marker settle, and the replacement attempt stands.
        #
        # Both writes also carry the claim's pin expectation and the
        # record's PR URL (#534 r12): the settle lands only on the
        # approval this pass merged on. In r11 the retry without the
        # attempt guard was unguarded, so a re-pin landing during
        # the merge — a new head approved in place of the merged
        # one, with its own attempt installed — was settled
        # EXECUTED by the old effect: the fallback dropped the one
        # guard that refused and kept no other. The retry now drops
        # only the attempt expectation; the pin guard is never
        # dropped, and a moved pin refuses both writes.
        finish_expect: dict[str, Any] = dict(pin_expectation)
        if attempt_confirmed:
            finish_expect[ATTEMPT_KEY] = confirmed_attempt
        done = decision_store.settle_marked(
            decision.id,
            mark_key=RECONCILE_KEY,
            expect_mark=marker,
            expect_tenant=decision.tenant_id,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            also_clear=(ATTEMPT_KEY,) if attempt_confirmed else (),
            expect_extra=finish_expect,
            expect_pr_url=decision.pr_url,
        )
        if done is None and attempt_confirmed:
            done = decision_store.settle_marked(
                decision.id,
                mark_key=RECONCILE_KEY,
                expect_mark=marker,
                expect_tenant=decision.tenant_id,
                origin_status=DecisionStatus.APPROVED,
                target_status=DecisionStatus.EXECUTED,
                reason="merged",
                expect_extra=dict(pin_expectation),
                expect_pr_url=decision.pr_url,
            )
        if done is None:
            # The marker this pass wrote was cleared or replaced by
            # another writer mid-finish, or the approval this pass
            # merged on was re-pinned under it: that writer owns
            # the record now. This pass settles nothing and clears
            # nothing; the recorded merge stands in its marker for
            # a later pass to reconcile, and the standing approval
            # and its attempt are preserved exactly as stored.
            return out(
                "waiting",
                "the recorded merge changed under this pass; a later pass reconciles",
            )
        decision.status = done.status
        decision.resolved_at = done.resolved_at
        decision.resolved_reason = done.resolved_reason
    else:
        settled = guarded_settle(DecisionStatus.EXECUTED, "merged", clear_attempt=marker is None)
        if settled is None:
            # A guard refused — above all the pin guard (#534 r12):
            # the approval this pass merged on changed under it, so
            # its effect settles nothing. The merge itself is a fact
            # and stands recorded in the marker (when one was
            # written) for the reconciling pass; the standing
            # approval is preserved for its own pass.
            return out(
                "waiting",
                "the approval changed under this pass; the recorded merge "
                "stands for reconciliation",
            )
    return out("merged")


def close_declined_dossier_pr(
    decision: Decision,
    *,
    github: Any,
    decision_store: Any,
    dossier_store: Any,
    now: datetime | None = None,
) -> DossierSweepOutcome:
    """D5 step 4: the owner declined. Close the PR with a comment; the crew
    keeps using the dossier."""
    from minions.dossiers.pr import CLOSED_KEY, pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY
    from minions.models.dossier import DossierStatus

    number, _, _ = pinned(decision)
    if number is not None:
        pr = github.get_pull_request(number)
        if not _response_bound_to_ask(decision, pr, dossier_store=dossier_store):
            # Not the asked-about PR: no comment, no close, no evidence,
            # no local settle — a later pass with the right read performs
            # the decline (#534 r3).
            return DossierSweepOutcome(
                decision_id=str(decision.id),
                project=decision.project,
                action="waiting",
                reason="the GitHub response did not match the asked-about pull request",
            )
        if pr.state == "open":
            github.comment_on_pull_request(
                number=number,
                body=(
                    "The owner declined this dossier, so it is closed without merging. "
                    "Minions keeps it and the crew still uses it."
                ),
            )
            github.close_pull_request(number=number)
        if not _terminal_evidence_recorded(
            decision,
            "merged" if pr.merged else "closed",
            dossier_store=dossier_store,
            pr_title=getattr(pr, "title", None),
            now=now,
            pr_url=pr.html_url,
        ):
            # The close happened (or already had), but the terminal
            # evidence did not land. The owner's decline stands recorded
            # on the decision itself — they are never asked again — but
            # CLOSED_KEY is written only over a recorded receipt, so a
            # later pass retries the reconciliation; its read sees the
            # PR already closed, so nothing is commented on or closed
            # twice (#534 r4).
            return DossierSweepOutcome(
                decision_id=str(decision.id),
                project=decision.project,
                action="waiting",
                reason="the dossier PR was closed, but that terminal observation is not recorded yet",
            )
        # The lifecycle gate applies exactly when a draft write would:
        # an ask with no linked draft (or no store) has no lifecycle to
        # condition, and settles as before.
        linked_draft = _dossier_extra(decision).get(DRAFT_ID_KEY)
        if (
            dossier_store is not None
            and linked_draft
            and not _transition_draft_lifecycle(
                decision,
                "merged" if pr.merged else "closed",
                dossier_store=dossier_store,
                status=DossierStatus.KEPT,
                pr_url=pr.html_url,
            )
        ):
            # The evidence landed, but the lifecycle write itself was
            # refused — the linked draft changed under this ask (a
            # reassignment, or another path's settle) between the CAS
            # and the flip. CLOSED_KEY is written only over a completed
            # lifecycle, so a later pass retries the reconciliation
            # instead of stranding the changed draft under this PR's
            # decline (#534 r5). The decline itself stays recorded; the
            # retry's read sees the PR already closed, so nothing is
            # commented on or closed twice.
            return DossierSweepOutcome(
                decision_id=str(decision.id),
                project=decision.project,
                action="waiting",
                reason="the dossier PR was closed, but the draft's lifecycle is not reconciled yet",
            )
    _save_extra(decision_store, decision, **{CLOSED_KEY: (now or datetime.now(tz=UTC)).isoformat()})
    return DossierSweepOutcome(
        decision_id=str(decision.id), project=decision.project, action="closed"
    )


def reask_dossier(
    decision: Decision,
    *,
    github: Any,
    decision_store: Any,
    notifier: Any,
    dossier_store: Any = None,
) -> DossierSweepOutcome:
    """D5 step 5: someone pushed to the PR. Withdraw this ask and ask again
    about the new head; the merge checks run on that one."""
    from minions.dossiers.pr import ask_to_merge, pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY, TARGET_PATH_KEY

    number, _, path = pinned(decision)
    assert number is not None
    pr = github.get_pull_request(number)
    if not _response_bound_to_ask(decision, pr, dossier_store=dossier_store):
        # The re-ask is filed from this re-read's URL and head; a response
        # that is not the asked-about PR files nothing (#534 r3).
        return DossierSweepOutcome(
            decision_id=str(decision.id),
            project=decision.project,
            action="waiting",
            reason="the GitHub response did not match the asked-about pull request",
        )
    extra = _dossier_extra(decision)
    ask_to_merge(
        project=decision.project,
        tenant_id=decision.tenant_id,
        draft_id=str(extra.get(DRAFT_ID_KEY) or ""),
        path=str(path or extra.get(TARGET_PATH_KEY) or ""),
        pr_number=number,
        pr_url=pr.html_url,
        head_sha=str(pr.head_sha or ""),
        store=decision_store,
        notifier=notifier,
    )
    return DossierSweepOutcome(
        decision_id=str(decision.id),
        project=decision.project,
        action="reasked",
        reason="the PR's head changed; the owner is asked about the new head",
    )


def _response_matches_ask(decision: Decision, pr: Any, *, dossier_store: Any) -> bool:
    """Bind a GitHub response to the exact ask before anything acts on it (#534 r2).

    The sweep reads a PR by number from the project's client, but a response
    is only evidence — and only a basis for terminal handling, a re-ask, or
    a merge — when it names the very PR the owner was asked about: same
    number, same URL as the ask (``decision.pr_url``), and, when the linked
    draft can be loaded, the same project/number/URL on the draft. Anything
    else (a wrong-repo same-number response is the reproduced case) is
    refused: no observation, no re-ask, no terminal handling, no merge.
    No new API call is made; the check runs on the already-read response.
    """
    from minions.dossiers.pr import pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY

    number, _, _ = pinned(decision)
    url = getattr(pr, "html_url", None)
    if number is None or getattr(pr, "number", None) != number or not url:
        return False
    ask_url = getattr(decision, "pr_url", None)
    if ask_url and url != ask_url:
        return False
    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    if dossier_store is not None and draft_id:
        try:
            draft = dossier_store.get(str(draft_id))
        except Exception:  # noqa: BLE001 - an unreadable draft cannot widen trust
            draft = None
        if draft is not None and (
            draft.project != decision.project
            or draft.pr_number != number
            or not draft.pr_url
            or draft.pr_url != url
        ):
            return False
    return True


def _response_bound_to_ask(decision: Decision, pr: Any, *, dossier_store: Any) -> bool:
    """Bind a GitHub response to the ask before the sweep ACTS on it (#534 r3).

    The decline, approved-merge and re-ask paths mutate the world — a
    comment, a close, a merge, a new ask — so the read they act on needs
    provenance, not just a matching number: the response URL must equal an
    anchor, either the ask's own ``pr_url`` or the linked draft's
    ``pr_url`` once the draft's project/number check out. A present-but-
    wrong anchor refuses outright, and when no anchor is present or
    readable the number alone binds nothing and the caller must not act.
    No new API call: the check runs on the already-read response and the
    already-stored draft.
    """
    from minions.dossiers.pr import pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY

    number, _, _ = pinned(decision)
    url = getattr(pr, "html_url", None)
    if number is None or getattr(pr, "number", None) != number or not url:
        return False
    bound = False
    ask_url = getattr(decision, "pr_url", None)
    if ask_url:
        if url != ask_url:
            return False
        bound = True
    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    if dossier_store is not None and draft_id:
        try:
            draft = dossier_store.get(str(draft_id))
        except Exception:  # noqa: BLE001 - an unreadable draft cannot widen trust
            draft = None
        if draft is not None:
            if (
                draft.project != decision.project
                or draft.pr_number != number
                or not draft.pr_url
                or draft.pr_url != url
            ):
                return False
            bound = True
    return bound


def _stamp_terminal_observation(
    decision: Decision,
    state: str,
    *,
    dossier_store: Any,
    pr_title: str | None = None,
    now: datetime | None = None,
    pr_url: str | None = None,
) -> bool:
    """Record a verified merged/closed read as dossier evidence (#534 r2).

    The terminal counterpart of :func:`_stamp_open_observation`: when the
    sweep (or the merge/decline paths) has read the asked-about PR and
    found it merged or closed, that fact reconciles the draft's
    ``gh_pr_state`` / ``last_synced_at`` through the monotonic metadata CAS
    (``record_terminal_observation``) instead of leaving an earlier "open"
    stamp standing as if current. Metadata-only: the ask and the local
    lifecycle are settled by the callers exactly as before, and an external
    close is recorded as GitHub state — never as an owner decline. Every
    failure here is a quiet False; evidence must never sink the sweep.

    ``pr_url`` is the URL from the caller's own verified GitHub read
    (#534 r7): when given, the stamp binds to THAT identity — the
    stored draft must still name it, and the CAS copy carries it, so a
    draft reassigned between the read and this stamp (even to the same
    PR number in another repo) refuses instead of stamping the new
    record with the old PR's terminal state.
    """
    from minions.dossiers.pr import pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY

    if dossier_store is None or state not in ("merged", "closed"):
        return False
    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    if not draft_id:
        return False
    try:
        draft = dossier_store.get(str(draft_id))
    except Exception:  # noqa: BLE001 - evidence must never sink the sweep
        return False
    number, _, _ = pinned(decision)
    ask_url = getattr(decision, "pr_url", None)
    if (
        draft is None
        or draft.project != decision.project
        or number is None
        or draft.pr_number != number
        or not draft.pr_url
        or (ask_url and draft.pr_url != ask_url)
        or (pr_url is not None and draft.pr_url != pr_url)
    ):
        return False
    observed = draft.model_copy(
        update={
            "gh_pr_state": state,
            "last_synced_at": now or datetime.now(tz=UTC),
            "pr_title": pr_title or draft.pr_title,
        }
    )
    with suppress(Exception):
        return bool(dossier_store.record_terminal_observation(observed))
    return False


def _terminal_receipt_recorded(
    decision: Decision,
    state: str,
    *,
    dossier_store: Any,
    pr_url: str | None = None,
) -> bool:
    """True when the draft already durably holds this terminal state (#534 r3).

    The settle gate's second leg: a terminal observation another observer
    already recorded is a durable receipt, so an ask may settle on it even
    when this pass's own stamp was refused as stale. The stores' monotonic
    CAS keeps the freshest evidence and a terminal state is never silently
    overwritten by an open one, so a stored terminal state is the newest
    word. Identity binds exactly as in :func:`_stamp_terminal_observation`
    — including, when the caller passes ``pr_url``, the URL from its own
    verified GitHub read (#534 r7) — and the receipt must carry its
    observation stamp: a bare state string with no ``last_synced_at`` is
    a claim, not a receipt, and settles nothing (#534 r4).
    """
    from minions.dossiers.pr import pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY

    if dossier_store is None or state not in ("merged", "closed"):
        return False
    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    if not draft_id:
        return False
    try:
        draft = dossier_store.get(str(draft_id))
    except Exception:  # noqa: BLE001 - evidence must never sink the sweep
        return False
    number, _, _ = pinned(decision)
    ask_url = getattr(decision, "pr_url", None)
    return bool(
        draft is not None
        and draft.project == decision.project
        and number is not None
        and draft.pr_number == number
        and draft.pr_url
        and (not ask_url or draft.pr_url == ask_url)
        and (pr_url is None or draft.pr_url == pr_url)
        and draft.gh_pr_state == state
        and draft.last_synced_at is not None
    )


def _terminal_evidence_recorded(
    decision: Decision,
    state: str,
    *,
    dossier_store: Any,
    pr_title: str | None = None,
    now: datetime | None = None,
    pr_url: str | None = None,
) -> bool:
    """Whether a terminal state is durably recorded for this ask (#534 r3).

    An ask may settle on a terminal read only when the evidence actually
    landed: this pass's CAS stamp, or a matching durable receipt already
    in the store. A refused stamp — a newer open observation is on record,
    or the store failed — leaves the ask unsettled and retryable instead
    of timing it out over evidence that still says "open", indefinitely.
    ``pr_url`` threads the caller's verified GitHub read through both
    legs (#534 r7), so the receipt that counts is the one naming the PR
    that was actually read.
    """
    return _stamp_terminal_observation(
        decision, state, dossier_store=dossier_store, pr_title=pr_title, now=now, pr_url=pr_url
    ) or _terminal_receipt_recorded(decision, state, dossier_store=dossier_store, pr_url=pr_url)


def _stamp_open_observation(
    decision: Decision,
    pr: Any,
    *,
    dossier_store: Any,
    now: datetime | None = None,
) -> bool:
    """Record the sweep's verified open read as dossier evidence (#534).

    The PR_REVIEW sweep already reads the exact PR behind a pending ask,
    but a successfully read, open, unchanged PR used to leave no trace:
    the dossier draft's ``gh_pr_state`` / ``last_synced_at`` observation —
    the one HQ's read projection confirms from — was only ever written by
    the founder-CLI dossier sync, so a tenant's pending dossier stayed
    unconfirmed forever while the decision detail presented the ask-time
    rationale as live state.

    The stamp is metadata-only and compare-and-set
    (``record_open_observation``): it binds to the stored draft's own
    project/PR identity, refuses a draft whose lifecycle has moved on
    (owner decline, merge), and never lets an older observation overwrite
    a newer one. A GitHub response for any other PR or repo fails closed:
    no stamp, no claim. Evidence must never sink the sweep, so every
    failure here is a quiet False.
    """
    from minions.dossiers.pr import pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY
    from minions.models.dossier import DossierStatus

    if dossier_store is None:
        return False
    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    if not draft_id:
        return False
    try:
        draft = dossier_store.get(str(draft_id))
    except Exception:  # noqa: BLE001 - evidence must never sink the sweep
        return False
    if draft is None or draft.status is not DossierStatus.PR_OPEN:
        return False
    number, _, _ = pinned(decision)
    if (
        draft.project != decision.project
        or number is None
        or draft.pr_number != number
        or getattr(pr, "number", None) != number
        or not draft.pr_url
        or getattr(pr, "html_url", None) != draft.pr_url
    ):
        return False
    observed = draft.model_copy(
        update={
            "gh_pr_state": "open",
            "last_synced_at": now or datetime.now(tz=UTC),
            "pr_title": getattr(pr, "title", None) or draft.pr_title,
        }
    )
    with suppress(Exception):
        return bool(dossier_store.record_open_observation(observed))
    return False


def _reconcile_merged_dossier(
    decision: Decision,
    *,
    github: Any,
    decision_store: Any,
    dossier_store: Any,
    now: datetime | None = None,
) -> DossierSweepOutcome:
    """Finish a merge whose terminal receipt did not land (#534 r5).

    The merge itself already happened and is recorded on the ask
    (RECONCILE_KEY); it is never replayed. The ask's own status may be
    EXECUTED (the crew-merge path), TIMED_OUT (an external-merge settle),
    or still PENDING/APPROVED (the settle write after the marker was
    lost). This pass re-reads the PR — read-only — and retries the
    terminal evidence and the conditional lifecycle transition, bound
    to the exact PR URL the marker recorded (#534 r7): the response
    must name that recorded URL before anything is stamped or settled,
    and the recorded URL — never the response's own claim — is what
    the evidence and the lifecycle bind, so a reassignment landing
    during the read itself is never followed (#534 r8). A marker that
    records no verified URL anywhere stays unverified. The key clears
    only once everything the marker records is durable: the matched
    receipt + lifecycle — or a confirmed permanent supersession of
    the draft — AND, when the ask is still unsettled at the status
    the marker was recorded from, the ask's own settle, finished here
    with the marker's recorded target status and cause. That finish
    is one conditional store write guarded by the marker itself
    (#534 r8): a settled status is never reopened or rewritten, a
    terminal owner answer is never touched — even one that landed
    mid-pass, after this pass read its stale copy of the ask — and
    no cause is ever claimed from this pass's own external read: the
    only cause it can apply is the one recorded on the marker when
    the merge happened. A marker recorded before r7 carries no cause,
    so its ask is left for the ordinary paths. Anything else leaves
    the key in place for a later pass.
    """
    from minions.dossiers.pr import ATTEMPT_KEY, RECONCILE_KEY, pinned
    from minions.dossiers.refresh import DRAFT_ID_KEY
    from minions.models.dossier import DossierStatus

    def out(action: DossierAction, reason: str | None = None) -> DossierSweepOutcome:
        return DossierSweepOutcome(
            decision_id=str(decision.id), project=decision.project, action=action, reason=reason
        )

    raw_key = _dossier_extra(decision).get(RECONCILE_KEY)
    key = raw_key if isinstance(raw_key, dict) else {}
    number = key.get("pr_number")
    if number is None:
        number = pinned(decision)[0]
    draft_id = _dossier_extra(decision).get(DRAFT_ID_KEY)
    if dossier_store is None or not draft_id or number is None:
        return out("waiting", "the merge reconciliation is missing its draft or PR")
    # The identity and the settlement the marker recorded (#534 r7):
    # the exact PR URL from the verified read at merge time, and the
    # target status + cause the effect still owes the ask. The ask's
    # own URL is the fallback identity for a marker recorded before
    # r7 stored one.
    recorded_url = key.get("pr_url") or getattr(decision, "pr_url", None)
    if not isinstance(recorded_url, str) or not recorded_url:
        recorded_url = None
    origin_status = key.get("origin_status")
    target: DecisionStatus | None = None
    if key.get("target_status") in (DecisionStatus.EXECUTED.value, DecisionStatus.TIMED_OUT.value):
        target = DecisionStatus(key["target_status"])
    recorded_reason = key.get("reason")
    if not isinstance(recorded_reason, str) or not recorded_reason:
        recorded_reason = None

    # The settlement this pass may apply (#534 r8): only the cause the
    # marker recorded, and only onto the status it was recorded from.
    origin: DecisionStatus | None = None
    if origin_status in (DecisionStatus.PENDING.value, DecisionStatus.APPROVED.value):
        origin = DecisionStatus(origin_status)
    # And only onto the approval the marker was recorded under
    # (#534 r12): the marker records the merged pin (PR number and
    # head), and if the ask has since been re-pinned — a new head
    # approved in place of the merged one — the standing approval
    # is a different approval, and the recorded effect must not
    # settle it. The draft legs below still finish (they bind the
    # recorded URL, not the ask's pin); the finish then clears the
    # marker without touching the standing approval, which is left
    # to its own pass. A marker that records no pin field binds
    # nothing here — the check is over what the marker claims.
    _current_number, _current_head, _current_path = pinned(decision)
    recorded_number = key.get("pr_number")
    recorded_head = key.get("head_sha")
    recorded_number_int: int | None = None
    if recorded_number is not None:
        with suppress(TypeError, ValueError):
            recorded_number_int = int(recorded_number)
    pin_matches = (
        recorded_number_int is None
        or _current_number is None
        or recorded_number_int == _current_number
    ) and (recorded_head is None or recorded_head == _current_head)
    settle_target = (
        target if (origin is not None and recorded_reason is not None and pin_matches) else None
    )

    def complete_recovery() -> bool:
        """Finish everything the marker records, in one conditional
        write (#534 r8).

        The settle and the marker clear used to be two writes off
        this pass's stale copy of the ask: an owner answer landing
        between them — REJECTED, with its own reason — was
        overwritten by the recovery's unconditional settle, and the
        clear was a whole-record save of the same stale copy. The
        store's ``settle_marked`` is one locked write guarded by the
        exact marker this pass read: it settles only a record still
        standing at the recorded origin, preserves any other status
        (a settle that already landed, a terminal owner answer)
        exactly as stored, and clears the marker in the same write —
        a patch of the freshly read record, never a stale save. The
        write is idempotent (a settle that landed but whose answer
        was lost leaves the ask at the target, where the settle leg
        no longer applies) and a failure propagates, so the marker
        stands for the next pass. False means the stored marker is
        no longer this pass's — another writer owns the recovery
        now — and nothing was written; the pass waits rather than
        clear a marker it did not finish.
        """
        # The fenced attempt the merge was recorded under (#534 r9)
        # has done its work once the recovery completes — but the
        # recovery may clear only the attempt its marker binds
        # (#534 r12). The marker records the attempt it was written
        # under — the exact attempt, or an explicit absence — and
        # the clear is a per-attempt CAS on THAT attempt: in r11
        # the guard was built from whichever attempt this pass
        # happened to read, so a replacement installed before the
        # recovery — a new claim on a re-pinned approval — matched
        # the guard by construction and was cleared together with
        # the old marker, erased by a recovery it never belonged
        # to. Now a standing attempt that is not the marker's own
        # is never cleared: the finish proceeds without the clear,
        # and the replacement stands for its own writer. A recorded
        # absence binds exactly too — the clear is a no-op only
        # while no attempt stands, and one installed during the
        # finish itself refuses the guarded write and is preserved
        # by the retry without the clear. A marker recorded before
        # the binding existed names no attempt, so it clears none:
        # what cannot be proven to be the marker's own is never
        # erased on its say-so.
        standing = _dossier_extra(decision).get(ATTEMPT_KEY)
        attempt_guard: dict[str, Any] | None = None
        also_clear: tuple[str, ...] = ()
        if "attempt" in key:
            bound_attempt = key.get("attempt")
            if isinstance(bound_attempt, dict) and standing == bound_attempt:
                attempt_guard = {ATTEMPT_KEY: standing}
                also_clear = (ATTEMPT_KEY,)
            elif bound_attempt is None and standing is None:
                attempt_guard = {ATTEMPT_KEY: None}
                also_clear = (ATTEMPT_KEY,)
        done = decision_store.settle_marked(
            decision.id,
            mark_key=RECONCILE_KEY,
            expect_mark=raw_key,
            expect_tenant=decision.tenant_id,
            origin_status=origin,
            target_status=settle_target,
            reason=recorded_reason if settle_target is not None else None,
            also_clear=also_clear,
            expect_extra=attempt_guard,
        )
        if done is None and attempt_guard is not None:
            done = decision_store.settle_marked(
                decision.id,
                mark_key=RECONCILE_KEY,
                expect_mark=raw_key,
                expect_tenant=decision.tenant_id,
                origin_status=origin,
                target_status=settle_target,
                reason=recorded_reason if settle_target is not None else None,
            )
        if done is None:
            return False
        decision.status = done.status
        decision.resolved_at = done.resolved_at
        decision.resolved_reason = done.resolved_reason
        return True

    def finish_recovery() -> bool:
        """Complete the recovery, keeping the attribution honest
        (#534 r10).

        The marked write above clears the attempt along with the
        marker — right for a merge the record credits to the crew.
        When the marker's recorded cause is the unverified one, the
        attempt is the attribution record, not a spent claim: it is
        restored, marked unknown, from this pass's own copy of it, so
        the finished record keeps the observed outcome and the
        unproven origin side by side."""
        if not complete_recovery():
            return False
        if recorded_reason in (MERGE_CAUSE_UNKNOWN, MERGE_CAUSE_UNKNOWN_LONG):
            # The trace restored is the marker's own attempt (#534
            # r12): when the marker binds an attempt, only that
            # attempt — still standing as this pass read it — is
            # annotated. An attempt that is not the marker's own (a
            # replacement claim on a re-pinned approval) is never
            # rewritten by this recovery, and a recorded absence has
            # no attempt to restore. A legacy marker binds nothing,
            # so the attempt this pass read is the only candidate,
            # exactly as before the binding existed.
            copy_attempt = _dossier_extra(decision).get(ATTEMPT_KEY)
            if "attempt" in key:
                bound_attempt = key.get("attempt")
                if isinstance(bound_attempt, dict) and copy_attempt == bound_attempt:
                    _mark_attempt_unknown(decision_store, decision)
            elif isinstance(copy_attempt, dict):
                _mark_attempt_unknown(decision_store, decision)
        return True

    def superseded(reason: str) -> DossierSweepOutcome:
        # The draft is permanently not this merge's to touch; the
        # recorded merge stands on the ask alone, so the ask's own
        # recorded settle is all that remains to make durable.
        if not finish_recovery():
            return out(
                "waiting",
                "the recorded merge changed under this pass; a later pass reconciles",
            )
        return out("gone", reason)

    try:
        draft = dossier_store.get(str(draft_id))
    except Exception:  # noqa: BLE001 - reconciliation must never sink the sweep
        draft = None
    if draft is None:
        return out("waiting", "the merge reconciliation's draft is not readable yet")
    if draft.project != decision.project or draft.pr_number != number:
        # The linked draft now names a different PR: for this ask the
        # draft is permanently superseded, and the recorded merge
        # stands on the ask alone. Nothing here is this merge's to
        # touch.
        return superseded(
            "the linked draft now names a different pull request; the recorded merge stands"
        )
    if not draft.pr_url:
        # A draft that never carried a URL is not a supersession
        # (#534 r7): there is no recorded identity to reconcile
        # against, so the marker stands and the pass says why, instead
        # of clearing the key as if the draft had been replaced.
        return out("waiting", "the linked draft has no PR URL; cannot reconcile")
    if recorded_url and draft.pr_url != recorded_url:
        return superseded(
            "the linked draft now names a different pull request; the recorded merge stands"
        )
    if draft.status is DossierStatus.SUPERSEDED:
        return superseded("the linked draft was superseded; the recorded merge stands")
    if recorded_url is None:
        # Neither the marker nor the ask names a verified URL for the
        # recorded merge (#534 r8): the draft's current URL is not a
        # substitute — it may have been reassigned since the merge —
        # so the marker stays unverified rather than guess an identity.
        return out("waiting", "the recorded merge names no verified PR URL; cannot reconcile")
    pr = github.get_pull_request(number)
    if getattr(pr, "html_url", None) != recorded_url:
        # The read must name the PR the marker recorded, exactly
        # (#534 r8). A response for any other URL — the same number
        # in another repo, after a reassignment that landed during
        # this very read — stamps and settles nothing, and the
        # recorded URL, never the response's own claim, is what the
        # evidence and the lifecycle bind below.
        return out("waiting", "the GitHub response did not match the recorded pull request")
    if not _response_bound_to_ask(decision, pr, dossier_store=dossier_store):
        return out("waiting", "the GitHub response did not match the asked-about pull request")
    if not pr.merged:
        return out("waiting", "GitHub does not yet show the recorded merge")
    if not _terminal_evidence_recorded(
        decision,
        "merged",
        dossier_store=dossier_store,
        pr_title=getattr(pr, "title", None),
        now=now,
        pr_url=recorded_url,
    ):
        return out("waiting", "the merge's terminal observation is not recorded yet")
    merged_at = now or datetime.now(tz=UTC)
    raw_merged_at = key.get("merged_at")
    if isinstance(raw_merged_at, str):
        with suppress(ValueError):
            merged_at = datetime.fromisoformat(raw_merged_at)
    if not _transition_draft_lifecycle(
        decision,
        "merged",
        dossier_store=dossier_store,
        status=DossierStatus.MERGED,
        merged_at=merged_at,
        pr_url=recorded_url,
    ):
        return out(
            "waiting",
            "the merge's receipt is recorded, but the draft lifecycle is not reconciled yet",
        )
    if not finish_recovery():
        return out(
            "waiting",
            "the recorded merge changed under this pass; a later pass reconciles",
        )
    return out("gone", "the recorded merge's terminal receipt is reconciled")


def sweep_dossier_prs(
    decisions: list[Decision],
    *,
    open_github: Callable[[str], Any],
    decision_store: Any,
    dossier_store: Any,
    notifier: Any,
    frozen: Callable[[str], bool],
    kill_switch_off: bool | None = None,
    now: datetime | None = None,
) -> list[DossierSweepOutcome]:
    """Every dossier ask, one pass: merge the approved, close the declined,
    re-ask where the head moved, and reconcile a recorded merge whose
    terminal receipt did not land (#534 r5) — including an external
    merge whose lifecycle transition was refused, whose ask settled with the
    marker standing (#534 r6), and a settle lost after the marker was
    written, which the reconciling pass finishes with the marker's
    recorded cause (#534 r7). One project's failure never stops
    another.

    ``kill_switch_off`` defaults to the fleet switch (``MINIONS_AUTONOMY``);
    when off, approved dossier PRs wait instead of merging (owner-approved
    class, task 5 census)."""
    from minions.dossiers.pr import CLOSED_KEY, RECONCILE_KEY, is_dossier_merge, pinned

    if kill_switch_off is None:
        kill_switch_off = autonomy_mode() == "off"

    out: list[DossierSweepOutcome] = []
    for d in decisions:
        if not is_dossier_merge(d):
            continue
        declined = d.status == DecisionStatus.REJECTED and not _dossier_extra(d).get(CLOSED_KEY)
        # A marked ask routes to the reconciling pass from any settled
        # or settling status (#534 r6): EXECUTED (the crew-merge path),
        # APPROVED (the settle write after the marker was lost), or
        # TIMED_OUT (an external-merge settle whose lifecycle was
        # refused) — and from PENDING, when an external merge's own
        # settle was the
        # write that was lost (#534 r7).
        reconcile = d.status in (
            DecisionStatus.PENDING,
            DecisionStatus.APPROVED,
            DecisionStatus.EXECUTED,
            DecisionStatus.TIMED_OUT,
        ) and bool(_dossier_extra(d).get(RECONCILE_KEY))
        if (
            d.status not in (DecisionStatus.PENDING, DecisionStatus.APPROVED)
            and not declined
            and not reconcile
        ):
            continue
        gh = open_github(d.project)
        if gh is None:
            out.append(
                DossierSweepOutcome(
                    decision_id=str(d.id),
                    project=d.project,
                    action="waiting",
                    reason="no GitHub access",
                )
            )
            continue
        try:
            if reconcile:
                out.append(
                    _reconcile_merged_dossier(
                        d,
                        github=gh,
                        decision_store=decision_store,
                        dossier_store=dossier_store,
                        now=now,
                    )
                )
                continue
            if declined:
                out.append(
                    close_declined_dossier_pr(
                        d,
                        github=gh,
                        decision_store=decision_store,
                        dossier_store=dossier_store,
                        now=now,
                    )
                )
                continue
            number, head_sha, _ = pinned(d)
            confirmed_open = False
            if number is not None and head_sha:
                pr = gh.get_pull_request(number)
                if not _response_matches_ask(d, pr, dossier_store=dossier_store):
                    # The response does not name the asked-about PR: it is
                    # not evidence for this dossier and settles nothing
                    # (#534 r2). The ask stands exactly as it was.
                    out.append(
                        DossierSweepOutcome(
                            decision_id=str(d.id),
                            project=d.project,
                            action="blocked" if d.status == DecisionStatus.APPROVED else "waiting",
                            reason="the GitHub response did not match the asked-about pull request",
                        )
                    )
                    continue
                if d.status == DecisionStatus.PENDING and (pr.merged or pr.state != "open"):
                    # Someone merged or closed it by hand: nothing left to ask.
                    from minions.models.dossier import DossierStatus

                    if not _terminal_evidence_recorded(
                        d,
                        "merged" if pr.merged else "closed",
                        dossier_store=dossier_store,
                        pr_title=getattr(pr, "title", None),
                        now=now,
                        pr_url=pr.html_url,
                    ):
                        # The terminal read is real, but its evidence did
                        # not land — a newer open observation is on record,
                        # or the store refused. Settling now would time the
                        # ask out over evidence that still says "open",
                        # indefinitely (#534 r3); a later pass reconciles.
                        out.append(
                            DossierSweepOutcome(
                                decision_id=str(d.id),
                                project=d.project,
                                action="waiting",
                                reason=(
                                    "the dossier PR was merged"
                                    if pr.merged
                                    else "the dossier PR was closed"
                                )
                                + ", but that terminal observation is not recorded yet",
                            )
                        )
                        continue
                    if pr.merged and not _transition_draft_lifecycle(
                        d,
                        "merged",
                        dossier_store=dossier_store,
                        status=DossierStatus.MERGED,
                        pr_url=pr.html_url,
                    ):
                        # The merge is a fact and its receipt landed,
                        # but the lifecycle write was refused: record
                        # the read-only reconciliation BEFORE the
                        # settle, so a later pass finishes the draft
                        # instead of stranding it PR_OPEN under a
                        # timed-out ask (#534 r6). The recorded cause
                        # is the honest one (#534 r10): the merge was
                        # observed; its origin is unverified — this
                        # path never held a crew claim on the effect,
                        # and absence of one is not evidence of a
                        # human.
                        _record_merge_reconcile(
                            decision_store,
                            d,
                            number=number,
                            pr_url=pr.html_url,
                            head_sha=head_sha,
                            merged_at=now or datetime.now(tz=UTC),
                            target_status=DecisionStatus.TIMED_OUT,
                            reason=MERGE_CAUSE_UNKNOWN_LONG,
                        )
                    # The settle is the guarded one (#534 r9): it
                    # lands only on a record still standing at
                    # PENDING, so an owner answer that landed during
                    # this pass's own reads — above all during the
                    # lifecycle transition — is preserved exactly as
                    # stored instead of being overwritten by the
                    # external-merge timeout.
                    done = decision_store.settle_guarded(
                        d.id,
                        expect_tenant=d.tenant_id,
                        origin_status=DecisionStatus.PENDING,
                        target_status=DecisionStatus.TIMED_OUT,
                        reason=MERGE_CAUSE_UNKNOWN_LONG
                        if pr.merged
                        else "the dossier PR was closed",
                    )
                    if done is not None:
                        d.status = done.status
                        d.resolved_at = done.resolved_at
                        d.resolved_reason = done.resolved_reason
                    out.append(
                        DossierSweepOutcome(decision_id=str(d.id), project=d.project, action="gone")
                    )
                    continue
                if pr.state == "open" and not pr.merged and pr.head_sha != head_sha:
                    out.append(
                        reask_dossier(
                            d,
                            github=gh,
                            decision_store=decision_store,
                            notifier=notifier,
                            dossier_store=dossier_store,
                        )
                    )
                    continue
                if d.status == DecisionStatus.PENDING and pr.state == "open" and not pr.merged:
                    # The read above verified this exact PR, open at the
                    # asked-about head: stamp the observation HQ confirms
                    # from (#534). Metadata-only; the ask itself is
                    # untouched, and a refused stamp changes nothing.
                    confirmed_open = _stamp_open_observation(
                        d, pr, dossier_store=dossier_store, now=now
                    )
            if d.status == DecisionStatus.APPROVED:
                out.append(
                    merge_dossier_pr(
                        d,
                        github=gh,
                        decision_store=decision_store,
                        dossier_store=dossier_store,
                        frozen=frozen(d.project),
                        kill_switch_off=kill_switch_off,
                        now=now,
                    )
                )
            else:
                out.append(
                    DossierSweepOutcome(
                        decision_id=str(d.id),
                        project=d.project,
                        action="waiting",
                        reason="asked; GitHub confirms the PR is open"
                        if confirmed_open
                        else "asked",
                    )
                )
        except Exception as e:  # noqa: BLE001 - one project's failure is its own
            out.append(
                DossierSweepOutcome(
                    decision_id=str(d.id),
                    project=d.project,
                    action="blocked",
                    reason=f"{type(e).__name__}: {e}"[:300],
                )
            )
    return out
