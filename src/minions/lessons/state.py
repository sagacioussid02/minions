"""Lesson state: presented, cited, applied, verified (company-knowledge K-5, #750).

A lesson is one record of agent learning. K-5 adds what happened to it, as
append-only events, each bound to one exact **scope**:

    tenant, project (canonical id), generation, seat, lesson id, lesson version

so a lesson from one project never reaches another project's prompt, even
with the same name, and a re-enrolled project (a new generation) starts clean.
The lesson version is a digest of what the lesson says (kind, seat and fact):
a reworded lesson is a new version and earns nothing from the old one's use.

The four states, each a separate event and never inferred from another:

- ``presented``: shown in a prompt, stamped with the run and the decision;
- ``cited``: named by an order's evidence lessons, in a plan whose prompt
  presented it;
- ``applied``: an approved order that cites it changed what was done, shown
  by the order's acceptance criterion or check (``evidence``);
- ``verified``: that change met its check (the repeat defect did not recur,
  or the owner's feedback was answered), again with ``evidence``.

Being presented is not use, and a citation is not application. ``status``
reads the events of one scope and reports a step whose prerequisite is
missing as invalid (an application with no citation for that order, a
verification with no application, a citation the plan's prompt never
presented), never as progress.

**Decay.** A lesson not presented during three closed sprints decays
(``decays``). Owner-stated constraints and safety lessons never decay.
Decaying supersedes; nothing is deleted.

This module only computes. Writing the events, the producers and the decay
sweep come in later K-5 steps.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from minions.models.learning import AgentLearningRecord
from minions.stage_receipts.model import canonical_id

LessonState = Literal["presented", "cited", "applied", "verified"]
STATES: tuple[str, ...] = LessonState.__args__  # type: ignore[attr-defined]

#: Closed sprints without a presentation before a lesson decays.
DECAY_SPRINTS = 3

#: Sources whose lessons are the owner's own words: never decay.
OWNER_SOURCES: frozenset[str] = frozenset(
    {"question_decision", "owner_feedback", "owner_direction"}
)
#: Themes that mark a safety lesson: never decay.
SAFETY_THEMES: frozenset[str] = frozenset({"safety", "security"})

#: How far an event's own time may run ahead of when it was seen.
CLOCK_SKEW = timedelta(minutes=5)

_SEAT = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _sha256(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _seat(role: str) -> str:
    return role.strip().lower().replace("-", "_").replace(" ", "_")


def lesson_version(record: AgentLearningRecord) -> str:
    """What the lesson says, as a digest: kind, seat and fact."""
    fact = record.fact.replace("\r\n", "\n").strip()
    return _sha256({"v": 1, "kind": record.kind, "seat": _seat(record.role), "fact": fact})


class LessonScope(BaseModel):
    """The exact scope a lesson's events belong to. Every part is required."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    project_id: str
    generation: int
    seat: str
    lesson_id: str
    lesson_version: str

    @field_validator("tenant_id", "project_id", "lesson_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        return str(UUID(str(v).strip()))

    @field_validator("lesson_version")
    @classmethod
    def _version(cls, v: str) -> str:
        return canonical_id(v)

    @field_validator("seat")
    @classmethod
    def _seat_name(cls, v: str) -> str:
        out = _seat(v)
        if not _SEAT.match(out):
            raise ValueError(f"not a seat: {v!r}")
        return out

    @field_validator("generation")
    @classmethod
    def _generation(cls, v: int) -> int:
        if v < 1:
            raise ValueError("generation starts at 1")
        return v


def scope_for(
    record: AgentLearningRecord,
    *,
    tenant_id: str,
    project_id: str,
    generation: int,
    stored_tenant_id: str | None,
) -> LessonScope:
    """The scope of one stored lesson. ``stored_tenant_id`` is the tenant the
    lesson's row is stored under (the record model does not carry it), passed
    explicitly so a caller cannot forget it. A lesson with no project, or one
    stored under no tenant or another tenant, has no project scope and is
    refused."""
    if record.project is None:
        raise ValueError("a lesson with no project has no project scope")
    if stored_tenant_id is None or str(UUID(str(stored_tenant_id))) != str(UUID(str(tenant_id))):
        raise ValueError("a lesson stored under no tenant or another tenant")
    return LessonScope(
        tenant_id=tenant_id,
        project_id=project_id,
        generation=generation,
        seat=record.role,
        lesson_id=str(record.id),
        lesson_version=lesson_version(record),
    )


def visible(lesson: LessonScope, *, tenant_id: str, project_id: str, generation: int) -> bool:
    """Whether a lesson may be shown in a prompt for this project: same
    tenant, same canonical project and same generation, never by name."""
    return (
        lesson.tenant_id == str(UUID(str(tenant_id)))
        and lesson.project_id == str(UUID(str(project_id)))
        and lesson.generation == generation
    )


#: What each state must name beyond its scope.
_NEEDS: dict[str, tuple[str, ...]] = {
    "presented": ("run_id",),
    "cited": ("order_id",),
    "applied": ("order_id", "evidence"),
    "verified": ("order_id", "evidence"),
}


class LessonEvent(BaseModel):
    """One append-only event in a lesson's state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: LessonScope
    state: LessonState
    decision_id: str
    run_id: str | None = None
    order_id: str | None = None
    #: The acceptance criterion or check that shows the application or its
    #: verification, as a reference (``criterion:<order>``, ``check:<name>``).
    evidence: str | None = None
    source_time: datetime
    observed_at: datetime

    @field_validator("decision_id", "run_id", "order_id")
    @classmethod
    def _ids(cls, v: str | None) -> str | None:
        return None if v is None else canonical_id(v)

    @field_validator("evidence")
    @classmethod
    def _evidence(cls, v: str | None) -> str | None:
        if v is None:
            return None
        out = v.strip()
        if not out or ":" not in out:
            raise ValueError("evidence must be a typed reference, such as check:<name>")
        return out

    @field_validator("source_time", "observed_at")
    @classmethod
    def _tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.utcoffset() is None:
            raise ValueError("a time must carry its timezone")
        return v

    @model_validator(mode="after")
    def _typed(self) -> LessonEvent:
        for need in _NEEDS[self.state]:
            if getattr(self, need) is None:
                raise ValueError(f"{self.state} needs {need}")
        if self.state == "presented" and self.order_id is not None:
            raise ValueError("a presentation is to a prompt, not an order")
        if self.source_time > self.observed_at + CLOCK_SKEW:
            raise ValueError("an event cannot happen after it was seen")
        return self

    def identity(self) -> dict[str, object]:
        """Scope plus the event's own identity; never the observation time."""
        return {
            "v": 1,
            **self.scope.model_dump(),
            "state": self.state,
            "decision_id": self.decision_id,
            "run_id": self.run_id,
            "order_id": self.order_id,
            "evidence": self.evidence,
            "source_time": self.source_time.astimezone(UTC).isoformat(),
        }

    @property
    def idempotency_key(self) -> str:
        return _sha256(self.identity())


@dataclass
class LessonStatus:
    """One lesson's state as read from its events."""

    presented_in: set[str] = field(default_factory=set)  # decision ids
    last_presented: datetime | None = None
    cited_by: set[str] = field(default_factory=set)  # order ids
    applied_by: set[str] = field(default_factory=set)
    verified_by: set[str] = field(default_factory=set)
    invalid: list[str] = field(default_factory=list)

    @property
    def furthest(self) -> LessonState | None:
        if self.verified_by:
            return "verified"
        if self.applied_by:
            return "applied"
        if self.cited_by:
            return "cited"
        if self.presented_in:
            return "presented"
        return None


def status(scope: LessonScope, events: Iterable[LessonEvent]) -> LessonStatus:
    """Read one lesson's events. Events of another scope are ignored; a step
    whose prerequisite is missing is listed as invalid, never counted."""
    mine = sorted(
        (e for e in events if e.scope == scope),
        key=lambda e: (e.source_time, STATES.index(e.state)),
    )
    out = LessonStatus()
    cited_in: dict[str, str] = {}  # order -> decision
    for e in mine:
        if e.state == "presented":
            out.presented_in.add(e.decision_id)
            if out.last_presented is None or e.source_time > out.last_presented:
                out.last_presented = e.source_time
        elif e.state == "cited":
            if e.decision_id not in out.presented_in:
                out.invalid.append(f"cited by {e.order_id} but never presented in that plan")
                continue
            out.cited_by.add(str(e.order_id))
            cited_in[str(e.order_id)] = e.decision_id
        elif e.state == "applied":
            if e.order_id not in out.cited_by or cited_in.get(str(e.order_id)) != e.decision_id:
                out.invalid.append(f"applied by {e.order_id} without a citation by that order")
                continue
            out.applied_by.add(str(e.order_id))
        elif e.order_id not in out.applied_by:
            out.invalid.append(f"verified by {e.order_id} without an application")
        else:
            out.verified_by.add(str(e.order_id))
    return out


def never_decays(record: AgentLearningRecord) -> bool:
    """Owner-stated constraints and safety lessons."""
    if record.source_type in OWNER_SOURCES:
        return True
    return bool(SAFETY_THEMES.intersection(t.lower() for t in record.themes))


def decays(
    record: AgentLearningRecord,
    lesson: LessonStatus,
    closed_sprints: Sequence[datetime],
) -> bool:
    """Whether a lesson decays: it was not presented during the last
    ``DECAY_SPRINTS`` closed sprints of its project (counted from its last
    presentation, or from its creation if it was never presented)."""
    if never_decays(record):
        return False
    since = lesson.last_presented or record.created_at
    if since.tzinfo is None:
        raise ValueError("a time must carry its timezone")
    closed_after = [c for c in closed_sprints if c > since]
    return len(closed_after) >= DECAY_SPRINTS
