"""Postgres concern store (migration ``0077_resilience_concerns.sql``).

Every read and write runs as the tenant: the connection is opened inside
``tenant_scope`` so the app role and the transaction-local ``app.tenant_id``
apply (RLS), and it refuses to run when another tenant is already active.
A batch is one transaction: it spans one tenant, each concern and receipt
is inserted once (``ON CONFLICT DO NOTHING``) and then read back and
compared field by field, so a colliding id or a receipt key holding a
different payload aborts the whole batch. Reads back use the same
transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from minions.db.connection import active_tenant, connect, tenant_scope
from minions.resilience.concerns import Concern
from minions.resilience.store import (
    ConcernRecord,
    ConcernStoreError,
    ObservationReceipt,
    concern_id,
    receipt_id,
    validate_batch,
)


def _scope_ok(tenant_id: str) -> None:
    if not tenant_id.strip():
        raise ConcernStoreError("a concern read or write needs its tenant")
    current = active_tenant()
    if current is not None and current != tenant_id:
        raise ConcernStoreError("another tenant is active")


class PostgresConcernStore:
    def record(self, concerns: list[Concern], now: datetime) -> list[ConcernRecord]:
        tenant = validate_batch(concerns)
        if tenant is None:
            return []
        _scope_ok(tenant)
        touched: list[tuple[str, str]] = []
        with tenant_scope(tenant), connect() as conn, conn.cursor() as cur:
            for c in concerns:
                k = c.key
                cid = concern_id(k.tenant_id, k.project_id, k.repo_id, k.cause_key)
                try:
                    # a different id for the same logical cause hits the
                    # logical unique constraint and aborts the whole batch
                    cur.execute(
                        """
                        INSERT INTO resilience_concerns
                            (tenant_id, concern_id, project_id, repo_id, cause_key,
                             episode, opened_at)
                        VALUES (%s, %s, %s, %s, %s, 1, %s)
                        ON CONFLICT (tenant_id, concern_id) DO NOTHING
                        """,
                        (k.tenant_id, cid, k.project_id, k.repo_id, k.cause_key, now),
                    )
                except psycopg.errors.UniqueViolation as e:
                    raise ConcernStoreError("a different id holds this logical cause") from e
                cur.execute(
                    "SELECT tenant_id::text, project_id, repo_id, cause_key, episode"
                    " FROM resilience_concerns WHERE tenant_id = %s AND concern_id = %s",
                    (k.tenant_id, cid),
                )
                row = cur.fetchone()
                want_row = (k.tenant_id, k.project_id, k.repo_id, k.cause_key, 1)
                if row is None or tuple(row) != want_row:
                    raise ConcernStoreError("concern id collides with a different stored identity")
                for o in c.observations:
                    rid = receipt_id(cid, o)
                    try:
                        cur.execute(
                            """
                            INSERT INTO resilience_observations
                                (tenant_id, receipt_id, concern_id, detector, label, reason,
                                 items, evidence, observed_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (tenant_id, receipt_id) DO NOTHING
                            """,
                            (k.tenant_id, rid, cid, o.detector, o.label, o.reason,
                             list(o.items), list(o.evidence), now),
                        )  # fmt: skip
                    except psycopg.errors.UniqueViolation as e:
                        raise ConcernStoreError("another receipt id holds this observation") from e
                    cur.execute(
                        "SELECT concern_id, detector, label, reason, items, evidence"
                        " FROM resilience_observations WHERE tenant_id = %s AND receipt_id = %s",
                        (k.tenant_id, rid),
                    )
                    got = cur.fetchone()
                    want = (cid, o.detector, o.label, o.reason, list(o.items), list(o.evidence))
                    if got is None or (got[0], got[1], got[2], got[3], list(got[4] or []),
                                       list(got[5] or [])) != want:  # fmt: skip
                        raise ConcernStoreError("receipt key already holds a different payload")
                if (k.project_id, cid) not in touched:
                    touched.append((k.project_id, cid))
            records = {
                r.concern_id: r
                for project in {p for p, _ in touched}
                for r in _list(cur, tenant, project)
            }
        return [records[cid] for _, cid in touched if cid in records]

    def list_for(self, tenant_id: str, project_id: str) -> list[ConcernRecord]:
        _scope_ok(tenant_id)
        with tenant_scope(tenant_id), connect(snapshot=True) as conn, conn.cursor() as cur:
            return _list(cur, tenant_id, project_id)


def _list(cur: Any, tenant_id: str, project_id: str) -> list[ConcernRecord]:
    cur.execute(
        """
        SELECT concern_id, repo_id, cause_key, episode, opened_at
        FROM resilience_concerns
        WHERE tenant_id = %s AND project_id = %s
        ORDER BY cause_key, concern_id
        """,
        (tenant_id, project_id),
    )
    heads = cur.fetchall()
    if not heads:
        return []
    cur.execute(
        """
        SELECT receipt_id, concern_id, detector, label, reason, items, evidence, observed_at
        FROM resilience_observations
        WHERE tenant_id = %s AND concern_id = ANY(%s)
        ORDER BY observed_at, receipt_id
        """,
        (tenant_id, [h[0] for h in heads]),
    )
    by: dict[str, list[ObservationReceipt]] = {}
    for r in cur.fetchall():
        by.setdefault(r[1], []).append(_receipt(r))
    return [
        ConcernRecord(
            concern_id=h[0],
            tenant_id=tenant_id,
            project_id=project_id,
            repo_id=h[1],
            cause_key=h[2],
            episode=int(h[3]),
            opened_at=h[4],
            receipts=tuple(by.get(h[0], [])),
        )
        for h in heads
    ]


def _receipt(r: tuple[Any, ...]) -> ObservationReceipt:
    return ObservationReceipt(
        receipt_id=r[0],
        concern_id=r[1],
        detector=r[2],
        label=r[3],
        reason=r[4],
        items=tuple(r[5] or ()),
        evidence=tuple(r[6] or ()),
        observed_at=r[7],
    )
