"""Automatic PO replan of blocked orders (delivery-floor task 3, D4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from minions.crews.refinement import create_task_for_item
from minions.crews.replan import (
    attempt_replan,
    evaluate_replans,
    narrowed_item,
    replan_available,
    replans_state,
)
from minions.launch.close import is_closable
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.task import Task
from minions.onboarding.profile import ProjectProfile
from minions.questions.store import QuestionStore
from minions.scheduled.execute_approved import _escalate_blocked_run
from minions.sprints.window import SprintWindow
from minions.tasks.store import TaskStore

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
TENANT = "11111111-1111-1111-1111-111111111111"
OPEN_WINDOW = SprintWindow(NOW - timedelta(hours=1), NOW + timedelta(hours=167))
ENDED_WINDOW = SprintWindow(NOW - timedelta(hours=200), NOW - timedelta(hours=32))


def _decision(**over: Any) -> Decision:
    fields: dict[str, Any] = {
        "project": "demo",
        "type": DecisionType.FEATURE,
        "summary": "Sprint proposal",
        "rationale": "r",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@demo",
        "status": DecisionStatus.EXECUTED,
        "sprint_number": 2,
        "tenant_id": TENANT,
        "created_at": NOW - timedelta(hours=2),
        "resolved_at": NOW - timedelta(hours=1),
    }
    fields.update(over)
    return Decision(**fields)


def _profile() -> ProjectProfile:
    return ProjectProfile(
        project="demo", source_kind="github", source_path="/repo", repo="acme/demo"
    )


def _blocked(d: Decision, title: str = "Add the widget", **payload: Any) -> Task:
    base: dict[str, Any] = {
        "blocked_reason": "the claim check failed",
        "work_order": {
            "files": ["src/a.py", "src/b.py"],
            "symbols": [],
            "adds_symbols": ["MakeWidget"],
            "checks": [
                {"kind": "exports", "arg": "MakeWidget", "text": ""},
                {"kind": "file_contains", "arg": "src/b.py", "text": "widget"},
            ],
            "not_paths": [],
            "not_symbols": [],
        },
    }
    base.update(payload)
    return Task(
        decision_id=d.id, project=d.project, sprint_number=d.sprint_number,
        category="feature", title=title, description="build the widget",
        acceptance_criteria="the widget renders", owner_role="engineer",
        owner_agent_id="engineer@demo", estimated_effort="m", status="blocked",
        payload=base,
    )  # fmt: skip


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.tasks = TaskStore(tmp_path / "tasks.json")
        self.decision = _decision()
        self.saved_decisions: list[Decision] = []

    def create(self, d: Decision, item: Any, category: Any) -> Task:
        return create_task_for_item(d, item=item, category=category, task_store=self.tasks)

    def attempt(self, task: Task, **kw: Any) -> Any:
        base: dict[str, Any] = {
            "window_open": True,
            "profile": _profile(),
            "create_task": self.create,
            "save_task": self.tasks.save,
            "save_decision": self.saved_decisions.append,
            "now": NOW,
        }
        base.update(kw)
        return attempt_replan(
            task, self.decision, self.tasks.list_by_decision(self.decision.id), **base
        )

    def evaluate(self, window: SprintWindow = OPEN_WINDOW, **kw: Any) -> Any:
        base: dict[str, Any] = {
            "decisions": [self.decision],
            "tasks_for": lambda d: self.tasks.list_by_decision(d.id),
            "window_for": lambda d: window,
            "profile_for": lambda d: _profile(),
            "create_task": self.create,
            "save_task": self.tasks.save,
            "save_decision": self.saved_decisions.append,
            "now": NOW,
        }
        base.update(kw)
        return evaluate_replans(**base)


def test_blocked_in_window_gets_gate_passing_replacement(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    outcome = w.attempt(original)
    assert outcome.status == "replanned" and outcome.replacement_id is not None

    replacement = w.tasks.get(outcome.replacement_id)
    assert replacement is not None
    assert replacement.decision_id == w.decision.id  # same decision / sprint
    assert replacement.status in ("queued", "unassigned")
    assert replacement.payload["replan_of"] == str(original.id)
    # Strictly smaller: the last planned file (and its check) dropped.
    order = replacement.payload["work_order"]
    assert order["files"] == ["src/a.py"]
    assert [c["kind"] for c in order["checks"]] == ["exports"]
    assert replacement.estimated_effort == "s"  # stepped down from m

    got = w.tasks.get(original.id)
    assert got is not None and got.payload["replanned_by"] == str(replacement.id)
    assert got.payload["replan_attempt"]["outcome"] == "replanned"

    state = replans_state(w.decision)
    assert state["total"] == 1 and state["by_order"] == {str(original.id): 1}
    assert w.saved_decisions == [w.decision]


def test_superseded_task_counts_as_ended_for_is_closable(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    outcome = w.attempt(original)
    replacement = w.tasks.get(outcome.replacement_id or "")
    assert replacement is not None
    w.tasks.update_status(replacement.id, "done")
    got = w.tasks.get(original.id)
    done = w.tasks.get(replacement.id)
    assert got is not None and done is not None
    # Inside the window the blocked original would hold the sprint open;
    # superseded by its (landed) replacement, the sprint is closable.
    assert is_closable([got], lambda t: None, window_open=True) is True
    assert is_closable([got, done], lambda t: None, window_open=True) is True


def test_gate_failing_replacement_not_appended_and_not_retried(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(
        _blocked(
            w.decision,
            work_order={
                "files": ["src/a.py"],
                "symbols": ["Ghost", "Other"],
                "adds_symbols": [],
                # A surviving check: a replacement that ends with zero
                # checks is refused before the gates ever run.
                "checks": [{"kind": "base_tests_pass", "arg": "", "text": ""}],
                "not_paths": [],
                "not_symbols": [],
            },
        )
    )
    # Narrowing drops "Other"; the replacement still relies on Ghost,
    # which the symbol gate says does not exist.
    lookup = lambda name: False if name == "Ghost" else None  # noqa: E731
    outcome = w.attempt(original, symbol_lookup=lookup)
    assert outcome.status == "failed" and "Ghost" in (outcome.reason or "")
    assert w.tasks.list_by_decision(w.decision.id) == [original]  # nothing appended
    got = w.tasks.get(original.id)
    assert got is not None and got.status == "blocked"
    assert got.payload["replan_attempt"]["outcome"] == "failed"
    assert "replanned_by" not in got.payload
    # A second pass does not retry the failed replan.
    again = w.attempt(got)
    assert again.status == "already_attempted"
    assert len(w.tasks.list_by_decision(w.decision.id)) == 1


def test_no_replan_after_window_end(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    outcome = w.attempt(original, window_open=False)
    assert outcome.status == "window_closed"
    got = w.tasks.get(original.id)
    assert got is not None and "replan_attempt" not in got.payload
    assert len(w.tasks.list_by_decision(w.decision.id)) == 1
    # The sweep pass agrees: an ended window yields no replacement.
    outcomes = w.evaluate(window=ENDED_WINDOW)
    assert [o.status for o in outcomes] == ["window_closed"]
    assert len(w.tasks.list_by_decision(w.decision.id)) == 1


def test_sprint_cap_two_replans_then_the_third_blocks(tmp_path: Path) -> None:
    w = World(tmp_path)
    for title in ("One", "Two", "Three"):
        w.tasks.save(_blocked(w.decision, title=f"Add {title}"))
    outcomes = w.evaluate()
    assert [o.status for o in outcomes] == ["replanned", "replanned", "capped"]
    tasks = w.tasks.list_by_decision(w.decision.id)
    assert len(tasks) == 5  # 3 originals + 2 replacements
    third = next(t for t in tasks if t.title == "Add Three")
    assert third.status == "blocked" and third.payload["replan_attempt"]["outcome"] == "capped"
    assert replans_state(w.decision)["total"] == 2


def test_second_block_of_the_same_order_gets_no_replan(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    outcome = w.attempt(original)
    replacement = w.tasks.get(outcome.replacement_id or "")
    assert replacement is not None
    # The replacement itself blocks: it is the same order, its one
    # replan is already used.
    blocked_again = w.tasks.update_status(replacement.id, "blocked")
    outcome2 = w.attempt(blocked_again)
    assert outcome2.status == "capped"
    assert len(w.tasks.list_by_decision(w.decision.id)) == 2


def test_per_order_cap_from_decision_counters(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    w.decision.__pydantic_extra__ = {"replans": {"total": 1, "by_order": {str(original.id): 1}}}
    assert not replan_available(original, w.decision, [original], window_open=True)
    outcome = w.attempt(original)
    assert outcome.status == "capped"
    assert len(w.tasks.list_by_decision(w.decision.id)) == 1


def test_narrowed_item_drops_the_file_the_blocked_reason_names(tmp_path: Path) -> None:
    d = _decision()
    task = _blocked(d, blocked_reason="src/a.py is generated and cannot change")
    item = narrowed_item(task)
    assert item is not None and item.files == ["src/b.py"]


def test_no_smaller_replacement_when_nothing_can_be_dropped(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(
        _blocked(
            w.decision,
            work_order={
                "files": ["src/a.py"],
                "symbols": [],
                "adds_symbols": [],
                "checks": [],
                "not_paths": [],
                "not_symbols": [],
            },
        )
    )
    outcome = w.attempt(original)
    assert outcome.status == "failed"
    got = w.tasks.get(original.id)
    assert got is not None and got.payload["replan_attempt"]["outcome"] == "failed"
    assert len(w.tasks.list_by_decision(w.decision.id)) == 1


def test_no_profile_burns_no_attempt(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    outcome = w.attempt(original, profile=None)
    assert outcome.status == "unavailable"
    got = w.tasks.get(original.id)
    assert got is not None and "replan_attempt" not in got.payload


def test_owner_question_suppressed_while_replan_available(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision))
    questions = QuestionStore(tmp_path / "questions.json")
    tasks = w.tasks.list_by_decision(w.decision.id)
    assert replan_available(original, w.decision, tasks, window_open=True)
    _escalate_blocked_run(
        questions,
        w.decision,
        original,
        "claim check failed",
        replan_available=True,
    )
    assert questions.list_all() == []
    # Once the replan is spent, normal filing resumes.
    outcome = w.attempt(original)
    assert outcome.status == "replanned"
    got = w.tasks.get(original.id)
    assert got is not None
    assert not replan_available(
        got, w.decision, w.tasks.list_by_decision(w.decision.id), window_open=True
    )
    _escalate_blocked_run(questions, w.decision, got, "claim check failed")
    filed = questions.list_all()
    assert len(filed) == 1 and "Edit the plan so" in filed[0].question


def test_owner_question_filed_after_replan_failed(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(
        _blocked(
            w.decision,
            work_order={
                "files": ["src/a.py"],
                "symbols": [],
                "adds_symbols": [],
                "checks": [],
                "not_paths": [],
                "not_symbols": [],
            },
        )
    )
    outcome = w.attempt(original)
    assert outcome.status == "failed"
    got = w.tasks.get(original.id)
    assert got is not None
    assert not replan_available(
        got, w.decision, w.tasks.list_by_decision(w.decision.id), window_open=True
    )
    questions = QuestionStore(tmp_path / "questions.json")
    _escalate_blocked_run(
        questions,
        w.decision,
        got,
        "no scope",
        replan_available=replan_available(
            got, w.decision, w.tasks.list_by_decision(w.decision.id), window_open=True
        ),
    )
    assert len(questions.list_all()) == 1


def test_narrowing_never_drops_a_check_directly(tmp_path: Path) -> None:
    # Single-file order, two checks, nothing else to drop: the old code
    # dropped the LAST check (here the failing one). Narrowing may only
    # drop files/symbols, so there is nothing to narrow — refused.
    d = _decision()
    task = _blocked(
        d,
        blocked_reason="the claim check failed",
        work_order={
            "files": ["src/a.py"],
            "symbols": [],
            "adds_symbols": [],
            "checks": [
                {"kind": "base_tests_pass", "arg": "", "text": ""},
                {"kind": "file_contains", "arg": "src/a.py", "text": "claim"},
            ],
            "not_paths": [],
            "not_symbols": [],
        },
    )
    assert narrowed_item(task) is None


def test_narrowing_drops_an_added_symbol_and_only_its_own_check(tmp_path: Path) -> None:
    # The failing check verifies MakeWidget; narrowing drops the other
    # added symbol (ExtraWidget) and only the check that verifies it.
    # The failing check stays — the bar is not lowered.
    d = _decision()
    task = _blocked(
        d,
        blocked_reason="the MakeWidget check failed",
        work_order={
            "files": ["src/a.py"],
            "symbols": [],
            "adds_symbols": ["MakeWidget", "ExtraWidget"],
            "checks": [
                {"kind": "exports", "arg": "MakeWidget", "text": ""},
                {"kind": "exports", "arg": "ExtraWidget", "text": ""},
            ],
            "not_paths": [],
            "not_symbols": [],
        },
    )
    item = narrowed_item(task)
    assert item is not None
    assert item.adds_symbols == ["MakeWidget"]
    assert [(c.kind, c.arg) for c in item.checks] == [("exports", "MakeWidget")]


def test_narrowing_refused_when_it_would_end_with_zero_checks(tmp_path: Path) -> None:
    # Dropping src/b.py takes the order's only check with it (the check
    # verifies that file): the replacement would be checkless, and a
    # checkless order counts as passing elsewhere — refused.
    d = _decision()
    task = _blocked(
        d,
        work_order={
            "files": ["src/a.py", "src/b.py"],
            "symbols": [],
            "adds_symbols": [],
            "checks": [{"kind": "file_contains", "arg": "src/b.py", "text": "widget"}],
            "not_paths": [],
            "not_symbols": [],
        },
    )
    assert narrowed_item(task) is None
    # And through the full attempt: failed, nothing appended.
    w = World(tmp_path)
    original = w.tasks.save(_blocked(w.decision, work_order=task.payload["work_order"]))
    outcome = w.attempt(original)
    assert outcome.status == "failed"
    assert len(w.tasks.list_by_decision(w.decision.id)) == 1


def test_replacement_is_partial_in_title_criteria_and_payload(tmp_path: Path) -> None:
    w = World(tmp_path)
    original = w.tasks.save(
        _blocked(
            w.decision,
            work_order={
                "files": ["src/a.py"],
                "symbols": [],
                "adds_symbols": ["MakeWidget", "ExtraWidget"],
                "checks": [
                    {"kind": "exports", "arg": "MakeWidget", "text": ""},
                    {"kind": "exports", "arg": "ExtraWidget", "text": ""},
                ],
                "not_paths": [],
                "not_symbols": [],
            },
        )
    )
    outcome = w.attempt(original)
    assert outcome.status == "replanned"
    replacement = w.tasks.get(outcome.replacement_id or "")
    assert replacement is not None
    assert replacement.title.startswith("Replan (partial):")
    assert replacement.title == "Replan (partial): Add the widget"
    # Criteria describe the narrowed scope, not the original promise.
    assert replacement.acceptance_criteria != original.acceptance_criteria
    assert "MakeWidget" in replacement.acceptance_criteria
    assert "ExtraWidget" not in replacement.acceptance_criteria
    # The partial marker the sprint_review listing reads.
    assert replacement.payload["replan_partial"] is True


def test_evaluate_replans_never_raises_on_a_broken_sprint(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.tasks.save(_blocked(w.decision))

    def boom(_d: Decision) -> Any:
        raise RuntimeError("store down")

    outcomes = w.evaluate(tasks_for=boom)
    assert outcomes == []
