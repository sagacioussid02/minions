"""War Room mode acceptance (openspec war-room-mode, chunk 5).

One war room, end to end, through the real code paths with the LLM and
GitHub faked at their edges:

1. Declare a war room on a project.
2. Within one planning cycle every new artifact carries the right label: the
   sprint proposal, its plan items, the refined tasks, and the GitHub labels
   on the PRs the engineer opens.
3. A planted blocker question reaches the owner in the same cycle: escalated
   at once, listed in the digest under "Blocked" and "Needs you", and a
   re-plan is queued.
4. Ending the war room restores the weekly cadence: planning is unlabelled
   again and the parked P2 work runs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews import engineer, planning
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.crews.refinement import refine_decision
from minions.models.decision import Decision, DecisionStatus
from minions.models.manifest import load_manifest
from minions.models.question import QuestionRecord, QuestionStatus
from minions.models.task import Task
from minions.scheduled.execute_approved import run_execute_approved
from minions.tasks.store import TaskStore
from minions.war_room.models import WarRoom
from minions.war_room.priority import live_room_for
from minions.war_room.store import WarRoomStore
from minions.war_room.sweep import (
    DIGEST_TIMES,
    RoomInput,
    TaskView,
    run_war_room_sweep,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = REPO_ROOT / "projects"
TENANT = "00000000-0000-0000-0000-0000000000ac"
OUTCOME = "Checkout works on mobile Safari"

PLAN = (
    '{"goal":"Unblock mobile checkout","features":['
    '{"title":"Fix the checkout button on mobile Safari","war_room_priority":"p0",'
    '"files":["src/checkout/button.ts"]},'
    '{"title":"Fix the Safari payment sheet for checkout","war_room_priority":"p0",'
    '"files":["src/checkout/payment.ts"]},'
    '{"title":"Pin the flaky browser test runner","war_room_priority":"p1",'
    '"files":["ci/browsers.yml"]}],'
    '"tech_debt":[{"title":"Rename the old date helpers","war_room_priority":"p2",'
    '"files":["src/util/dates.ts"]}]}'
)
PLAN_AFTER = '{"goal":"Back to normal","features":[{"title":"Add dark mode"}]}'


class FakeGitHub:
    """Records the labels the engineer puts on the PRs it opens."""

    def __init__(self) -> None:
        self.labels: dict[int, list[str]] = {}
        self.ensured: set[str] = set()

    def __enter__(self) -> FakeGitHub:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def ensure_label(self, *, name: str, color: str, description: str) -> None:
        self.ensured.add(name)

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels.setdefault(number, []).extend(labels)


def _first_slot_after(t: datetime) -> datetime:
    day = t.date()
    while True:
        for slot_time in DIGEST_TIMES:
            slot = datetime.combine(day, slot_time, tzinfo=UTC)
            if slot > t:
                return slot
        day += timedelta(days=1)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", TENANT)
    monkeypatch.delenv("MINIONS_WAR_ROOM_FANOUT", raising=False)
    plans = [PLAN]

    def debate(**_kwargs: Any) -> str:
        return plans.pop(0)

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", debate)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **_k: None)
    return {
        "rooms": WarRoomStore(tmp_path / "war_rooms.json"),
        "decisions": DecisionStore(tmp_path / "decisions.json"),
        "tasks": TaskStore(tmp_path / "tasks.json"),
        "runs": EngineerRunStore(tmp_path / "runs.json"),
        "manifest": load_manifest(PROJECTS_DIR / "demo.yaml"),
        "plans": plans,
        "github": FakeGitHub(),
    }


def _engineer(github: FakeGitHub, opened: list[str]):
    """The engineer at its edge: opens a PR and labels it the real way."""

    def runner(decision: Decision, *_a: Any, task: Task | None = None, **_k: Any) -> EngineerResult:
        number = len(opened) + 1
        opened.append(task.title if task else decision.summary)
        engineer._label_war_room_pr(github, number, decision=decision, task=task)  # type: ignore[arg-type]
        return EngineerResult(
            decision_id=str(decision.id),
            task_id=str(task.id) if task else None,
            pr_url=f"https://github.example/sandbox/pull/{number}",
            pr_number=number,
            branch_name=f"minions/eng/{number}",
            files_changed=["x"],
            dry_run=False,
        )

    return runner


def _execute(env: dict[str, Any], opened: list[str]) -> Any:
    return run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=env["decisions"],
        engineer_runs_store=env["runs"],
        open_github_client=lambda _m: env["github"],
        dry_run=False,
        runner=_engineer(env["github"], opened),
        task_store=env["tasks"],
        war_room_store=env["rooms"],
    )


def _plan_and_approve(env: dict[str, Any]) -> Decision:
    manifest = env["manifest"]
    room = live_room_for(manifest.name, manifest.tenant_id, store=env["rooms"])
    decision = planning.run_planning_crew(manifest, dry_run=False, api_key="test", war_room=room)
    decision.status = DecisionStatus.APPROVED
    env["decisions"].save(decision)
    return decision


def test_a_war_room_end_to_end(env: dict[str, Any]) -> None:
    rooms: WarRoomStore = env["rooms"]
    tasks: TaskStore = env["tasks"]
    github: FakeGitHub = env["github"]
    declared = datetime.now(UTC)

    # 1. Declare.
    room = rooms.declare(
        WarRoom(
            tenant_id=TENANT,
            project=env["manifest"].name,
            outcome=OUTCOME,
            ends_at=declared + timedelta(hours=48),
            declared_by="owner",
            created_at=declared,
        )
    )

    # 2. One planning cycle: every artifact carries the right label.
    decision = _plan_and_approve(env)
    assert decision.war_room_id == str(room.id)
    assert decision.war_room_priority == "p0"
    plan = decision.structured_plan
    assert plan is not None
    assert [i.war_room_priority for i in plan.features] == ["p0", "p0", "p1"]
    assert [i.war_room_priority for i in plan.tech_debt] == ["p2"]

    refined = refine_decision(decision, task_store=tasks)
    by_title = {t.title: t for t in refined}
    assert {t.payload["war_room_priority"] for t in refined} == {"p0", "p1", "p2"}
    assert all(t.payload["war_room_id"] == str(room.id) for t in refined)
    assert all(t.payload["files"] for t in refined)

    opened: list[str] = []
    report = _execute(env, opened)
    # Fan-out: the three independent P0/P1 tasks in one pass; P2 parked.
    assert report.executed == 3
    assert sorted(opened) == sorted(
        [
            "Fix the checkout button on mobile Safari",
            "Fix the Safari payment sheet for checkout",
            "Pin the flaky browser test runner",
        ]
    )
    pr_labels = {opened[n - 1]: labels for n, labels in github.labels.items()}
    assert pr_labels["Fix the checkout button on mobile Safari"] == ["minions:war-room-p0"]
    assert pr_labels["Fix the Safari payment sheet for checkout"] == ["minions:war-room-p0"]
    assert pr_labels["Pin the flaky browser test runner"] == ["minions:war-room-p1"]
    parked = tasks.get(by_title["Rename the old date helpers"].id)
    assert parked is not None and parked.status == "queued"

    # 3. A planted blocker reaches the owner in the same cycle.
    blocker = QuestionRecord(
        project=env["manifest"].name,
        asker_role="engineer",
        asker_agent_id="engineer@Demo",
        target_role="operator",
        question="Which payment provider sandbox should checkout use on Safari?",
        related_decision_id=decision.id,
        created_at=declared + timedelta(minutes=1),
    )
    now = _first_slot_after(declared) + timedelta(minutes=5)
    sent: list[tuple[str, str]] = []
    saved: list[QuestionRecord] = []
    replans: list[str] = []
    views = [
        TaskView(
            title=t.title,
            priority=t.payload.get("war_room_priority"),
            status=t.status,
            pr_url=t.pr_url,
        )
        for t in tasks.list_by_decision(decision.id)
    ]
    sweep = run_war_room_sweep(
        [
            RoomInput(
                room=rooms.active_all()[0],
                tasks=views,
                questions=[blocker],
                urgent_decision_ids={str(decision.id)},
                job_project="demo",
            )
        ],
        now=now,
        store=rooms,
        save_question=saved.append,
        send=lambda _tenant, subject, body: sent.append((subject, body)),
        enqueue_replan=lambda _room, _project, reason: replans.append(reason),
    )
    assert sweep.errors == []
    assert saved[0].war_room_priority == "p1"
    assert saved[0].status is QuestionStatus.ESCALATED
    subjects = [s for s, _ in sent]
    assert any("blocker" in s for s in subjects)
    digest = next(body for s, body in sent if "digest" in s)
    blocked_part = digest.split("Blocked")[1].split("Needs you")[0]
    assert "Which payment provider sandbox" in blocked_part
    assert "answer: Which payment provider sandbox" in digest.split("Needs you")[1]
    assert replans == ["a blocker question was raised"]

    # 4. End it: the weekly cadence is back, unlabelled, and P2 runs.
    rooms.end(TENANT, "outcome shipped")
    assert live_room_for(env["manifest"].name, env["manifest"].tenant_id, store=rooms) is None
    assert rooms.active_all() == []

    opened.clear()
    _execute(env, opened)
    assert opened == ["Rename the old date helpers"]
    finished = env["decisions"].get(decision.id)
    assert finished is not None and finished.status is DecisionStatus.EXECUTED

    env["plans"].append(PLAN_AFTER)
    after = _plan_and_approve(env)
    assert after.war_room_id is None
    assert after.war_room_priority is None
    assert after.structured_plan is not None
    assert all(i.war_room_priority is None for i in after.structured_plan.features)
