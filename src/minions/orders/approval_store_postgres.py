"""Postgres approved plan store (migration ``0073_order_plan_approvals.sql``).

Append-only, under the tenant's RLS. ``record`` runs in one transaction that
first takes a transaction-scoped advisory lock on the (tenant, decision), so
two concurrent approvals of one decision are numbered in order and never
share a number, and the record is written whole or not at all. When no
``tenant_scope`` is active the store enters one for the tenant it reads or
writes; an active scope for another tenant is refused, never replaced.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from minions.db.connection import connect, tenant_scope
from minions.orders.approval_store import (
    ApprovalRecord,
    RecordResult,
    Revocation,
    check_scope,
    check_source,
    idempotency_key,
    new_record,
    scoped_tenant,
)
from minions.orders.materialize import ApprovalScope, MaterializedPlan


@contextlib.contextmanager
def _as_tenant(tenant_id: str) -> Iterator[None]:
    check_scope(tenant_id)
    if scoped_tenant() is None:
        with tenant_scope(tenant_id):
            yield
    else:
        yield


def _history(cur: Any, tenant: str, decision: str) -> list[ApprovalRecord]:
    cur.execute(
        "SELECT record FROM order_plan_approvals WHERE tenant_id = %s AND decision_id = %s "
        "ORDER BY sequence",
        (tenant, decision),
    )
    return [ApprovalRecord.model_validate(r[0]) for r in cur.fetchall()]


class PostgresApprovalStore:
    def record(
        self,
        scope: ApprovalScope,
        plan: MaterializedPlan,
        approved_plan: dict[str, Any],
        *,
        approved_at: datetime,
        approved_by: str,
    ) -> tuple[ApprovalRecord, RecordResult]:
        check_source(plan, approved_plan)
        key = idempotency_key(scope, plan.frozen.approved_revision, approved_at, approved_by)
        with _as_tenant(scope.tenant_id), connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"order_plan_approvals:{scope.tenant_id}:{scope.decision_id}",),
            )
            prior = _history(cur, scope.tenant_id, scope.decision_id)
            for r in prior:
                if r.idempotency_key == key:
                    return r, "duplicate"
            rec = new_record(
                scope,
                plan,
                approved_plan,
                approved_at=approved_at,
                approved_by=approved_by,
                sequence=len(prior) + 1,
                supersedes=prior[-1].epoch if prior else None,
            )
            cur.execute(
                "INSERT INTO order_plan_approvals (tenant_id, decision_id, sequence, epoch, "
                "supersedes, project_id, generation, repo, source_revision, approved_revision, "
                "approved_at, approved_by, idempotency_key, record) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    scope.tenant_id, scope.decision_id, rec.sequence, rec.epoch, rec.supersedes,
                    scope.project_id, scope.generation, scope.repo, rec.source_revision,
                    rec.approved_revision, rec.approved_at, rec.approved_by, rec.idempotency_key,
                    Jsonb(rec.model_dump(mode="json")),
                ),
            )  # fmt: skip
            conn.commit()
            return rec, "written"

    def revoke(self, revocation: Revocation) -> RecordResult:
        import psycopg

        r = revocation
        with _as_tenant(r.tenant_id), connect() as conn, conn.cursor() as cur:
            try:
                cur.execute(
                    "INSERT INTO order_plan_revocations (tenant_id, epoch, revoked_at, "
                    "revoked_by, reason) VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (tenant_id, epoch) DO NOTHING RETURNING epoch",
                    (r.tenant_id, r.epoch, r.revoked_at, r.revoked_by, r.reason),
                )
            except psycopg.errors.ForeignKeyViolation as e:
                raise ValueError("no such approval epoch for this tenant") from e
            written = cur.fetchone() is not None
            conn.commit()
            return "written" if written else "duplicate"

    def history(self, tenant_id: str, decision_id: str) -> list[ApprovalRecord]:
        t, d = str(UUID(str(tenant_id))), str(UUID(str(decision_id)))
        with _as_tenant(t), connect() as conn, conn.cursor() as cur:
            return _history(cur, t, d)

    def revoked(self, tenant_id: str, epoch: str) -> bool:
        t, e = str(UUID(str(tenant_id))), str(UUID(str(epoch)))
        with _as_tenant(t), connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM order_plan_revocations WHERE tenant_id = %s AND epoch = %s",
                (t, e),
            )
            return cur.fetchone() is not None

    def current(self, tenant_id: str, decision_id: str) -> ApprovalRecord | None:
        """The latest approval while it is not revoked, read in one snapshot."""
        t, d = str(UUID(str(tenant_id))), str(UUID(str(decision_id)))
        with _as_tenant(t), connect(snapshot=True) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT a.record, r.epoch IS NOT NULL FROM order_plan_approvals a "
                "LEFT JOIN order_plan_revocations r "
                "ON r.tenant_id = a.tenant_id AND r.epoch = a.epoch "
                "WHERE a.tenant_id = %s AND a.decision_id = %s "
                "ORDER BY a.sequence DESC LIMIT 1",
                (t, d),
            )
            row = cur.fetchone()
            if row is None or row[1]:
                return None
            return ApprovalRecord.model_validate(row[0])
