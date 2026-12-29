"""Pure review-stage overlap proof. No lifecycle writes or production call sites.

Callers must build the snapshot from current authoritative, tenant-scoped
records under the lifecycle transaction. Prompt hints are not scope evidence.
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal


@dataclass(frozen=True)
class WorkScope:
    work_id: str
    paths: frozenset[str]
    dependencies: frozenset[str]
    verified: bool
    dependencies_complete: bool


@dataclass(frozen=True)
class OccupiedWork:
    scope: WorkScope
    lease_state: Literal["waiting_pr", "running", "reserved", "unknown"]


@dataclass(frozen=True)
class ContinuitySnapshot:
    occupied: tuple[OccupiedWork, ...]
    snapshot_complete: bool
    remaining_slots: int | None
    unresolved_proposal: bool
    phase: Literal["draft", "dispatch"]
    separately_approved: bool = False


def _trusted(scope: WorkScope) -> bool:
    return (
        bool(scope.work_id.strip())
        and scope.verified
        and scope.dependencies_complete
        and bool(scope.paths)
        and all(
            path
            and path == str(PurePosixPath(path))
            and not PurePosixPath(path).is_absolute()
            and ".." not in PurePosixPath(path).parts
            and path != "."
            and not any(c in path for c in "*?[\\")
            for path in scope.paths
        )
        and all(dep.strip() for dep in scope.dependencies)
    )


def _paths_overlap(left: frozenset[str], right: frozenset[str]) -> bool:
    return any(
        a == b or a.startswith(b + "/") or b.startswith(a + "/") for a in left for b in right
    )


def continuity_blocker(candidate: WorkScope, snapshot: ContinuitySnapshot) -> str | None:
    """None permits this overlap check only, not a decision, claim, or merge."""
    if snapshot.unresolved_proposal:
        return "another sprint proposal still needs a decision"
    if snapshot.phase == "dispatch" and not snapshot.separately_approved:
        return "next sprint is not separately approved"
    if not snapshot.snapshot_complete:
        return "occupied-work snapshot is incomplete"
    if snapshot.remaining_slots is None or snapshot.remaining_slots < 1:
        return "available capacity is not proven"
    if not _trusted(candidate):
        return "candidate scope is not verified"
    for occupied in snapshot.occupied:
        scope = occupied.scope
        if occupied.lease_state == "unknown" or not _trusted(scope):
            return "occupied scope or lease is not verified"
        if candidate.work_id == scope.work_id:
            return "work is already occupied"
        if _paths_overlap(candidate.paths, scope.paths):
            return "repository paths overlap occupied work"
        if (
            candidate.work_id in scope.dependencies
            or scope.work_id in candidate.dependencies
            or candidate.dependencies & scope.dependencies
        ):
            return "dependencies overlap occupied work"
    return None
