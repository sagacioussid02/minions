"""Tests for the canonical sprint lifecycle (PR 5 task 2, gate D1–D5)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from minions.sprints.lifecycle import (
    InMemorySprintStore,
    SprintLifecycle,
    SprintTransitionError,
)
from minions.sprints.view import project_sprint_view


def _lifecycle() -> SprintLifecycle:
    return SprintLifecycle(InMemorySprintStore())


def _draft(lc: SprintLifecycle, key: str = "k1", project: str = "p"):
    sprint, created = lc.create_draft(
        tenant_id="t1", project_key=project, idempotency_key=key, plan={"goal": "g"}
    )
    assert created
    return sprint


def test_first_sprint_is_number_1_and_idempotent() -> None:
    lc = _lifecycle()
    sprint = _draft(lc)
    assert sprint.display_number == 1  # D2: new projects start at Sprint 1
    again, created = lc.create_draft(
        tenant_id="t1", project_key="p", idempotency_key="k1", plan={"goal": "other"}
    )
    assert not created
    assert again.sprint_id == sprint.sprint_id


def test_one_pending_per_project() -> None:
    lc = _lifecycle()
    _draft(lc, "k1")
    with pytest.raises(SprintTransitionError, match="already has a pending"):
        lc.create_draft(tenant_id="t1", project_key="p", idempotency_key="k2", plan={})


def test_numbers_burn_on_draft_and_are_never_reused() -> None:
    lc = _lifecycle()
    s1 = _draft(lc, "k1")
    lc.reject(s1.sprint_id, reason="no")
    s2 = _draft(lc, "k2")
    assert (s1.display_number, s2.display_number) == (1, 2)  # gap explained, not reused


def test_same_project_name_two_tenants_have_separate_numbers() -> None:
    """The tenant-less counter collision (gate doc) cannot recur: the
    sequence is keyed by (tenant, project)."""
    lc = _lifecycle()
    a, _ = lc.create_draft(tenant_id="t1", project_key="p", idempotency_key="a", plan={})
    b, _ = lc.create_draft(tenant_id="t2", project_key="p", idempotency_key="b", plan={})
    assert a.display_number == b.display_number == 1


def test_approval_binds_to_exact_revision() -> None:
    lc = _lifecycle()
    s = _draft(lc)
    with pytest.raises(SprintTransitionError, match="exact revision"):
        lc.approve(s.sprint_id, revision_id=uuid4())
    approved = lc.approve(s.sprint_id, revision_id=s.current_revision_id)
    assert approved.state == "approved_not_dispatched"
    assert approved.approved_revision_id == s.current_revision_id


def test_material_edit_after_approval_returns_same_sprint_to_pending() -> None:
    """T5/D4: re-approval on the SAME sprint and number; the old approval
    authorizes nothing new."""
    lc = _lifecycle()
    s = _draft(lc)
    lc.approve(s.sprint_id, revision_id=s.current_revision_id)
    revised = lc.revise(s.sprint_id, plan={"goal": "changed"}, reason="scope grew")
    assert revised.state == "pending"
    assert revised.display_number == s.display_number
    assert revised.approved_revision_id is None
    revisions = lc.store.list_revisions(s.sprint_id)
    assert [r.revision_no for r in revisions] == [1, 2]
    assert revisions[0].superseded_at is not None


def test_blocked_is_an_overlay_not_a_state() -> None:
    lc = _lifecycle()
    s = _draft(lc)
    lc.approve(s.sprint_id, revision_id=s.current_revision_id)
    lc.mark_dispatched(s.sprint_id)
    blocked = lc.set_blocked(s.sprint_id, actor="owner", action="merge PR #3")
    assert blocked.state == "running"
    assert blocked.blocked is not None and blocked.blocked["actor"] == "owner"
    cleared = lc.clear_blocked(s.sprint_id)
    assert cleared.state == "running" and cleared.blocked is None


def test_zero_merge_sprint_closes_as_missed_not_invalid() -> None:
    lc = _lifecycle()
    s = _draft(lc)
    lc.approve(s.sprint_id, revision_id=s.current_revision_id)
    closed = lc.close(s.sprint_id, boundary=True, kpi_verdict="missed")
    assert closed.state == "completed"
    assert closed.kpi_verdict == "missed"
    assert closed.closed_at is not None


def test_terminal_states_reject_further_transitions() -> None:
    lc = _lifecycle()
    s = _draft(lc)
    lc.reject(s.sprint_id, reason="no")
    with pytest.raises(SprintTransitionError, match="not pending"):
        lc.approve(s.sprint_id, revision_id=s.current_revision_id)
    with pytest.raises(SprintTransitionError, match="terminal"):
        lc.revise(s.sprint_id, plan={}, reason="too late")


def test_late_result_is_an_addendum_verdict_unchanged() -> None:
    lc = _lifecycle()
    s = _draft(lc)
    lc.approve(s.sprint_id, revision_id=s.current_revision_id)
    lc.mark_dispatched(s.sprint_id)
    lc.close(s.sprint_id, boundary=True, kpi_verdict="missed", report_id="r1")
    lc.add_addendum(s.sprint_id, note="PR merged after cutoff")
    after = lc.store.get(s.sprint_id)
    assert after is not None and after.kpi_verdict == "missed"
    transitions = [t.transition for t in lc.store.list_transitions(s.sprint_id)]
    assert transitions == ["T1", "T3", "T6", "T9", "T10"]


def test_headline_tiebreak_running_over_approved_over_pending() -> None:
    """D5: headline = running > approved > pending > last closed, and the
    pending sprint is always visible alongside."""
    lc = _lifecycle()
    s1 = _draft(lc, "k1")
    lc.approve(s1.sprint_id, revision_id=s1.current_revision_id)
    lc.mark_dispatched(s1.sprint_id)
    lc.close(s1.sprint_id, boundary=True, kpi_verdict="met")
    s2 = _draft(lc, "k2")
    lc.approve(s2.sprint_id, revision_id=s2.current_revision_id)
    view = project_sprint_view(lc.store, tenant_id="t1", project_key="p")
    assert view.headline_number == 2 and view.headline_state == "approved_not_dispatched"
    lc.mark_dispatched(s2.sprint_id)
    s3 = _draft(lc, "k3")
    view = project_sprint_view(lc.store, tenant_id="t1", project_key="p")
    assert view.headline_number == 2 and view.headline_state == "running"
    assert view.pending is not None and view.pending.display_number == 3
    assert view.last_closed is not None and view.last_closed.display_number == 1
    assert view.launch_count == 2  # s1 completed + s2 running; s3 pending never counts
    _ = s3


@pytest.mark.parametrize(("tenant_id", "project"), [("t2", "p"), ("t1", "other")])
def test_t1_early_replay_rejects_another_scope(tenant_id: str, project: str) -> None:
    lifecycle = _lifecycle()
    _draft(lifecycle)
    with pytest.raises(SprintTransitionError, match="another sprint scope"):
        lifecycle.create_draft(
            tenant_id=tenant_id, project_key=project, idempotency_key="k1", plan={}
        )


@pytest.mark.parametrize(
    ("actual_tenant", "actual_project"), [("t1", "p"), ("t2", "p"), ("t1", "q")]
)
def test_postgres_t1_rechecks_replay_under_lock(
    monkeypatch: pytest.MonkeyPatch, actual_tenant: str, actual_project: str
) -> None:
    from contextlib import nullcontext

    from minions.sprints import store_lifecycle_postgres as pg

    existing = _draft(_lifecycle())
    seen: list[str] = []

    class Cursor:
        row: tuple[object, ...] | None = None

        def execute(self, statement: str, _params: tuple[object, ...]) -> None:
            if "INSERT INTO sprint_sequences" in statement:
                seen.append("seed")
            elif "FOR UPDATE" in statement:
                seen.append("lock")
                self.row = (2,)
            elif "FROM sprints WHERE idempotency_key" in statement:
                assert seen[-1] == "lock"
                seen.append("replay")
                self.row = (existing.sprint_id, actual_tenant, actual_project)
            else:
                pytest.fail(f"replay must not check pending or allocate a number: {statement!r}")

        def fetchone(self) -> tuple[object, ...] | None:
            return self.row

    class Connection:
        def cursor(self):
            return nullcontext(Cursor())

        def rollback(self) -> None:
            seen.append("rollback")

    store = pg.PostgresSprintStore()
    monkeypatch.setattr(pg, "connect", lambda: nullcontext(Connection()))
    monkeypatch.setattr(pg, "writer_payload", lambda **_kwargs: {})
    # The early lifecycle read missed the first writer before the lock.
    monkeypatch.setattr(store, "get_by_idempotency_key", lambda _key: None)

    def read_existing(sprint_id):
        assert sprint_id == existing.sprint_id
        seen.append("load")
        return existing

    monkeypatch.setattr(store, "get", read_existing)
    lifecycle = SprintLifecycle(store)
    args = dict(tenant_id="t1", project_key="p", idempotency_key="k1", plan={})
    if (actual_tenant, actual_project) == ("t1", "p"):
        assert lifecycle.create_draft(**args) == (existing, False)
        assert seen == ["seed", "lock", "replay", "rollback", "load"]
    else:
        with pytest.raises(SprintTransitionError, match="another sprint scope"):
            lifecycle.create_draft(**args)
        assert seen == ["seed", "lock", "replay"]
