"""Direction store interface and the JSON backend. Always go through the factory.

Rules (also enforced by partial unique indexes in Postgres): at most one
approved and one in-flight (draft or proposed) version per project; approving
a version supersedes the previous approved one.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID

from minions.direction.model import DirectionRecord, DirectionStatus, ProjectDirection

PENDING: frozenset[str] = frozenset({"draft", "proposed"})


class DirectionConflictError(RuntimeError):
    """A second in-flight version for a project that already has one."""


class DirectionStoreLike(Protocol):
    def get(self, direction_id: UUID | str) -> DirectionRecord | None: ...

    def history(self, tenant_id: str, project: str) -> list[DirectionRecord]:
        """Every version, newest first."""
        ...

    def create(
        self,
        tenant_id: str,
        project: str,
        body: ProjectDirection,
        *,
        status: DirectionStatus = "draft",
        meeting_run_id: str | None = None,
        now: datetime | None = None,
    ) -> DirectionRecord:
        """A new version (max + 1). Raises ``DirectionConflictError`` when a
        draft or proposed one exists and the new one is not approved."""
        ...

    def update(self, record: DirectionRecord) -> DirectionRecord:
        """Save the body, status, decision and meeting of an in-flight version."""
        ...

    def approve(self, direction_id: UUID | str, *, now: datetime | None = None) -> DirectionRecord:
        """Approve it and supersede the previous approved version."""
        ...


def approved(history: list[DirectionRecord]) -> DirectionRecord | None:
    return next((r for r in history if r.status == "approved"), None)


def pending(history: list[DirectionRecord]) -> DirectionRecord | None:
    return next((r for r in history if r.status in PENDING), None)


def in_use(history: list[DirectionRecord]) -> DirectionRecord | None:
    """What planning works to: the approved version, else the draft or
    proposed one (shown as "Draft, not approved")."""
    return approved(history) or pending(history)


class DirectionStore:
    """JSON backend: ``data/local/project_directions.json`` by default."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> list[DirectionRecord]:
        if not self.path.exists():
            return []
        return [
            DirectionRecord.model_validate(r) for r in json.loads(self.path.read_text() or "[]")
        ]

    def _write(self, rows: list[DirectionRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([r.model_dump(mode="json") for r in rows], indent=2))

    def get(self, direction_id: UUID | str) -> DirectionRecord | None:
        return next((r for r in self._load() if str(r.id) == str(direction_id)), None)

    def history(self, tenant_id: str, project: str) -> list[DirectionRecord]:
        rows = [r for r in self._load() if r.tenant_id == tenant_id and r.project == project]
        return sorted(rows, key=lambda r: r.version, reverse=True)

    def create(
        self,
        tenant_id: str,
        project: str,
        body: ProjectDirection,
        *,
        status: DirectionStatus = "draft",
        meeting_run_id: str | None = None,
        now: datetime | None = None,
    ) -> DirectionRecord:
        now = now or datetime.now(tz=UTC)
        rows = self._load()
        mine = [r for r in rows if r.tenant_id == tenant_id and r.project == project]
        if status in PENDING and any(r.status in PENDING for r in mine):
            raise DirectionConflictError(f"{project} already has a direction in flight")
        rec = DirectionRecord(
            tenant_id=tenant_id,
            project=project,
            version=max((r.version for r in mine), default=0) + 1,
            status="draft" if status == "approved" else status,
            body=body,
            meeting_run_id=meeting_run_id,
            created_at=now,
        )
        rows.append(rec)
        self._write(rows)
        if status == "approved":
            return self.approve(rec.id, now=now)
        return rec

    def update(self, record: DirectionRecord) -> DirectionRecord:
        rows = self._load()
        for i, r in enumerate(rows):
            if r.id == record.id:
                if r.status not in PENDING:
                    raise ValueError("only a draft or proposed direction can change")
                rows[i] = record.model_copy(update={"version": r.version})
                self._write(rows)
                return rows[i]
        raise KeyError(record.id)

    def approve(self, direction_id: UUID | str, *, now: datetime | None = None) -> DirectionRecord:
        now = now or datetime.now(tz=UTC)
        rows = self._load()
        target = next((r for r in rows if str(r.id) == str(direction_id)), None)
        if target is None:
            raise KeyError(direction_id)
        if target.status == "approved":
            return target
        if target.status == "superseded":
            raise ValueError("a superseded direction cannot be approved")
        for i, r in enumerate(rows):
            same = r.tenant_id == target.tenant_id and r.project == target.project
            if same and r.status == "approved":
                rows[i] = r.model_copy(update={"status": "superseded", "superseded_at": now})
            if r.id == target.id:
                rows[i] = r.model_copy(update={"status": "approved", "approved_at": now})
                target = rows[i]
        self._write(rows)
        return target
