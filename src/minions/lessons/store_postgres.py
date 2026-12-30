"""Postgres lesson state store (migration ``0074_lesson_state.sql``).

Append-only, under the tenant's strict RLS. ``bind`` reads the lesson's
retro from ``knowledge_retros`` in the same transaction that writes the
binding, so the binding's tenant, project and generation come from the
stored retro, never from the caller. ``bind`` and ``append`` first take a
transaction-scoped advisory lock on the (tenant, lesson), so binds and events
of one lesson are serialized and checked against everything already stored.
Every read checks each row's columns against its stored JSON. When no
``tenant_scope`` is active the store enters one for the tenant it reads or
writes; an active scope for another tenant is refused, never replaced.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from minions.db.connection import connect, tenant_scope
from minions.lessons.provenance import TrustedBinding, UntrustedSourceError, _uuid, verify_binding
from minions.lessons.state import LessonEvent, LessonScope, UnboundLessonError
from minions.lessons.store import (
    WriteResult,
    check_binding,
    check_event,
    check_tenant,
    retro_id_of,
    scoped_tenant,
)
from minions.models.learning import AgentLearningRecord
from minions.retro.model import Retro
from minions.retro.store_postgres import _COLS as _RETRO_COLS
from minions.retro.store_postgres import _retro

_B_COLS = (
    "tenant_id, lesson_id, lesson_version, project_id, generation, seat, source_kind, "
    "source_ref, source_item, source_revision, decision_id, terminal_receipt_id, protection, "
    "bound_at, binding"
)
_E_COLS = (
    "tenant_id, lesson_id, lesson_version, project_id, generation, seat, state, decision_id, "
    "run_id, order_id, order_revision, evidence, source_time, observed_at, idempotency_key, event"
)


@contextlib.contextmanager
def _as_tenant(tenant_id: str) -> Iterator[None]:
    check_tenant(tenant_id)
    if scoped_tenant() is None:
        with tenant_scope(_uuid(tenant_id)):
            yield
    else:
        yield


def _lock(cur: Any, tenant: str, lesson: str) -> None:
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"lesson_state:{_uuid(tenant)}:{_uuid(lesson)}",),
    )


def _norm(values: tuple[Any, ...]) -> tuple[Any, ...]:
    return tuple(str(v) if hasattr(v, "hex") else v for v in values)


def _binding_cols(tb: TrustedBinding) -> tuple[Any, ...]:
    b = tb.binding
    return (
        b.tenant_id, b.lesson_id, b.lesson_version, b.project_id, b.generation, b.seat,
        tb.source_kind, tb.source_ref, tb.source_item, tb.source_revision, tb.decision_id,
        tb.terminal_receipt_id, tb.protection, tb.bound_at,
    )  # fmt: skip


def _event_cols(e: LessonEvent) -> tuple[Any, ...]:
    s = e.scope
    return (
        s.tenant_id, s.lesson_id, s.lesson_version, s.project_id, s.generation, s.seat,
        e.state, e.decision_id, e.run_id, e.order_id, e.order_revision, e.evidence,
        e.source_time, e.observed_at, e.idempotency_key,
    )  # fmt: skip


def _load_binding(cur: Any, tenant: str, lesson: str) -> TrustedBinding | None:
    cur.execute(
        f"SELECT {_B_COLS} FROM lesson_bindings WHERE tenant_id = %s AND lesson_id = %s",
        (_uuid(tenant), _uuid(lesson)),
    )
    row = cur.fetchone()
    if row is None:
        return None
    tb = TrustedBinding.model_validate(row[-1])
    if _norm(tuple(row[:-1])) != _norm(_binding_cols(tb)):
        raise UnboundLessonError("a stored binding's columns differ from its record")
    return tb


def _load_events(cur: Any, tenant: str, lesson: str) -> list[LessonEvent]:
    cur.execute(
        f"SELECT {_E_COLS} FROM lesson_events WHERE tenant_id = %s AND lesson_id = %s "
        "ORDER BY source_time, idempotency_key",
        (_uuid(tenant), _uuid(lesson)),
    )
    out: list[LessonEvent] = []
    for row in cur.fetchall():
        e = LessonEvent.model_validate(row[-1])
        if _norm(tuple(row[:-1])) != _norm(_event_cols(e)):
            raise UnboundLessonError("a stored event's columns differ from its record")
        out.append(e)
    return out


def _load_retro(cur: Any, retro_id: str) -> Retro | None:
    cur.execute(f"SELECT {_RETRO_COLS} FROM knowledge_retros WHERE id = %s", (retro_id,))
    row = cur.fetchone()
    return _retro(row) if row else None


class PostgresLessonStore:
    def bind(
        self, record: AgentLearningRecord, *, bound_at: datetime
    ) -> tuple[TrustedBinding, WriteResult]:
        retro_id = retro_id_of(record)
        tenant = scoped_tenant()
        if tenant is None:
            raise UntrustedSourceError("binding a lesson needs the tenant scope of its retro")
        with connect() as conn, conn.cursor() as cur:
            _lock(cur, tenant, str(record.id))
            retro = _load_retro(cur, retro_id)
            existing = (
                None if retro is None else _load_binding(cur, retro.tenant_id, str(record.id))
            )
            tb, dup = check_binding(record, retro, existing, bound_at)
            if dup is not None:
                return tb, dup
            cur.execute(
                f"INSERT INTO lesson_bindings ({_B_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (*_binding_cols(tb), Jsonb(tb.model_dump(mode="json"))),
            )
            conn.commit()
            return tb, "written"

    def binding(self, tenant_id: str, lesson_id: str) -> TrustedBinding | None:
        with _as_tenant(tenant_id), connect(snapshot=True) as conn, conn.cursor() as cur:
            return _load_binding(cur, tenant_id, lesson_id)

    def scope_of(self, record: AgentLearningRecord, *, tenant_id: str) -> LessonScope:
        with _as_tenant(tenant_id), connect(snapshot=True) as conn, conn.cursor() as cur:
            stored = _load_binding(cur, tenant_id, str(record.id))
            if stored is None:
                raise UnboundLessonError("a lesson with no stored binding has no scope")
            retro = _load_retro(cur, stored.source_ref)
        return verify_binding(record, stored, retro)

    def append(self, event: LessonEvent) -> tuple[LessonEvent, WriteResult]:
        s = event.scope
        with _as_tenant(s.tenant_id), connect() as conn, conn.cursor() as cur:
            _lock(cur, s.tenant_id, s.lesson_id)
            prior = _load_events(cur, s.tenant_id, s.lesson_id)
            dup = check_event(event, _load_binding(cur, s.tenant_id, s.lesson_id), prior)
            if dup is not None:
                return next(p for p in prior if p.idempotency_key == event.idempotency_key), dup
            cur.execute(
                f"INSERT INTO lesson_events ({_E_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (*_event_cols(event), Jsonb(event.model_dump(mode="json"))),
            )
            conn.commit()
            return event, "written"

    def events(self, scope: LessonScope) -> list[LessonEvent]:
        with _as_tenant(scope.tenant_id), connect(snapshot=True) as conn, conn.cursor() as cur:
            rows = _load_events(cur, scope.tenant_id, scope.lesson_id)
        return [e for e in rows if e.scope == scope]
