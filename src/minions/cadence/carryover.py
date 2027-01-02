"""Carry-over references and handoff (sprint-cadence-followups D4).

The terminal close writes one durable reference per unfinished item; a
reference transfers nothing. The lifecycle handoff (T11) may run only when
the target is a started Sprint and the old claim is relinquished or
terminal. A reference whose work merged or ended legitimately is fulfilled
and never eligible for another run.
"""

from __future__ import annotations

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
    origin_window: int
    work_id: str  # canonical work id
    seat: str | None  # owning seat at close
    state: CarryState = CarryState.REFERENCED
    reason: str = ""

    @property
    def key(self) -> tuple[str, str, int, str]:
        return (self.tenant_id, self.project_id, self.origin_window, self.work_id)

    def fulfilled(self) -> CarryRef:
        return replace(self, state=CarryState.FULFILLED)

    def dropped(self, reason: str) -> CarryRef:
        if not reason.strip():
            raise ValueError("dropping a carried item needs a recorded reason")
        return replace(self, state=CarryState.DROPPED, reason=reason)


@dataclass(frozen=True)
class OpenItem:
    work_id: str
    seat: str | None
    finished: bool


def references_at_close(
    tenant_id: str, project_id: str, origin_window: int, items: Iterable[OpenItem]
) -> list[CarryRef]:
    """One reference per unfinished item, de-duplicated by key (a replayed
    close yields the same keys)."""
    refs: dict[tuple[str, str, int, str], CarryRef] = {}
    for it in items:
        if it.finished:
            continue
        ref = CarryRef(tenant_id, project_id, origin_window, it.work_id, it.seat)
        refs.setdefault(ref.key, ref)
    return sorted(refs.values(), key=lambda r: r.work_id)


def may_handoff(ref: CarryRef, *, target_started: bool, old_claim_terminal: bool) -> bool:
    """T11 may run only for a still-referenced item, into a started Sprint,
    after its old claim ended. A fulfilled, dropped or already handed-off
    reference never hands off again."""
    return ref.state is CarryState.REFERENCED and target_started and old_claim_terminal
