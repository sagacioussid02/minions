"""First-user test B3: the hosted repair loop.

On Dec 23 a new owner asked for changes on the crew's first PR. The crew's
review pass posted "the owner sweep will re-dispatch the original engineer
against this same branch shortly", and nothing ever ran: no tenant job
dispatched a repair, and the engineer's review-response mode could not see
an owner's GitHub review anyway. These tests pin the repaired loop:

* the owner's "Request changes" review is a repair trigger, ahead of the
  crew's own verdict;
* a trigger is answered by exactly one fix decision, and a queued repair
  holds further ones;
* the tenant review pass promises nothing it does not queue;
* the engineer's review feedback carries the owner's review body and inline
  comments, not the crew's status lines;
* an in-place repair's run row is a commit on the original PR, and the
  original is re-opened for review at its new head;
* a verdict covers one head: the crew re-reviews a repaired branch.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.approval.store import DecisionStore
from minions.crews.engineer import (
    EngineerResult,
    _gather_review_comments,
    render_review_feedback,
)
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.crews.repair_lease import RepairLeaseStore
from minions.models.decision import DecisionStatus
from minions.questions.store import QuestionStore
from minions.scheduled.fix_decision import (
    FIX_DECISION_ROLE,
    gh_review_state_of,
    mark_in_place_repair,
    note_repair_held,
    queue_tenant_repairs,
    repair_triggers,
)

T0 = datetime(2026, 12, 23, 3, 54, tzinfo=UTC)
TENANT = "11111111-1111-4111-8111-111111111111"
DECISION = "00000000-0000-4000-8000-0000000000b5"

OWNER_REVIEW = {
    "id": "6472922291",
    "user": "duetclaude",
    "user_type": "User",
    "state": "CHANGES_REQUESTED",
    "body": "Keep argparse and main(argv). Default output must stay a bare number.",
    "commit_id": "8ea3daf",
    "submitted_at": "2026-12-23T03:54:00Z",
}


class _FakeGH:
    def __init__(
        self,
        *,
        head_sha: str = "8ea3daf",
        reviews: list[dict[str, Any]] | None = None,
        inline: list[dict[str, Any]] | None = None,
        comments: list[dict[str, Any]] | None = None,
    ) -> None:
        self.head_sha = head_sha
        self.reviews = reviews or []
        self.inline = inline or []
        self.comments_in = comments or []
        self.posted: list[str] = []
        self.repo = "duetclaude/wordtally"

    def __enter__(self) -> _FakeGH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pull_request(self, _n: int) -> Any:
        return SimpleNamespace(head_sha=self.head_sha)

    def list_pull_request_reviews(self, _n: int) -> list[dict[str, Any]]:
        return list(self.reviews)

    def list_pull_request_review_comments(self, _n: int) -> list[dict[str, Any]]:
        return list(self.inline)

    def list_issue_comments(self, *, number: int) -> list[dict[str, Any]]:
        return list(self.comments_in)

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.posted.append(body)

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        return None


def _record(**kw: Any) -> EngineerRunRecord:
    defaults: dict[str, Any] = {
        "decision_id": DECISION,
        "project": "wordtally",
        "tenant_id": TENANT,
        "completed_at": T0,
        "pr_url": "https://github.com/duetclaude/wordtally/pull/5",
        "pr_number": 5,
        "branch_name": "minions/eng/implement-top-n-flag-bb0cc699",
        "pr_state": "open",
        "owner_agent_id": "engineer@wordtally",
        "review_status": "not_started",
        "files_changed": ["src/tally/cli.py", "src/tally/counter.py"],
    }
    defaults.update(kw)
    return EngineerRunRecord(**defaults)


def _manifest() -> Any:
    return SimpleNamespace(
        name="wordtally",
        source=SimpleNamespace(repo="duetclaude/wordtally"),
        flow_control=SimpleNamespace(max_retries_per_pr=3),
    )


def _queue(tmp_path: Path, gh: _FakeGH, rec: EngineerRunRecord) -> tuple[list[Any], Any, Any]:
    runs = EngineerRunStore(tmp_path / "runs.json")
    runs.update(rec)
    decisions = DecisionStore(tmp_path / "dec.json")
    out = queue_tenant_repairs(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},  # type: ignore[dict-item]
        store=decisions,
        engineer_runs_store=runs,
        lease_store=RepairLeaseStore(tmp_path / "leases.json"),
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        questions_store=QuestionStore(tmp_path / "q.json"),
        now=T0,
    )
    return out, decisions, runs


# --- triggers ---------------------------------------------------------------


def test_owner_request_changes_is_a_trigger_ahead_of_the_crew() -> None:
    rec = _record(review_status="changes_requested", reviewed_head_sha="8ea3daf")
    assert repair_triggers(rec, [OWNER_REVIEW], "8ea3daf") == [
        "review:6472922291",
        "crew:8ea3daf",
    ]


def test_owner_approval_after_a_change_request_clears_the_owner_trigger() -> None:
    approved = {**OWNER_REVIEW, "id": "2", "state": "APPROVED", "submitted_at": "2026-12-23T05"}
    assert repair_triggers(_record(), [OWNER_REVIEW, approved], "8ea3daf") == []
    assert gh_review_state_of([OWNER_REVIEW, approved]) == "approved"


def test_bot_reviews_are_not_owner_triggers() -> None:
    bot = {**OWNER_REVIEW, "user": "founder-minions-app[bot]", "user_type": "Bot"}
    assert repair_triggers(_record(), [bot], "8ea3daf") == []


# --- the queue --------------------------------------------------------------


def test_owner_review_files_one_in_place_fix_decision(tmp_path: Path) -> None:
    gh = _FakeGH(reviews=[OWNER_REVIEW])
    out, decisions, runs = _queue(tmp_path, gh, _record())

    assert [o.status for o in out] == ["dispatched"]
    fixes = [d for d in decisions.list_all() if d.proposer_role == FIX_DECISION_ROLE]
    assert len(fixes) == 1
    fix = fixes[0]
    extras = fix.model_extra or {}
    assert fix.status == DecisionStatus.APPROVED
    assert extras["existing_pr_number"] == 5
    assert extras["existing_pr_branch"] == "minions/eng/implement-top-n-flag-bb0cc699"
    assert extras["triggering_review_id"] == "review:6472922291"
    # The record now carries GitHub's standing review state for HQ.
    assert runs.get(DECISION).gh_review_state == "changes_requested"  # type: ignore[union-attr]
    # What the PR is told is what was queued, not a promise about a sweep.
    assert any("Fix decision filed" in c for c in gh.posted)
    assert not any("owner sweep" in c for c in gh.posted)


def test_a_queued_repair_holds_the_next_pass(tmp_path: Path) -> None:
    gh = _FakeGH(reviews=[OWNER_REVIEW])
    _queue(tmp_path, gh, _record())
    runs = EngineerRunStore(tmp_path / "runs.json")
    again = queue_tenant_repairs(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},  # type: ignore[dict-item]
        store=DecisionStore(tmp_path / "dec.json"),
        engineer_runs_store=runs,
        lease_store=RepairLeaseStore(tmp_path / "leases.json"),
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=T0,
    )
    assert [o.status for o in again] == ["leased"]
    fixes = [
        d
        for d in DecisionStore(tmp_path / "dec.json").list_all()
        if d.proposer_role == FIX_DECISION_ROLE
    ]
    assert len(fixes) == 1


def test_an_answered_owner_review_is_not_repaired_twice(tmp_path: Path) -> None:
    gh = _FakeGH(reviews=[OWNER_REVIEW])
    _, decisions, runs = _queue(tmp_path, gh, _record())
    fix = next(d for d in decisions.list_all() if d.proposer_role == FIX_DECISION_ROLE)
    decisions.update_status(fix.id, DecisionStatus.EXECUTED)
    runs.save(
        EngineerResult(
            decision_id=str(fix.id),
            project="wordtally",
            completed_at=T0,
            pr_url="https://github.com/duetclaude/wordtally/pull/5",
            pr_number=5,
            branch_name="minions/eng/implement-top-n-flag-bb0cc699",
        ),
        project="wordtally",
        tenant_id=TENANT,
    )
    gh.head_sha = "f1x0000"
    again = queue_tenant_repairs(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},  # type: ignore[dict-item]
        store=decisions,
        engineer_runs_store=runs,
        lease_store=RepairLeaseStore(tmp_path / "leases.json"),
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=T0,
    )
    assert [o.status for o in again if o.status == "dispatched"] == []


def test_a_skipped_repair_run_leaves_the_trigger_open(tmp_path: Path) -> None:
    gh = _FakeGH(reviews=[OWNER_REVIEW])
    _, decisions, runs = _queue(tmp_path, gh, _record())
    fix = next(d for d in decisions.list_all() if d.proposer_role == FIX_DECISION_ROLE)
    decisions.update_status(fix.id, DecisionStatus.EXECUTED)
    runs.save(
        EngineerResult(
            decision_id=str(fix.id),
            project="wordtally",
            completed_at=T0,
            skipped=True,
            skip_reason="preflight failed twice",
        ),
        project="wordtally",
        tenant_id=TENANT,
    )
    again = queue_tenant_repairs(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},  # type: ignore[dict-item]
        store=decisions,
        engineer_runs_store=runs,
        lease_store=RepairLeaseStore(
            tmp_path / "leases.json",
        ),
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=datetime(2026, 12, 23, 6, 0, tzinfo=UTC),
    )
    assert [o.status for o in again] == ["dispatched"]


def test_other_tenants_prs_are_left_alone(tmp_path: Path) -> None:
    gh = _FakeGH(reviews=[OWNER_REVIEW])
    out, decisions, _ = _queue(tmp_path, gh, _record(tenant_id="someone-else"))
    assert out == []
    assert decisions.list_all() == []


# --- what the engineer reads ------------------------------------------------


def test_review_feedback_carries_the_owners_review_and_drops_status_lines() -> None:
    gh = _FakeGH(
        reviews=[OWNER_REVIEW],
        inline=[
            {
                "user": "duetclaude",
                "path": "src/tally/cli.py",
                "line": 12,
                "body": "Print `word count`, one per line.",
                "created_at": "2026-12-23T03:54:00Z",
            }
        ],
        comments=[
            {
                "user": "founder-minions-app[bot]",
                "created_at": "2026-12-23T04:37:00Z",
                "body": "Tech Team Lead Review: Breaking interface change in cli.py",
            },
            {
                "user": "founder-minions-app[bot]",
                "created_at": "2026-12-23T04:39:00Z",
                "body": "🤖 **Addressing review feedback in place**\n\nround 1 of 2",
            },
        ],
    )
    feedback = _gather_review_comments(gh, 5)  # type: ignore[arg-type]
    bodies = [f["body"] for f in feedback]
    assert any("bare number" in b for b in bodies)
    assert any("src/tally/cli.py" in b and "line 12" in b for b in bodies)
    assert any("Breaking interface change" in b for b in bodies)
    assert not any("Addressing review feedback" in b for b in bodies)

    block = render_review_feedback(feedback)
    assert block.index("owner's review (binding") < block.index("Crew reviewer feedback")


# --- in-place repair rows ---------------------------------------------------


def test_in_place_repair_row_is_tied_to_the_original_pr(tmp_path: Path) -> None:
    runs = EngineerRunStore(tmp_path / "runs.json")
    runs.update(
        _record(review_status="changes_requested", reviewed_head_sha="8ea3daf", reviewers=[])
    )
    repair = runs.save(
        EngineerResult(
            decision_id="00000000-0000-4000-8000-00000000f1f1",
            project="wordtally",
            completed_at=T0,
            pr_url="https://github.com/duetclaude/wordtally/pull/5",
            pr_number=5,
            branch_name="minions/eng/implement-top-n-flag-bb0cc699",
        ),
        project="wordtally",
        tenant_id=TENANT,
    )
    original = mark_in_place_repair(runs, repair=repair)
    assert original is not None and original.decision_id == DECISION
    saved_repair = runs.get(str(repair.decision_id))
    assert saved_repair is not None and saved_repair.repair_of_decision_id == DECISION
    # ...and is no longer a PR row, so HQ lists and counts PR #5 once.
    assert saved_repair.pr_number is None and saved_repair.pr_url is None
    saved_original = runs.get(DECISION)
    assert saved_original is not None
    assert saved_original.review_status == "not_started"
    assert saved_original.reviewed_head_sha is None


def test_review_loop_and_owner_sweep_skip_repair_rows() -> None:
    from minions.scheduled.pr_owner_sweep import _is_owner_actionable
    from minions.scheduled.pr_review_loop import _is_open

    repair = _record(repair_of_decision_id=DECISION, tenant_id=None)
    assert not _is_open(repair)
    assert not _is_owner_actionable(repair)
    # The founder sweep leaves tenant PRs to the tenant repair loop.
    assert not _is_owner_actionable(_record())
    assert _is_owner_actionable(_record(tenant_id=None))


# --- review state is replayed from the whole, ordered list (#602 review) ----


def test_a_dismissed_request_no_longer_triggers_a_repair() -> None:
    dismissed = {**OWNER_REVIEW, "state": "DISMISSED"}
    assert repair_triggers(_record(), [dismissed], "8ea3daf") == []
    assert gh_review_state_of([dismissed]) is None


def test_delivery_order_does_not_matter_only_submission_order() -> None:
    later_ok = {
        **OWNER_REVIEW,
        "id": "2",
        "state": "APPROVED",
        "submitted_at": "2026-12-23T09:59:00Z",
    }
    # The approval arrives first, the older request is replayed after it.
    assert gh_review_state_of([later_ok, OWNER_REVIEW]) == "approved"
    assert repair_triggers(_record(), [later_ok, OWNER_REVIEW], "8ea3daf") == []


def test_another_reviewers_approval_does_not_hide_a_standing_request() -> None:
    other_ok = {
        **OWNER_REVIEW,
        "id": "3",
        "user": "teammate",
        "state": "APPROVED",
        "submitted_at": "2026-12-23T10:00:00Z",
    }
    assert gh_review_state_of([OWNER_REVIEW, other_ok]) == "changes_requested"
    assert repair_triggers(_record(), [OWNER_REVIEW, other_ok], "8ea3daf") == ["review:6472922291"]


def test_a_pushed_repair_clears_the_lease_holder(tmp_path: Path) -> None:
    """repair_lease_holder stayed "fix_decision" forever on wordtally #5 and
    ts-tally #3/#5, long after their repairs finished."""
    runs = EngineerRunStore(tmp_path / "runs.json")
    runs.update(_record(review_status="changes_requested", repair_lease_holder="fix_decision"))
    repair = runs.save(
        EngineerResult(
            decision_id="00000000-0000-4000-8000-00000000f1f2",
            project="wordtally",
            completed_at=T0,
            pr_url="https://github.com/duetclaude/wordtally/pull/5",
            pr_number=5,
        ),
        project="wordtally",
        tenant_id=TENANT,
    )
    mark_in_place_repair(runs, repair=repair)
    original = runs.get(DECISION)
    assert original is not None and original.repair_lease_holder is None


def test_a_held_repair_releases_the_pr_and_the_loop_tries_again(tmp_path: Path) -> None:
    """A repair whose checks were red pushes nothing; the PR is released and
    the next review pass files one more attempt (bounded by the cap)."""
    gh = _FakeGH(reviews=[OWNER_REVIEW])
    _, decisions, runs = _queue(tmp_path, gh, _record())
    fix = next(d for d in decisions.list_all() if d.proposer_role == FIX_DECISION_ROLE)
    decisions.update_status(fix.id, DecisionStatus.EXECUTED)
    held = runs.save(
        EngineerResult(
            decision_id=str(fix.id),
            project="wordtally",
            completed_at=T0,
            skipped=True,
            skip_reason="preflight failed on step 'test'",
            skip_reason_code="preflight_failed",
        ),
        project="wordtally",
        tenant_id=TENANT,
    )
    original = note_repair_held(runs, repair=held, pr_number=5)
    assert original is not None and original.repair_lease_holder is None
    saved_held = runs.get(str(fix.id))
    assert saved_held is not None and saved_held.repair_of_decision_id == DECISION
    again = queue_tenant_repairs(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},  # type: ignore[dict-item]
        store=decisions,
        engineer_runs_store=runs,
        lease_store=RepairLeaseStore(tmp_path / "leases2.json"),
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=datetime(2026, 12, 23, 6, 0, tzinfo=UTC),
    )
    assert [o.status for o in again] == ["dispatched"]
