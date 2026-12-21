from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier, Lock
from uuid import UUID, uuid4

import pytest

from minions.sprint_delivery.continuity import ContinuitySnapshot, OccupiedWork, WorkScope
from minions.sprint_delivery.dispatch import (
    CurrentDispatch,
    DispatchAuthority,
    DispatchClaim,
    DispatchKey,
    Lease,
    claim_approved_dispatch,
)

TENANT = UUID("aaaaaaaa-0000-0000-0000-000000000001")
OLD = OccupiedWork(WorkScope("old", frozenset({"a.py"}), frozenset(), True, True), "waiting_pr")


class Authority:
    def __init__(self):
        self.lock = Lock()
        self.current = {}
        self.claims = {}
        self.jobs = []
        self.fail_enqueue = False

    @contextmanager
    def locked_dispatch(self, tenant_id, project_id):
        assert (tenant_id, project_id) == (TENANT, "repo")
        with self.lock:
            old_claims, old_jobs = self.claims.copy(), self.jobs.copy()
            try:
                yield self
            except Exception:
                self.claims, self.jobs = old_claims, old_jobs
                raise

    def read_current(self, key):
        row = self.current.get(key)
        if row is None:
            return None
        reserved = tuple(OccupiedWork(c.scope, "reserved") for c in self.claims.values())
        return replace(
            row,
            occupancy=replace(
                row.occupancy, occupied=(OLD, *reserved), remaining_slots=1 - len(reserved)
            ),
        )

    def find_claim(self, key):
        return self.claims.get(key)

    def reserve(self, claim: DispatchClaim):
        assert claim.key not in self.claims
        self.claims[claim.key] = claim

    def enqueue_reserved(self, claim: DispatchClaim):
        if self.fail_enqueue:
            raise RuntimeError("queue write failed")
        self.jobs.append(claim)


@pytest.fixture
def authority(monkeypatch):
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY", "1")
    monkeypatch.setenv("MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS", str(TENANT))
    return Authority()


def add(authority, path="b.py", approved=True):
    key = DispatchKey(TENANT, "repo", uuid4(), uuid4(), uuid4(), uuid4())
    lease = Lease(uuid4(), "worker", 1, datetime(2026, 12, 20, tzinfo=UTC))
    scope = WorkScope(str(key.task_id), frozenset({path}), frozenset(), True, True)
    authority.current[key] = CurrentDispatch(
        key,
        key.revision_id if approved else None,
        lease,
        True,
        scope,
        ContinuitySnapshot((OLD,), True, 1, False, "dispatch"),
    )
    return key, lease


def dispatch(authority: DispatchAuthority, item):
    key, lease = item
    return claim_approved_dispatch(authority, key=key, lease=lease)


def test_independently_approved_dispatch_with_old_pr_still_waiting(authority):
    item = add(authority)
    first = dispatch(authority, item)
    assert first.queued
    replay = dispatch(authority, item)
    assert not replay.queued and replay.claim == first.claim
    assert len(authority.jobs) == 1


def test_concurrent_workers_share_one_remaining_slot(authority):
    items = [add(authority, path) for path in ("b.py", "c.py")]
    barrier = Barrier(2)

    def run(item):
        barrier.wait()
        return dispatch(authority, item)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, items))
    assert sum(r.queued for r in results) == 1
    assert {r.blocker for r in results} == {None, "available capacity is not proven"}
    assert len(authority.jobs) == len(authority.claims) == 1


def test_separate_approval_scope_flag_and_stale_lease_gate_dispatch(authority, monkeypatch):
    assert dispatch(authority, add(authority, approved=False)).blocker
    assert dispatch(authority, add(authority, path="a.py")).blocker
    key, lease = add(authority)
    assert dispatch(authority, (key, replace(lease, attempt=2))).blocker
    monkeypatch.delenv("MINIONS_RELIABLE_SPRINT_DELIVERY")
    assert dispatch(authority, (key, lease)).blocker == "sprint overlap is disabled"
    assert not authority.jobs and not authority.claims


def test_enqueue_failure_rolls_back_reservation(authority):
    item = add(authority)
    authority.fail_enqueue = True
    with pytest.raises(RuntimeError, match="queue write failed"):
        dispatch(authority, item)
    assert not authority.claims and not authority.jobs
    authority.fail_enqueue = False
    assert dispatch(authority, item).queued


def test_matching_claim_with_changed_lease_needs_reconciliation(authority):
    key, lease = add(authority)
    assert dispatch(authority, (key, lease)).queued
    successor = replace(lease, claimed_at=lease.claimed_at + timedelta(seconds=1))
    authority.current[key] = replace(authority.current[key], lease=successor)
    result = dispatch(authority, (key, successor))
    assert result.blocker == "prior claim belongs to another lease"
    assert len(authority.jobs) == 1
