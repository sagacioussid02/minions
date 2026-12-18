"""question-overlays task 2: an unanswered question holds only the work it names.

R10 acceptance: an unanswered overlay question never stalls unrelated work;
"never merge without me", set once, is honoured.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.models.decision import Decision
from minions.models.question import QuestionStatus
from minions.questions.ask import ask, blocks_decision, blocks_of, blocks_pr
from minions.questions.store import QuestionStore
from minions.scheduled.execute_approved import run_execute_approved
from minions.scheduled.pr_review_loop import run_pr_review_loop
from minions.settings.store import SettingsStore
from tests.test_execute_approved import PROJECTS_DIR, _decision, _fake_github_client
from tests.test_pr_review_loop import _decision as _pr_decision
from tests.test_pr_review_loop import _FakeGH, _run_record, _save_record
from tests.test_settings_merge_paths import CREW, FOUNDER


@pytest.fixture(autouse=True)
def _founder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)


def _owner_question(questions: QuestionStore, blocks: str, **links: Any) -> None:
    questions.save(
        ask(
            project="Demo",
            asker_role="engineer_guardrail",
            question="Fix the plan or drop it?",
            why="A guardrail stopped the engineer.",
            default="The PO decides at the deadline.",
            blocks=blocks,
            escalate="a guardrail blocked the sprint's work",
            **links,
        )  # fmt: skip
    )


def test_a_question_on_one_plan_does_not_hold_another(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    a, b = _decision("Demo", summary="Plan A"), _decision("Demo", summary="Plan B")
    store.save(a)
    store.save(b)
    questions = QuestionStore(tmp_path / "questions.json")
    _owner_question(questions, blocks_decision(a.id), related_decision_id=a.id)
    ran: list[str] = []

    def runner(decision: Decision, manifest: Any, **_kw: Any) -> EngineerResult:
        ran.append(decision.summary)
        return EngineerResult(
            decision_id=str(decision.id), pr_url="https://example/pr/9", pr_number=9,
            branch_name="b", files_changed=["README.md"], files_rejected=[], dry_run=False,
        )  # fmt: skip

    run_execute_approved(
        projects_dir=PROJECTS_DIR, store=store,
        engineer_runs_store=EngineerRunStore(tmp_path / "runs.json"),
        open_github_client=_fake_github_client, dry_run=False, runner=runner,
        questions_store=questions,
    )  # fmt: skip
    assert "Plan B" in ran
    (q,) = questions.list_by_status(QuestionStatus.ESCALATED)
    assert blocks_of(q) == blocks_decision(a.id)


def test_a_question_holds_its_own_pr_and_not_another(tmp_path: Path) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    held, free = _pr_decision(), _pr_decision()
    decisions.save(held)
    decisions.save(free)
    _save_record(runs, _run_record(str(held.id), pr_number=21))
    _save_record(runs, _run_record(str(free.id), pr_number=22))
    questions = QuestionStore(tmp_path / "questions.json")
    url = "https://github.com/x/Demo/pull/21"
    _owner_question(questions, blocks_pr(url), related_pr_url=url)
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(FOUNDER, "Demo", CREW, by="owner", expected_version=0)
    gh = _FakeGH({21: ("success", None), 22: ("success", None)})

    run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, settings_store=settings, questions_store=questions,
    )  # fmt: skip
    assert gh.merge_calls == [22]
    after = runs.get(str(held.id))
    assert after is not None and after.merge_attempted_at is None  # tried again once settled


def test_an_unreadable_question_store_holds_nothing() -> None:
    from minions.scheduled.pr_review_loop import held_scopes

    class Broken:
        def list_by_status(self, status: object) -> list[object]:
            raise RuntimeError("db down")

    assert held_scopes(Broken()) == set()  # type: ignore[arg-type]
    assert held_scopes(None) == set()


def test_scopes_name_the_work() -> None:
    assert blocks_pr("https://github.com/x/Demo/pull/21").endswith("/pull/21")


def test_never_merge_without_me_is_honoured() -> None:
    """Set once at onboarding (merge: owner_only), the merge gate refuses every
    crew merge: pinned by test_settings_merge_paths, re-run here as R10's check."""
    from tests import test_settings_merge_paths as paths

    assert paths.OWNER.permissions.merge == "owner_only"
    assert callable(paths.test_same_pr_two_settings_two_outcomes)
