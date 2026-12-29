"""Retro records (company-knowledge K-4).

A retro is written once per sprint window by the terminal close path. While
it cannot be written it is ``pending`` with a count of failed attempts; after
:data:`MAX_RETRIES` failed retries it is ``unverified``. A ``written`` retro is
frozen: nothing later rewrites it. Late feedback, late fulfillments and
corrections are :class:`Addendum` rows linked to it, one per source revision.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field

#: Failed retries after the first attempt before a retro reads unverified.
MAX_RETRIES = 3
#: Lesson candidates kept per seat.
MAX_LESSONS_PER_SEAT = 5

RetroStatus = Literal["written", "pending", "unverified"]
AddendumKind = Literal["owner_answer", "fulfillment", "correction"]


class RetroLine(BaseModel):
    """One retro line. Every line cites at least one receipt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    receipt_ids: list[str]


class LessonCandidate(BaseModel):
    """A deterministic lesson candidate for one seat and cause."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seat: str
    cause: str
    text: str
    count: int
    receipt_ids: list[str]


class RetroScope(BaseModel):
    """Who a retro belongs to: canonical tenant, project and generation, and
    the sprint decision and window."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    project_id: str
    project: str
    generation: int
    decision_id: str
    window_start: datetime

    @property
    def retro_id(self) -> str:
        return retro_id(
            self.tenant_id, self.project_id, self.generation, self.decision_id, self.window_start
        )


class Retro(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    tenant_id: str
    project_id: str
    project: str
    generation: int
    decision_id: str
    window_start: datetime
    terminal_receipt_id: str
    status: RetroStatus
    attempts: int = 0
    lines: list[RetroLine] = Field(default_factory=list)
    lessons: list[LessonCandidate] = Field(default_factory=list)
    drift: dict[str, object] = Field(default_factory=dict)
    # Input source -> "read" | "unverified" | "not_applicable".
    inputs: dict[str, str] = Field(default_factory=dict)
    # The owner answer revision the retro already includes, if any.
    owner_answer_revision: str | None = None
    last_error: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    written_at: datetime | None = None

    @property
    def scope(self) -> RetroScope:
        return RetroScope(
            tenant_id=self.tenant_id,
            project_id=self.project_id,
            project=self.project,
            generation=self.generation,
            decision_id=self.decision_id,
            window_start=self.window_start,
        )


class Addendum(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    retro_id: str
    tenant_id: str
    project_id: str
    source_kind: AddendumKind
    source_ref: str
    source_revision: str
    lines: list[RetroLine] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat()


def retro_id(
    tenant_id: str, project_id: str, generation: int, decision_id: str, window_start: datetime
) -> str:
    key = f"minions:retro:{tenant_id}:{project_id}:{generation}:{decision_id}:{_iso(window_start)}"
    return str(uuid5(NAMESPACE_URL, key))


def answer_revision(question_id: object, answered_at: datetime) -> str:
    """The canonical revision of one owner answer: its question and its
    answer time. The close hook and the scheduler both use this, so a stored
    addendum is matched to the exact answer it applied."""
    when = answered_at.astimezone(UTC).isoformat()
    return str(uuid5(NAMESPACE_URL, f"minions:retro-answer:{question_id}:{when}"))


def addendum_id(retro: str, kind: str, ref: str, revision: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"minions:retro-addendum:{retro}:{kind}:{ref}:{revision}"))
