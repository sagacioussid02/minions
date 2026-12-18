"""The shape of a project's direction, and the limits it must keep.

Ten sprints is a project's "quarter", whatever a sprint's length: hours, days
or weeks. So a direction names sprints by number and never carries a date or
an estimated completion time (the honesty rule).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

HORIZON_SPRINTS = 10
MILESTONES = 3
CONCRETE_SPRINTS = 2
MAX_VISION_SENTENCES = 3
MAX_VISION_CHARS = 600

DirectionStatus = Literal["draft", "proposed", "approved", "superseded"]
ItemKind = Literal["feature", "bug", "tech_debt", "docs", "security", "devops"]

# A date or a calendar promise: ISO dates, "Jan 5", "5 January", "Q1 2027",
# "by March", "in 3 weeks". Sprints are numbers; time is not promised.
_DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b"
    r"|\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b"
    r"|\bq[1-4]\s*'?\d{2,4}\b"
    r"|\bby\s+(?:january|february|march|april|may|june|july|august|september|october|"
    r"november|december|next\s+(?:week|month|quarter|year))\b"
    r"|\bin\s+\d+\s+(?:days?|weeks?|months?)\b",
    re.IGNORECASE,
)


def has_date(text: str) -> bool:
    """Whether ``text`` names a date or a calendar promise (sprints are numbers)."""
    return _DATE.search(text) is not None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Goal(_Strict):
    text: str = Field(min_length=1, max_length=200)
    check: str = Field(min_length=1, max_length=200)  # how we will know


class Milestone(_Strict):
    name: str = Field(min_length=1, max_length=60)
    theme: str = Field(min_length=1, max_length=200)
    sprints: tuple[int, int]  # relative, 1-based, inclusive
    outcomes: list[str] = Field(default_factory=list, max_length=5)


class SprintItem(_Strict):
    title: str = Field(min_length=1, max_length=120)
    kind: ItemKind = "feature"
    milestone: str


class ConcreteSprint(_Strict):
    sprint: int  # relative: 1 or 2
    items: list[SprintItem] = Field(min_length=1, max_length=8)


class Assumption(_Strict):
    text: str = Field(min_length=1, max_length=300)
    from_question: str | None = None  # question id whose default this is


class ProjectDirection(_Strict):
    starts_at_sprint: int = Field(ge=0)
    vision: str = Field(min_length=1, max_length=MAX_VISION_CHARS)
    goals: list[Goal] = Field(min_length=2, max_length=4)
    milestones: list[Milestone] = Field(min_length=MILESTONES, max_length=MILESTONES)
    next_sprints: list[ConcreteSprint] = Field(
        min_length=CONCRETE_SPRINTS, max_length=CONCRETE_SPRINTS
    )
    assumptions: list[Assumption] = Field(default_factory=list, max_length=10)
    based_on: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _limits(self) -> ProjectDirection:
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", self.vision.strip()) if s]
        if len(sentences) > MAX_VISION_SENTENCES:
            raise ValueError(f"the vision is {len(sentences)} sentences; at most 3")
        expected = 1
        for m in self.milestones:
            lo, hi = m.sprints
            if lo != expected or hi < lo:
                raise ValueError("milestones must cover sprints 1 to 10 in order, with no gaps")
            expected = hi + 1
        if expected != HORIZON_SPRINTS + 1:
            raise ValueError("milestones must cover sprints 1 to 10 in order, with no gaps")
        names = {m.name for m in self.milestones}
        if len(names) != MILESTONES:
            raise ValueError("milestone names must be distinct")
        if [s.sprint for s in self.next_sprints] != [1, 2]:
            raise ValueError("next_sprints must be sprints 1 and 2")
        for s in self.next_sprints:
            for item in s.items:
                if item.milestone not in names:
                    raise ValueError(f"item {item.title!r} names an unknown milestone")
        for text in self.texts():
            if _DATE.search(text):
                raise ValueError(f"a direction names sprints, not dates: {text[:80]!r}")
        return self

    def texts(self) -> list[str]:
        """Every free-text field, for the date check and grounding checks."""
        out = [self.vision]
        out += [t for g in self.goals for t in (g.text, g.check)]
        for m in self.milestones:
            out += [m.name, m.theme, *m.outcomes]
        out += [i.title for s in self.next_sprints for i in s.items]
        out += [a.text for a in self.assumptions]
        return out

    def milestone_for(self, absolute_sprint: int) -> Milestone | None:
        """The milestone an absolute sprint number falls in, if inside the horizon."""
        rel = absolute_sprint - self.starts_at_sprint + 1
        for m in self.milestones:
            if m.sprints[0] <= rel <= m.sprints[1]:
                return m
        return None

    @property
    def replan_at_sprint(self) -> int:
        return self.starts_at_sprint + HORIZON_SPRINTS


class DirectionRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    tenant_id: str
    project: str
    version: int = Field(ge=1)
    status: DirectionStatus = "draft"
    body: ProjectDirection
    decision_id: UUID | None = None
    meeting_run_id: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    approved_at: datetime | None = None
    superseded_at: datetime | None = None
