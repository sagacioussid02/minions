"""Closing and auditing sprints (openspec sprint-audit task 3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.task import Task
from minions.runs.store import RunStore
from minions.sprint_audit import close
from minions.sprint_audit.close import MAX_ATTEMPTS, audit_closed_sprints, candidates, run_id_for
from minions.sprint_audit.store import SprintAuditStore

T = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def decision(
    n: int, status: DecisionStatus = DecisionStatus.EXECUTED, project: str = "demo"
) -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project=project, title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=status, sprint_number=n, tenant_id=T,
        proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=NOW + timedelta(days=n),
    )  # fmt: skip


def task(d: Decision, pr: int | None, status: str = "done", category: str = "feature") -> Task:
    return Task(
        decision_id=d.id, project=d.project, category=category, title="t", description="d",
        owner_role="engineer", status=status, pr_number=pr,
    )  # fmt: skip


class GH:
    def __init__(self, merged: dict[int, bool], files: dict[int, list[dict[str, Any]]]) -> None:
        self.merged, self.files, self.fail = merged, files, False

    def get_pull_request(self, n: int) -> Any:
        if self.fail:
            raise RuntimeError("GitHub 502")
        return SimpleNamespace(merged=self.merged.get(n, False))

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        if self.fail:
            raise RuntimeError("GitHub 502")
        return self.files.get(n, [])


CODE = [{"filename": "src/a.py", "additions": 40, "deletions": 2, "patch": "@@\n+x"}]


class Decisions:
    def __init__(self, ds: list[Decision]) -> None:
        self.by_id = {d.id: d for d in ds}

    def get(self, i: object) -> Decision | None:
        return self.by_id.get(i)  # type: ignore[call-overload]

    def save(self, d: Decision) -> None:
        self.by_id[d.id] = d


@pytest.fixture(autouse=True)
def runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RunStore:
    store = RunStore(tmp_path / "runs.json")
    monkeypatch.setattr("minions.runs.api._default_store", lambda: store)
    return store


def sweep(
    ds: list[Decision],
    tasks: dict[Any, list[Task]],
    gh: GH,
    audits: SprintAuditStore,
    dstore: Any = None,
) -> list[Any]:
    return audit_closed_sprints(
        decisions=ds, tasks_for=lambda d: tasks.get(d.id, []), github_for=lambda _d: gh,
        audit_store=audits, decision_store=dstore,
    )  # fmt: skip


def test_candidates_are_all_live_sprints_oldest_first() -> None:
    # D-D6 (PR-D): the newest-two coverage cap is removed — every eligible
    # sprint is a candidate, oldest first.
    ds = [decision(1), decision(2), decision(3), decision(4, DecisionStatus.PENDING),
          decision(1, project="other")]  # fmt: skip
    got = [
        (c.decision.project, c.decision.sprint_number, c.later_plan_approved)
        for c in candidates(ds)
    ]
    assert got == [
        ("demo", 1, True),
        ("other", 1, False),
        ("demo", 2, True),
        ("demo", 3, False),
    ]


def test_all_tasks_ended_closes_and_audits(tmp_path: Path, runs: RunStore) -> None:
    d = decision(3)
    gh = GH({7: True}, {7: CODE})
    audits = SprintAuditStore(tmp_path / "a.json")
    out = sweep([d], {d.id: [task(d, 7, status="review")]}, gh, audits)
    assert [a.verdict for a in out] == ["valid"]
    assert out[0].closed_by == "all_tasks_ended"
    run = runs.get(T, run_id_for(d.id))
    assert run is not None and run.state == "succeeded" and run.kind == "analysis"
    # A second sweep writes nothing.
    assert sweep([d], {d.id: [task(d, 7, status="review")]}, gh, audits) == []


def test_an_open_sprint_is_not_audited(tmp_path: Path) -> None:
    d = decision(3)
    out = sweep(
        [d],
        {d.id: [task(d, 7, status="in_progress")]},
        GH({}, {}),
        SprintAuditStore(tmp_path / "a.json"),
    )
    assert out == []


def test_the_next_plan_closes_an_open_sprint(tmp_path: Path) -> None:
    d2, d3 = decision(2), decision(3)
    tasks = {
        d2.id: [task(d2, None, status="in_progress")],
        d3.id: [task(d3, None, status="queued")],
    }
    out = sweep([d2, d3], tasks, GH({}, {}), SprintAuditStore(tmp_path / "a.json"))
    assert [(a.sprint_number, a.closed_by, a.verdict) for a in out] == [
        (2, "next_plan_approved", "invalid")
    ]


def test_the_decisions_own_pr_is_untraced(tmp_path: Path) -> None:
    d = decision(3)
    out = audit_closed_sprints(
        decisions=[d], tasks_for=lambda _d: [task(d, 7)], github_for=lambda _d: GH({7: True, 9: True}, {7: CODE, 9: CODE}),
        audit_store=SprintAuditStore(tmp_path / "a.json"), decision_pr=lambda _d: 9,
    )  # fmt: skip
    assert out[0].verdict == "thin" and out[0].reasons[0]["code"] == "untraced"


def test_github_failures_retry_then_give_up(tmp_path: Path, runs: RunStore) -> None:
    d = decision(3)
    dstore = Decisions([d])
    gh = GH({7: True}, {7: CODE})
    tasks = {d.id: [task(d, 7, status="done")]}
    audits = SprintAuditStore(tmp_path / "a.json")
    gh.fail = True
    for _ in range(MAX_ATTEMPTS):
        assert sweep(list(dstore.by_id.values()), tasks, gh, audits, dstore) == []
    run = runs.get(T, run_id_for(d.id))
    assert run is not None and run.state == "failed"
    assert run.failure is not None and run.failure.kind == "machinery"
    assert close.gave_up(dstore.by_id[d.id])
    gh.fail = False  # even once GitHub is back, it stays given up
    assert sweep(list(dstore.by_id.values()), tasks, gh, audits, dstore) == []


def test_a_retry_lands_on_the_same_run(tmp_path: Path, runs: RunStore) -> None:
    d = decision(3)
    dstore = Decisions([d])
    gh = GH({7: True}, {7: CODE})
    tasks = {d.id: [task(d, 7)]}
    audits = SprintAuditStore(tmp_path / "a.json")
    gh.fail = True
    sweep([d], tasks, gh, audits, dstore)
    gh.fail = False
    out = sweep([dstore.by_id[d.id]], tasks, gh, audits, dstore)
    assert [a.verdict for a in out] == ["valid"]
    run = runs.get(T, run_id_for(d.id))
    assert run is not None and run.state == "succeeded" and run.attempts == 2


def test_no_tenant_no_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    d = decision(3)
    d.tenant_id = None
    assert (
        sweep(
            [d],
            {d.id: [task(d, 7)]},
            GH({7: True}, {7: CODE}),
            SprintAuditStore(tmp_path / "a.json"),
        )
        == []
    )


def test_unused_id() -> None:
    assert run_id_for(uuid4()) != run_id_for(uuid4())
