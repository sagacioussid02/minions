"""The canonical sprint lifecycle — one writer (PR 5 task 2).

Implements the approved gate artifact
(``pr5-sprint-transition-table.md``, D1–D5 approved Dec 20, 2026):

* One ``sprints`` row per (tenant, project, display_number) is the only
  lifecycle authority. Nothing derives sprint state from
  ``MAX(sprint_number)``, ``sprint_counters``, job success, or prose.
* Every state change goes through :class:`SprintLifecycle` and appends a
  receipt to ``sprint_transitions``. Forbidden transitions (out of a
  terminal state, approval carried to a new revision, number reuse)
  raise :class:`SprintTransitionError` — a wrong count surfaces as an
  error, never a silent zero.
* ``blocked`` is an overlay on approved/running, never a state (D4).
* Numbers are allocated once, inside the creation transaction, from the
  per-project sequence (gate §5): burn-on-draft, never reused; a
  planning run that produces no draft burns nothing; missed windows
  burn nothing (T13). Existing projects keep their numbers (the backfill
  seeds the sequence from legacy data); new projects start at Sprint 1
  (D2).
* Approval binds to the exact current revision (T3); a material edit
  supersedes it — before approval as a new pending revision (T2), after
  approval by returning the same sprint to ``pending`` (T5).

``sprint_counters`` is untouched by this module: its drop is a separate
deployment gate (gate §8), after the reader cutover this module's stage
receipt names.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Any, Protocol
from uuid import UUID, uuid4

from minions.db.identity import writer_payload

logger = logging.getLogger(__name__)

# Lifecycle states (gate §2). `no_sprint` is a derived absence, never stored.
PENDING = "pending"
APPROVED = "approved_not_dispatched"
RUNNING = "running"
COMPLETED = "completed"
REJECTED = "rejected"
SUPERSEDED = "superseded"

NONTERMINAL_STATES = frozenset({PENDING, APPROVED, RUNNING})
TERMINAL_STATES = frozenset({COMPLETED, REJECTED, SUPERSEDED})

KPI_VERDICTS = frozenset({"met", "missed", "unverified"})


class SprintTransitionError(RuntimeError):
    """A forbidden lifecycle transition was attempted (gate §3)."""


def tenant_key(tenant_id: str | None) -> str:
    """Storage key for a tenant: the founder's ``None`` becomes ``""`` so
    uniqueness contracts (which treat NULLs as distinct) still bind."""
    return tenant_id or ""


@dataclass
class Sprint:
    sprint_id: UUID
    tenant_id: str | None
    project_key: str
    display_number: int
    state: str
    window_start: datetime | None = None
    window_end: datetime | None = None
    cadence: str | None = None
    timezone: str | None = None
    blocked: dict[str, Any] | None = None
    current_revision_id: UUID | None = None
    approved_revision_id: UUID | None = None
    decision_id: str | None = None
    closed_at: datetime | None = None
    close_reason: str | None = None
    report_id: str | None = None
    kpi_verdict: str | None = None
    idempotency_key: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


def _assert_replay_scope(sprint: Sprint, tenant_id: str | None, project_key: str) -> None:
    if (tenant_key(sprint.tenant_id), sprint.project_key) != (tenant_key(tenant_id), project_key):
        raise SprintTransitionError("idempotency key belongs to another sprint scope")


@dataclass
class SprintRevision:
    revision_id: UUID
    sprint_id: UUID
    revision_no: int
    plan: dict[str, Any] = field(default_factory=dict)
    risk: str | None = None
    superseded_at: datetime | None = None
    created_at: datetime | None = None


@dataclass
class SprintTransition:
    transition_id: UUID
    sprint_id: UUID
    transition: str
    from_state: str | None
    to_state: str
    reason: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None


class SprintStore(Protocol):
    """Storage contract for the lifecycle writer.

    ``create_with_number`` is the ONLY way a sprint comes into existence:
    it allocates the display number and inserts sprint + revision +
    receipt in one atomic step, or returns the existing sprint for an
    already-used idempotency key.
    """

    def create_with_number(
        self,
        *,
        tenant_id: str | None,
        project_key: str,
        idempotency_key: str,
        sprint: Sprint,
        revision: SprintRevision,
        receipt: SprintTransition,
        first_number: int,
    ) -> tuple[Sprint, bool]: ...

    def get(self, sprint_id: UUID) -> Sprint | None: ...

    def get_by_idempotency_key(self, key: str) -> Sprint | None: ...

    def seed_sequence(self, tenant_id: str | None, project_key: str, next_number: int) -> None:
        """Set the project's next display number. Used by the legacy
        backfill to preserve existing numbering exactly (D2); normal
        creation never calls this — allocation is the store's job."""
        ...

    def list_for_project(self, tenant_id: str | None, project_key: str) -> list[Sprint]: ...

    def persist_transition(
        self,
        sprint: Sprint,
        receipt: SprintTransition,
        *,
        expected_at: datetime | None,
        revisions: tuple[SprintRevision, ...] = (),
    ) -> datetime:
        """Commit the changed sprint, revisions, and receipt iff the read version still owns it."""
        ...

    def get_revision(self, revision_id: UUID) -> SprintRevision | None: ...

    def list_revisions(self, sprint_id: UUID) -> list[SprintRevision]: ...

    def append_transition(self, receipt: SprintTransition) -> None: ...

    def list_transitions(self, sprint_id: UUID) -> list[SprintTransition]: ...


class InMemorySprintStore:
    """In-memory SprintStore implementing the same contracts (uniqueness,
    one-pending, atomic number allocation) for tests and local runs."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._sprints: dict[UUID, Sprint] = {}
        self._revisions: dict[UUID, SprintRevision] = {}
        self._transitions: list[SprintTransition] = []
        self._sequences: dict[tuple[str, str], int] = {}
        self._by_idempotency: dict[str, UUID] = {}

    def create_with_number(
        self,
        *,
        tenant_id: str | None,
        project_key: str,
        idempotency_key: str,
        sprint: Sprint,
        revision: SprintRevision,
        receipt: SprintTransition,
        first_number: int,
    ) -> tuple[Sprint, bool]:
        existing_id = self._by_idempotency.get(idempotency_key)
        if existing_id is not None:
            existing = self._sprints[existing_id]
            _assert_replay_scope(existing, tenant_id, project_key)
            return deepcopy(existing), False
        for other in self._sprints.values():
            if (
                tenant_key(other.tenant_id) == tenant_key(tenant_id)
                and other.project_key == project_key
                and other.state == PENDING
            ):
                raise SprintTransitionError(
                    f"project {project_key!r} already has a pending sprint "
                    f"(#{other.display_number}); exactly one pending is allowed"
                )
        key = (tenant_key(tenant_id), project_key)
        number = self._sequences.get(key, first_number)
        self._sequences[key] = number + 1
        sprint.display_number = number
        self._sprints[sprint.sprint_id] = deepcopy(sprint)
        self._by_idempotency[idempotency_key] = sprint.sprint_id
        self._revisions[revision.revision_id] = deepcopy(revision)
        self._transitions.append(receipt)
        return sprint, True

    def get(self, sprint_id: UUID) -> Sprint | None:
        return deepcopy(self._sprints.get(sprint_id))

    def get_by_idempotency_key(self, key: str) -> Sprint | None:
        sid = self._by_idempotency.get(key)
        return self.get(sid) if sid else None

    def seed_sequence(self, tenant_id: str | None, project_key: str, next_number: int) -> None:
        self._sequences[(tenant_key(tenant_id), project_key)] = next_number

    def list_for_project(self, tenant_id: str | None, project_key: str) -> list[Sprint]:
        rows = [
            s
            for s in self._sprints.values()
            if tenant_key(s.tenant_id) == tenant_key(tenant_id) and s.project_key == project_key
        ]
        return deepcopy(sorted(rows, key=lambda s: s.display_number))

    def persist_transition(
        self,
        sprint: Sprint,
        receipt: SprintTransition,
        *,
        expected_at: datetime | None,
        revisions: tuple[SprintRevision, ...] = (),
    ) -> datetime:
        with self._lock:
            row = self._sprints.get(sprint.sprint_id)
            if (
                row is None
                or (row.tenant_id, row.project_key) != (sprint.tenant_id, sprint.project_key)
                or row.updated_at != expected_at
            ):
                raise SprintTransitionError("sprint changed since read; reload before retrying")
            if sprint.state == PENDING and any(
                other.sprint_id != sprint.sprint_id
                and (other.tenant_id, other.project_key) == (sprint.tenant_id, sprint.project_key)
                and other.state == PENDING
                for other in self._sprints.values()
            ):
                raise SprintTransitionError("project already has a pending sprint")
            version = _now()
            if expected_at is not None:
                version = max(version, expected_at + timedelta(microseconds=1))
            stored = deepcopy(sprint)
            stored.updated_at = version
            self._sprints[sprint.sprint_id] = stored
            for revision in revisions:
                self._revisions[revision.revision_id] = deepcopy(revision)
            self._transitions.append(deepcopy(receipt))
            return version

    def get_revision(self, revision_id: UUID) -> SprintRevision | None:
        return deepcopy(self._revisions.get(revision_id))

    def list_revisions(self, sprint_id: UUID) -> list[SprintRevision]:
        rows = [r for r in self._revisions.values() if r.sprint_id == sprint_id]
        return deepcopy(sorted(rows, key=lambda r: r.revision_no))

    def append_transition(self, receipt: SprintTransition) -> None:
        self._transitions.append(receipt)

    def list_transitions(self, sprint_id: UUID) -> list[SprintTransition]:
        return [t for t in self._transitions if t.sprint_id == sprint_id]


def _now() -> datetime:
    return datetime.now(tz=UTC)


class SprintLifecycle:
    """The one writer for sprint lifecycle state (gate §3, T1–T13)."""

    def __init__(self, store: SprintStore) -> None:
        self.store = store

    # -- helpers -----------------------------------------------------------

    def _require(self, sprint_id: UUID) -> Sprint:
        sprint = self.store.get(sprint_id)
        if sprint is None:
            raise SprintTransitionError(f"no sprint with id {sprint_id}")
        return sprint

    def _apply(
        self,
        sprint: Sprint,
        *,
        transition: str,
        to_state: str,
        reason: str | None = None,
        payload: dict[str, Any] | None = None,
        revisions: tuple[SprintRevision, ...] = (),
    ) -> Sprint:
        from_state = sprint.state
        sprint.state = to_state
        receipt = SprintTransition(
            transition_id=uuid4(),
            sprint_id=sprint.sprint_id,
            transition=transition,
            from_state=from_state,
            to_state=to_state,
            reason=reason,
            payload=payload or {},
            created_at=_now(),
        )
        sprint.updated_at = self.store.persist_transition(
            sprint, receipt, expected_at=sprint.updated_at, revisions=revisions
        )
        return sprint

    def _forbid_terminal(self, sprint: Sprint, transition: str) -> None:
        if sprint.state in TERMINAL_STATES:
            raise SprintTransitionError(
                f"{transition}: sprint #{sprint.display_number} is {sprint.state} (terminal)"
            )

    # -- T1: creation --------------------------------------------------------

    def create_draft(
        self,
        *,
        tenant_id: str | None,
        project_key: str,
        idempotency_key: str,
        plan: dict[str, Any],
        risk: str | None = None,
        decision_id: str | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        cadence: str | None = None,
        timezone: str | None = None,
        first_number: int = 1,
        payload: dict[str, Any] | None = None,
    ) -> tuple[Sprint, bool]:
        """T1 — create a pending sprint with revision 1 and its number.

        Idempotent on ``idempotency_key``: a retried planning job returns
        the existing draft instead of drafting (or burning) again.
        ``first_number`` seeds a brand-new project's sequence (D2: new
        projects start at Sprint 1; the backfill seeds existing projects
        from their legacy numbers instead).
        """
        existing = self.store.get_by_idempotency_key(idempotency_key)
        if existing is not None:
            _assert_replay_scope(existing, tenant_id, project_key)
            return existing, False
        sprint_id = uuid4()
        revision = SprintRevision(
            revision_id=uuid4(),
            sprint_id=sprint_id,
            revision_no=1,
            plan=plan,
            risk=risk,
            created_at=_now(),
        )
        sprint = Sprint(
            sprint_id=sprint_id,
            tenant_id=tenant_id,
            project_key=project_key,
            display_number=0,  # allocated by the store, in the creation step
            state=PENDING,
            window_start=window_start,
            window_end=window_end,
            cadence=cadence,
            timezone=timezone,
            current_revision_id=revision.revision_id,
            decision_id=decision_id,
            idempotency_key=idempotency_key,
            payload=payload or {},
            created_at=_now(),
            updated_at=_now(),
        )
        receipt = SprintTransition(
            transition_id=uuid4(),
            sprint_id=sprint_id,
            transition="T1",
            from_state=None,
            to_state=PENDING,
            reason="draft created",
            payload={"revision_id": str(revision.revision_id)},
            created_at=_now(),
        )
        return self.store.create_with_number(
            tenant_id=tenant_id,
            project_key=project_key,
            idempotency_key=idempotency_key,
            sprint=sprint,
            revision=revision,
            receipt=receipt,
            first_number=first_number,
        )

    # -- T2 / T5: revisions --------------------------------------------------

    def revise(
        self, sprint_id: UUID, *, plan: dict[str, Any], risk: str | None = None, reason: str
    ) -> Sprint:
        """T2 (pre-approval) / T5 (post-approval) — a material edit.

        The current revision is superseded by a new one. Before approval
        the sprint stays ``pending`` (T2). After approval the SAME sprint
        returns to ``pending`` for re-approval (T5/D4): the prior approval
        is preserved in history and authorizes nothing new; the sprint
        keeps its number.
        """
        sprint = self._require(sprint_id)
        self._forbid_terminal(sprint, "revise")
        if sprint.state not in (PENDING, APPROVED, RUNNING):
            raise SprintTransitionError(f"revise: cannot revise from {sprint.state}")
        revisions = self.store.list_revisions(sprint_id)
        current = (
            self.store.get_revision(sprint.current_revision_id)
            if sprint.current_revision_id
            else None
        )
        if current is not None:
            current.superseded_at = _now()
        new_revision = SprintRevision(
            revision_id=uuid4(),
            sprint_id=sprint_id,
            revision_no=(max((r.revision_no for r in revisions), default=0) + 1),
            plan=plan,
            risk=risk,
            created_at=_now(),
        )
        was_approved = sprint.state in (APPROVED, RUNNING)
        sprint.current_revision_id = new_revision.revision_id
        if was_approved:
            sprint.approved_revision_id = None
        return self._apply(
            sprint,
            transition="T5" if was_approved else "T2",
            to_state=PENDING,
            reason=reason,
            payload={"revision_id": str(new_revision.revision_id)},
            revisions=(new_revision,) if current is None else (current, new_revision),
        )

    # -- T3 / T4 -------------------------------------------------------------

    def approve(self, sprint_id: UUID, *, revision_id: UUID, reason: str | None = None) -> Sprint:
        """T3 — approve the exact current revision. Approval of any other
        revision (stale, superseded) is rejected: approval never carries
        to a revision the approver didn't see."""
        sprint = self._require(sprint_id)
        if sprint.state != PENDING:
            raise SprintTransitionError(f"approve: sprint is {sprint.state}, not pending")
        if sprint.current_revision_id is None or revision_id != sprint.current_revision_id:
            raise SprintTransitionError(
                "approve: revision is not the sprint's current revision — "
                "approval binds to the exact revision seen"
            )
        sprint.approved_revision_id = revision_id
        return self._apply(sprint, transition="T3", to_state=APPROVED, reason=reason)

    def reject(self, sprint_id: UUID, *, reason: str) -> Sprint:
        """T4 — owner reject or approval timeout. The number is retired
        with the sprint (burn-on-draft); it is never reused."""
        sprint = self._require(sprint_id)
        if sprint.state != PENDING:
            raise SprintTransitionError(f"reject: sprint is {sprint.state}, not pending")
        return self._apply(sprint, transition="T4", to_state=REJECTED, reason=reason)

    # -- T6 / T7 -------------------------------------------------------------

    def mark_dispatched(self, sprint_id: UUID, *, reason: str | None = None) -> Sprint:
        """T6 — first task claimed: approved → running."""
        sprint = self._require(sprint_id)
        if sprint.state == RUNNING:
            return sprint
        if sprint.state != APPROVED:
            raise SprintTransitionError(
                f"mark_dispatched: sprint is {sprint.state}, not approved_not_dispatched"
            )
        return self._apply(sprint, transition="T6", to_state=RUNNING, reason=reason)

    def note_activity(
        self, sprint_id: UUID, *, event: str, payload: dict[str, Any] | None = None
    ) -> Sprint:
        """T7 — task/PR events on a running sprint: receipts only, the
        sprint's state never moves on one task or one PR alone."""
        sprint = self._require(sprint_id)
        self._forbid_terminal(sprint, "note_activity")
        self.store.append_transition(
            SprintTransition(
                transition_id=uuid4(),
                sprint_id=sprint_id,
                transition="T7",
                from_state=sprint.state,
                to_state=sprint.state,
                reason=event,
                payload=payload or {},
                created_at=_now(),
            )
        )
        return sprint

    # -- T12: blocked overlay --------------------------------------------------

    def set_blocked(
        self, sprint_id: UUID, *, actor: str, action: str, link: str | None = None
    ) -> Sprint:
        """T12 — name a blocker (actor + action) on an approved/running
        sprint. An overlay: the underlying state does not change."""
        sprint = self._require(sprint_id)
        if sprint.state not in (APPROVED, RUNNING):
            raise SprintTransitionError(
                f"set_blocked: overlay only applies to approved/running, not {sprint.state}"
            )
        sprint.blocked = {
            "actor": actor,
            "action": action,
            "link": link,
            "since": _now().isoformat(),
        }
        return self._apply(
            sprint,
            transition="T12",
            to_state=sprint.state,
            reason=f"blocked: {action}",
            payload={"blocked": sprint.blocked},
        )

    def clear_blocked(self, sprint_id: UUID, *, reason: str | None = None) -> Sprint:
        """T12 — the blocker cleared; the underlying state is unchanged."""
        sprint = self._require(sprint_id)
        self._forbid_terminal(sprint, "clear_blocked")
        sprint.blocked = None
        return self._apply(
            sprint,
            transition="T12",
            to_state=sprint.state,
            reason=reason or "blocker cleared",
        )

    # -- T8 / T9 / T10: closure ------------------------------------------------

    def close(
        self,
        sprint_id: UUID,
        *,
        boundary: bool,
        kpi_verdict: str,
        report_id: str | None = None,
        reason: str | None = None,
    ) -> Sprint:
        """T8 (all-terminal early close) / T9 (boundary close).

        Closure is not success: the KPI verdict is recorded separately,
        and a zero-merge sprint closes as ``missed``, never invalid (D3).
        """
        if kpi_verdict not in KPI_VERDICTS:
            raise SprintTransitionError(f"close: unknown KPI verdict {kpi_verdict!r}")
        sprint = self._require(sprint_id)
        self._forbid_terminal(sprint, "close")
        if sprint.state == PENDING:
            raise SprintTransitionError(
                "close: a pending sprint is rejected (T4) or times out, never closed"
            )
        sprint.closed_at = _now()
        sprint.close_reason = reason or ("boundary" if boundary else "all items terminal")
        sprint.kpi_verdict = kpi_verdict
        sprint.report_id = report_id
        sprint.blocked = None
        return self._apply(
            sprint,
            transition="T9" if boundary else "T8",
            to_state=COMPLETED,
            reason=sprint.close_reason,
            payload={"kpi_verdict": kpi_verdict, "report_id": report_id},
        )

    def add_addendum(
        self, sprint_id: UUID, *, note: str, payload: dict[str, Any] | None = None
    ) -> Sprint:
        """T10 — a late result lands on a completed sprint as a dated
        addendum. The sealed verdict and on-time counts never change."""
        sprint = self._require(sprint_id)
        if sprint.state != COMPLETED:
            raise SprintTransitionError(f"add_addendum: sprint is {sprint.state}, not completed")
        self.store.append_transition(
            SprintTransition(
                transition_id=uuid4(),
                sprint_id=sprint_id,
                transition="T10",
                from_state=COMPLETED,
                to_state=COMPLETED,
                reason=note,
                payload=payload or {},
                created_at=_now(),
            )
        )
        return sprint

    def quarantine(self, sprint_id: UUID, *, reason: str) -> Sprint:
        """Gate §4.6 — a duplicate/legacy-defect sprint is quarantined as
        ``superseded`` with provenance, for owner review. Never silently
        merged into the row that kept the number."""
        sprint = self._require(sprint_id)
        self._forbid_terminal(sprint, "quarantine")
        sprint.payload["quarantine"] = reason
        return self._apply(sprint, transition="quarantine", to_state=SUPERSEDED, reason=reason)

    # -- T11 / T13 -------------------------------------------------------------

    def record_carryover(
        self,
        sprint_id: UUID,
        *,
        work_id: str,
        to_sprint_id: UUID,
        reason: str,
    ) -> Sprint:
        """T11 — an item is handed to a newer sprint only after its old
        claim is relinquished/terminal. The item's ``original_sprint_id``
        (this sprint) is immutable; until handoff it is a visible
        reference in the new plan, not a new task."""
        sprint = self._require(sprint_id)
        target = self._require(to_sprint_id)
        if target.state in TERMINAL_STATES:
            raise SprintTransitionError("record_carryover: target sprint is terminal")
        self.store.append_transition(
            SprintTransition(
                transition_id=uuid4(),
                sprint_id=sprint_id,
                transition="T11",
                from_state=sprint.state,
                to_state=sprint.state,
                reason=reason,
                payload={"work_id": work_id, "to_sprint_id": str(to_sprint_id)},
                created_at=_now(),
            )
        )
        return sprint

    def missed_window_receipt(
        self, *, tenant_id: str | None, project_key: str, window_start: datetime, reason: str
    ) -> SprintTransition:
        """T13 — a scheduler outage across a window is recorded as a
        missed-window receipt. No display number is burned (D2) and no
        sprint is created: the next draft covers the current window
        only, never a burst."""
        receipt = SprintTransition(
            transition_id=uuid4(),
            sprint_id=UUID(int=0),  # no sprint exists for a missed window
            transition="T13",
            from_state=None,
            to_state="no_sprint",
            reason=reason,
            payload={
                "tenant_id": tenant_id,
                "project_key": project_key,
                "window_start": window_start.isoformat(),
            },
            created_at=_now(),
        )
        logger.warning(
            "sprint T13 missed window: tenant=%s project=%s window=%s (%s)",
            tenant_id,
            project_key,
            window_start,
            reason,
        )
        return receipt


def writer_stamp_fields() -> dict[str, str]:
    """PR 1 writer stamps for sprint rows (task 10 provenance)."""
    return writer_payload(backend="postgres")


__all__ = [
    "APPROVED",
    "COMPLETED",
    "NONTERMINAL_STATES",
    "PENDING",
    "REJECTED",
    "RUNNING",
    "SUPERSEDED",
    "TERMINAL_STATES",
    "InMemorySprintStore",
    "Sprint",
    "SprintLifecycle",
    "SprintRevision",
    "SprintStore",
    "SprintTransition",
    "SprintTransitionError",
    "tenant_key",
    "writer_stamp_fields",
]
