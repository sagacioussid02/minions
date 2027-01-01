import pytest

from minions.approval.store import DecisionStore
from minions.models.decision import Decision, DecisionStatus, DecisionType


def _decision(project: str = "Demo", risk: str = "low") -> Decision:
    return Decision(
        project=project,
        type=DecisionType.FEATURE,
        summary="Test sprint",
        rationale="for unit test",
        risk=risk,
        proposer_role="manager",
        proposer_agent_id=f"manager@{project}",
    )


def test_save_and_get(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    store.save(d)
    fetched = store.get(d.id)
    assert fetched is not None
    assert fetched.id == d.id
    assert fetched.project == "Demo"


def test_get_missing_returns_none(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    assert store.get("00000000-0000-0000-0000-000000000000") is None


def test_list_by_status(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    a = _decision("Demo")
    b = _decision("demo_three")
    store.save(a)
    store.save(b)
    pending = store.list_by_status(DecisionStatus.PENDING)
    assert {d.id for d in pending} == {a.id, b.id}
    assert store.list_by_status(DecisionStatus.APPROVED) == []


def test_update_status_records_resolution(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    store.save(d)
    updated = store.update_status(d.id, DecisionStatus.APPROVED, reason="LGTM")
    assert updated.status == DecisionStatus.APPROVED
    assert updated.resolved_at is not None
    assert updated.resolved_reason == "LGTM"
    # Persisted across re-load:
    assert store.get(d.id).status == DecisionStatus.APPROVED


def test_update_status_missing_raises(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    with pytest.raises(KeyError):
        store.update_status("00000000-0000-0000-0000-000000000000", DecisionStatus.APPROVED)


MARK = {"effect": "merged", "pr_number": 7, "reason": "merged"}


def _marked(store: DecisionStore, status: DecisionStatus = DecisionStatus.APPROVED) -> Decision:
    d = _decision()
    d.__pydantic_extra__ = {"recovery_mark": dict(MARK)}
    store.save(d)
    if status is not DecisionStatus.PENDING:
        store.update_status(
            d.id, status, reason="approved" if status is DecisionStatus.APPROVED else None
        )
        # update_status rewrote the record from its own read; the mark survives.
    return d


def test_settle_marked_settles_at_the_origin_and_clears_the_mark(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _marked(store)
    done = store.settle_marked(
        d.id,
        mark_key="recovery_mark",
        expect_mark=MARK,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    assert done.resolved_reason == "merged" and done.resolved_at is not None
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.EXECUTED
    assert (got.model_extra or {}).get("recovery_mark") is None


def test_settle_marked_preserves_a_terminal_owner_answer(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _marked(store, DecisionStatus.PENDING)
    store.update_status(d.id, DecisionStatus.REJECTED, reason="owner declined")
    done = store.settle_marked(
        d.id,
        mark_key="recovery_mark",
        expect_mark=MARK,
        origin_status=DecisionStatus.PENDING,
        target_status=DecisionStatus.TIMED_OUT,
        reason="the dossier PR was merged by hand",
    )
    assert done is not None and done.status is DecisionStatus.REJECTED
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.REJECTED
    assert got.resolved_reason == "owner declined"
    assert (got.model_extra or {}).get("recovery_mark") is None


def test_settle_marked_refuses_a_marker_it_does_not_own(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _marked(store)
    # A different marker value: another writer's recovery, not this caller's.
    assert (
        store.settle_marked(
            d.id,
            mark_key="recovery_mark",
            expect_mark={"effect": "merged", "pr_number": 8},
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    # No marker at all under the key.
    assert (
        store.settle_marked(
            d.id,
            mark_key="other_mark",
            expect_mark=MARK,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    # A tenant mismatch (both sides named) also refuses.
    other = _decision()
    other.tenant_id = "tenant-a"
    other.__pydantic_extra__ = {"recovery_mark": dict(MARK)}
    store.save(other)
    store.update_status(other.id, DecisionStatus.APPROVED)
    assert (
        store.settle_marked(
            other.id,
            mark_key="recovery_mark",
            expect_mark=MARK,
            expect_tenant="tenant-b",
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    got_other = store.get(other.id)
    assert got_other is not None and got_other.status is DecisionStatus.APPROVED
    assert (got_other.model_extra or {}).get("recovery_mark") == MARK
    # Nothing was written by any of the refusals.
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.APPROVED
    assert (got.model_extra or {}).get("recovery_mark") == MARK
    # And a missing record is a quiet None, not a raise.
    assert (
        store.settle_marked(
            "00000000-0000-0000-0000-000000000000",
            mark_key="recovery_mark",
            expect_mark=MARK,
        )
        is None
    )
