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

**Closes come from K-4's scoped terminal receipts, pinned by the sprint's
own decision.** A close counts toward decay only when a retro of exactly the
lesson's tenant, canonical project and generation names a terminal receipt
(``sprint_close_terminal``) that exists with the same id, tenant, project
name and decision, with a cutoff after the window started, *and* the sprint's
decision itself pins the same tenant, canonical project and generation and the
same frozen window (``close_pin``). The terminal receipt id is keyed by the
display name, so a name never proves the close on its own: a sibling project
or a later generation reusing a name and decision is refused. A close that
cannot be matched, or that two retros claim, is not counted: unknown history
is never decay. A legacy backfill receipt is not a close of this generation.

This module only computes. The stores (``store``, ``store_postgres``) persist
bindings and events, and nothing decays, emits ``applied`` or emits
``verified`` yet.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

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
from minions.sprint_audit.close_pass import TerminalReceipt, terminal_receipt_id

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


def _same_uuid(a: object, b: object) -> bool:
    try:
        return _uuid(a) == _uuid(b)
    except ValueError:
        return False


def retro_source_id(retro_id: str, seat: str, cause: str) -> str:
    """The ``source_id`` of a lesson recorded from one retro candidate."""
    return f"{_uuid(retro_id)}#{_seat(seat)}:{cause}"


def parse_retro_source_id(source_id: str) -> tuple[str, str, str]:
    """``(retro id, seat, cause)``; anything else is refused.

    Only the exact canonical spelling parses (#815 r4): surrounding
    whitespace or a seat kept in the role's own casing (``Engineer``) is
    another spelling, so another identity, and is refused. A capitalized
    role is still supported where it is data, not identity (#818/#828): a
    retro candidate recorded as ``Engineer`` binds under the canonical seat
    (``bind_from_retro`` and ``candidate_revision`` normalize the
    candidate's seat, and migration 0076's guard compares it in canonical
    form), provided the lesson's own source id is the canonical one."""
    head, sep, item = source_id.partition("#")
    seat, sep2, cause = item.partition(":")
    if not sep or not sep2 or not seat or not _CAUSE.fullmatch(cause):
        raise UntrustedSourceError("not a retro lesson source id")
    try:
        retro = _uuid(head)
    except ValueError as exc:
        raise UntrustedSourceError("not a retro lesson source id") from exc
    if source_id != retro_source_id(retro, seat, cause):
        raise UntrustedSourceError("not the canonical spelling of a retro lesson source id")
    return retro, _seat(seat), cause


def candidate_seat(raw: str) -> str | None:
    """The canonical seat of a retro candidate, or None when its spelling is
    one the Postgres guard (migration 0076) would canonicalize differently.

    0076 canonicalizes with ``lower(replace(replace(btrim(seat), '-', '_'),
    ' ', '_'))``: ``btrim`` trims only spaces and ``lower`` follows the
    database collation. Python's ``strip``/``lower`` also trim tabs and
    newlines and fold non-ASCII letters, so a seat like ``"\tEngineer\t"``
    would bind in the JSON store and be refused natively. Such a candidate
    is unbindable in both stores instead (#815 r5): only an ASCII seat with
    no whitespace other than plain spaces is read."""
    if not raw.isascii() or any(ch.isspace() and ch != " " for ch in raw):
        return None
    return _seat(raw)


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
            # #828: the candidate's seat in canonical form, so a source
            # revision never depends on the role's casing (#815 r5 restores
            # this after a merge dropped it).
            "seat": _seat(candidate.seat),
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


def candidate_item(candidate: object) -> str:
    """A candidate's binding item (``seat:cause``, the seat normalized as a
    binding stores it), from the candidate or its stored JSON; "" when it
    names neither (#815 r3: the scheduler's expected set)."""
    if isinstance(candidate, dict):
        seat, cause = candidate.get("seat"), candidate.get("cause")
    else:
        seat, cause = getattr(candidate, "seat", None), getattr(candidate, "cause", None)
    if not isinstance(seat, str) or not isinstance(cause, str) or not seat.strip() or not cause:
        return ""
    return f"{_seat(seat)}:{cause}"


def lesson_uuid(source_id: str) -> UUID:
    """The one learning-record id a retro candidate's lesson ever has, from
    its retro source id (#815 r3): two records can never both be bound to
    the same candidate."""
    return uuid5(NAMESPACE_URL, "minions:lesson:" + source_id)


def bind_from_retro(
    record: AgentLearningRecord, retro: Retro, *, bound_at: datetime
) -> TrustedBinding:
    """The binding for a lesson recorded from one candidate of a written
    retro, or ``UntrustedSourceError``. ``retro`` must be read by the caller
    from the retro store, never built from the caller's own values."""
    if record.source_type.strip() != RETRO_SOURCE:
        raise UntrustedSourceError("only a lesson recorded from a retro has a trusted source yet")
    retro_id, seat, cause = parse_retro_source_id(record.source_id)
    canonical = retro_source_id(retro_id, seat, cause)
    if record.source_id != canonical or str(record.id) != str(lesson_uuid(canonical)):
        # #815 r3 (Dot): one candidate, one lesson id, so a second record
        # under another id can never be bound to the same candidate.
        raise UntrustedSourceError("the lesson's id is not its candidate's deterministic id")
    if retro.id != retro.scope.retro_id or _uuid(retro.id) != retro_id:
        raise UntrustedSourceError("the lesson names another retro")
    if retro.status != "written" or retro.written_at is None:
        raise UntrustedSourceError("only a written retro is a source receipt")
    matches = [c for c in retro.lessons if (candidate_seat(c.seat), c.cause) == (seat, cause)]
    if len(matches) != 1:
        raise UntrustedSourceError("the retro has no single candidate for this seat and cause")
    candidate = matches[0]
    if _seat(record.role) != seat or candidate_seat(candidate.seat) != seat:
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


def check_source(stored: TrustedBinding, retro: Retro | None) -> Retro:
    """The stored binding's source receipt, checked without the lesson
    record: the retro still exists, is written, is the one named, has exactly
    the binding's tenant, canonical project, generation, decision and
    terminal receipt, and holds exactly one candidate of the bound seat and
    cause whose revision is the one recorded. Used on every read and append."""
    if retro is None:
        raise UnboundLessonError("the lesson's source retro cannot be read")
    b = stored.binding
    if (
        retro.id != retro.scope.retro_id
        or not _same_uuid(retro.id, stored.source_ref)
        or retro.status != "written"
        or not _same_uuid(retro.tenant_id, b.tenant_id)
        or not _same_uuid(retro.project_id, b.project_id)
        or retro.generation != b.generation
        or retro.decision_id != stored.decision_id
        or retro.terminal_receipt_id != stored.terminal_receipt_id
    ):
        raise UnboundLessonError("the binding's source retro is not the one it was bound to")
    if retro.written_at is None or stored.bound_at < _utc(retro.written_at):
        raise UnboundLessonError("the binding's source retro was written after it was bound")
    matches = [
        c for c in retro.lessons if f"{candidate_seat(c.seat)}:{c.cause}" == stored.source_item
    ]
    if len(matches) != 1 or candidate_revision(retro, matches[0]) != stored.source_revision:
        raise UnboundLessonError("the binding's source candidate changed or is ambiguous")
    return retro


def verify_binding(
    record: AgentLearningRecord, stored: TrustedBinding, retro: Retro | None
) -> LessonScope:
    """The lesson's scope, after checking that its stored binding is still
    exactly what its source receipt supports. A missing or changed retro, a
    reworded lesson or a binding of another lesson is refused."""
    source = check_source(stored, retro)
    try:
        fresh = bind_from_retro(record, source, bound_at=stored.bound_at)
    except UntrustedSourceError as exc:
        raise UnboundLessonError(str(exc)) from exc
    if fresh.identity() != stored.identity():
        raise UnboundLessonError("the stored binding is not what the lesson's source supports")
    b = stored.binding
    return scope_for(
        record, b, tenant_id=b.tenant_id, project_id=b.project_id, generation=b.generation
    )


TerminalFor = Callable[[str, str, str], TerminalReceipt | None]


class ClosePin(BaseModel):
    """What the sprint's own decision says it was: the tenant, canonical
    project and generation of its plan's knowledge stamp, and the window
    frozen at approval. Read from the decision, never from a retro."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    project_id: str
    #: The decision's own project display name, which keys its terminal
    #: receipt (``close_pass.terminal_receipt_id``).
    project: str
    generation: int
    decision_id: str
    window_start: datetime
    window_end: datetime

    @field_validator("tenant_id", "project_id")
    @classmethod
    def _id(cls, v: str) -> str:
        return _uuid(v)

    @field_validator("project", "decision_id")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v or v != v.strip():
            raise ValueError("required")
        return v

    @field_validator("generation", mode="before")
    @classmethod
    def _generation(cls, v: object) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise ValueError("generation must be an integer from 1")
        return v

    @field_validator("window_start", "window_end")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return _utc(v)

    @model_validator(mode="after")
    def _ordered(self) -> ClosePin:
        if self.window_end <= self.window_start:
            raise ValueError("a window ends after it starts")
        return self


def close_pin(decision: Any) -> ClosePin | None:
    """The decision's own pin, or None when it has none: no enabled
    knowledge stamp, no generation, a stamp for another tenant, or no window
    frozen at approval."""
    from minions.retro.live import plan_pin
    from minions.sprint_audit.close_pass import frozen_window

    pin = plan_pin(decision)
    window = frozen_window(decision)
    generation = pin.get("generation")
    project = getattr(decision, "project", None)
    if (
        pin.get("enabled") is not True
        or window is None
        or isinstance(generation, bool)
        or not isinstance(generation, int)
        or not isinstance(project, str)
    ):
        return None
    if not _same_uuid(pin.get("tenant_id"), getattr(decision, "tenant_id", None)):
        return None
    try:
        return ClosePin(
            tenant_id=str(pin.get("tenant_id")),
            project_id=str(pin.get("project_id")),
            project=project,
            generation=generation,
            decision_id=str(decision.id),
            window_start=window.start,
            window_end=window.end,
        )
    except ValueError:
        return None


PinFor = Callable[[str], ClosePin | None]


def closes_from(
    scope: LessonScope,
    retros: Iterable[Retro],
    terminal_for: TerminalFor,
    pin_for: PinFor,
) -> list[TerminalClose]:
    """The terminal closes of the lesson's tenant, canonical project and
    generation.

    A close counts only when all of these hold (Dot, #788 hold 3):

    - the retro is of exactly the lesson's scope;
    - the sprint's own decision, read by ``pin_for(decision_id)``, pins the
      same tenant, canonical project and generation, the retro's window is
      the window frozen at that decision's approval, and the retro carries
      the decision's own project display name;
    - the terminal receipt (``terminal_for(tenant_id, project, decision_id)``)
      is the retro's, has exactly the id the close pass gives that tenant,
      decision project name and decision, is of kind ``floor`` or
      ``unverified``, and its cutoff is exactly the frozen window's end (the
      close pass sets cutoff to the window's end, Dot #788 r2);
    - no other retro given claims the same receipt.

    A name alone proves nothing: the terminal receipt id is keyed by display
    name, so a sibling project or a later generation reusing a name and
    decision is refused by the decision's pin. ``terminal_for`` and
    ``pin_for`` must raise when they cannot read, so the caller reports the
    history as unknown; unmatched closes are not counted."""
    claimed: dict[str, int] = {}
    found: dict[str, TerminalClose] = {}
    for r in retros:
        claimed[r.terminal_receipt_id] = claimed.get(r.terminal_receipt_id, 0) + 1
        if r.id != r.scope.retro_id:
            continue
        if not (
            _same_uuid(r.tenant_id, scope.tenant_id)
            and _same_uuid(r.project_id, scope.project_id)
            and r.generation == scope.generation
        ):
            continue
        pin = pin_for(r.decision_id)
        if (
            pin is None
            or pin.decision_id != r.decision_id
            or not _same_uuid(pin.tenant_id, scope.tenant_id)
            or not _same_uuid(pin.project_id, scope.project_id)
            or pin.generation != scope.generation
            or pin.window_start != _utc(r.window_start)
            or pin.project != r.project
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
            or receipt.id != terminal_receipt_id(receipt.tenant_id, pin.project, pin.decision_id)
            or receipt.cutoff.tzinfo is None
            or _utc(receipt.cutoff) != pin.window_end
        ):
            continue
        found[receipt.id] = TerminalClose(
            tenant_id=scope.tenant_id,
            project_id=scope.project_id,
            generation=scope.generation,
            close_id=receipt.id,
            closed_at=receipt.cutoff,
        )
    kept = [c for cid, c in found.items() if claimed.get(cid, 0) == 1]
    return sorted(kept, key=lambda c: (c.closed_at, c.close_id))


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
