"""Incident records (openspec self-healing-ops D3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

Severity = Literal["medium", "high", "critical"]
Status = Literal["open", "diagnosing", "fix_proposed", "resolved"]
Resolution = Literal["fixed", "stopped_occurring"]

SEVERITY_RANK: dict[str, int] = {"medium": 1, "high": 2, "critical": 3}


def worse(a: Severity, b: Severity) -> Severity:
    return a if SEVERITY_RANK[a] >= SEVERITY_RANK[b] else b


@dataclass
class Impact:
    """One tenant project's part in an incident. Private: tenant data."""

    tenant_id: str
    project: str
    kind: str
    job_ids: list[str]
    sample_error: str
    first_seen: datetime
    last_seen: datetime


@dataclass
class Incident:
    """One failure, however many tenants and errors it spans.

    ``summary`` is the only text field that may leave the database: it is
    redacted when the incident opens. Everything about tenants lives in
    ``impacts``.
    """

    signature: str
    summary: str
    severity: Severity
    first_seen: datetime
    last_seen: datetime
    id: UUID = field(default_factory=uuid4)
    signatures: list[str] = field(default_factory=list)
    status: Status = "open"
    regression: bool = False
    issue_number: int | None = None
    issue_published: dict[str, object] | None = None  # what the issue last said (D4)
    issue_updated_at: datetime | None = None
    fix_pr: str | None = None
    lesson_id: UUID | None = None
    resolved_at: datetime | None = None
    resolution: Resolution | None = None
    impacts: list[Impact] = field(default_factory=list)
    # Set only in the sweep that reopens a resolved incident, for its email;
    # not stored. The incident's own fix and lesson are cleared at that point,
    # so a later resolution is never credited to the fix that didn't hold.
    previous_fix: str | None = None
    previous_lesson: UUID | None = None
    previous_resolution: Resolution | None = None

    @property
    def occurrences(self) -> int:
        """Distinct failing jobs across every impact. Derived, so a sweep
        that sees the same rows twice can't inflate it."""
        return len({j for i in self.impacts for j in i.job_ids})

    @property
    def tenant_count(self) -> int:
        return len({i.tenant_id for i in self.impacts})

    def has_signature(self, sig: str) -> bool:
        return sig == self.signature or sig in self.signatures
