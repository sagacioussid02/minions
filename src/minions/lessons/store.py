"""Lesson state store: the interface and the JSON backend (company-knowledge K-5, step 2).

Always go through ``store_factory.make_lesson_store``. Dark: nothing in the
product calls it yet. Rules every backend keeps:

- **One binding per lesson**, made only from its source receipt
  (``provenance.bind_from_retro``) read by the store itself from the retro
  store, never from values the caller passes. The same lesson bound again
  from the same source is a duplicate; anything else is a conflict. A
  binding is never changed or removed.
- **Events are append-only** and need the lesson's binding: an event whose
  scope is not exactly the binding's (tenant, canonical project, generation,
  seat, lesson id and version) is refused. One event per idempotency key;
  the same event seen twice is a duplicate.
- **A citation needs its presentation**: the same scope, decision and
  presenting run, presented no later than it was cited.
- **No application or verification yet.** ``applied`` and ``verified`` need
  T-2's authorization epoch and the order's concrete attempt and terminal
  receipt; until those are joined they are refused, never stored.
- Reads re-validate every stored row; a tenant scope never reaches another
  tenant's lessons.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from minions.db.connection import active_tenant
from minions.lessons.provenance import (
    TrustedBinding,
    UntrustedSourceError,
    _uuid,
    bind_from_retro,
    parse_retro_source_id,
    verify_binding,
)
from minions.lessons.state import CLOCK_SKEW, LessonEvent, LessonScope, UnboundLessonError
from minions.models.learning import AgentLearningRecord
from minions.retro.model import Retro
from minions.retro.store import RetroStoreLike

WriteResult = Literal["written", "duplicate"]


class BindingConflictError(ValueError):
    """The lesson is already bound, to something else."""


class NotAdmissibleError(ValueError):
    """An event this store does not record yet, or whose prerequisite is missing."""


class LessonTenantScopeError(PermissionError):
    """A tenant scope reaching another tenant's lessons."""


def scoped_tenant() -> str | None:
    t = active_tenant()
    return None if t is None else _uuid(t)


def check_tenant(tenant_id: str) -> None:
    t = scoped_tenant()
    if t is not None and t != _uuid(tenant_id):
        raise LessonTenantScopeError("a tenant scope cannot reach another tenant's lessons")


def retro_id_of(record: AgentLearningRecord) -> str:
    try:
        return parse_retro_source_id(record.source_id)[0]
    except UntrustedSourceError as exc:
        raise UnboundLessonError(str(exc)) from exc


def check_binding(
    record: AgentLearningRecord,
    retro: Retro | None,
    existing: TrustedBinding | None,
    bound_at: datetime,
) -> tuple[TrustedBinding, WriteResult | None]:
    """The binding to store (result None) or the stored duplicate."""
    if retro is None:
        raise UntrustedSourceError("the lesson's source retro cannot be read")
    check_tenant(retro.tenant_id)
    fresh = bind_from_retro(record, retro, bound_at=bound_at)
    if existing is None:
        return fresh, None
    if existing.identity() == fresh.identity():
        return existing, "duplicate"
    raise BindingConflictError("the lesson is already bound to another source or version")


def check_event(
    event: LessonEvent, stored: TrustedBinding | None, prior: list[LessonEvent]
) -> WriteResult | None:
    """None when the event may be written, ``duplicate`` when it already is."""
    check_tenant(event.scope.tenant_id)
    if event.state in ("applied", "verified"):
        raise NotAdmissibleError(
            f"{event.state} needs the order's authorization epoch, attempt and terminal "
            "receipt; it is not recorded yet"
        )
    if stored is None:
        raise UnboundLessonError("a lesson with no stored binding has no events")
    if stored.scope != event.scope:
        raise UnboundLessonError("the event's scope is not the lesson's binding")
    key = event.idempotency_key
    for p in prior:
        if p.idempotency_key == key:
            return "duplicate"
    if event.source_time < stored.bound_at - CLOCK_SKEW:
        raise NotAdmissibleError("a lesson cannot be used before it was bound")
    if event.state == "cited":
        presented = any(
            p.state == "presented"
            and (p.decision_id, p.run_id) == (event.decision_id, event.run_id)
            and p.source_time <= event.source_time
            for p in prior
        )
        if not presented:
            raise NotAdmissibleError("a citation needs that run's presentation of the lesson")
    return None


class LessonStoreLike(Protocol):
    def bind(
        self, record: AgentLearningRecord, *, bound_at: datetime
    ) -> tuple[TrustedBinding, WriteResult]: ...

    def binding(self, tenant_id: str, lesson_id: str) -> TrustedBinding | None: ...

    def scope_of(self, record: AgentLearningRecord, *, tenant_id: str) -> LessonScope: ...

    def append(self, event: LessonEvent) -> tuple[LessonEvent, WriteResult]: ...

    def events(self, scope: LessonScope) -> list[LessonEvent]: ...


def _key(tenant_id: str, lesson_id: str) -> str:
    return f"{_uuid(tenant_id)}:{_uuid(lesson_id)}"


class LessonStore:
    """JSON backend, for local runs without a database. Every operation,
    reads included, holds one exclusive file lock for its whole read. The
    retro store is the trusted source of every binding."""

    def __init__(self, path: Path, retros: RetroStoreLike) -> None:
        self.path = path
        self.lock_path = path.with_name(path.name + ".lock")
        self.retros = retros

    @contextlib.contextmanager
    def _locked(self, write: bool) -> Iterator[dict[str, Any]]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                raw = self.path.read_text() if self.path.exists() else ""
                data: dict[str, Any] = json.loads(raw or "{}")
                data.setdefault("bindings", {})
                data.setdefault("events", {})
                yield data
                if write:
                    tmp = self.path.with_suffix(self.path.suffix + ".tmp")
                    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
                    tmp.replace(self.path)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    @staticmethod
    def _binding(data: dict[str, Any], tenant_id: str, lesson_id: str) -> TrustedBinding | None:
        raw = data["bindings"].get(_key(tenant_id, lesson_id))
        if raw is None:
            return None
        tb = TrustedBinding.model_validate(raw)
        if _key(tb.binding.tenant_id, tb.binding.lesson_id) != _key(tenant_id, lesson_id):
            raise UnboundLessonError("a stored binding is filed under another lesson")
        return tb

    @staticmethod
    def _events(data: dict[str, Any], tenant_id: str, lesson_id: str) -> list[LessonEvent]:
        out: list[LessonEvent] = []
        for key, raw in (data["events"].get(_key(tenant_id, lesson_id)) or {}).items():
            e = LessonEvent.model_validate(raw)
            if e.idempotency_key != key or _key(e.scope.tenant_id, e.scope.lesson_id) != _key(
                tenant_id, lesson_id
            ):
                raise UnboundLessonError("a stored event is filed under another key")
            out.append(e)
        return sorted(out, key=lambda e: (e.source_time, e.idempotency_key))

    def bind(
        self, record: AgentLearningRecord, *, bound_at: datetime
    ) -> tuple[TrustedBinding, WriteResult]:
        retro = self.retros.get(retro_id_of(record))
        with self._locked(write=True) as data:
            existing = (
                None if retro is None else self._binding(data, retro.tenant_id, str(record.id))
            )
            tb, dup = check_binding(record, retro, existing, bound_at)
            if dup is not None:
                return tb, dup
            data["bindings"][_key(tb.binding.tenant_id, tb.binding.lesson_id)] = tb.model_dump(
                mode="json"
            )
            return tb, "written"

    def binding(self, tenant_id: str, lesson_id: str) -> TrustedBinding | None:
        check_tenant(tenant_id)
        with self._locked(write=False) as data:
            return self._binding(data, tenant_id, lesson_id)

    def scope_of(self, record: AgentLearningRecord, *, tenant_id: str) -> LessonScope:
        stored = self.binding(tenant_id, str(record.id))
        if stored is None:
            raise UnboundLessonError("a lesson with no stored binding has no scope")
        return verify_binding(record, stored, self.retros.get(stored.source_ref))

    def append(self, event: LessonEvent) -> tuple[LessonEvent, WriteResult]:
        s = event.scope
        check_tenant(s.tenant_id)
        with self._locked(write=True) as data:
            prior = self._events(data, s.tenant_id, s.lesson_id)
            dup = check_event(event, self._binding(data, s.tenant_id, s.lesson_id), prior)
            if dup is not None:
                return next(p for p in prior if p.idempotency_key == event.idempotency_key), dup
            bucket = data["events"].setdefault(_key(s.tenant_id, s.lesson_id), {})
            bucket[event.idempotency_key] = event.model_dump(mode="json")
            return event, "written"

    def events(self, scope: LessonScope) -> list[LessonEvent]:
        check_tenant(scope.tenant_id)
        with self._locked(write=False) as data:
            return [
                e for e in self._events(data, scope.tenant_id, scope.lesson_id) if e.scope == scope
            ]
