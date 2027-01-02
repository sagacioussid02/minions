"""Carry-over references and handoff (sprint-cadence-followups D4).

The terminal close writes one durable reference per unfinished item; a
reference transfers nothing. Items are scoped to tenant, project and
repository; a work id with conflicting state (finished and unfinished,
two owners, or unreadable) yields a recorded conflict and no live
reference. The lifecycle handoff (T11) may run only on a typed proof bound
to the same scope and a newer started window, after the reference's own old
claim ended. A fulfilled, dropped or handed-off reference never hands off
again.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum


class CarryState(StrEnum):
    REFERENCED = "referenced"
    HANDED_OFF = "handed_off"
    FULFILLED = "fulfilled"
    DROPPED = "dropped"


@dataclass(frozen=True)
class CarryRef:
    tenant_id: str
    project_id: str
    repo_id: str
    origin_window: int
    work_id: str  # canonical work id
    seat: str | None  # owning seat pinned at close
    claim_id: str | None  # the claim receipt at close; None = verified never claimed
    state: CarryState = CarryState.REFERENCED
    reason: str = ""

    @property
    def key(self) -> tuple[str, str, str, int, str]:
        return (self.tenant_id, self.project_id, self.repo_id, self.origin_window, self.work_id)

    def fulfilled(self) -> CarryRef:
        return replace(self, state=CarryState.FULFILLED)

    def handed_off(self) -> CarryRef:
        return replace(self, state=CarryState.HANDED_OFF)

    def dropped(self, reason: str) -> CarryRef:
        if not reason.strip():
            raise ValueError("dropping a carried item needs a recorded reason")
        return replace(self, state=CarryState.DROPPED, reason=reason)


@dataclass(frozen=True)
class OpenItem:
    repo_id: str
    work_id: str
    seat: str | None
    finished: bool | None  # None = state could not be read at the cutoff
    claim_id: str = ""  # the claim/attempt receipt at the cutoff
    # True = claimed under claim_id; False = verified never claimed (e.g.
    # owner-held, not yet dispatched); None = the claim state is unknown.
    claimed: bool | None = True


@dataclass(frozen=True)
class CarryConflict:
    repo_id: str
    work_id: str
    reason: str


@dataclass(frozen=True)
class CloseRefs:
    refs: tuple[CarryRef, ...]
    conflicts: tuple[CarryConflict, ...]


def references_at_close(
    tenant_id: str, project_id: str, origin_window: int, items: Iterable[OpenItem]
) -> CloseRefs:
    """One reference per unfinished item, keyed by scope and work id. A
    replayed close yields the same keys; conflicting or unreadable state
    yields a conflict and no reference."""
    grouped: dict[tuple[str, str], list[OpenItem]] = defaultdict(list)
    for it in items:
        if not it.repo_id.strip() or not it.work_id.strip():
            raise ValueError("a carried item needs its repository and work id")
        grouped[(it.repo_id, it.work_id)].append(it)
    refs: list[CarryRef] = []
    conflicts: list[CarryConflict] = []
    for (repo, work), its in sorted(grouped.items()):
        states = {it.finished for it in its}
        seats = {it.seat for it in its}
        claims = {it.claim_id.strip() for it in its}
        claimed = {it.claimed for it in its}
        if None in states:
            conflicts.append(CarryConflict(repo, work, "state unreadable at cutoff"))
        elif len(states) > 1:
            conflicts.append(CarryConflict(repo, work, "finished and unfinished records"))
        elif len(seats) > 1:
            conflicts.append(CarryConflict(repo, work, "conflicting owning seats"))
        elif states == {False} and (None in claimed or len(claimed) > 1):
            conflicts.append(CarryConflict(repo, work, "claim state unknown or conflicting"))
        elif states == {False} and claimed == {False}:
            if claims != {""}:
                conflicts.append(CarryConflict(repo, work, "never-claimed item names a claim"))
            else:
                # Verified never claimed: an inert reference. It transfers
                # nothing and never hands off; starting it needs its own
                # admission under the right authority.
                refs.append(
                    CarryRef(tenant_id, project_id, repo, origin_window, work, its[0].seat, None)
                )
        elif states == {False} and (len(claims) != 1 or "" in claims):
            conflicts.append(CarryConflict(repo, work, "no single claim receipt at cutoff"))
        elif states == {False}:
            refs.append(
                CarryRef(
                    tenant_id, project_id, repo, origin_window, work, its[0].seat, claims.pop()
                )
            )
    return CloseRefs(tuple(refs), tuple(conflicts))


@dataclass(frozen=True)
class HandoffProof:
    """What the handoff checks: the target window and the old claim."""

    tenant_id: str
    project_id: str
    repo_id: str
    target_window: int
    target_started: bool
    old_claim_id: str
    old_claim_work_id: str
    old_claim_window: int
    old_claim_terminal: bool


def may_handoff(ref: CarryRef, proof: HandoffProof) -> bool:
    """T11 may run only for a still-referenced item, into a newer started
    window of the same tenant, project and repository, after the
    reference's own old claim ended. The atomic claim and close transaction
    stay with the store; this only refuses what must never happen."""
    return (
        ref.state is CarryState.REFERENCED
        and ref.claim_id is not None
        and (proof.tenant_id, proof.project_id, proof.repo_id)
        == (ref.tenant_id, ref.project_id, ref.repo_id)
        and proof.target_window > ref.origin_window
        and proof.target_started
        and (proof.old_claim_id, proof.old_claim_work_id, proof.old_claim_window)
        == (ref.claim_id, ref.work_id, ref.origin_window)
        and proof.old_claim_terminal
    )
