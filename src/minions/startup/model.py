"""Startup records and operations (beta-startup-lifecycle S-1).

A project generation has one :class:`StartupRecord`: which phase it is in
and how that phase stands. Each phase it runs has one durable
:class:`StartupOperation`, shared by every trigger that could start it, with
the current claim and the one committed outcome.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

Phase = Literal["beta", "alpha", "done"]
OperationPhase = Literal["beta", "alpha"]
Status = Literal[
    "awaiting_completion",
    "queued",
    "running",
    "verified",
    "partial",
    "blocked",
    "failed",
    "superseded",
]
BlockKind = Literal["machinery", "budget", "auth_transient", "grant"]

#: Statuses that end a phase's attempt with an outcome.
OUTCOME_STATUSES: frozenset[str] = frozenset({"verified", "partial", "blocked", "failed"})


def _uuid_text(v: Any) -> str:
    return str(UUID(str(v)))


class Outcome(BaseModel):
    """What one attempt of a phase came to, committed once per operation."""

    status: Literal["verified", "partial", "blocked", "failed"]
    reason: str | None = None
    block_kind: BlockKind | None = None
    retry_at: datetime | None = None
    baseline_ref: str | None = None
    repo_sha: str | None = None
    # The next phase's intent, written in the same commit (S-3).
    successor_receipt: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _block_kind_only_when_blocked(self) -> Outcome:
        if self.status == "blocked" and self.block_kind is None:
            raise ValueError("a blocked outcome names its block kind")
        if self.status != "blocked" and self.block_kind is not None:
            raise ValueError("only a blocked outcome has a block kind")
        return self


class StartupRecord(BaseModel):
    tenant_id: str
    project_id: str
    generation: int = Field(ge=1)
    phase: Phase = "beta"
    status: Status = "awaiting_completion"
    repo_id: int | None = None
    repo_sha: str | None = None
    baseline_ref: str | None = None
    reason: str | None = None
    block_kind: BlockKind | None = None
    retry_at: datetime | None = None
    successor_receipt: dict[str, Any] | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    _norm_t = field_validator("tenant_id", "project_id", mode="before")(_uuid_text)


class StartupOperation(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    generation: int = Field(ge=1)
    phase: OperationPhase
    attempt: int = 0
    attempt_token: str | None = None
    lease_until: datetime | None = None
    committed_at: datetime | None = None
    outcome: Outcome | None = None
    receipts: list[dict[str, Any]] = Field(default_factory=list)
    budget_state: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    _norm_t = field_validator("tenant_id", "project_id", mode="before")(_uuid_text)

    @property
    def committed(self) -> bool:
        return self.committed_at is not None

    def lease_live(self, now: datetime) -> bool:
        return self.lease_until is not None and self.lease_until > now


__all__ = [
    "OUTCOME_STATUSES",
    "BlockKind",
    "OperationPhase",
    "Outcome",
    "Phase",
    "StartupOperation",
    "StartupRecord",
    "Status",
]
