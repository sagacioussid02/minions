"""A run record keeps the claim gate's PR-time work-order results.

Both run stores built the record from the engineer result without the
``work_order_checks`` lines, so every merged PR with a work order read as
unchecked and the floor counted it as not merged (go-tally Sprint 4 and
ts-tally Sprint 1 closed "0 merged" with five PRs merged in the window).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.crews.engineer_runs_store_postgres import PostgresEngineerRunStore
from minions.models.task import Task
from minions.sprint_audit.floor import work_order_checks_pass

DEC = "11111111-1111-4111-8111-111111111111"
LINES = ["exports X0: pass — ok", "exports X1: pass — ok"]


def _result(**kwargs: Any) -> EngineerResult:
    base: dict[str, Any] = {
        "decision_id": DEC,
        "task_id": "task-1",
        "pr_url": "https://github.com/o/r/pull/1",
        "pr_number": 1,
        "branch_name": "minions/eng/x",
        "files_changed": ["a.py"],
        "dry_run": False,
        "work_order_checks": list(LINES),
    }
    base.update(kwargs)
    return EngineerResult(**base)


def _task() -> Task:
    return Task(
        decision_id=DEC, project="demo", category="feature", title="t", description="d",
        owner_role="engineer", status="review", pr_number=1,
        pr_url="https://github.com/o/r/pull/1",
        payload={"work_order": {"checks": [{"kind": "exports", "arg": "X0"},
                                           {"kind": "exports", "arg": "X1"}]}},
    )  # fmt: skip


def test_json_store_keeps_the_pr_time_check_lines(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "engineer_runs.json")
    record = store.save(_result(), project="demo")
    assert record.work_order_check_results == LINES
    fetched = store.get(DEC)
    assert fetched is not None
    assert fetched.work_order_check_results == LINES
    assert work_order_checks_pass(_task(), fetched) is True


def test_postgres_store_keeps_the_pr_time_check_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: list[EngineerRunRecord] = []

    def fake_upsert(self: PostgresEngineerRunStore, record: EngineerRunRecord) -> EngineerRunRecord:
        saved.append(record)
        return record

    monkeypatch.setattr(PostgresEngineerRunStore, "_upsert", fake_upsert)
    record = PostgresEngineerRunStore().save(_result(), project="demo")
    assert record.work_order_check_results == LINES
    assert saved[0].work_order_check_results == LINES
    assert work_order_checks_pass(_task(), record) is True


def test_an_unknown_line_still_does_not_count(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "engineer_runs.json")
    lines = ["exports X0: pass — ok", "exports X1: unknown — no record"]
    record = store.save(_result(work_order_checks=lines), project="demo")
    assert work_order_checks_pass(_task(), record) is False


def test_a_run_with_no_work_order_records_no_lines(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "engineer_runs.json")
    record = store.save(_result(work_order_checks=[]), project="demo")
    assert record.work_order_check_results == []
