"""Run records (openspec run-records D1, D2): explicit states, typed failures,
nested runs, and recording that never breaks the work."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from minions.runs.api import (
    PolicyRefusal,
    WorkFailure,
    current_run,
    load_run,
    run_scope,
    start_run,
)
from minions.runs.model import Failure, Run
from minions.runs.store import RunStore

T = "11111111-1111-1111-1111-111111111111"
T0 = datetime(2026, 12, 17, 9, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


@pytest.fixture
def store(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path / "runs.json")


def _steps(store: RunStore, run_id: UUID) -> list[tuple[str, str]]:
    return [(e.step, e.status) for e in store.events(T, run_id)]


# ---- the model refuses implicit states ---------------------------------------


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"state": "waiting"}, "what it waits on"),
        ({"state": "failed", "finished_at": T0}, "record its failure"),
        ({"state": "succeeded"}, "when it finished"),
    ],
)
def test_implicit_states_are_refused(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Run(tenant_id=T, kind="job", title="t", **fields)


def test_evidence_is_redacted_and_capped() -> None:
    f = Failure(step="s", kind="work", summary="x", evidence="token=ghp_" + "a" * 36 + "b" * 5000)
    assert "ghp_aaaa" not in f.evidence
    assert len(f.evidence) <= 4000


# ---- run_scope --------------------------------------------------------------


def test_a_block_that_finishes_succeeds(store: RunStore) -> None:
    with run_scope("plan", "Sprint 4 plan", tenant_id=T, project="p", store=store) as run:
        with run.step("debate"):
            pass
    got = store.get(T, run.id)
    assert got is not None and got.state == "succeeded" and got.finished_at is not None
    assert got.attempts == 1
    assert _steps(store, run.id) == [
        ("run", "started"), ("debate", "started"), ("debate", "done"), ("run", "done"),
    ]  # fmt: skip


def test_an_unexpected_exception_is_a_machinery_failure_at_the_last_step(store: RunStore) -> None:
    with (
        pytest.raises(KeyError),
        run_scope("job", "planning job", tenant_id=T, store=store) as run,
        run.step("parse"),
    ):
        raise KeyError("goal")
    got = store.get(T, run.id)
    assert got is not None and got.failure is not None
    assert (got.failure.step, got.failure.kind) == ("parse", "machinery")
    assert "KeyError" in got.failure.summary


@pytest.mark.parametrize(("exc", "kind"), [(WorkFailure, "work"), (PolicyRefusal, "policy")])
def test_typed_failures_keep_their_kind(store: RunStore, exc: type[Exception], kind: str) -> None:
    with pytest.raises(exc), run_scope("merge", "merge PR #3", tenant_id=T, store=store) as run:
        raise exc("Merges: low risk only; this PR is medium", step="merge.permit")  # type: ignore[call-arg]
    got = store.get(T, run.id)
    assert got is not None and got.failure is not None
    assert (got.failure.kind, got.failure.step) == (kind, "merge.permit")


def test_runs_nest_under_the_current_run(store: RunStore) -> None:
    with run_scope("sprint_task", "task", tenant_id=T, store=store) as task:
        assert current_run() is task
        with run_scope("pr", "PR #12", tenant_id=T, store=store) as pr:
            assert current_run() is pr
        assert current_run() is task
    assert current_run() is None
    assert [r.id for r in store.children(T, task.id)] == [pr.id]


def test_a_waiting_run_stays_waiting_and_is_live(store: RunStore) -> None:
    with run_scope("pr", "PR #12", tenant_id=T, project="p", store=store) as pr:
        pr.wait("review", "QA review on PR #12", ref="12")
    got = store.get(T, pr.id)
    assert got is not None and got.state == "waiting"
    assert got.waiting_on is not None and got.waiting_on.kind == "review"
    assert [r.id for r in store.live(T, "p")] == [pr.id]
    again = load_run(T, pr.id, store=store)
    assert again is not None
    again.resume("review.done")
    again.succeed()
    assert store.live(T, "p") == []


def test_a_retry_is_recorded_not_overwritten(store: RunStore) -> None:
    clock = Clock()
    run = start_run("job", "scrum", tenant_id=T, store=store, clock=clock)
    run.retried(Failure(step="llm", kind="machinery", summary="503 from provider"))
    run.start()
    run.succeed()
    got = store.get(T, run.id)
    assert got is not None and got.state == "succeeded" and got.attempts == 2
    retried = [e for e in store.events(T, run.id) if e.status == "retried"]
    assert retried[0].detail["failure"]["summary"] == "503 from provider"


def test_a_broken_store_never_breaks_the_work() -> None:
    class Broken:
        def __getattr__(self, _name: str) -> Any:
            def boom(*_a: object, **_k: object) -> None:
                raise RuntimeError("database down")

            return boom

    with run_scope("job", "j", tenant_id=T, store=Broken()) as run:  # type: ignore[arg-type]
        run.wait("ci", "CI on PR #1")
        run.resume()
    assert run.run.state == "succeeded"


def test_no_tenant_keeps_the_run_in_memory(
    store: RunStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    with run_scope("job", "j", store=store) as run:
        pass
    assert run.run.state == "succeeded"
    assert not store.path.exists()


def test_the_founder_tenant_is_used_when_none_is_given(
    store: RunStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", T)
    with run_scope("job", "j", store=store) as run:
        pass
    assert store.get(T, run.id) is not None


def test_a_run_picked_up_by_id_is_never_founder_legacy(
    store: RunStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#166 (Dot #795 follow-up): the legacy mark belongs only to a run this
    process opened with no tenant. A run loaded by id, with or without a
    tenant, takes the tenant budget path."""
    from minions.runs.api import load_run, start_run

    founder = "00000000-0000-4000-8000-00000000f0f0"
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", founder)
    opened = start_run("plan", "Plan for twin", tenant_id=None, project="twin", store=store)
    assert opened.run.tenant_id == founder and opened.founder_legacy
    for tenant in (None, founder):
        again = load_run(tenant, opened.id, store=store)
        assert again is not None and again.run.id == opened.id
        assert not again.founder_legacy
