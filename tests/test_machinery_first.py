"""Machinery failures never become the owner's task (run-records D4, task 5).

Our side breaking (an unparsable reply, a provider outage, a crash) is retried
by the system, then goes to the platform operator. Only work and policy
failures may become a question for the project owner.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.questions.store import QuestionStore
from minions.runs.mirror import MirroredEngineerRunStore, task_run_id
from minions.runs.store import RunStore
from minions.scheduled.execute_approved import (
    MACHINERY_ATTEMPTS,
    MACHINERY_BLOCKED,
    run_execute_approved,
)
from tests.test_execute_approved import PROJECTS_DIR, _decision, _fake_github_client

TID = "11111111-1111-1111-1111-111111111111"
SRC = Path(__file__).resolve().parents[1] / "src" / "minions"


class World:
    def __init__(self, tmp_path: Path, runner: Any) -> None:
        self.decisions = DecisionStore(tmp_path / "decisions.json")
        self.decision = _decision("Demo")
        self.decisions.save(self.decision)
        self.questions = QuestionStore(tmp_path / "questions.json")
        self.runs = RunStore(tmp_path / "runs.json")
        self.engineer_runs = MirroredEngineerRunStore(
            EngineerRunStore(tmp_path / "engineer_runs.json"), self.runs
        )
        self.alerts: list[tuple[str, str]] = []
        self.runner = runner

    def sweep(self) -> Any:
        return run_execute_approved(
            projects_dir=PROJECTS_DIR, store=self.decisions,
            engineer_runs_store=self.engineer_runs,  # type: ignore[arg-type]
            open_github_client=_fake_github_client, dry_run=False, runner=self.runner,
            questions_store=self.questions,
            alert_operator=lambda s, b: self.alerts.append((s, b)),
        )  # fmt: skip

    def task_run(self) -> Any:
        return self.runs.get(TID, task_run_id(TID, str(self.decision.id), None))


@pytest.fixture(autouse=True)
def _founder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", TID)


def _unparsable(decision: Any, _manifest: Any, **_kw: Any) -> EngineerResult:
    return EngineerResult(
        decision_id=str(decision.id), skipped=True,
        skip_reason="could not parse the engineer's JSON reply", dry_run=False,
    )  # fmt: skip


def _crash(*_a: Any, **_k: Any) -> EngineerResult:
    raise TimeoutError("provider timed out")


@pytest.mark.parametrize("runner", [_unparsable, _crash])
def test_a_machinery_failure_is_requeued_without_a_question(tmp_path: Path, runner: Any) -> None:
    w = World(tmp_path, runner)
    report = w.sweep()
    assert "requeued" in (report.outcomes[0].reason or "")
    assert w.questions.list_all() == [] and w.alerts == []
    run = w.task_run()
    assert run is not None and run.state == "queued"
    assert any(e.status == "retried" for e in w.runs.events(TID, run.id))


@pytest.mark.parametrize("runner", [_unparsable, _crash])
def test_after_the_last_attempt_the_operator_is_told_never_the_owner(
    tmp_path: Path, runner: Any
) -> None:
    w = World(tmp_path, runner)
    for _ in range(MACHINERY_ATTEMPTS):
        report = w.sweep()
    assert "operator alerted" in (report.outcomes[0].reason or "")
    assert w.questions.list_all() == []
    ((subject, body),) = w.alerts
    assert "machinery failure" in subject and str(w.decision.id) in body
    run = w.task_run()
    assert run is not None and run.failure is not None and run.failure.kind == "machinery"


def test_retries_stop_even_without_run_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID")
    w = World(tmp_path, _unparsable)
    for _ in range(MACHINERY_ATTEMPTS):
        w.sweep()
    assert len(w.alerts) == 1 and w.questions.list_all() == []


def test_a_crashed_task_goes_back_to_the_queue_not_stuck_in_progress(tmp_path: Path) -> None:
    from minions.models.task import Task
    from minions.tasks.store import TaskStore

    w = World(tmp_path, _crash)
    tasks = TaskStore(tmp_path / "tasks.json")
    task = tasks.save(
        Task(
            decision_id=w.decision.id,
            project="Demo",
            title="Add pricing page",
            description="d",
            category="feature",
            owner_role="engineer",
            owner_agent_id="engineer@Demo",
        )  # fmt: skip
    )
    run_execute_approved(
        projects_dir=PROJECTS_DIR, store=w.decisions,
        engineer_runs_store=w.engineer_runs,  # type: ignore[arg-type]
        open_github_client=_fake_github_client, dry_run=False, runner=_crash,
        task_store=tasks, alert_operator=lambda s, b: None,
    )  # fmt: skip
    got = tasks.get(task.id)
    assert got is not None and got.status == "queued"
    assert got.payload["machinery_attempts"] == 1


def test_after_the_last_attempt_the_task_says_it_was_our_side(tmp_path: Path) -> None:
    from minions.models.task import Task
    from minions.tasks.store import TaskStore

    w = World(tmp_path, _crash)
    tasks = TaskStore(tmp_path / "tasks.json")
    task = tasks.save(
        Task(
            decision_id=w.decision.id,
            project="Demo",
            title="Add pricing page",
            description="d",
            category="feature",
            owner_role="engineer",
            owner_agent_id="engineer@Demo",
        )  # fmt: skip
    )
    for _ in range(MACHINERY_ATTEMPTS):
        run_execute_approved(
            projects_dir=PROJECTS_DIR, store=w.decisions,
            engineer_runs_store=w.engineer_runs,  # type: ignore[arg-type]
            open_github_client=_fake_github_client, dry_run=False, runner=_crash,
            task_store=tasks, alert_operator=lambda s, b: None,
        )  # fmt: skip
    got = tasks.get(task.id)
    assert got is not None and got.status == "blocked"
    assert got.payload["blocked_reason"] == MACHINERY_BLOCKED


# Every place that files a question for a person, and why its cause is work or
# policy, never machinery. A new site fails this test until it is reviewed.
QUESTION_SITES = {
    "direction/session.py": "the crew asks the owner about the direction (product)",
    "goals/settle.py": "the PO asks the owner to confirm the next sprint's goal (product)",
    "engineer/peer.py": "a reviewer asks the PE a design question (work); the PE answers",
    "scheduled/blocker_escalation.py": "a blocker aged past a day (work); machinery blocks are skipped",
    "scheduled/execute_approved.py": "a guardrail blocked the plan (policy); machinery is requeued",
    "scheduled/fix_decision.py": "the tenant fix loop's review rounds ran out (work)",
    "scheduled/pr_owner_sweep.py": "CI, conflict or review rounds ran out (work)",
    "scheduled/pr_review_loop.py": "review rounds ran out (work)",
    "scheduled/scrum.py": "a blocker raised to the PO (work)",
    "suggestions/run.py": "the PE suggests an architecture change (product); it blocks nothing",
    "sprint_audit/floor.py": "a sprint closed below its delivery floor (policy); only the owner can waive it",
    "sprint_audit/close_pass.py": "the close pass asks the owner to release planning after an unverified close or for a legacy sprint (policy); only the owner can release it",
}


def test_every_question_site_is_reviewed() -> None:
    sites = {
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        # Every question is filed through questions/ask.py (question-overlays D1).
        if re.search(r"from minions\.questions\.ask import [^\n]*\bask\b", p.read_text())
        and not str(p.relative_to(SRC)).startswith(("models/", "questions/"))
    }
    assert sites == set(QUESTION_SITES)
