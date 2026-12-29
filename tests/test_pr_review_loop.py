"""Tests for the PR review-loop sweep."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.github.client import GitHubError
from minions.github.models import PullRequest
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.scheduled.pr_review_loop import run_pr_review_loop
from minions.settings.model import Consent, Permissions, ProjectSettings
from minions.settings.store import SettingsStore

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = REPO_ROOT / "projects"
FOUNDER_TENANT = "11111111-1111-1111-1111-111111111111"


def _saved_settings(tmp_path: Path, monkeypatch: Any) -> SettingsStore:
    """A saved crew-merge consent record for Demo (task 5: derived-only
    settings no longer merge; a live merge needs a saved record)."""
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER_TENANT)
    store = SettingsStore(tmp_path / "settings.json")
    store.save(
        FOUNDER_TENANT,
        "Demo",
        ProjectSettings(
            permissions=Permissions(merge="crew_low_medium", consent=Consent.granted())
        ),
        by="owner",
        expected_version=0,
    )
    return store


class _FakeGH:
    def __init__(
        self,
        ci_for: dict[int, tuple[str | None, str | None]],
        *,
        merge_error: GitHubError | None = None,
        merge_result: bool = True,
        merge_state_for: dict[int, str | None] | None = None,
        merged_prs: set[int] | None = None,
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        self.ci_for = ci_for
        # A small diff in one source directory plus its test: low risk.
        self.files = (
            files
            if files is not None
            else [
                {"filename": "src/app.py", "additions": 4, "deletions": 1},
                {"filename": "tests/test_app.py", "additions": 6, "deletions": 0},
            ]
        )
        self.comments: list[tuple[int, str]] = []
        self.merge_error = merge_error
        self.merge_result = merge_result
        self.merge_calls: list[int] = []
        self.merge_state_for = merge_state_for or {}
        self.merged_prs = merged_prs or set()
        self.closed_prs: list[int] = []

    def __enter__(self) -> _FakeGH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pr_check_status(self, number: int) -> tuple[str | None, str | None]:
        return self.ci_for.get(number, (None, None))

    def get_pr_merge_state(self, number: int) -> str | None:
        return self.merge_state_for.get(number, "clean")

    def get_pull_request(self, number: int) -> PullRequest:
        return PullRequest(
            number=number,
            title=f"PR {number}",
            state="open",
            head=f"branch-{number}",
            base="main",
            draft=False,
            html_url=f"https://github.com/x/Demo/pull/{number}",
            merged=number in self.merged_prs,
        )

    def close_pull_request(self, *, number: int) -> PullRequest:
        self.closed_prs.append(number)
        return PullRequest(
            number=number,
            title=f"PR {number}",
            state="closed",
            head=f"branch-{number}",
            base="main",
            draft=False,
            html_url=f"https://github.com/x/Demo/pull/{number}",
        )

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append((number, body))

    def list_pull_request_files(self, *, number: int, **_: Any) -> list[dict[str, Any]]:
        return self.files

    def merge_pull_request(self, *, number: int, **_: Any) -> bool:
        self.merge_calls.append(number)
        if self.merge_error is not None:
            raise self.merge_error
        return self.merge_result


def _decision(**kwargs: Any) -> Decision:
    base = {
        "project": "Demo",
        "type": DecisionType.FEATURE,
        "summary": "Add a crew loop",
        "rationale": "Investors should see the team reviewing its work.",
        "diff_or_plan": "Open a PR and run crew review.",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@Demo",
        "risk": "low",
    }
    base.update(kwargs)
    return Decision(**base)


def _run_record(decision_id: str, *, pr_number: int = 7) -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id=decision_id,
        project="Demo",
        completed_at=datetime.now(tz=UTC),
        pr_url=f"https://github.com/x/Demo/pull/{pr_number}",
        pr_number=pr_number,
        branch_name="minions/eng/crew-loop",
        files_changed=["src/app.py", "tests/test_app.py"],
        pr_state="open",
    )


def _save_record(store: EngineerRunStore, record: EngineerRunRecord) -> None:
    store.save(
        EngineerResult(
            decision_id=record.decision_id,
            pr_url=record.pr_url,
            pr_number=record.pr_number,
            branch_name=record.branch_name,
            files_changed=record.files_changed,
            dry_run=False,
        ),
        project=record.project,
    )


def test_pr_review_loop_assigns_reviewers_and_posts_comments(
    tmp_path: Path, monkeypatch: Any
) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=7))

    gh = _FakeGH({7: ("success", "https://ci/7")})

    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        settings_store=_saved_settings(tmp_path, monkeypatch),
    )

    assert report.merged == 1
    assert report.outcomes[0].comments_posted == 2
    assert len(gh.comments) == 3  # assignment + TTL + QA
    assert "Crew review started" in gh.comments[0][1]
    assert "Tech Team Lead review" in gh.comments[1][1]
    assert "QA Engineer review" in gh.comments[2][1]

    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "merged"
    assert after.pr_state == "merged"
    assert [r.role for r in after.reviewers] == ["ttl", "qa_engineer"]
    assert all(r.comment_posted_at is not None for r in after.reviewers)
    assert all(r.verdict == "approve" for r in after.reviewers)
    assert after.crew_approved_at is not None
    assert after.merge_attempted_at is not None
    assert gh.merge_calls == [7]


def test_pr_review_loop_records_changes_requested_on_failed_ci(tmp_path: Path) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=9))

    gh = _FakeGH({9: ("failure", "https://ci/9")})

    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
    )

    # PR 2 contract: review_round bumps, NO sibling fix Decision is filed.
    # The owner sweep handles the in-place re-dispatch on next tick.
    assert report.creator_responded == 1
    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "changes_requested"
    assert after.review_round == 1
    assert after.creator_response_posted_at is not None
    assert {r.verdict for r in after.reviewers} == {"request_changes"}
    # Outcome carries no sibling Decision id any more.
    assert report.outcomes[0].fix_decision_id is None
    # Zero approved Decisions filed by the review loop.
    assert decisions.list_by_status(DecisionStatus.APPROVED) == []


def test_pr_review_loop_does_not_file_new_decision_even_if_legacy_one_exists(
    tmp_path: Path,
) -> None:
    """A pre-existing legacy ``pr_followup`` Decision in the store from before
    PR 2 shipped must NOT cause the review loop to file a fresh one. Idempotency
    guard for the rollout window.
    """
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=9))
    legacy = _decision(
        type=DecisionType.BUG,
        summary="Fix CI failure on PR #9 (Demo)",
        proposer_role="pr_followup",
        proposer_agent_id="pr_followup@Demo",
        status=DecisionStatus.APPROVED,
    )
    decisions.save(legacy)

    gh = _FakeGH({9: ("failure", "https://ci/9")})

    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
    )

    # Only the legacy row remains; no new Decisions filed.
    fixes = decisions.list_by_status(DecisionStatus.APPROVED)
    assert [f.id for f in fixes] == [legacy.id]


def test_pr_review_loop_does_not_double_comment(tmp_path: Path, monkeypatch: Any) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=11))

    gh = _FakeGH({11: ("success", None)})
    settings_store = _saved_settings(tmp_path, monkeypatch)

    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        settings_store=settings_store,
    )
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        settings_store=settings_store,
    )

    assert len(gh.comments) == 3
    assert gh.merge_calls == [11]


def test_pr_review_loop_adds_security_reviewer_for_high_risk(tmp_path: Path) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision(risk="high")
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=12))

    gh = _FakeGH({12: ("success", None)})

    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
    )

    after = runs.get(str(decision.id))
    assert after is not None
    assert [r.role for r in after.reviewers] == [
        "ttl",
        "qa_engineer",
        "security_champion",
    ]


def test_pr_review_loop_hands_off_when_branch_protection_blocks_merge(
    tmp_path: Path, monkeypatch: Any
) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=14))

    gh = _FakeGH(
        {14: ("success", None)},
        merge_error=GitHubError("Required approving review", status_code=405),
    )

    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        settings_store=_saved_settings(tmp_path, monkeypatch),
    )

    assert report.handoff == 1
    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "merge_blocked"
    assert after.merge_attempted_at is not None
    assert after.human_handoff_posted_at is not None
    assert "Required approving review" in (after.merge_blocked_reason or "")
    assert "Ready for operator merge" in gh.comments[-1][1]


def test_pr_review_loop_closes_original_when_linked_followup_merged(
    tmp_path: Path,
) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    original = _decision()
    decisions.save(original)
    _save_record(runs, _run_record(str(original.id), pr_number=51))

    followup = _decision(
        type=DecisionType.BUG,
        summary="Fix CI failure on PR #51 (Demo)",
        rationale="Creator response for https://github.com/x/Demo/pull/51.",
        diff_or_plan="Linked follow-up for https://github.com/x/Demo/pull/51.",
        proposer_role="creator_response",
        proposer_agent_id="creator_response@Demo",
        status=DecisionStatus.EXECUTED,
    )
    decisions.save(followup)
    _save_record(runs, _run_record(str(followup.id), pr_number=52))

    gh = _FakeGH({51: ("success", None), 52: ("success", None)}, merged_prs={52})

    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
    )

    assert report.superseded == 1
    after = runs.get(str(original.id))
    assert after is not None
    assert after.review_status == "superseded"
    assert after.pr_state == "closed"
    assert after.superseded_by_pr_url == "https://github.com/x/Demo/pull/52"
    assert gh.closed_prs == [51]
    assert "Original PR superseded" in gh.comments[0][1]


def test_pr_review_loop_marks_dirty_pr_for_owner_sweep(
    tmp_path: Path,
) -> None:
    """pr-ownership-sweep Phase 4: dirty merge state no longer files a
    conflict-resolution Decision. It just stamps review_status +
    conflict_resolution_queued_at on the record so the next pr_owner_sweep
    tick re-dispatches the original owner agent in-place."""
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=51))

    gh = _FakeGH({51: ("success", None)}, merge_state_for={51: "dirty"})

    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
    )

    assert report.conflict_queued == 1
    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "conflict_queued"
    assert after.conflict_resolution_queued_at is not None

    # Zero new Decisions filed — owner sweep handles it.
    conflicts = [
        d
        for d in decisions.list_by_status(DecisionStatus.APPROVED)
        if d.proposer_role == "conflict_resolution"
    ]
    assert conflicts == []
    # No comment posted by review loop — owner sweep posts its own.
    assert gh.comments == []


def test_tenant_mode_review_loop_promises_no_repair_it_does_not_queue(
    tmp_path: Path,
) -> None:
    """First-user test B3: in fix_decision mode the review loop only reviews.

    It must not bump the round or post "the owner sweep will re-dispatch"
    (no tenant job runs the owner sweep); fix_decision.queue_tenant_repairs
    files the repair and says what it queued.
    """
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=9))

    gh = _FakeGH({9: ("failure", "https://ci/9")})
    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        in_place_dispatch="fix_decision",
    )

    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "changes_requested"
    assert after.review_round == 0
    assert report.creator_responded == 0
    assert not any("owner sweep" in body for _, body in gh.comments)


def test_a_changes_requested_verdict_is_stamped_with_its_head(tmp_path: Path) -> None:
    """A verdict covers one head, so a repaired branch is re-reviewed."""
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=9))

    class _HeadGH(_FakeGH):
        head = "aaa111"

        def get_pull_request(self, number: int) -> Any:
            pr = super().get_pull_request(number)
            return pr.model_copy(update={"head_sha": self.head})

    gh = _HeadGH({9: ("failure", "https://ci/9")})
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        in_place_dispatch="fix_decision",
    )
    first = runs.get(str(decision.id))
    assert first is not None and first.reviewed_head_sha == "aaa111"

    gh.head = "bbb222"
    gh.ci_for = {9: ("success", None)}
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        in_place_dispatch="fix_decision",
    )
    second = runs.get(str(decision.id))
    assert second is not None
    assert second.reviewed_head_sha == "bbb222"
    assert second.review_status != "changes_requested"


def test_an_approval_from_older_checks_is_reviewed_again_once(tmp_path: Path) -> None:
    """Beta design rule 5: ts-tally #4 was approved before the crew checked
    doc examples, and the owner was then asked to merge it. An approval made
    by older checks covers less than the crew checks now, so it is redone."""
    from minions.scheduled.pr_review_loop import REVIEW_CHECKS_VERSION

    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    rec = _run_record(str(decision.id), pr_number=9)
    rec.review_status = "crew_approved"
    rec.reviewed_head_sha = "aaa111"
    _save_record(runs, rec)
    runs.update(rec)

    class _HeadGH(_FakeGH):
        def get_pull_request(self, number: int) -> Any:
            pr = super().get_pull_request(number)
            return pr.model_copy(update={"head_sha": "aaa111"})

    gh = _HeadGH({9: ("failure", "https://ci/9")})

    def _loop() -> None:
        run_pr_review_loop(
            projects_dir=PROJECTS_DIR,
            store=decisions,
            engineer_runs_store=runs,
            open_github_client=lambda _m: gh,
            in_place_dispatch="fix_decision",
        )

    _loop()
    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "changes_requested"  # reviewed again, at the same head
    assert after.review_checks_version == REVIEW_CHECKS_VERSION
    assert after.reviewed_head_sha == "aaa111"


def test_an_approval_from_current_checks_stands(tmp_path: Path) -> None:
    from minions.scheduled.pr_review_loop import REVIEW_CHECKS_VERSION

    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    rec = _run_record(str(decision.id), pr_number=9)
    rec.review_status = "crew_approved"
    rec.reviewed_head_sha = "aaa111"
    rec.review_checks_version = REVIEW_CHECKS_VERSION
    _save_record(runs, rec)
    runs.update(rec)

    class _HeadGH(_FakeGH):
        def get_pull_request(self, number: int) -> Any:
            pr = super().get_pull_request(number)
            return pr.model_copy(update={"head_sha": "aaa111"})

    gh = _HeadGH({9: ("success", None)})
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        in_place_dispatch="fix_decision",
    )
    after = runs.get(str(decision.id))
    assert after is not None and after.reviewed_head_sha == "aaa111"
    assert after.review_status == "crew_approved"


def _asked_changes() -> Any:
    from minions.crews.engineer_runs_store import PRReviewerAssignment

    return PRReviewerAssignment(
        role="ttl",
        agent_id="ttl@x",
        display_name="TTL",
        status="changes_requested",
        verdict="request_changes",
        comment_posted_at=datetime.now(tz=UTC),
    )


def test_an_escalated_change_request_from_older_checks_is_reviewed_again(tmp_path: Path) -> None:
    """ts-tally #6, Dec 25: the crew kept asking for changes on a correct PR
    because of a review note about another PR's branch, and the repair loop
    had stopped. A verdict from older checks is redone, whichever way it went."""
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    rec = _run_record(str(decision.id), pr_number=9)
    rec.review_status = "changes_requested"
    rec.reviewed_head_sha = "aaa111"
    rec.review_checks_version = 3
    rec.escalated_question_id = "00000000-0000-4000-8000-0000000000e6"
    rec.reviewers = [_asked_changes()]
    _save_record(runs, rec)
    runs.update(rec)

    class _HeadGH(_FakeGH):
        def get_pull_request(self, number: int) -> Any:
            pr = super().get_pull_request(number)
            return pr.model_copy(update={"head_sha": "aaa111"})

    gh = _HeadGH({9: ("success", None)})
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        in_place_dispatch="fix_decision",
    )
    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "crew_approved"


def test_a_change_request_the_repair_loop_is_working_on_is_left_alone(tmp_path: Path) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    rec = _run_record(str(decision.id), pr_number=9)
    rec.review_status = "changes_requested"
    rec.reviewed_head_sha = "aaa111"
    rec.review_checks_version = 3
    rec.reviewers = [_asked_changes()]
    _save_record(runs, rec)
    runs.update(rec)

    class _HeadGH(_FakeGH):
        def get_pull_request(self, number: int) -> Any:
            pr = super().get_pull_request(number)
            return pr.model_copy(update={"head_sha": "aaa111"})

    gh = _HeadGH({9: ("success", None)})
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=decisions,
        engineer_runs_store=runs,
        open_github_client=lambda _m: gh,
        in_place_dispatch="fix_decision",
    )
    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "changes_requested"


def test_only_a_question_about_the_pr_itself_holds_its_crew_merge() -> None:
    """go-tally #3, Dec 25: every gate passed, and the merge waited on a
    question about another task of the same sprint."""
    from minions.questions.ask import blocks_decision, blocks_pr
    from minions.scheduled.pr_review_loop import held_pr

    rec = _run_record("00000000-0000-4000-8000-000000000003", pr_number=3)
    assert rec.pr_url
    assert held_pr({blocks_pr(rec.pr_url)}, rec)
    assert not held_pr({blocks_decision(rec.decision_id)}, rec)
    assert not held_pr(set(), rec)


def test_a_review_where_everyone_only_commented_is_redone_once(tmp_path: Path) -> None:
    """twin #116/#117: every reviewer posted a bare comment (their calls had
    failed), so the PR stayed "reviewing" for six weeks."""
    from minions.crews.engineer_runs_store import PRReviewerAssignment
    from minions.scheduled.pr_review_loop import REVIEW_CHECKS_VERSION

    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    rec = _run_record(str(decision.id), pr_number=9)
    rec.review_status = "reviewing"
    rec.reviewers = [
        PRReviewerAssignment(
            role="ttl",
            agent_id="ttl@x",
            display_name="TTL",
            status="commented",
            verdict="comment",
            summary="Reviewer could not complete this pass (reviewer LLM call failed).",
            comment_posted_at=datetime.now(tz=UTC),
        )
    ]
    _save_record(runs, rec)
    runs.update(rec)

    class _HeadGH(_FakeGH):
        def get_pull_request(self, number: int) -> Any:
            pr = super().get_pull_request(number)
            return pr.model_copy(update={"head_sha": "aaa111"})

    gh = _HeadGH({9: ("success", None)})

    def _loop() -> None:
        run_pr_review_loop(
            projects_dir=PROJECTS_DIR,
            store=decisions,
            engineer_runs_store=runs,
            open_github_client=lambda _m: gh,
            in_place_dispatch="fix_decision",
        )

    _loop()
    after = runs.get(str(decision.id))
    assert after is not None
    assert after.review_status == "crew_approved"
    assert after.review_checks_version == REVIEW_CHECKS_VERSION
