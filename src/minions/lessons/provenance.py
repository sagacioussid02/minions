"""Trusted lesson bindings and scoped closes (company-knowledge K-5, step 2, #750).

Step 1 (``state``) made a lesson's scope come only from a *persisted*
binding. This step says where a binding may come from, and it is never the
caller's word:

**A binding comes from the lesson's source receipt.** Today the only source
K-5 binds is a written K-4 retro (``knowledge_retros``) and one of its lesson
candidates. The tenant, canonical project and generation are copied from that
retro row, never from the caller; the seat and the fact must be the
candidate's, and the lesson's source id must name that retro and candidate.
A lesson recorded from anything else (a legacy name-only lesson, an incident
lesson, a question pattern) has no trusted source here and gets no binding,
so it is never stamped into a project's prompt by K-5.

**Labels are not authority.** Whether a lesson may decay follows from the
verified source kind alone. A retro candidate is the crew's own pattern, so
its protection is ``standard``. A record whose own labels claim owner-stated
or safety protection (``state.never_decays``) that its source does not give
is refused, not bound: the label is neither trusted nor silently dropped.
Owner-stated and safety sources get their bindings in a later step, from their
own receipts.

**Closes come from K-4's scoped terminal receipts.** A close counts toward
decay only when a retro of exactly the lesson's tenant, canonical project and
generation names a terminal receipt, and that receipt (``sprint_close_terminal``)
exists with the same id, tenant, project and decision. Its own cutoff is the
close time. A close that cannot be matched is not counted: unknown history is
never decay. A legacy backfill receipt is not a close of this generation.

This module only computes. The stores (``store``, ``store_postgres``) persist
bindings and events, and nothing decays, emits ``applied`` or emits
``verified`` yet.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from minions.lessons.state import (
    DECAY_SPRINTS,
    LessonBinding,
    LessonScope,
    LessonStatus,
    TerminalClose,
    UnboundLessonError,
    _digest,
    _seat,
    _sha256,
    active,
    lesson_version,
    never_decays,
    scope_for,
)
from minions.models.learning import AgentLearningRecord
from minions.retro.model import LessonCandidate, Retro
from minions.sprint_audit.close_pass import TerminalReceipt

SourceKind = Literal["retro"]
Protection = Literal["standard", "owner", "safety"]

#: The ``source_type`` a lesson recorded from a retro candidate carries.
RETRO_SOURCE: Literal["retro"] = "retro"
#: Terminal receipt kinds that are a real close of the sprint.
CLOSE_KINDS: frozenset[str] = frozenset({"floor", "unverified"})

_CAUSE = re.compile(r"^[a-z][a-z0-9_]*(:[A-Za-z0-9._/-]+)?$")


class UntrustedSourceError(ValueError):
    """The lesson's source receipt does not support the binding asked for."""


def _uuid(v: object) -> str:
    if not isinstance(v, (str, UUID)):
        raise ValueError("expected a UUID")
    return str(UUID(str(v).strip()))


def _utc(v: datetime) -> datetime:
    if v.tzinfo is None or v.utcoffset() is None:
        raise ValueError("a time must carry its timezone")
    return v.astimezone(UTC)


def retro_source_id(retro_id: str, seat: str, cause: str) -> str:
    """The ``source_id`` of a lesson recorded from one retro candidate."""
    return f"{_uuid(retro_id)}#{_seat(seat)}:{cause}"


def parse_retro_source_id(source_id: str) -> tuple[str, str, str]:
    """``(retro id, seat, cause)``; anything else is refused."""
    head, sep, item = source_id.strip().partition("#")
    seat, sep2, cause = item.partition(":")
    if not sep or not sep2 or not seat or not _CAUSE.fullmatch(cause):
        raise UntrustedSourceError("not a retro lesson source id")
    try:
        retro = _uuid(head)
    except ValueError as exc:
        raise UntrustedSourceError("not a retro lesson source id") from exc
    if source_id.strip() != retro_source_id(retro, seat, cause):
        raise UntrustedSourceError("not the canonical spelling of a retro lesson source id")
    return retro, _seat(seat), cause


def candidate_revision(retro: Retro, candidate: LessonCandidate) -> str:
    """The exact source the lesson was taken from: the retro's scope, its
    terminal receipt and the candidate as written."""
    return _sha256(
        {
            "v": 1,
            "retro_id": _uuid(retro.id),
            "terminal_receipt_id": retro.terminal_receipt_id,
            "tenant_id": _uuid(retro.tenant_id),
            "project_id": _uuid(retro.project_id),
            "generation": retro.generation,
            "decision_id": retro.decision_id,
            "seat": candidate.seat,
            "cause": candidate.cause,
            "text": candidate.text,
            "receipt_ids": sorted(candidate.receipt_ids),
        }
    )


class TrustedBinding(BaseModel):
    """A lesson's persisted binding together with the source receipt it was
    made from. Only ``bind_from_retro`` makes one."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    binding: LessonBinding
    source_kind: SourceKind
    source_ref: str
    source_item: str
    source_revision: str
    decision_id: str
    terminal_receipt_id: str
    protection: Protection
    bound_at: datetime

    @field_validator("source_ref")
    @classmethod
    def _ref(cls, v: str) -> str:
        return _uuid(v)

    @field_validator("source_revision", mode="before")
    @classmethod
    def _revision(cls, v: object) -> str:
        return _digest(v, "a source revision")

    @field_validator("bound_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return _utc(v)

    @field_validator("decision_id", "terminal_receipt_id", "source_item")
    @classmethod
    def _text(cls, v: str) -> str:
        if not v or v != v.strip() or len(v) > 512:
            raise ValueError("required")
        return v

    @model_validator(mode="after")
    def _protection_follows_source(self) -> TrustedBinding:
        if self.source_kind == RETRO_SOURCE and self.protection != "standard":
            raise ValueError("a retro candidate is the crew's pattern: its protection is standard")
        seat, _, _ = self.source_item.partition(":")
        if seat != self.binding.seat:
            raise ValueError("the source item belongs to another seat")
        return self

    @property
    def scope(self) -> LessonScope:
        b = self.binding
        return LessonScope(
            tenant_id=b.tenant_id,
            project_id=b.project_id,
            generation=b.generation,
            seat=b.seat,
            lesson_id=b.lesson_id,
            lesson_version=b.lesson_version,
        )

    def identity(self) -> dict[str, object]:
        """Everything but the time it was bound: two binds of the same lesson
        from the same source are one binding."""
        return {
            "v": 1,
            **self.binding.model_dump(),
            "source_kind": self.source_kind,
            "source_ref": self.source_ref,
            "source_item": self.source_item,
            "source_revision": self.source_revision,
            "decision_id": self.decision_id,
            "terminal_receipt_id": self.terminal_receipt_id,
            "protection": self.protection,
        }


def _fact(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def bind_from_retro(
    record: AgentLearningRecord, retro: Retro, *, bound_at: datetime
) -> TrustedBinding:
    """The binding for a lesson recorded from one candidate of a written
    retro, or ``UntrustedSourceError``. ``retro`` must be read by the caller
    from the retro store, never built from the caller's own values."""
    if record.source_type.strip() != RETRO_SOURCE:
        raise UntrustedSourceError("only a lesson recorded from a retro has a trusted source yet")
    retro_id, seat, cause = parse_retro_source_id(record.source_id)
    if retro.id != retro.scope.retro_id or _uuid(retro.id) != retro_id:
        raise UntrustedSourceError("the lesson names another retro")
    if retro.status != "written" or retro.written_at is None:
        raise UntrustedSourceError("only a written retro is a source receipt")
    matches = [c for c in retro.lessons if (_seat(c.seat), c.cause) == (seat, cause)]
    if len(matches) != 1:
        raise UntrustedSourceError("the retro has no single candidate for this seat and cause")
    candidate = matches[0]
    if _seat(record.role) != seat or _seat(candidate.seat) != seat:
        raise UntrustedSourceError("the lesson's seat is not the candidate's")
    if _fact(record.fact) != _fact(candidate.text):
        raise UntrustedSourceError("the lesson does not say what the candidate says")
    if record.project is not None and record.project != retro.project:
        raise UntrustedSourceError("the lesson's project name is not the retro's")
    if never_decays(record):
        raise UntrustedSourceError(
            "the lesson's labels claim owner or safety protection its source does not give"
        )
    at = _utc(bound_at)
    if at < _utc(retro.written_at):
        raise UntrustedSourceError("a lesson cannot be bound before its retro was written")
    return TrustedBinding(
        binding=LessonBinding(
            lesson_id=str(record.id),
            lesson_version=lesson_version(record),
            tenant_id=retro.tenant_id,
            project_id=retro.project_id,
            generation=retro.generation,
            seat=seat,
        ),
        source_kind=RETRO_SOURCE,
        source_ref=retro_id,
        source_item=f"{seat}:{cause}",
        source_revision=candidate_revision(retro, candidate),
        decision_id=retro.decision_id,
        terminal_receipt_id=retro.terminal_receipt_id,
        protection="standard",
        bound_at=at,
    )


def verify_binding(
    record: AgentLearningRecord, stored: TrustedBinding, retro: Retro | None
) -> LessonScope:
    """The lesson's scope, after checking that its stored binding is still
    exactly what its source receipt supports. A missing or changed retro, a
    reworded lesson or a binding of another lesson is refused."""
    if retro is None:
        raise UnboundLessonError("the lesson's source retro cannot be read")
    try:
        fresh = bind_from_retro(record, retro, bound_at=stored.bound_at)
    except UntrustedSourceError as exc:
        raise UnboundLessonError(str(exc)) from exc
    if fresh.identity() != stored.identity():
        raise UnboundLessonError("the stored binding is not what the lesson's source supports")
    b = stored.binding
    return scope_for(
        record, b, tenant_id=b.tenant_id, project_id=b.project_id, generation=b.generation
    )


TerminalFor = Callable[[str, str, str], TerminalReceipt | None]


def _same_uuid(a: object, b: object) -> bool:
    try:
        return _uuid(a) == _uuid(b)
    except ValueError:
        return False


def closes_from(
    scope: LessonScope, retros: Iterable[Retro], terminal_for: TerminalFor
) -> list[TerminalClose]:
    """The terminal closes of the lesson's tenant, canonical project and
    generation, each matched to its own terminal receipt.

    ``terminal_for(tenant_id, project, decision_id)`` reads one terminal
    receipt as stored (``TerminalStore.terminal_for``); an unreadable store
    must raise, not return None, so the caller reports the history as
    unknown."""
    out: dict[str, TerminalClose] = {}
    for r in retros:
        if r.id != r.scope.retro_id:
            continue
        if not (
            _same_uuid(r.tenant_id, scope.tenant_id)
            and _same_uuid(r.project_id, scope.project_id)
            and r.generation == scope.generation
        ):
            continue
        receipt = terminal_for(r.tenant_id, r.project, r.decision_id)
        if receipt is None or receipt.kind not in CLOSE_KINDS:
            continue
        if (
            receipt.id != r.terminal_receipt_id
            or not _same_uuid(receipt.tenant_id, r.tenant_id)
            or receipt.project != r.project
            or receipt.decision_id != r.decision_id
        ):
            continue
        if receipt.cutoff.tzinfo is None:
            continue
        out[receipt.id] = TerminalClose(
            tenant_id=scope.tenant_id,
            project_id=scope.project_id,
            generation=scope.generation,
            close_id=receipt.id,
            closed_at=receipt.cutoff,
        )
    return sorted(out.values(), key=lambda c: (c.closed_at, c.close_id))


def decays_trusted(
    record: AgentLearningRecord,
    stored: TrustedBinding,
    retro: Retro | None,
    lesson: LessonStatus,
    closes: Iterable[TerminalClose] | None,
    *,
    now: datetime,
) -> bool:
    """``state.decays`` for a bound lesson, with protection taken from its
    verified source, never from its labels. The binding is re-checked against
    its retro first; ``closes`` is None when the history cannot be read."""
    scope = verify_binding(record, stored, retro)
    if lesson.scope != scope:
        raise UnboundLessonError("the status was read for another lesson or scope")
    if stored.protection != "standard" or not active(record, now=now) or closes is None:
        return False
    since = _utc(lesson.last_presented or record.created_at)
    counted = {
        c.close_id
        for c in closes
        if (c.tenant_id, c.project_id, c.generation)
        == (scope.tenant_id, scope.project_id, scope.generation)
        and since < c.closed_at <= now
    }
    return len(counted) >= DECAY_SPRINTS
