"""The war room record (openspec war-room-mode D1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator

WarRoomStatus = Literal["active", "ended"]

# The time boxes the owner can pick (D6). The store accepts any positive
# duration up to the longest; the UI offers these.
TIME_BOXES_HOURS = (24, 48, 72, 168)
MAX_TIME_BOX = timedelta(hours=max(TIME_BOXES_HOURS))
MAX_OUTCOME_CHARS = 200


class WarRoomError(ValueError):
    """A declaration or end the rules refuse (one active, bad input)."""


class WarRoom(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    tenant_id: str
    project: str
    outcome: str
    ends_at: datetime
    status: WarRoomStatus = "active"
    declared_by: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime | None = None
    end_reason: str | None = None
    # Sweep bookkeeping (chunk 3, migration 0039): each trigger fires once.
    last_digest_at: datetime | None = None
    last_replan_at: datetime | None = None

    @field_validator("outcome")
    @classmethod
    def _one_line_outcome(cls, v: str) -> str:
        line = " ".join(v.split())
        if not line:
            raise ValueError("a war room needs a one-line outcome")
        if len(line) > MAX_OUTCOME_CHARS:
            raise ValueError(f"keep the outcome to one line ({MAX_OUTCOME_CHARS} characters)")
        return line

    def is_live(self, now: datetime | None = None) -> bool:
        """Active and inside its time box (D1): expiry needs no sweep."""
        now = now or datetime.now(UTC)
        return self.status == "active" and self.ends_at > now


def time_box_end(hours: float, now: datetime | None = None) -> datetime:
    """When a war room declared now with ``hours`` ends; refuses a bad box."""
    if hours <= 0:
        raise WarRoomError("the time box must be positive")
    box = timedelta(hours=hours)
    if box > MAX_TIME_BOX:
        raise WarRoomError(f"the longest time box is {max(TIME_BOXES_HOURS)} hours")
    return (now or datetime.now(UTC)) + box
