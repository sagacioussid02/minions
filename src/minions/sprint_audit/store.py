"""Sprint audit records: the JSON store and the shared interface.

Insert only. A sprint is audited once per rules version; a second insert of
the same (tenant, decision, rules version) returns the row already stored, so
a sweep that runs twice writes one verdict.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from minions.sprint_audit.rules import RULES_VERSION, SprintAudit, Verdict

ClosedBy = Literal["all_tasks_ended", "next_plan_approved", "window_ended"]


class StoredAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    tenant_id: str
    project: str
    decision_id: str
    sprint_number: int | None = None
    verdict: Verdict
    reasons: list[dict[str, Any]]
    prs: list[dict[str, Any]]
    # delivery-floor-owner-feedback D7: per KPI named by a shipped order,
    # {"kpi", "start", "start_day", "latest", "latest_day"} — the value at
    # window start and the latest value. Empty for audits before this
    # change and for sprints whose shipped orders named no KPI.
    kpi_changes: list[dict[str, Any]] = Field(default_factory=list)
    closed_by: ClosedBy
    rules_version: str = RULES_VERSION
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))

    @classmethod
    def of(
        cls,
        audit: SprintAudit,
        *,
        tenant_id: str,
        project: str,
        decision_id: str,
        sprint_number: int | None,
        closed_by: ClosedBy,
        now: datetime | None = None,
        kpi_changes: list[dict[str, Any]] | None = None,
    ) -> StoredAudit:
        return cls(
            tenant_id=tenant_id,
            project=project,
            decision_id=decision_id,
            sprint_number=sprint_number,
            verdict=audit.verdict,
            reasons=[{**asdict(r), "prs": list(r.prs)} for r in audit.reasons],
            prs=[{**asdict(p), "classes": list(p.classes)} for p in audit.prs],
            kpi_changes=list(kpi_changes or []),
            closed_by=closed_by,
            created_at=now or datetime.now(tz=UTC),
        )


class SprintAuditStoreLike(Protocol):
    def insert(self, audit: StoredAudit) -> StoredAudit: ...

    def for_decision(
        self, tenant_id: str, decision_id: str, rules_version: str = RULES_VERSION
    ) -> StoredAudit | None: ...

    def latest(self, tenant_id: str, project: str) -> StoredAudit | None: ...


class SprintAuditStore:
    """JSON file backend for dev and tests."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> list[StoredAudit]:
        if not self.path.exists():
            return []
        return [StoredAudit.model_validate(r) for r in json.loads(self.path.read_text())]

    def _write(self, rows: list[StoredAudit]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = [r.model_dump(mode="json") for r in rows]
        self.path.write_text(json.dumps(data, indent=2))

    def insert(self, audit: StoredAudit) -> StoredAudit:
        with self._lock:
            rows = self._load()
            for r in rows:
                if (r.tenant_id, r.decision_id, r.rules_version) == (
                    audit.tenant_id,
                    audit.decision_id,
                    audit.rules_version,
                ):
                    return r
            rows.append(audit)
            self._write(rows)
            return audit

    def for_decision(
        self, tenant_id: str, decision_id: str, rules_version: str = RULES_VERSION
    ) -> StoredAudit | None:
        return next(
            (
                r
                for r in self._load()
                if r.tenant_id == tenant_id
                and r.decision_id == decision_id
                and r.rules_version == rules_version
            ),
            None,
        )

    def latest(self, tenant_id: str, project: str) -> StoredAudit | None:
        rows = [r for r in self._load() if r.tenant_id == tenant_id and r.project == project]
        return max(rows, key=lambda r: r.created_at, default=None)
