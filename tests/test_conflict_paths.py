"""engineer-conflicts task 2: a conflict is resolved or escalated, never bare."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.branch_update import BranchUpdate
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.engineer.verify import MARKER
from minions.questions.store import QuestionStore
from minions.scheduled.pr_owner_sweep import run_pr_owner_sweep
from minions.scheduled.pr_review_loop import run_pr_review_loop
from minions.settings.store import SettingsStore
from tests.test_conflict_analysis import BASE, PR
from tests.test_engineer_loop import GOOD, GREEN, _VerifyGH
from tests.test_pr_owner_sweep import _decision, _FakeGH, _record, _SilentNotifier
from tests.test_pr_review_loop import PROJECTS_DIR
from tests.test_settings_merge_paths import CREW, FOUNDER

FILE = "web/lib/money.ts"
NEW_HEAD = "c" * 40


class _ConflictGH(_FakeGH):
    def __init__(self) -> None:
        super().__init__("success", "dirty")
        self.labels: list[str] = []

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels += labels

    def get_merge_base(self, *, base: str, head: str) -> str:
        return "anc"

    def compare_commits(self, *, base: str, head: str) -> list[dict[str, str]]:
        side = PR if head == "head" else BASE
        return [{"sha": c.sha, "subject": c.subject} for c in side]

    def list_commit_shas(self, *, ref: str, path: str, per_page: int = 30) -> list[str]:
        side = PR if ref == "head" else BASE
        return [c.sha for c in reversed(side) if path in c.files]


def _updater(final: BranchUpdate) -> Any:
    def update(_gh: Any, *, dry_run: bool = False, **_: Any) -> BranchUpdate:
        if dry_run:
            return BranchUpdate("resolved", "main", "head", "base", resolved_files=[FILE])
        return final

    return update


def _sweep(
    tmp_path: Path, final: BranchUpdate
) -> tuple[EngineerRunStore, QuestionStore, _ConflictGH]:
    runs = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    questions = QuestionStore(tmp_path / "q.json")
    runs.update(_record())
    decisions.save(_decision())
    gh = _ConflictGH()
    run_pr_owner_sweep(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        questions_store=questions, open_github_client=lambda _m: gh,
        notifier=_SilentNotifier(), dry_run=False, branch_updater=_updater(final),
    )  # fmt: skip
    return runs, questions, gh


def test_resolved_the_pr_says_why_and_is_verified_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved = BranchUpdate(
        "resolved", "main", "head", "base", resolved_files=[FILE], commit_sha=NEW_HEAD
    )
    runs, _q, gh = _sweep(tmp_path, resolved)
    body = gh.comments[-1]
    assert body.startswith("🤖 **Merged `main` into this PR.**")
    assert "**What conflicts.** Both this PR and `main` changed `web/lib/money.ts`." in body
    assert "Rename formatMoney to formatAmount" in body and "**What resolving it solves.**" in body
    rec = runs.list_all()[0]
    assert rec.conflict_resolved_sha == NEW_HEAD and rec.conflict_analysis
    assert rec.reviewers == []  # the new head is reviewed again

    # ...and verified again on its new head by the review loop
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    monkeypatch.setenv("MINIONS_ENGINEER_LOOP", "on")
    rec.verified_head_sha = "a" * 40
    runs.update(rec)
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(FOUNDER, "Demo", CREW, by="owner", expected_version=0)
    vgh = _VerifyGH(GOOD, GREEN)
    vgh.ci_for = {rec.pr_number or 0: ("success", None)}
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=DecisionStore(tmp_path / "dec.json"),
        engineer_runs_store=runs, open_github_client=lambda _m: vgh, settings_store=settings,
    )  # fmt: skip
    after = runs.list_all()[0]
    assert after.verified_head_sha == "f" * 40  # _VerifyGH's head
    assert any(b.startswith(MARKER) for _n, b in vgh.comments)


def test_unresolvable_goes_to_the_owner_as_a_question_with_the_analysis(tmp_path: Path) -> None:
    stuck = BranchUpdate(
        "needs_owner", "main", "head", "base",
        reason=f"{FILE} has changed too much on both sides to merge safely", blocked_path=FILE,
    )  # fmt: skip
    runs, questions, gh = _sweep(tmp_path, stuck)
    body = gh.comments[-1]
    assert body.startswith("🚨 **The crew could not merge `main` into this PR**")
    assert "**What conflicts.**" in body
    rec = runs.list_all()[0]
    assert rec.conflict_question_id
    q = questions.get(rec.conflict_question_id)
    assert q is not None
    assert q.question.startswith("This PR conflicts with main and the crew could not resolve it")
    assert q.blocks == f"pr:{rec.pr_url}"
    assert "Rename formatMoney to formatAmount" in q.why
    assert "changed too much on both sides" in q.why
    assert q.context and "**What resolving it solves.**" in q.context
    assert q.default_answer.startswith("The PR stays open and does not merge")

    # the same blocked pair is not asked twice
    run_pr_owner_sweep(
        projects_dir=PROJECTS_DIR, store=DecisionStore(tmp_path / "dec.json"),
        engineer_runs_store=runs, questions_store=questions,
        open_github_client=lambda _m: gh, notifier=_SilentNotifier(), dry_run=False,
        branch_updater=lambda _g, **_k: BranchUpdate("needs_owner", "main", "head", "base"),
    )  # fmt: skip
    assert len(questions.list_all()) == 1
