"""A stale sprint writer cannot overwrite the approval or its transition history."""

from contextlib import nullcontext
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from minions.sprints import store_lifecycle_postgres as pg
from minions.sprints.lifecycle import (
    APPROVED,
    PENDING,
    InMemorySprintStore,
    Sprint,
    SprintLifecycle,
    SprintTransition,
    SprintTransitionError,
)


def test_approval_started_before_revision_edit_cannot_win(monkeypatch) -> None:
    store = InMemorySprintStore()
    lifecycle = SprintLifecycle(store)
    draft, _ = lifecycle.create_draft(
        tenant_id="tenant", project_key="project", idempotency_key="first", plan={}
    )
    current = store.get
    stale = current(draft.sprint_id)
    assert stale is not None and stale.current_revision_id is not None
    changed = lifecycle.revise(draft.sprint_id, plan={"goal": "changed"}, reason="new scope")
    monkeypatch.setattr(store, "get", lambda _: stale)
    with pytest.raises(SprintTransitionError, match="changed since read"):
        lifecycle.approve(draft.sprint_id, revision_id=stale.current_revision_id)
    assert current(draft.sprint_id) == changed
    assert [r.transition for r in store.list_transitions(draft.sprint_id)] == ["T1", "T2"]


def test_dispatch_started_before_boundary_close_cannot_reopen_sprint(monkeypatch) -> None:
    store = InMemorySprintStore()
    lifecycle = SprintLifecycle(store)
    draft, _ = lifecycle.create_draft(
        tenant_id="tenant", project_key="project", idempotency_key="first", plan={}
    )
    assert draft.current_revision_id is not None
    lifecycle.approve(draft.sprint_id, revision_id=draft.current_revision_id)
    current = store.get
    stale = current(draft.sprint_id)
    closed = lifecycle.close(draft.sprint_id, boundary=True, kpi_verdict="unverified")
    monkeypatch.setattr(store, "get", lambda _: stale)
    with pytest.raises(SprintTransitionError, match="changed since read"):
        lifecycle.mark_dispatched(draft.sprint_id)
    assert current(draft.sprint_id) == closed
    assert [r.transition for r in store.list_transitions(draft.sprint_id)] == ["T1", "T3", "T9"]


@pytest.mark.parametrize("cas_wins,receipt_fails", [(False, False), (True, False), (True, True)])
def test_database_skips_stale_receipt_and_never_commits_without_one(
    monkeypatch, cas_wins: bool, receipt_fails: bool
) -> None:
    version = datetime(2026, 12, 20, tzinfo=UTC)
    sprint = Sprint(uuid4(), "tenant", "project", 1, APPROVED, updated_at=version)
    receipt = SprintTransition(uuid4(), sprint.sprint_id, "T3", PENDING, APPROVED)
    writes: list[str] = []

    class Cursor:
        def execute(self, sql, params):
            if "UPDATE sprints" in sql:
                assert "updated_at IS NOT DISTINCT FROM" in sql and "RETURNING updated_at" in sql
                assert params[-4:] == (str(sprint.sprint_id), "tenant", "project", version)
                writes.append("update")
            elif "INSERT INTO sprint_transitions" in sql:
                assert writes == ["update"]
                assert params[1] == str(sprint.sprint_id)
                if receipt_fails:
                    raise RuntimeError("receipt failed")
                writes.append("receipt")
            else:
                pytest.fail(f"unexpected statement: {sql}")

        def fetchone(self):
            return (version,) if cas_wins else None

    class Connection:
        def cursor(self):
            return nullcontext(Cursor())

        def commit(self):
            writes.append("commit")

    monkeypatch.setattr(pg, "connect", lambda: nullcontext(Connection()))
    monkeypatch.setattr(
        pg,
        "writer_payload",
        lambda **_: dict.fromkeys(("writer_fleet", "writer_commit", "writer_db")),
    )
    store = pg.PostgresSprintStore()
    if not cas_wins:
        with pytest.raises(SprintTransitionError, match="changed since read"):
            store.persist_transition(sprint, receipt, expected_at=version)
        assert writes == ["update"]
    elif receipt_fails:
        with pytest.raises(RuntimeError, match="receipt failed"):
            store.persist_transition(sprint, receipt, expected_at=version)
        assert writes == ["update"]
    else:
        assert store.persist_transition(sprint, receipt, expected_at=version) == version
        assert writes == ["update", "receipt", "commit"]
