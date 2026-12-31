"""War room fan-out and the parking lot (openspec war-room-mode D5, chunk 4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.crews.refinement import _create_task_for_item
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem
from minions.models.task import Task
from minions.scheduled.execute_approved import run_execute_approved
from minions.tasks.store import TaskStore
from minions.war_room.fanout import fanout_cap, independent, pick_tasks, task_files
from minions.war_room.models import WarRoom
from minions.war_room.priority import brief_block
from minions.war_room.store import WarRoomStore

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = REPO_ROOT / "projects"
FOUNDER = "00000000-0000-0000-0000-00000000f00d"
T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


def _room(project: str = "Demo") -> WarRoom:
    return WarRoom(
        tenant_id=FOUNDER,
        project=project,
        outcome="Checkout works on mobile Safari",
        ends_at=datetime.now(UTC) + timedelta(hours=24),
        declared_by="owner",
    )


def _decision() -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="Sprint proposal for Demo",
        rationale="r",
        diff_or_plan="plan body",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        proposer_display_name="m",
        status=DecisionStatus.APPROVED,
    )


def _task(
    decision: Decision,
    title: str,
    *,
    priority: str | None = None,
    files: list[str] | None = None,
    room: WarRoom | None = None,
    minutes: int = 0,
) -> Task:
    payload: dict[str, Any] = {}
    if priority:
        payload["war_room_priority"] = priority
        if room is not None:
            payload["war_room_id"] = str(room.id)
    if files is not None:
        payload["files"] = files
    return Task(
        decision_id=decision.id,
        project=decision.project,
        category="feature",
        title=title,
        description=title,
        owner_role="engineer",
        owner_agent_id="engineer@Demo",
        owner_display_name="Eli",
        created_at=T0 + timedelta(minutes=minutes),
        payload=payload,
    )


# ---- pick_tasks ---------------------------------------------------------------


def test_no_war_room_claims_the_oldest_task_only() -> None:
    d = _decision()
    a = _task(d, "a", minutes=2)
    b = _task(d, "b", minutes=1)
    assert pick_tasks([a, b], None) == ([b], [])


def test_independent_p0_p1_tasks_fan_out_up_to_the_cap() -> None:
    d, room = _decision(), _room()
    tasks = [
        _task(d, "cart", priority="p0", files=["src/cart.ts"], room=room, minutes=0),
        _task(d, "pay", priority="p0", files=["src/pay.ts"], room=room, minutes=1),
        _task(d, "auth", priority="p1", files=["src/auth.ts"], room=room, minutes=2),
        _task(d, "css", priority="p1", files=["src/css.ts"], room=room, minutes=3),
    ]
    claims, parked = pick_tasks(tasks, room, cap=3)
    assert [t.title for t in claims] == ["cart", "pay", "auth"]
    assert parked == []


def test_overlapping_or_undeclared_files_run_alone() -> None:
    d, room = _decision(), _room()
    cart = _task(d, "cart", priority="p0", files=["src/checkout/"], room=room, minutes=0)
    inside = _task(d, "inside", priority="p0", files=["src/checkout/cart.ts"], room=room, minutes=1)
    unknown = _task(d, "unknown", priority="p1", room=room, minutes=2)
    claims, _ = pick_tasks([cart, inside, unknown], room, cap=3)
    assert [t.title for t in claims] == ["cart"]

    # The first claim declared no files: nothing can be shown independent of it.
    claims, _ = pick_tasks(
        [unknown, _task(d, "x", priority="p1", files=["a.py"], room=room, minutes=3)], room
    )
    assert [t.title for t in claims] == ["unknown"]


def test_p0_goes_before_p1_and_unlabelled_work() -> None:
    d, room = _decision(), _room()
    old = _task(d, "old work", minutes=0)
    p1 = _task(d, "unblock", priority="p1", files=["b.py"], room=room, minutes=1)
    p0 = _task(d, "deliver", priority="p0", files=["a.py"], room=room, minutes=2)
    claims, _ = pick_tasks([old, p1, p0], room, cap=3)
    assert [t.title for t in claims] == ["deliver", "unblock"]


def test_p2_of_the_live_room_is_parked_but_older_p2_is_not() -> None:
    d, room = _decision(), _room()
    parked = _task(d, "drive-by", priority="p2", files=["c.py"], room=room)
    earlier = _room()
    old_p2 = _task(d, "earlier room", priority="p2", room=earlier, minutes=1)
    claims, held = pick_tasks([parked, old_p2], room)
    assert [t.title for t in claims] == ["earlier room"]
    assert [t.title for t in held] == ["drive-by"]
    assert pick_tasks([parked], room) == ([], [parked])


def test_paths_are_normalised_before_comparing() -> None:
    d = _decision()
    t = _task(d, "x", files=["./src/a.py", " ", "src\\b.py", "dir/"])
    assert task_files(t) == frozenset({"src/a.py", "src/b.py", "dir"})
    assert task_files(_task(d, "y", files=[])) is None
    assert not independent(["dir/x.py"], ["dir"])
    assert independent(["dir2/x.py"], ["dir"])


def test_fanout_cap_reads_the_env_within_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_WAR_ROOM_FANOUT", raising=False)
    assert fanout_cap() == 3
    monkeypatch.setenv("MINIONS_WAR_ROOM_FANOUT", "99")
    assert fanout_cap() == 5
    monkeypatch.setenv("MINIONS_WAR_ROOM_FANOUT", "0")
    assert fanout_cap() == 1
    monkeypatch.setenv("MINIONS_WAR_ROOM_FANOUT", "lots")
    assert fanout_cap() == 3


# ---- the plan carries files to the task ------------------------------------------


def test_plan_item_files_are_tolerant_and_reach_the_task(tmp_path: Path) -> None:
    assert PlanItem(title="t", files="src/a.py").files == ["src/a.py"]
    assert PlanItem(title="t", files={"bad": 1}).files == []
    assert PlanItem(title="t", files=None).files == []

    d = _decision()
    d.war_room_id = "room-1"
    task = _create_task_for_item(
        parent_title=None,
        item=PlanItem(title="cart", war_room_priority="p0", files=["src/cart.ts"]),
        category="feature",
        decision=d,
        open_load={},
        task_store=TaskStore(tmp_path / "tasks.json"),
    )
    assert task.payload["files"] == ["src/cart.ts"]
    assert task.payload["war_room_priority"] == "p0"


def test_the_brief_asks_for_files_and_explains_the_parking_lot() -> None:
    text = brief_block(_room())
    assert "`files`" in text
    assert "parking lot" in text


# ---- execute_approved -----------------------------------------------------------


def _runner(calls: list[str]):
    def runner(decision: Decision, *_a: Any, task: Task | None = None, **_k: Any) -> EngineerResult:
        calls.append(task.title if task else "-")
        n = len(calls)
        return EngineerResult(
            decision_id=str(decision.id),
            task_id=str(task.id) if task else None,
            pr_url=f"https://example/pr/{n}",
            pr_number=n,
            branch_name=f"minions/eng/{n}",
            files_changed=["x"],
            dry_run=False,
        )

    return runner


def _fake_github(_m: Any) -> Any:
    class _C:
        def __enter__(self) -> _C:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

    return _C()


def _sweep(
    tmp_path: Path, tasks: TaskStore, store: DecisionStore, rooms: WarRoomStore, calls: list[str]
):
    return run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=EngineerRunStore(tmp_path / "runs.json"),
        open_github_client=_fake_github,
        dry_run=False,
        runner=_runner(calls),
        task_store=tasks,
        war_room_store=rooms,
    )


def test_a_live_war_room_fans_out_and_parks_p2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    monkeypatch.delenv("MINIONS_WAR_ROOM_FANOUT", raising=False)
    rooms = WarRoomStore(tmp_path / "war_rooms.json")
    room = rooms.declare(_room())
    store = DecisionStore(tmp_path / "decisions.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    d = _decision()
    store.save(d)
    tasks.save(_task(d, "cart", priority="p0", files=["src/cart.ts"], room=room, minutes=0))
    tasks.save(_task(d, "pay", priority="p1", files=["src/pay.ts"], room=room, minutes=1))
    p2 = tasks.save(
        _task(d, "lint cleanup", priority="p2", files=["src/x.ts"], room=room, minutes=2)
    )
    calls: list[str] = []

    report = _sweep(tmp_path, tasks, store, rooms, calls)

    assert calls == ["cart", "pay"]
    assert report.executed == 2
    assert tasks.get(p2.id).status == "queued"  # type: ignore[union-attr]
    # The parked task keeps the sprint open: it runs after the war room ends.
    assert store.get(d.id).status is DecisionStatus.APPROVED  # type: ignore[union-attr]

    calls.clear()
    again = _sweep(tmp_path, tasks, store, rooms, calls)
    assert calls == []
    assert any("parked until the war room ends" in (o.reason or "") for o in again.outcomes)

    rooms.end(FOUNDER, "done")
    _sweep(tmp_path, tasks, store, rooms, calls)
    assert calls == ["lint cleanup"]
    assert store.get(d.id).status is DecisionStatus.EXECUTED  # type: ignore[union-attr]


def test_fan_out_still_honours_max_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    rooms = WarRoomStore(tmp_path / "war_rooms.json")
    room = rooms.declare(_room())
    store = DecisionStore(tmp_path / "decisions.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    d = _decision()
    store.save(d)
    for i in range(3):
        tasks.save(_task(d, f"t{i}", priority="p0", files=[f"f{i}.py"], room=room, minutes=i))
    calls: list[str] = []
    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=EngineerRunStore(tmp_path / "runs.json"),
        open_github_client=_fake_github,
        dry_run=False,
        runner=_runner(calls),
        task_store=tasks,
        war_room_store=rooms,
        max_runs=2,
    )
    assert calls == ["t0", "t1"]
    assert report.capped is True


def test_unlabelled_work_never_reads_the_war_room(tmp_path: Path) -> None:
    class Boom(WarRoomStore):
        def live(self, tenant_id: str, now: datetime | None = None) -> WarRoom | None:
            raise AssertionError("unlabelled work must not look up the war room")

    store = DecisionStore(tmp_path / "decisions.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    d = _decision()
    store.save(d)
    tasks.save(_task(d, "plain", minutes=0))
    tasks.save(_task(d, "plain 2", minutes=1))
    calls: list[str] = []
    _sweep(tmp_path, tasks, store, Boom(tmp_path / "w.json"), calls)
    assert calls == ["plain"]
