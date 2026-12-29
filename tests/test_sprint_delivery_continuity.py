from dataclasses import replace

import pytest

from minions.sprint_delivery.continuity import (
    ContinuitySnapshot,
    OccupiedWork,
    WorkScope,
    continuity_blocker,
)

OLD = WorkScope("old", frozenset({"pkg/a.py"}), frozenset({"dep:old"}), True, True)
NEW = WorkScope("new", frozenset({"pkg/b.py"}), frozenset({"dep:new"}), True, True)
DRAFT = ContinuitySnapshot((OccupiedWork(OLD, "waiting_pr"),), True, 1, False, "draft")


def test_independent_draft_does_not_authorize_early_dispatch() -> None:
    assert continuity_blocker(NEW, DRAFT) is None
    assert continuity_blocker(NEW, replace(DRAFT, phase="dispatch"))
    assert (
        continuity_blocker(NEW, replace(DRAFT, phase="dispatch", separately_approved=True)) is None
    )
    assert continuity_blocker(NEW, replace(DRAFT, unresolved_proposal=True))


@pytest.mark.parametrize(
    "changed",
    [
        replace(NEW, work_id="old"),
        replace(NEW, paths=frozenset({"pkg"})),
        replace(NEW, paths=frozenset({"pkg/a.py"})),
        replace(NEW, paths=frozenset({"pkg/*.py"})),
        replace(NEW, paths=frozenset({"pkg/../other"})),
        replace(NEW, dependencies=frozenset({"old"})),
        replace(NEW, dependencies=frozenset({"dep:old"})),
        replace(NEW, dependencies_complete=False),
        replace(NEW, verified=False),
    ],
)
def test_overlap_or_ambiguous_scope_fails_closed(changed: WorkScope) -> None:
    assert continuity_blocker(changed, DRAFT)


def test_unknown_capacity_lease_and_occupancy_fail_closed() -> None:
    assert continuity_blocker(NEW, replace(DRAFT, remaining_slots=None))
    assert continuity_blocker(NEW, replace(DRAFT, remaining_slots=0))
    assert continuity_blocker(NEW, replace(DRAFT, snapshot_complete=False))
    assert continuity_blocker(NEW, replace(DRAFT, occupied=(OccupiedWork(OLD, "unknown"),)))
