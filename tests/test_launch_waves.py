"""Waves, file-overlap serialization and the sprint-close summary (launch mode, task 6b)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.activity import ActivityEntry
from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.launch import close as close_mod
from minions.launch.waves import gate
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.models.task import Task
from minions.scheduled.execute_approved import run_execute_approved
from minions.tasks.store import TaskStore

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = REPO_ROOT / "projects"
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _decision(project: str = "Demo", sprint: int | None = 1) -> Decision:
    return Decision(
        project=project,
        type=DecisionType.FEATURE,
        summary="Sprint proposal",
        rationale="r",
        diff_or_plan="plan",
        proposer_role="manager",
        proposer_agent_id="manager@x",
        proposer_display_name="m",
        status=DecisionStatus.APPROVED,
        sprint_number=sprint,
    )


def _task(
    d: Decision,
    title: str,
    *,
    wave: int | None = None,
    files: list[str] | None = None,
    status: str = "queued",
    pr: int | None = None,
    age: int = 0,
) -> Task:
    payload: dict[str, Any] = {}
    if wave is not None:
        payload["wave"] = wave
    if files is not None:
        payload["files"] = files
    return Task(
        decision_id=d.id,
        project=d.project,
        sprint_number=d.sprint_number,
        category="feature",
        title=title,
        description=title,
        owner_role="engineer",
        owner_agent_id="engineer@x",
        status=status,  # type: ignore[arg-type]
        pr_number=pr,
        pr_url=f"https://example/pr/{pr}" if pr else None,
        created_at=T0 + timedelta(minutes=age),
        payload=payload,
    )


def _never(_t: Task) -> bool | None:
    return None


def test_wave_is_parsed_and_bad_values_are_dropped() -> None:
    assert PlanItem(title="a", wave=2).wave == 2
    assert PlanItem(title="a", wave="3").wave == 3  # type: ignore[arg-type]
    for bad in (0, -1, "soon", True, None):
        assert PlanItem(title="a", wave=bad).wave is None  # type: ignore[arg-type]
    assert PlanItem(title="a").wave is None


def test_refinement_copies_the_wave_onto_tasks_and_subtasks(tmp_path: Path) -> None:
    from minions.crews.refinement import _create_task_for_item

    d = _decision()
    store = TaskStore(tmp_path / "t.json")
    t = _create_task_for_item(
        parent_title=None,
        item=PlanItem(title="scaffold", wave=1, files=["a.py"]),
        category="feature",
        decision=d,
        open_load={},
        task_store=store,
    )
    assert t.payload["wave"] == 1
    sub = _create_task_for_item(
        parent_title="big",
        item=PlanItem(title="part"),
        category="feature",
        parent_wave=2,
        decision=d,
        open_load={},
        task_store=store,
    )
    assert sub.payload["wave"] == 2


def test_sprint_without_waves_is_not_gated() -> None:
    d = _decision()
    assert gate([_task(d, "a"), _task(d, "b")], merged=_never) is None


def test_only_the_current_wave_runs_and_disjoint_files_run_together() -> None:
    d = _decision()
    tasks = [
        _task(d, "scaffold", wave=1, files=["app/"], age=0),
        _task(d, "ci", wave=1, files=[".github/"], age=1),
        _task(d, "docs-in-app", wave=1, files=["app/readme.md"], age=2),  # overlaps scaffold
        _task(d, "core flow", wave=2, files=["core/"], age=3),
    ]
    g = gate(tasks, merged=_never)
    assert g is not None
    assert [t.title for t in g.claims] == ["scaffold", "ci"]
    assert g.current_wave == 1


def test_undeclared_files_run_alone_and_the_cap_holds() -> None:
    d = _decision()
    solo = gate(
        [_task(d, "a", wave=1, age=0), _task(d, "b", wave=1, files=["x"], age=1)], merged=_never
    )
    assert solo is not None and [t.title for t in solo.claims] == ["a"]
    many = [_task(d, f"t{i}", wave=1, files=[f"d{i}/"], age=i) for i in range(6)]
    g = gate(many, merged=_never, cap=2)
    assert g is not None and len(g.claims) == 2


def test_in_flight_files_block_overlap_and_the_next_wave_waits_for_merge() -> None:
    d = _decision()
    tasks = [
        _task(d, "scaffold", wave=1, files=["app/"], status="review", pr=11),
        _task(d, "overlap", wave=1, files=["app/x.py"], age=1),
        _task(d, "core", wave=2, files=["core/"], age=2),
    ]
    g = gate(tasks, merged=_never)
    assert g is not None and g.claims == []
    assert g.waiting_on_owner is True
    assert "wave 1" in (g.reason or "") and "merge" in (g.reason or "")
    # Disjoint work in the same wave still joins the open PR.
    tasks.append(_task(d, "ci", wave=1, files=[".github/"], age=3))
    g2 = gate(tasks, merged=_never)
    assert g2 is not None and [t.title for t in g2.claims] == ["ci"]


def test_merged_pr_releases_the_next_wave() -> None:
    d = _decision()
    scaffold = _task(d, "scaffold", wave=1, files=["app/"], status="review", pr=11)
    core = _task(d, "core", wave=2, files=["core/"], age=2)
    g = gate([scaffold, core], merged=lambda t: t.pr_number == 11)
    assert g is not None
    assert [t.title for t in g.claims] == ["core"]
    assert [t.title for t in g.merged_now] == ["scaffold"]
    assert g.current_wave == 2


def test_a_blocked_task_stalls_the_wave_and_says_so() -> None:
    d = _decision()
    g = gate(
        [_task(d, "scaffold", wave=1, status="blocked"), _task(d, "core", wave=2, age=1)],
        merged=_never,
    )
    assert g is not None and g.claims == []
    assert "stuck" in (g.reason or "")


def test_unwaved_tasks_run_after_waved_ones() -> None:
    d = _decision()
    g = gate([_task(d, "loose", age=0), _task(d, "w1", wave=1, age=1)], merged=_never)
    assert g is not None and [t.title for t in g.claims] == ["w1"]


def _client_factory(merged_prs: set[int]) -> Any:
    class _Client:
        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def close(self) -> None:
            return None

        def get_pull_request(self, n: int) -> Any:
            return SimpleNamespace(merged=n in merged_prs)

    return lambda _m: _Client()


def _runner(counter: list[str]) -> Any:
    def runner(
        decision: Decision, manifest: Any, *, task: Task | None = None, **_k: Any
    ) -> EngineerResult:
        assert task is not None
        counter.append(task.title)
        n = 100 + len(counter)
        return EngineerResult(
            decision_id=str(decision.id),
            task_id=str(task.id),
            pr_url=f"https://example/pr/{n}",
            pr_number=n,
            branch_name=f"minions/eng/{n}",
            files_changed=["README.md"],
            dry_run=False,
        )

    return runner


def test_sweep_runs_wave_one_then_holds_wave_two_until_merge(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    d = _decision()
    store.save(d)
    tasks.save(_task(d, "scaffold", wave=1, files=["app/"], age=0))
    tasks.save(_task(d, "ci", wave=1, files=[".github/"], age=1))
    tasks.save(_task(d, "core", wave=2, files=["core/"], age=2))
    ran: list[str] = []

    def sweep(merged: set[int]) -> Any:
        return run_execute_approved(
            projects_dir=PROJECTS_DIR,
            store=store,
            engineer_runs_store=runs,
            open_github_client=_client_factory(merged),
            dry_run=False,
            runner=_runner(ran),
            task_store=tasks,
            max_runs=10,
        )

    first = sweep(set())
    assert sorted(ran) == ["ci", "scaffold"]  # wave 1, in parallel
    assert first.executed == 2

    held = sweep(set())  # both PRs still open: wave 2 waits
    assert sorted(ran) == ["ci", "scaffold"]
    assert held.executed == 0
    assert "wave 1" in (held.outcomes[0].reason or "")

    released = sweep({101, 102})  # both merged: wave 2 starts
    assert ran[-1] == "core"
    assert released.executed == 1
    done = {t.title: t.status for t in tasks.list_by_decision(d.id)}
    assert done["scaffold"] == "done" and done["ci"] == "done"
    assert done["core"] == "review"


def test_a_skipped_run_records_why_for_the_summary(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    d = _decision()
    store.save(d)
    t = tasks.save(_task(d, "scaffold", wave=1))

    def runner(decision: Decision, manifest: Any, **_k: Any) -> EngineerResult:
        return EngineerResult(
            decision_id=str(decision.id),
            skipped=True,
            skip_reason="preflight failed twice",
            dry_run=False,
        )

    run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_client_factory(set()),
        dry_run=False,
        runner=runner,
        task_store=tasks,
    )
    after = tasks.get(t.id)
    assert after is not None and after.status == "blocked"
    assert after.payload["blocked_reason"] == "preflight failed twice"


def _ledger(d: Decision, outcome: str, shadow: bool) -> ActivityEntry:
    return ActivityEntry(
        timestamp=T0,
        event="autonomous_action",
        run_id=f"a-{outcome}-{shadow}",
        crew="autonomy",
        project=d.project,
        decision_id=str(d.id),
        agents=(),
        extra={"outcome": outcome, "shadow": shadow},
    )


def test_summary_waits_until_every_task_ended() -> None:
    d = _decision()
    open_pr = _task(d, "a", status="review", pr=1)
    assert close_mod.is_closable([open_pr], _never) is False
    assert close_mod.is_closable([open_pr], lambda t: True) is True
    assert close_mod.is_closable([_task(d, "q")], _never) is False
    assert close_mod.is_closable([], _never) is False


def test_summary_lists_shipped_slipped_next_and_what_the_crew_did_alone() -> None:
    d = _decision(sprint=1)
    d.structured_plan = StructuredSprintPlan(goal="Ship the core flow")
    tasks = [
        _task(d, "scaffold", status="done", pr=1),
        _task(d, "core", status="review", pr=2),
        _task(d, "deploy", status="blocked"),
    ]
    tasks[2].payload["blocked_reason"] = "preflight failed twice"
    tasks.append(_task(d, "old", status="cancelled"))
    log = [_ledger(d, "merge", False), _ledger(d, "would_merge", True)]
    s = close_mod.build_summary(d, tasks, lambda t: t.pr_number == 2, log)
    assert [x["title"] for x in s["shipped"]] == ["scaffold", "core"]
    assert {x["title"]: x["reason"] for x in s["slipped"]} == {
        "deploy": "preflight failed twice",
        "old": "cancelled",
    }
    assert s["goal"] == "Ship the core flow"
    assert "within 24h" in s["next"]
    assert s["without_owner"] == {"merged": 1, "would_merge": 1}
    assert s["summary"].startswith("Sprint 1 closed: 2 merged, 2 slipped")
    # A blocked task with no recorded reason says so rather than inventing one.
    bare = close_mod.build_summary(d, [_task(d, "x", status="blocked")], _never, [])
    assert "no reason was recorded" in bare["slipped"][0]["reason"]


def test_summary_is_written_once() -> None:
    d = _decision(sprint=3)
    tasks = [_task(d, "scaffold", status="done", pr=1)]
    written: list[ActivityEntry] = []
    log: list[ActivityEntry] = []

    def write(e: ActivityEntry) -> None:
        written.append(e)
        log.append(e)

    first = close_mod.close_if_done(d, tasks, _never, write=write, read=lambda: log)
    second = close_mod.close_if_done(d, tasks, _never, write=write, read=lambda: log)
    assert first is not None and second is None
    assert len(written) == 1
    assert written[0].event == "launch_sprint_closed"
    assert "Launch is over" in first["next"]


def test_sweep_helper_closes_only_launch_projects_with_the_flag_on(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from minions import activity
    from minions.models.manifest import load_active_manifests
    from minions.scheduled.execute_approved import _close_launch_sprints

    original = activity.get_log_path()
    activity.set_log_path(tmp_path / "activity.jsonl")
    base = next(iter(load_active_manifests(PROJECTS_DIR).values()))
    d = _decision(project=base.name, sprint=1)
    d.tenant_id = base.tenant_id
    d.status = DecisionStatus.EXECUTED
    store = DecisionStore(tmp_path / "decisions.json")
    store.save(d)
    tasks = TaskStore(tmp_path / "tasks.json")
    tasks.save(_task(d, "scaffold", status="done", pr=1))
    key = (base.tenant_id, base.name)
    eligible = base.model_copy(update={"launch_eligible": True})
    plain = base.model_copy(update={"launch_eligible": False})
    args = {"store": store, "task_store": tasks, "open_github_client": _client_factory(set())}

    monkeypatch.delenv("MINIONS_LAUNCH", raising=False)
    assert _close_launch_sprints(manifests_by_key={key: eligible}, **args) == 0  # flag off
    monkeypatch.setenv("MINIONS_LAUNCH", "on")
    assert _close_launch_sprints(manifests_by_key={key: plain}, **args) == 0  # not launch
    assert _close_launch_sprints(manifests_by_key={key: eligible}, **args) == 1
    assert _close_launch_sprints(manifests_by_key={key: eligible}, **args) == 0  # once
    events = [e for e in activity.read_log() if e.event == "launch_sprint_closed"]
    activity.set_log_path(original)
    assert len(events) == 1
