"""One typed stage receipt (throughput-value T-1b, #751).

A receipt records one authoritative event in an order's chain: the time the
event's own source gives for it (``source_time``), kept apart from the time
this system saw it (``observed_at``). The receipt's identity is the event's
own: tenant, order, kind, reference, status and source time. A repeated
observation of the same event is the same receipt, while a new status or a
new retry is a new one. The order is part of the identity so that one PR
shared by two orders gives each order its own receipt and neither chain
borrows the other's. Receipts are append-only.

Only an aware ``source_time`` is accepted: a naive or missing time is never
guessed into a timezone, and an event without its own time gets no receipt
(the stage then reads ``unknown``).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

#: The stage events a receipt can record, in chain order.
StageKind = Literal[
    "approved",  # the decision was approved (the approval transition's own time)
    "claimed",  # this exact order was claimed for an attempt
    "attempt_started",
    "attempt_finished",  # status says how: opened, retryable, failed, held, ...
    "pr_opened",  # GitHub's created_at for the order's PR
    "review_ready",  # the PR head reviewed for merge
    "merged",  # GitHub's merged_at, with the merge commit
    "deployed",  # the provider's deploy time for the merge commit
]
KINDS: tuple[str, ...] = StageKind.__args__  # type: ignore[attr-defined]

#: Where the source time comes from. Never "observed": an observation is
#: ``observed_at``, not an event time.
Source = Literal["approval", "job_table", "engineer_run", "github", "provider"]
SOURCES: tuple[str, ...] = Source.__args__  # type: ignore[attr-defined]


def _aware(v: datetime | None, name: str) -> datetime | None:
    if v is None:
        return None
    if v.tzinfo is None or v.utcoffset() is None:
        raise ValueError(f"{name} must carry its timezone")
    return v


def idempotency_key(
    tenant_id: str, order_id: str, kind: str, reference: str, status: str, source_time: datetime
) -> str:
    """The event's own identity for one order: never the time it was observed."""
    raw = "\x1f".join(
        (tenant_id, order_id, kind, reference, status, source_time.astimezone(UTC).isoformat())
    )
    return hashlib.sha256(raw.encode()).hexdigest()


class StageReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    project: str
    generation: int | None = None
    decision_id: str
    approved_revision: str | None = None
    order_id: str
    order_revision: str | None = None
    attempt_id: str | None = None
    repo: str | None = None
    pr_number: int | None = None
    head_sha: str | None = None
    merge_sha: str | None = None
    environment: str | None = None
    kind: StageKind
    status: str
    source_time: datetime
    observed_at: datetime
    source: Source
    #: What the event is about, in the source's own terms (a PR as
    #: ``owner/repo#n``, a job id, a deploy id). Never free text.
    reference: str

    @field_validator("source_time", "observed_at")
    @classmethod
    def _tz(cls, v: datetime) -> datetime:
        out = _aware(v, "time")
        assert out is not None
        return out

    @field_validator("tenant_id", "project", "decision_id", "order_id", "status", "reference")
    @classmethod
    def _present(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be empty")
        return v

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str | None) -> str | None:
        return v.strip().lower().removesuffix(".git") if v else None

    @model_validator(mode="after")
    def _pr(self) -> StageReceipt:
        if self.pr_number is not None and (self.pr_number < 1 or not self.repo):
            raise ValueError("a PR number needs its repository")
        if self.generation is not None and self.generation < 1:
            raise ValueError("generation starts at 1")
        return self

    @property
    def idempotency_key(self) -> str:
        return idempotency_key(
            self.tenant_id, self.order_id, self.kind, self.reference, self.status,
            self.source_time,
        )  # fmt: skip

    @property
    def id(self) -> str:
        return str(uuid5(NAMESPACE_URL, f"minions:stage-receipt:{self.idempotency_key}"))
