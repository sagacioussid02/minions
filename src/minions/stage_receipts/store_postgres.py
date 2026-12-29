"""Postgres stage receipt store (migration ``0070_order_stage_receipts.sql``).

Append-only: an INSERT that meets an existing (tenant, idempotency key) does
nothing, and the stored row is read back to tell a duplicate from a conflict.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from minions.db.connection import connect
from minions.stage_receipts.model import StageReceipt
from minions.stage_receipts.store import (
    PutResult,
    check_write_scope,
    compare,
    ordered,
    read_allowed,
    scope_args,
)

_COLS = (
    "id, tenant_id, project, generation, decision_id, approved_revision, order_id, "
    "order_revision, attempt_id, repo, pr_number, head_sha, merge_sha, environment, kind, "
    "status, source_time, observed_at, source, reference, idempotency_key"
)
_READ = (
    "tenant_id, project, generation, decision_id, approved_revision, order_id, "
    "order_revision, attempt_id, repo, pr_number, head_sha, merge_sha, environment, kind, "
    "status, source_time, observed_at, source, reference"
)
_FIELDS = tuple(c.strip() for c in _READ.split(","))


def _receipt(row: Any) -> StageReceipt:
    values = dict(zip(_FIELDS, row, strict=True))
    values["tenant_id"] = str(values["tenant_id"])
    return StageReceipt.model_validate(values)


class PostgresStageReceiptStore:
    def put(self, receipt: StageReceipt) -> PutResult:
        check_write_scope(receipt)  # RLS refuses it too; fail the same way as JSON
        r = receipt
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO order_stage_receipts ({_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s) ON CONFLICT (tenant_id, idempotency_key) DO NOTHING RETURNING id",
                (
                    r.id, r.tenant_id, r.project, r.generation, r.decision_id,
                    r.approved_revision, r.order_id, r.order_revision, r.attempt_id, r.repo,
                    r.pr_number, r.head_sha, r.merge_sha, r.environment, r.kind, r.status,
                    r.source_time, r.observed_at, r.source, r.reference, r.idempotency_key,
                ),
            )  # fmt: skip
            if cur.fetchone() is not None:
                conn.commit()
                return "written"
            cur.execute(
                f"SELECT {_READ} FROM order_stage_receipts "
                "WHERE tenant_id = %s AND idempotency_key = %s",
                (r.tenant_id, r.idempotency_key),
            )
            row = cur.fetchone()
            conn.rollback()
        if row is None:  # pragma: no cover - append-only table, nothing deletes
            raise RuntimeError("stage receipt vanished during put")
        return compare(_receipt(row), receipt)

    def for_decisions(
        self, tenant_id: str, project: str, decision_ids: Iterable[str]
    ) -> list[StageReceipt]:
        tenant, want = scope_args(tenant_id, decision_ids)
        if not want or not read_allowed(tenant):
            return []
        ids = sorted(want)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_READ} FROM order_stage_receipts WHERE tenant_id = %s "
                "AND project = %s AND decision_id = ANY(%s)",
                (tenant, project, ids),
            )
            rows = cur.fetchall()
            conn.rollback()
        return ordered(_receipt(r) for r in rows)
