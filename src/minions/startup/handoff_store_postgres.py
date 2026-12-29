"""Postgres Alpha hand-off store (migration ``0066_startup_handoff.sql``).

Each change is one transaction that locks the row (``FOR UPDATE``), applies
the rule from :mod:`minions.startup.handoff` and writes, so two consumers or
a retried close cannot both win.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from minions.db.connection import connect
from minions.startup.authorize import AlphaDisposition
from minions.startup.handoff import (
    Consumer,
    Handoff,
    HandoffRefused,
    check_ack,
    check_block,
    check_close,
    handoff_id,
)
from minions.startup.transitions import ALPHA_INTENT_TYPE

_COLS = (
    "id, tenant_id, project_id, generation, type, version, mode, baseline_ref, repo_sha, "
    "verified_domains, gaps, owner_revision, settings_revision, correlation_id, status, "
    "consumer, ack_receipt, acknowledged_at, disposition, close_receipt, closed_at, "
    "blocked_reason, created_at, updated_at"
)


def _json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def _row(r: Any) -> Handoff:
    names = [c.strip() for c in _COLS.split(",")]
    d = dict(zip(names, r, strict=True))
    for k in ("id", "tenant_id", "project_id", "correlation_id"):
        d[k] = str(d[k])
    for k in ("verified_domains", "gaps", "ack_receipt", "close_receipt"):
        d[k] = _json(d[k])
    return Handoff.model_validate(d)


class PostgresHandoffStore:
    @contextmanager
    def _tx(self, conn: Any | None) -> Iterator[Any]:
        if conn is not None:
            with conn.cursor() as cur:
                yield cur
            return
        with connect() as own, own.cursor() as cur:
            yield cur

    def _locked(self, cur: Any, hid: str) -> Handoff:
        cur.execute(f"SELECT {_COLS} FROM startup_handoff WHERE id = %s FOR UPDATE", (hid,))
        r = cur.fetchone()
        if r is None:
            raise HandoffRefused("no such hand-off")
        return _row(r)

    def record(
        self, handoff: Handoff, *, now: datetime, conn: Any | None = None
    ) -> tuple[Handoff, bool]:
        h = handoff
        with self._tx(conn) as cur:
            cur.execute(
                "INSERT INTO startup_handoff (id, tenant_id, project_id, generation, type, "
                "version, mode, baseline_ref, repo_sha, verified_domains, gaps, owner_revision, "
                "settings_revision, correlation_id, created_at, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, "
                "%s, %s) ON CONFLICT DO NOTHING RETURNING id",
                (
                    h.id, h.tenant_id, h.project_id, h.generation, h.type, h.version, h.mode,
                    h.baseline_ref, h.repo_sha, json.dumps(h.verified_domains),
                    json.dumps(h.gaps), h.owner_revision, h.settings_revision,
                    h.correlation_id, now, now,
                ),
            )  # fmt: skip
            created = cur.fetchone() is not None
            cur.execute(f"SELECT {_COLS} FROM startup_handoff WHERE id = %s", (h.id,))
            return _row(cur.fetchone()), created

    def get(self, tenant_id: str, project_id: str, generation: int) -> Handoff | None:
        hid = handoff_id(tenant_id, project_id, generation, ALPHA_INTENT_TYPE)
        with self._tx(None) as cur:
            cur.execute(f"SELECT {_COLS} FROM startup_handoff WHERE id = %s", (hid,))
            r = cur.fetchone()
        return _row(r) if r is not None else None

    def acknowledge(
        self,
        handoff_id: str,
        consumer: Consumer,
        receipt: dict[str, Any],
        *,
        test_enrollment: bool,
        now: datetime,
    ) -> Handoff:
        with self._tx(None) as cur:
            h = self._locked(cur, handoff_id)
            if not check_ack(h, consumer, test_enrollment=test_enrollment):
                return h
            cur.execute(
                "UPDATE startup_handoff SET status = 'acknowledged', consumer = %s, "
                "ack_receipt = %s::jsonb, acknowledged_at = %s, updated_at = %s "
                f"WHERE id = %s RETURNING {_COLS}",
                (consumer, json.dumps(receipt), now, now, handoff_id),
            )
            return _row(cur.fetchone())

    def close(
        self,
        handoff_id: str,
        consumer: Consumer,
        disposition: AlphaDisposition,
        receipt: dict[str, Any],
        *,
        current_generation: int | None,
        test_enrollment: bool,
        now: datetime,
    ) -> Handoff:
        with self._tx(None) as cur:
            h = self._locked(cur, handoff_id)
            if not check_close(
                h,
                consumer,
                disposition,
                receipt,
                current_generation=current_generation,
                test_enrollment=test_enrollment,
            ):
                return h
            cur.execute(
                "UPDATE startup_handoff SET status = 'closed', disposition = %s, "
                "close_receipt = %s::jsonb, closed_at = %s, updated_at = %s "
                f"WHERE id = %s RETURNING {_COLS}",
                (disposition, json.dumps(receipt), now, now, handoff_id),
            )
            return _row(cur.fetchone())

    def block(self, handoff_id: str, reason: str, *, now: datetime) -> Handoff:
        with self._tx(None) as cur:
            h = self._locked(cur, handoff_id)
            check_block(h, reason)
            cur.execute(
                "UPDATE startup_handoff SET status = 'blocked', blocked_reason = %s, "
                f"updated_at = %s WHERE id = %s RETURNING {_COLS}",
                (reason, now, handoff_id),
            )
            return _row(cur.fetchone())


__all__ = ["PostgresHandoffStore"]
