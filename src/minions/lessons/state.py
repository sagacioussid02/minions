"""Lesson state: presented, cited, applied, verified (company-knowledge K-5, #750).

A lesson is one record of agent learning. K-5 adds what happened to it, as
append-only events, each bound to one exact **scope**:

    tenant, project (canonical id), generation, seat, lesson id, lesson version

so a lesson from one project never reaches another project's prompt, even
with the same name, and a re-enrolled project (a new generation) starts clean.
The lesson version is a SHA-256 of what the lesson says (kind, seat and fact)
and of where it came from (its source type and source id): a reworded lesson,
or one whose provenance changed, is a new version and earns nothing from the
old one's use, including never-decay protection.

**No scope from a name.** Stored lessons carry only a display project name
today. A scope is built only from a *persisted* binding recorded with the
lesson (its lesson id and version, tenant, canonical project, generation and
seat) that belongs to exactly that lesson and matches what the caller
expects; a legacy, name-only lesson has no binding and gets no scope, so it
can never be stamped into today's project or generation, and another
lesson's binding is never accepted.

The four states, each a separate event and never inferred from another:

- ``presented``: shown in one prompt, stamped with its run and decision;
- ``cited``: named by an order's evidence lessons, in the plan that the same
  run's prompt produced, at the order's exact revision;
- ``applied``: that same order (same decision, run and order revision)
  changed what was done, shown by a planned criterion or a named check;
- ``verified``: that change met its check, shown by a check's receipt, a
  terminal outcome or the owner's answered feedback.

Being presented is not use, and a citation is not application. ``status``
reads the events of one scope and reports a step whose prerequisite is
missing, or whose causal keys do not match its prerequisite's, as invalid,
never as progress. A valid chain is not disturbed by an invalid one.

**Decay.** A lesson not presented during three distinct terminal sprint
closes of its project and generation decays (``decays``). Owner-stated
constraints and safety lessons never decay. Unknown close history is not
decay. Decaying supersedes; nothing is deleted. Never decaying is not
immortality: a corrected or superseded lesson is inactive (``active``).

**The run is the presenting run.** ``run_id`` is the planner run whose prompt
presented the lesson, not the run that executed the order. When the store
and producers land, ``applied`` and ``verified`` must also join T-2's full
approved plan revision and authorization epoch and the concrete execution
attempt and terminal receipt of the order; the helper's four-key chain
(decision, presenting run, order, order revision) does not claim that the
planning run executed a named check.

This module only computes. Writing the events, the producers, the persisted
binding (and checking it against a trusted store and the lesson's source
receipt) and the decay sweep come in later K-5 steps, and nothing emits
``applied`` or ``verified`` before T-2's frozen order identity exists.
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

#: Distinct terminal closes without a presentation before a lesson decays.
DECAY_SPRINTS = 3

#: Sources whose lessons are the owner's own words: never decay.
#: ``question_override`` is the owner's correction of the crew; a
#: ``question_decision`` is the PO's pattern and is not owner-stated.
OWNER_SOURCES: frozenset[str] = frozenset(
    {"question_override", "owner_feedback", "owner_direction"}
)
#: Themes that mark a safety lesson: never decay.
SAFETY_THEMES: frozenset[str] = frozenset({"safety", "security"})

#: The evidence each state may name. Application and verification are
#: different proofs: a planned criterion or a named check shows what was
#: done; only a check's receipt, a terminal outcome or the owner's answered
#: feedback shows that it worked.
APPLIED_EVIDENCE: frozenset[str] = frozenset({"criterion", "check"})
VERIFIED_EVIDENCE: frozenset[str] = frozenset({"check_receipt", "outcome", "owner_feedback"})

#: How far an event's own time may run ahead of when it was seen.
CLOCK_SKEW = timedelta(minutes=5)

_SEAT = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REF_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/#-]{0,255}$")


def _sha256(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _seat(role: str) -> str:
    return role.strip().lower().replace("-", "_").replace(" ", "_")


def _strict_generation(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("generation must be an integer")
    if v < 1:
        raise ValueError("generation starts at 1")
    return v


def _digest(v: object, what: str) -> str:
    if not isinstance(v, str) or not _SHA256.fullmatch(v):
        raise ValueError(f"{what} must be a lower-case SHA-256 digest")
    return v


def lesson_version(record: AgentLearningRecord) -> str:
    """What the lesson says and where it came from, as a digest: kind, seat,
    fact, source type and source id. A change of provenance is a new
    version (Dot, #774 round 2 item 3)."""
    fact = record.fact.replace("\r\n", "\n").strip()
    return _sha256(
        {
            "v": 2,
            "kind": record.kind,
            "seat": _seat(record.role),
            "fact": fact,
            "source_type": record.source_type.strip(),
            "source_id": record.source_id.strip(),
        }
    )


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

    @field_validator("lesson_version", mode="before")
    @classmethod
    def _version(cls, v: object) -> str:
        return _digest(v, "a lesson version")

    @field_validator("seat")
    @classmethod
    def _seat_name(cls, v: str) -> str:
        out = _seat(v)
        if not _SEAT.fullmatch(out):
            raise ValueError(f"not a seat: {v!r}")
        return out

    @field_validator("generation", mode="before")
    @classmethod
    def _generation(cls, v: object) -> int:
        return _strict_generation(v)


class LessonBinding(BaseModel):
    """The canonical binding persisted with one lesson when it was recorded:
    which lesson (id and version, so its source too) and where it belongs.
    Legacy lessons have none. Make one with ``bind``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lesson_id: str
    lesson_version: str
    tenant_id: str
    project_id: str
    generation: int
    seat: str

    @field_validator("tenant_id", "project_id", "lesson_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        return str(UUID(str(v).strip()))

    @field_validator("lesson_version", mode="before")
    @classmethod
    def _version(cls, v: object) -> str:
        return _digest(v, "a lesson version")

    @field_validator("generation", mode="before")
    @classmethod
    def _generation(cls, v: object) -> int:
        return _strict_generation(v)

    @field_validator("seat")
    @classmethod
    def _seat_name(cls, v: str) -> str:
        return _seat(v)


def bind(
    record: AgentLearningRecord, *, tenant_id: str, project_id: str, generation: int
) -> LessonBinding:
    """The binding to persist with a lesson at the moment it is recorded."""
    return LessonBinding(
        lesson_id=str(record.id),
        lesson_version=lesson_version(record),
        tenant_id=tenant_id,
        project_id=project_id,
        generation=generation,
        seat=record.role,
    )


class UnboundLessonError(ValueError):
    """A lesson with no persisted canonical binding, or a binding that is
    not the one expected."""


def scope_for(
    record: AgentLearningRecord,
    stored: LessonBinding | None,
    *,
    tenant_id: str,
    project_id: str,
    generation: int,
) -> LessonScope:
    """The scope of one stored lesson, from its persisted binding only.

    The caller says which tenant, project and generation it expects; the
    binding stored with the lesson must be exactly that. A legacy lesson
    (no binding) or one bound elsewhere is refused, never re-bound."""
    if stored is None:
        raise UnboundLessonError("a lesson with no persisted binding has no scope")
    if stored.lesson_id != str(record.id):
        raise UnboundLessonError("the binding belongs to another lesson")
    if stored.lesson_version != lesson_version(record):
        raise UnboundLessonError("the lesson changed (wording or provenance) since it was bound")
    expected = (str(UUID(str(tenant_id))), str(UUID(str(project_id))), generation)
    if (stored.tenant_id, stored.project_id, stored.generation) != expected:
        raise UnboundLessonError("the lesson is bound to another tenant, project or generation")
    if stored.seat != _seat(record.role):
        raise UnboundLessonError("the lesson is bound to another seat")
    return LessonScope(
        tenant_id=stored.tenant_id,
        project_id=stored.project_id,
        generation=stored.generation,
        seat=stored.seat,
        lesson_id=stored.lesson_id,
        lesson_version=stored.lesson_version,
    )


def active(record: AgentLearningRecord, *, now: datetime) -> bool:
    """Not superseded (corrected or decayed) and not expired."""
    if record.superseded_by is not None:
        return False
    return record.expires_at is None or record.expires_at > now


def visible(
    lesson: LessonScope,
    record: AgentLearningRecord,
    *,
    tenant_id: str,
    project_id: str,
    generation: int,
    seat: str,
    now: datetime,
) -> bool:
    """Whether a lesson may be shown in this seat's prompt for this project:
    same tenant, canonical project, generation and seat, the same version as
    the record now says, and still active. Never by name."""
    return (
        lesson.tenant_id == str(UUID(str(tenant_id)))
        and lesson.project_id == str(UUID(str(project_id)))
        and lesson.generation == generation
        and lesson.seat == _seat(seat)
        and lesson.lesson_id == str(record.id)
        and lesson.lesson_version == lesson_version(record)
        and active(record, now=now)
    )


#: What each state must name beyond its scope, decision and run.
_NEEDS: dict[str, tuple[str, ...]] = {
    "presented": (),
    "cited": ("order_id", "order_revision"),
    "applied": ("order_id", "order_revision", "evidence"),
    "verified": ("order_id", "order_revision", "evidence"),
}


class LessonEvent(BaseModel):
    """One append-only event in a lesson's state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: LessonScope
    state: LessonState
    decision_id: str
    #: The run whose prompt presented the lesson. Every later state names
    #: the same run, so a retry or replan under one decision is not the
    #: prompt that presented it.
    run_id: str
    order_id: str | None = None
    #: The order's frozen revision (T-2). Required from citation on.
    order_revision: str | None = None
    #: A typed reference ``<kind>:<id>``, the kind closed per state.
    evidence: str | None = None
    source_time: datetime
    observed_at: datetime

    @field_validator("decision_id", "run_id", "order_id")
    @classmethod
    def _ids(cls, v: str | None) -> str | None:
        return None if v is None else canonical_id(v)

    @field_validator("order_revision", mode="before")
    @classmethod
    def _revision(cls, v: object) -> str | None:
        return None if v is None else _digest(v, "an order revision")

    @field_validator("evidence")
    @classmethod
    def _evidence(cls, v: str | None) -> str | None:
        if v is None:
            return None
        kind, sep, ref = v.strip().partition(":")
        if not sep or not _REF_ID.fullmatch(ref.strip()):
            raise ValueError("evidence must be a typed reference <kind>:<id>")
        return f"{kind}:{ref.strip()}"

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
        if self.state == "presented" and (
            self.order_id is not None or self.order_revision is not None or self.evidence
        ):
            raise ValueError("a presentation is to a prompt, not an order")
        if self.state == "cited" and self.evidence is not None:
            raise ValueError("a citation carries no evidence")
        allowed = {"applied": APPLIED_EVIDENCE, "verified": VERIFIED_EVIDENCE}.get(self.state)
        if allowed is not None and str(self.evidence).split(":", 1)[0] not in allowed:
            raise ValueError(f"{self.state} evidence must be one of {sorted(allowed)}")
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
            "order_revision": self.order_revision,
            "evidence": self.evidence,
            "source_time": self.source_time.astimezone(UTC).isoformat(),
        }

    @property
    def idempotency_key(self) -> str:
        return _sha256(self.identity())


#: One causal chain: the prompt that presented the lesson and the order at
#: its exact revision.
Chain = tuple[str, str, str, str]  # decision, run, order, order revision


@dataclass
class LessonStatus:
    """One lesson's state as read from its events, bound to its scope."""

    scope: LessonScope
    presented_in: set[tuple[str, str]] = field(default_factory=set)  # (decision, run)
    last_presented: datetime | None = None
    cited: set[Chain] = field(default_factory=set)
    applied: set[Chain] = field(default_factory=set)
    verified: set[Chain] = field(default_factory=set)
    invalid: list[str] = field(default_factory=list)

    @property
    def furthest(self) -> LessonState | None:
        if self.verified:
            return "verified"
        if self.applied:
            return "applied"
        if self.cited:
            return "cited"
        if self.presented_in:
            return "presented"
        return None


def status(scope: LessonScope, events: Iterable[LessonEvent]) -> LessonStatus:
    """Read one lesson's events. Events of another scope are ignored. A step
    counts only when its prerequisite exists with exactly the same causal
    keys; otherwise it is listed as invalid."""
    mine = sorted(
        (e for e in events if e.scope == scope),
        key=lambda e: (e.source_time, STATES.index(e.state)),
    )
    out = LessonStatus(scope=scope)
    for e in mine:
        if e.state == "presented":
            out.presented_in.add((e.decision_id, e.run_id))
            if out.last_presented is None or e.source_time > out.last_presented:
                out.last_presented = e.source_time
            continue
        chain: Chain = (e.decision_id, e.run_id, str(e.order_id), str(e.order_revision))
        if e.state == "cited":
            if (e.decision_id, e.run_id) not in out.presented_in:
                out.invalid.append(f"cited by {e.order_id} but its prompt never presented it")
            else:
                out.cited.add(chain)
        elif e.state == "applied":
            if chain not in out.cited:
                out.invalid.append(f"applied by {e.order_id} without that order's citation")
            else:
                out.applied.add(chain)
        elif chain not in out.applied:
            out.invalid.append(f"verified by {e.order_id} without that order's application")
        else:
            out.verified.add(chain)
    return out


def never_decays(record: AgentLearningRecord) -> bool:
    """Owner-stated constraints and safety lessons."""
    if record.source_type in OWNER_SOURCES:
        return True
    themes = {" ".join(t.split()).lower() for t in record.themes}
    return bool(SAFETY_THEMES & themes)


class TerminalClose(BaseModel):
    """One terminal sprint close (K-4 receipt), pinned to its tenant,
    canonical project and generation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    project_id: str
    generation: int
    close_id: str
    closed_at: datetime

    @field_validator("tenant_id", "project_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        return str(UUID(str(v).strip()))

    @field_validator("close_id")
    @classmethod
    def _close(cls, v: str) -> str:
        return canonical_id(v)

    @field_validator("generation", mode="before")
    @classmethod
    def _generation(cls, v: object) -> int:
        return _strict_generation(v)

    @field_validator("closed_at")
    @classmethod
    def _tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.utcoffset() is None:
            raise ValueError("a time must carry its timezone")
        return v


def decays(
    record: AgentLearningRecord,
    scope: LessonScope,
    lesson: LessonStatus,
    closes: Sequence[TerminalClose] | None,
    *,
    now: datetime,
) -> bool:
    """Whether a lesson decays: ``DECAY_SPRINTS`` distinct terminal closes of
    its project's generation have passed since its last presentation (or its
    creation, if never presented). ``closes`` is None when the close history
    cannot be read: that is not decay. Closes of another tenant, project or
    generation, or in the future, never count.

    The status must be this lesson's, read for this scope, and the scope
    must be this record at its current version: a mismatch is refused, so
    no lesson consumes another's history (Dot, #774 round 2 item 2)."""
    if lesson.scope != scope:
        raise UnboundLessonError("the status was read for another lesson or scope")
    if scope.lesson_id != str(record.id) or scope.lesson_version != lesson_version(record):
        raise UnboundLessonError("the scope is not this lesson at its current version")
    if never_decays(record) or not active(record, now=now) or closes is None:
        return False
    since = lesson.last_presented or record.created_at
    if since.tzinfo is None:
        raise ValueError("a time must carry its timezone")
    counted = {
        c.close_id
        for c in closes
        if (c.tenant_id, c.project_id, c.generation)
        == (scope.tenant_id, scope.project_id, scope.generation)
        and since < c.closed_at <= now
    }
    return len(counted) >= DECAY_SPRINTS
