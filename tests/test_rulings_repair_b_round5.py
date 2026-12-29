"""Repair B round 5 (Dot's hold on #760 at 69f1042), fail-first.

1. A close left to the owner is held by every crew merge path while its
   handoff stands at the PR's head: the founder review loop and the tenant
   autonomy gates read one held predicate. An unrelated PR still merges.
2. A denial transfers hold provenance only when its receipt names exactly
   this run's project, repository and PR number. A receipt for the same
   number in another repository recovers nothing; a legacy receipt with no
   proof leaves the PR for the owner and transfers nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    RulingReceipt,
    owner_only_held,
    recover_denied_escalation,
    stamp_escalation_hold,
)
from minions.scheduled.pr_review_loop import run_pr_review_loop
from minions.settings.store import SettingsStore
from tests.test_pr_review_loop import PROJECTS_DIR, _decision, _FakeGH, _run_record, _save_record
from tests.test_settings_merge_paths import CREW, FOUNDER, NOW, _settings_permit


@pytest.fixture(autouse=True)
def _founder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)


def _handoff(head: str) -> dict[str, Any]:
    return {
        "action": "close",
        "pr_url": "https://github.com/x/Demo/pull/21",
        "head": head,
        "question_id": "q2",
        "reason": "closing is left to you",
        "at": NOW.isoformat(),
    }


class _HeadGH(_FakeGH):
    head = "head1"

    def get_pull_request(self, number: int) -> Any:
        return super().get_pull_request(number).model_copy(update={"head_sha": self.head})


def _sweep(tmp_path: Path, handoff: dict[str, Any] | None) -> tuple[Any, _HeadGH]:
    gh = _HeadGH({21: ("success", None)})
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=21))
    saved = runs.get(str(decision.id))
    assert saved is not None
    saved.owner_action_handoff = handoff
    runs.update(saved)
    store = SettingsStore(tmp_path / "settings.json")
    store.save(FOUNDER, "Demo", CREW, by="owner", expected_version=0)
    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, settings_store=store,
    )  # fmt: skip
    return report, gh


# ---- 1. the handoff holds every crew merge path ----------------------------------


def test_a_close_left_to_the_owner_is_not_merged_by_the_review_loop(tmp_path: Path) -> None:
    report, gh = _sweep(tmp_path, _handoff("head1"))
    assert gh.merge_calls == [] and report.merged == 0


def test_an_unrelated_pr_still_merges(tmp_path: Path) -> None:
    report, gh = _sweep(tmp_path, None)
    assert gh.merge_calls == [21] and report.merged == 1


def test_the_held_predicate_covers_handoffs_and_unreadable_heads() -> None:
    rec = EngineerRunRecord(
        decision_id="d", project="Demo", completed_at=NOW, owner_action_handoff=_handoff("h1")
    )
    assert owner_only_held(rec, "h1") is True
    assert owner_only_held(rec, None) is True  # unreadable still holds
    assert owner_only_held(rec, "h2") is False  # the owner moved the PR
    rec.owner_action_handoff = None
    assert owner_only_held(rec, "h1") is False
    rec.owner_must_merge = True
    assert owner_only_held(rec, "h1") is True


def test_the_tenant_gates_hold_a_handed_off_pr() -> None:
    from minions.activity import ActivityEntry
    from minions.autonomy.review import shadow_pass
    from minions.crews.engineer_runs_store import PRReviewerAssignment
    from minions.github.models import PullRequest
    from tests.test_autonomy_gates import SRC, TEST

    def run(handoff: dict[str, Any] | None) -> Any:
        rec = EngineerRunRecord(
            decision_id="d1", project="Demo", completed_at=NOW,
            pr_url="https://github.com/x/Demo/pull/7", pr_number=7, pr_state="open",
            review_status="crew_approved", reviewed_head_sha="abc",
            reviewers=[PRReviewerAssignment(
                role="ttl", agent_id="a", display_name="A", status="approved")],
            owner_action_handoff=handoff,
        )  # fmt: skip

        class GH:
            def __enter__(self) -> GH:
                return self

            def __exit__(self, *_: Any) -> None:
                return None

            def get_pull_request(self, n: int) -> PullRequest:
                return PullRequest(
                    number=n, title="t", state="open", head="b", head_sha="abc",
                    base="main", draft=False, html_url="u", labels=[],
                )  # fmt: skip

            def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[Any]:
                return [SRC, TEST]

            def get_pr_check_status(self, n: int) -> tuple[str, None]:
                return "success", None

        events: list[ActivityEntry] = []
        return shadow_pass(
            tenant_id="t1", records=[rec], open_github=lambda _p: GH(),
            planner_risk=lambda _d: "low", save=lambda _r: None,
            record_activity=events.append, mode="shadow", budget_ok=lambda _p: True,
            merge_permit=_settings_permit(CREW),
        )  # fmt: skip

    held = run(_handoff("abc"))
    assert (held.would_merge, held.left_for_owner) == (0, 1)
    free = run(None)
    assert free.would_merge == 1


def test_the_handoff_shows_as_the_owners_action() -> None:
    from minions.engineer.requirements import chain_events

    rec = EngineerRunRecord(
        decision_id="d", project="Demo", completed_at=NOW, owner_action_handoff=_handoff("h1")
    )
    kinds = [k for _id, k, _text in chain_events(rec)]
    assert "handoff" in kinds


# ---- 2. denial proof must name this exact PR -------------------------------------


def _held(receipt: RulingReceipt) -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id="d",
        project="wordtally",
        completed_at=NOW,
        pr_url="https://github.com/duetclaude/wordtally/pull/5",
        pr_number=5,
        owner_must_merge=True,
        owner_must_merge_escalation_id="q1",
        escalated_question_id="q1",
        escalated_at_head="aaa1111",
        ruling_receipts=[receipt],
    )


def test_a_denial_for_the_same_number_in_another_repo_recovers_nothing() -> None:
    rec = _held(
        RulingReceipt(
            question_id="q1", result="denied", project="wordtally", repo="other/repo", pr_number=5
        )
    )
    assert recover_denied_escalation(rec) == "none"
    assert rec.escalated_question_id == "q1"
    assert stamp_escalation_hold(rec, "q2") is False
    assert rec.owner_must_merge_escalation_id == "q1"


def test_a_legacy_denial_without_proof_is_left_for_the_owner() -> None:
    rec = _held(RulingReceipt(question_id="q1", result="denied"))
    assert recover_denied_escalation(rec) == "handoff"
    assert rec.owner_action_handoff is not None
    assert rec.escalation_recovered_from is None
    assert stamp_escalation_hold(rec, "q2") is False  # no transfer
    assert rec.owner_must_merge_escalation_id == "q1"


def test_an_exact_denial_still_recovers_and_transfers() -> None:
    rec = _held(
        RulingReceipt(
            question_id="q1",
            result="denied",
            project="wordtally",
            repo="duetclaude/wordtally",
            pr_number=5,
        )
    )
    assert recover_denied_escalation(rec) == "recovered"
    assert stamp_escalation_hold(rec, "q2") is True
    assert rec.owner_must_merge_escalation_id == "q2"
