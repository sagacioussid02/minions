"""Postgres approved plan store (migration ``0073_order_plan_approvals.sql``).

Append-only, under the tenant's RLS. ``record`` and ``revoke`` run in one
transaction that first takes a transaction-scoped advisory lock on the
(tenant, decision): approvals and revocations of one decision are
serialized, numbered in order, and written whole or not at all. Every read
loads the decision's approvals and revocations in one snapshot, checks that
each row's columns equal its stored record, and verifies the whole chain
(``approval_store.verify_chain``) before answering. When no ``tenant_scope``
is active the store enters one for the tenant it reads or writes; an active
scope for another tenant is refused, never replaced.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from minions.db.connection import connect, tenant_scope
from minions.models.sprint_plan import StructuredSprintPlan
from minions.orders.approval_store import (
    ApprovalRecord,
    ChainError,
    RecordResult,
    Revocation,
    _uuid,
    check_revocation,
    check_scope,
    current_of,
    next_record,
    scoped_tenant,
    verify_chain,
)
from minions.orders.materialize import ApprovalScope

_APPROVAL_COLS = (
    "tenant_id, decision_id, sequence, epoch, approval_event_id, supersedes, project_id, "
    "generation, repo, source_revision, approved_revision, approved_at, approved_by, "
    "idempotency_key, record"
)


@contextlib.contextmanager
def _as_tenant(tenant_id: str) -> Iterator[None]:
    check_scope(tenant_id)
    if scoped_tenant() is None:
        with tenant_scope(tenant_id):
            yield
    else:
        yield


def _lock(cur: Any, tenant: str, decision: str) -> None:
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"order_plan_approvals:{tenant}:{decision}",),
    )


def _columns_of(rec: ApprovalRecord) -> tuple[Any, ...]:
    s = rec.scope
    return (
        s.tenant_id, s.decision_id, rec.sequence, rec.epoch, rec.approval_event_id,
        rec.supersedes, s.project_id, s.generation, s.repo, rec.source_revision,
        rec.approved_revision, rec.approved_at, rec.approved_by, rec.idempotency_key,
    )  # fmt: skip


def _load(cur: Any, tenant: str, decision: str) -> tuple[list[ApprovalRecord], list[Revocation]]:
    cur.execute(
        f"SELECT {_APPROVAL_COLS} FROM order_plan_approvals "
        "WHERE tenant_id = %s AND decision_id = %s ORDER BY sequence",
        (tenant, decision),
    )
    records: list[ApprovalRecord] = []
    for row in cur.fetchall():
        rec = ApprovalRecord.model_validate(row[-1])
        cols = tuple(str(v) if hasattr(v, "hex") else v for v in row[:-1])
        if cols != tuple(str(v) if hasattr(v, "hex") else v for v in _columns_of(rec)):
            raise ChainError("a stored approval's columns differ from its record")
        records.append(rec)
    cur.execute(
        "SELECT tenant_id, epoch, revoked_at, revoked_by, reason FROM order_plan_revocations "
        "WHERE tenant_id = %s AND decision_id = %s",
        (tenant, decision),
    )
    revs = [
        Revocation(tenant_id=r[0], epoch=r[1], revoked_at=r[2], revoked_by=r[3], reason=r[4])
        for r in cur.fetchall()
    ]
    return verify_chain(records, revs), revs


class PostgresApprovalStore:
    def record(
        self,
        scope: ApprovalScope,
        plan: StructuredSprintPlan,
        *,
        war_room_id: str | None,
        approval_event_id: str,
        approved_at: datetime,
        approved_by: str,
    ) -> tuple[ApprovalRecord, RecordResult]:
        with _as_tenant(scope.tenant_id), connect() as conn, conn.cursor() as cur:
            _lock(cur, scope.tenant_id, scope.decision_id)
            chain, revs = _load(cur, scope.tenant_id, scope.decision_id)
            rec, result = next_record(
                chain,
                revs,
                scope,
                plan,
                war_room_id=war_room_id,
                approval_event_id=approval_event_id,
                approved_at=approved_at,
                approved_by=approved_by,
            )
            if result == "duplicate":
                return rec, result
            cur.execute(
                f"INSERT INTO order_plan_approvals ({_APPROVAL_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (*_columns_of(rec), Jsonb(rec.model_dump(mode="json"))),
            )
            conn.commit()
            return rec, "written"

    def revoke(self, decision_id: str, revocation: Revocation) -> RecordResult:
        r = revocation
        d = _uuid(decision_id)
        with _as_tenant(r.tenant_id), connect() as conn, conn.cursor() as cur:
            _lock(cur, r.tenant_id, d)
            chain, revs = _load(cur, r.tenant_id, d)
            dup = check_revocation(chain, revs, r)
            if dup is not None:
                return dup
            cur.execute(
                "INSERT INTO order_plan_revocations (tenant_id, decision_id, epoch, revoked_at, "
                "revoked_by, reason) VALUES (%s, %s, %s, %s, %s, %s)",
                (r.tenant_id, d, r.epoch, r.revoked_at, r.revoked_by, r.reason),
            )
            conn.commit()
            return "written"

    def history(self, tenant_id: str, decision_id: str) -> list[ApprovalRecord]:
        t, d = _uuid(tenant_id), _uuid(decision_id)
        with _as_tenant(t), connect(snapshot=True) as conn, conn.cursor() as cur:
            return _load(cur, t, d)[0]

    def current(self, tenant_id: str, decision_id: str) -> ApprovalRecord | None:
        """The latest approval while it is not revoked, from one snapshot."""
        t, d = _uuid(tenant_id), _uuid(decision_id)
        with _as_tenant(t), connect(snapshot=True) as conn, conn.cursor() as cur:
            chain, revs = _load(cur, t, d)
            return current_of(chain, {v.epoch for v in revs})
