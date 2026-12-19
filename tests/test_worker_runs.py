"""Every job is a run (openspec run-records task 2): retries are recorded on
the same run, failures carry their kind, and LLM spend is metered to it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from minions import cost
from minions.jobs import Job, JobKind
from minions.jobs.fake import FakeJobStore
from minions.runs.store import RunStore
from minions.scheduled.worker import (
    JobBlockedError,
    JobDeferredError,
    JobFailedError,
    WorkerDeps,
    run_worker_once,
)

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
T0 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def runs(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path / "runs.json")


def _deps(store: FakeJobStore, handler: Any, runs: RunStore, clock: Clock) -> WorkerDeps:
    return WorkerDeps(
        store=store, handlers={JobKind.SCRUM: handler}, clock=clock,
        heartbeat_interval=3600, run_store=runs,
    )  # fmt: skip


def _enqueue(store: FakeJobStore, **kw: Any) -> Job:
    return store.enqueue(Job(tenant_id=A, project="p", kind=JobKind.SCRUM, run_at=T0, **kw))


def test_a_job_is_a_run_with_the_jobs_id(runs: RunStore) -> None:
    store, clock = FakeJobStore(), Clock()
    job = _enqueue(store)
    run_worker_once(_deps(store, lambda j: "recorded", runs, clock), worker_id="w")
    got = runs.get(str(A), job.id)
    assert got is not None and got.kind == "job" and got.state == "succeeded"
    assert got.title == "scrum job for p" and got.subject["job_kind"] == "scrum"
    assert any(
        e.status == "note" and e.detail["text"] == "recorded" for e in runs.events(str(A), job.id)
    )


def test_a_retry_lands_on_the_same_run_and_keeps_the_first_failure(runs: RunStore) -> None:
    store, clock = FakeJobStore(), Clock()
    job = _enqueue(store)
    calls = {"n": 0}

    def flaky(_j: Job) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("provider timed out")
        return "ok"

    deps = _deps(store, flaky, runs, clock)
    run_worker_once(deps, worker_id="w")
    clock.now += timedelta(hours=1)
    run_worker_once(deps, worker_id="w")
    got = runs.get(str(A), job.id)
    assert got is not None and got.state == "succeeded" and got.attempts == 2
    (retried,) = [e for e in runs.events(str(A), job.id) if e.status == "retried"]
    assert retried.detail["failure"]["kind"] == "machinery"
    assert "provider timed out" in retried.detail["failure"]["summary"]


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (JobBlockedError("guardrail: protected path"), "policy"),
        (RuntimeError("boom"), "machinery"),
    ],
)
def test_a_dead_job_fails_its_run_with_the_kind(
    runs: RunStore, error: Exception, kind: str
) -> None:
    store, clock = FakeJobStore(), Clock()
    job = _enqueue(store, max_attempts=1)

    def handler(_j: Job) -> str:
        raise error

    run_worker_once(_deps(store, handler, runs, clock), worker_id="w")
    got = runs.get(str(A), job.id)
    assert got is not None and got.state == "failed" and got.failure is not None
    assert (got.failure.kind, got.failure.step) == (kind, "job.scrum")


def test_a_handler_failure_is_work(runs: RunStore) -> None:
    store, clock = FakeJobStore(), Clock()
    job = _enqueue(store, max_attempts=1)

    def handler(_j: Job) -> str:
        raise JobFailedError("scrum failed: no sprint")

    run_worker_once(_deps(store, handler, runs, clock), worker_id="w")
    got = runs.get(str(A), job.id)
    assert got is not None and got.failure is not None and got.failure.kind == "work"


def test_a_deferred_job_waits_until_its_retry_time(runs: RunStore) -> None:
    store, clock = FakeJobStore(), Clock()
    job = _enqueue(store)

    def handler(_j: Job) -> str:
        raise JobDeferredError("tenant lock held", delay=timedelta(minutes=5))

    run_worker_once(_deps(store, handler, runs, clock), worker_id="w")
    got = runs.get(str(A), job.id)
    assert got is not None and got.state == "waiting" and got.waiting_on is not None
    assert got.waiting_on.kind == "retry_at"
    assert got.waiting_on.ref == (T0 + timedelta(minutes=5)).isoformat()


def test_llm_spend_inside_a_job_is_metered_to_its_run(runs: RunStore, tmp_path: Path) -> None:
    store, clock = FakeJobStore(), Clock()
    job = _enqueue(store)
    log = tmp_path / "cost.jsonl"

    def handler(_j: Job) -> str:
        cost.append_entry(
            cost.CostEntry(
                timestamp=T0, project="p", decision_id="", role="scrum_master",
                model="claude-haiku-4-5", input_tokens=10, output_tokens=5, cost_usd=0.01,
                tenant_id=str(A),
            ),
            path=log,
        )  # fmt: skip
        return "ok"

    run_worker_once(_deps(store, handler, runs, clock), worker_id="w")
    (entry,) = cost.read_log(log)
    assert entry.run_id == str(job.id)


def test_without_a_run_store_nothing_is_recorded(tmp_path: Path) -> None:
    store, clock = FakeJobStore(), Clock()
    _enqueue(store)
    deps = WorkerDeps(store=store, handlers={JobKind.SCRUM: lambda j: "ok"}, clock=clock)
    report = run_worker_once(deps, worker_id="w")
    assert report.count("succeeded") == 1
