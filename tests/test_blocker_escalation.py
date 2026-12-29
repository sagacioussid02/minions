"""Blocker aging escalation tests (#519).

A blocked Task is the canonical blocked-work record. These tests pin
the aging watch: nothing before 24h, one owner question at the
threshold, no copies while it is live, re-escalation at the grown
interval once the previous question closed, withdrawal when the block
clears, and no owner homework for machinery blocks.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.models.question import QuestionStatus
from minions.models.task import Task
from minions.questions.store import QuestionStore
from minions.scheduled.blocker_escalation import run_blocker_escalation
from minions.tasks.store import TaskStore

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
MACHINERY_REASON = "Minions hit a problem on its side; the operator has been told"


def _blocked_task(
    *,
    age: timedelta,
    project: str = "AaaG",
    title: str = "Wire the export endpoint",
    reason: str | None = "waiting on a second engineer",
    machinery: bool = False,
) -> Task:
    payload: dict = {"blocked_since": (NOW - age).isoformat()}
    if machinery:
        payload["blocked_reason"] = MACHINERY_REASON
    elif reason is not None:
        payload["blocked_reason"] = reason
    return Task(
        decision_id="00000000-0000-0000-0000-000000000001",  # type: ignore[arg-type]
        project=project,
        sprint_number=3,
        category="feature",
        title=title,
        description=f"Implement {title}",
        owner_role="engineer",
        owner_agent_id=f"engineer@{project}",
        status="blocked",
        payload=payload,
    )


def _stores(tmp_path: Path) -> tuple[TaskStore, QuestionStore]:
    return TaskStore(tmp_path / "tasks.json"), QuestionStore(tmp_path / "questions.json")


def test_no_escalation_before_threshold(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    tasks.save(_blocked_task(age=timedelta(hours=23)))

    report = run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)

    assert report.escalated == 0
    assert [o.status for o in report.outcomes] == ["waiting"]
    assert questions.list_all() == []


def test_escalates_at_threshold_with_record_content(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    task = _blocked_task(age=timedelta(hours=76))
    tasks.save(task)

    report = run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)

    assert report.escalated == 1
    (q,) = questions.list_all()
    assert q.status is QuestionStatus.ESCALATED
    assert q.target_role == "operator"
    assert q.authority == "owner"
    assert q.project == "AaaG"
    assert "Wire the export endpoint" in q.question
    assert "AaaG" in q.question
    assert q.context is not None and q.context.startswith(f"blocker-age:{task.id}")
    # The record's own facts ride along: the reason, and the block's age.
    assert "waiting on a second engineer" in q.context
    assert "3 days" in q.context
    assert q.related_decision_id == task.decision_id
    saved = tasks.get(task.id)
    assert saved is not None
    assert saved.payload["blocker_escalation"]["level"] == 1
    assert saved.payload["blocker_escalation"]["question_id"] == str(q.id)


def test_first_observation_past_second_level_files_level_two(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    tasks.save(_blocked_task(age=timedelta(hours=100)))

    report = run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)

    assert report.escalated == 1
    assert report.outcomes[0].level == 2
    (q,) = questions.list_all()
    assert "escalation 2" in q.question


def test_no_second_escalation_while_live(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    tasks.save(_blocked_task(age=timedelta(hours=30)))

    run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)
    report = run_blocker_escalation(
        task_store=tasks, questions_store=questions, now=NOW + timedelta(hours=50)
    )

    assert report.escalated == 0
    assert [o.status for o in report.outcomes] == ["already_escalated"]
    assert len(questions.list_all()) == 1


def test_reescalation_after_previous_closed_and_next_level_due(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    task = _blocked_task(age=timedelta(hours=30))
    tasks.save(task)
    run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)
    (first,) = questions.list_all()
    first.status = QuestionStatus.DECIDED
    questions.save(first)

    # Closed, but the next level (96h) is not due yet: nothing new.
    report = run_blocker_escalation(
        task_store=tasks, questions_store=questions, now=NOW + timedelta(hours=10)
    )
    assert report.escalated == 0
    assert len(questions.list_all()) == 1

    # Still blocked at 110h of age: level 2 files.
    report = run_blocker_escalation(
        task_store=tasks, questions_store=questions, now=NOW + timedelta(hours=80)
    )
    assert report.escalated == 1
    assert report.outcomes[0].level == 2
    assert len(questions.list_all()) == 2
    saved = tasks.get(task.id)
    assert saved is not None and saved.payload["blocker_escalation"]["level"] == 2


def test_machinery_blocked_task_never_escalated(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    tasks.save(_blocked_task(age=timedelta(days=10), machinery=True))

    report = run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)

    assert report.escalated == 0
    assert [o.status for o in report.outcomes] == ["machinery"]
    assert questions.list_all() == []


def test_missing_reason_and_attempts_stated_not_invented(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    tasks.save(_blocked_task(age=timedelta(hours=30), reason=None))

    run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)

    (q,) = questions.list_all()
    assert q.context is not None
    assert "no reason recorded on the task" in q.context
    assert "no attempts recorded" in q.context


def test_auto_resolve_when_task_unblocks(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    task = _blocked_task(age=timedelta(hours=30))
    tasks.save(task)
    run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)
    tasks.update_status(task.id, "queued")

    report = run_blocker_escalation(
        task_store=tasks, questions_store=questions, now=NOW + timedelta(hours=1)
    )

    assert report.resolved == 1
    (q,) = questions.list_all()
    assert q.status is QuestionStatus.WITHDRAWN
    assert q.withdrawn_reason is not None and "no longer blocked" in q.withdrawn_reason
    saved = tasks.get(task.id)
    assert saved is not None
    assert "blocked_since" not in saved.payload
    assert "blocker_escalation" not in saved.payload


def test_blocked_since_falls_back_to_updated_at(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    task = _blocked_task(age=timedelta(hours=30))
    dump = task.model_dump(mode="json")
    dump["payload"] = {}  # blocked before blocked_since existed
    dump["updated_at"] = (NOW - timedelta(hours=30)).isoformat()
    (tmp_path / "tasks.json").write_text(json.dumps({str(task.id): dump}))

    report = run_blocker_escalation(task_store=tasks, questions_store=questions, now=NOW)

    assert report.escalated == 1
    saved = tasks.get(task.id)
    assert saved is not None
    assert saved.payload["blocked_since"] == (NOW - timedelta(hours=30)).isoformat()


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    tasks, questions = _stores(tmp_path)
    task = _blocked_task(age=timedelta(hours=76))
    tasks.save(task)

    report = run_blocker_escalation(
        task_store=tasks, questions_store=questions, now=NOW, dry_run=True
    )

    assert report.escalated == 1
    assert questions.list_all() == []
    saved = tasks.get(task.id)
    assert saved is not None and "blocker_escalation" not in saved.payload
