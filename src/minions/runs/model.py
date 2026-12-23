"""Run records (openspec run-records): one record per unit of work.

A run's state is always explicit. ``waiting`` says what it waits on, ``failed``
carries a typed failure that names the step, and a finished run has a finish
time. The model enforces the same rules as the table's CHECK constraints
(migration 0046), so a bad run is refused before it reaches the database.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

RunKind = Literal[
    "job", "analysis", "plan", "direction", "sprint_task", "pr", "review", "merge", "summary",
    "other",
]  # fmt: skip
RunState = Literal["queued", "running", "waiting", "succeeded", "failed", "cancelled"]
FailureKind = Literal["machinery", "work", "policy"]
WaitKind = Literal["owner_answer", "owner_approval", "ci", "review", "retry_at", "run", "external"]
EventStatus = Literal[
    "started", "done", "retried", "adjusted", "waiting", "resumed", "failed", "note"
]  # fmt: skip

TERMINAL: frozenset[str] = frozenset({"succeeded", "failed", "cancelled"})
LIVE: frozenset[str] = frozenset({"queued", "running", "waiting"})
MAX_EVIDENCE_CHARS = 4000


def _now() -> datetime:
    return datetime.now(tz=UTC)


class WaitingOn(BaseModel):
    kind: WaitKind
    ref: str | None = None  # question id, decision id, PR number, run id, ISO time
    summary: str = Field(min_length=1, max_length=200)  # "QA review on PR #12"
    since: datetime = Field(default_factory=_now)


class Failure(BaseModel):
    """What went wrong: where (``step``), whose problem (``kind``), and the proof.

    ``machinery``: our side broke (parse, provider, timeout, outage); the system
    retries it and it never becomes the owner's task. ``work``: the work itself
    failed (tests fail, review requests changes). ``policy``: a gate or a
    permission refused.
    """

    step: str = Field(min_length=1, max_length=120)
    kind: FailureKind
    summary: str = Field(min_length=1, max_length=300)
    evidence: str = ""
    at: datetime = Field(default_factory=_now)
    attempt: int = Field(default=1, ge=1)

    @field_validator("evidence")
    @classmethod
    def _cap_and_redact(cls, v: str) -> str:
        from minions.jobs.redact import redact

        v = redact(v or "")
        return v if len(v) <= MAX_EVIDENCE_CHARS else v[: MAX_EVIDENCE_CHARS - 1] + "…"


class Run(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    tenant_id: str
    project: str | None = None
    kind: RunKind
    parent_id: UUID | None = None
    subject: dict[str, Any] = Field(default_factory=dict)
    title: str = Field(min_length=1, max_length=200)
    actor: str | None = None
    state: RunState = "queued"
    waiting_on: WaitingOn | None = None
    failure: Failure | None = None
    attempts: int = Field(default=0, ge=0)
    heartbeat_at: datetime | None = None
    # Writer stamps (One Source of Truth PR 1, design D3): which fleet wrote
    # this record, from which deployment commit, into which database. The
    # stores fill them on first save (migration 0051); None on records
    # written before the stamps existed.
    writer_fleet: str | None = None
    writer_commit: str | None = None
    writer_db: str | None = None
    created_at: datetime = Field(default_factory=_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = Field(default_factory=_now)

    @model_validator(mode="after")
    def _explicit_state(self) -> Run:
        if self.state == "waiting" and self.waiting_on is None:
            raise ValueError("a waiting run must say what it waits on")
        if self.state == "failed" and self.failure is None:
            raise ValueError("a failed run must record its failure")
        if self.state in TERMINAL and self.finished_at is None:
            raise ValueError("a finished run must record when it finished")
        return self


class RunEvent(BaseModel):
    run_id: UUID
    tenant_id: str
    at: datetime = Field(default_factory=_now)
    step: str = Field(min_length=1, max_length=120)
    status: EventStatus
    detail: dict[str, Any] = Field(default_factory=dict)
