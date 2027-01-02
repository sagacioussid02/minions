"""Postgres concern store (migration ``0077_resilience_concerns.sql``).

Append-only: one insert per concern (the unique key is the atomic "one per
cause"), one idempotent insert per observation receipt. Writes run as the
tenant (RLS) inside one transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from minions.db.connection import connect
from minions.resilience.concerns import Concern
from minions.resilience.store import (
    ConcernRecord,
    ObservationReceipt,
    _repo_key,
    concern_id,
    receipt_id,
)


class PostgresConcernStore:
    def record(self, concerns: list[Concern], now: datetime) -> list[ConcernRecord]:
        ids: list[tuple[str, str, str]] = []
        with connect() as conn, conn.cursor() as cur:
            for c in concerns:
                k = c.key
                cid = concern_id(k.tenant_id, k.project_id, k.repo_id, k.cause_key)
                cur.execute(
                    """
                    INSERT INTO resilience_concerns
                        (tenant_id, concern_id, project_id, repo_key, cause_key, episode, opened_at)
                    VALUES (%s, %s, %s, %s, %s, 1, %s)
                    ON CONFLICT (tenant_id, concern_id) DO NOTHING
                    """,
                    (k.tenant_id, cid, k.project_id, _repo_key(k.repo_id), k.cause_key, now),
                )
                for o in c.observations:
                    cur.execute(
                        """
                        INSERT INTO resilience_observations
                            (tenant_id, receipt_id, concern_id, detector, label, reason,
                             items, evidence, observed_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, receipt_id) DO NOTHING
                        """,
                        (
                            k.tenant_id,
                            receipt_id(cid, o),
                            cid,
                            o.detector,
                            o.label,
                            o.reason,
                            list(o.items),
                            list(o.evidence),
                            now,
                        ),
                    )
                ids.append((k.tenant_id, k.project_id, cid))
        out: list[ConcernRecord] = []
        for tenant, project, cid in ids:
            out.extend(r for r in self.list_for(tenant, project) if r.concern_id == cid)
        return out

    def list_for(self, tenant_id: str, project_id: str) -> list[ConcernRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT concern_id, repo_key, cause_key, episode, opened_at
                FROM resilience_concerns
                WHERE tenant_id = %s AND project_id = %s
                ORDER BY cause_key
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
                ORDER BY observed_at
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
                repo_id=None if h[1] == "*" else h[1],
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
