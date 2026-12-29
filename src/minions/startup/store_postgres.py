"""Postgres startup store (migration ``0064_startup_records.sql``).

Every state change is one transaction that locks the operation row
(``FOR UPDATE``) and checks its claim before writing, so concurrent
triggers and stale workers cannot both win.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from minions.db.connection import connect
from minions.startup.model import OperationPhase, Outcome, StartupOperation, StartupRecord
from minions.startup.store import (
    CLAIMABLE,
    FINAL_OUTCOMES,
    STOP_OUTCOMES,
    operation_id,
)

_REC_COLS = (
    "tenant_id, project_id, generation, phase, status, repo_id, repo_sha, baseline_ref, "
    "reason, block_kind, retry_at, successor_receipt, created_at, updated_at"
)
_OP_COLS = (
    "id, tenant_id, project_id, generation, phase, attempt, attempt_token, lease_until, "
    "committed_at, outcome, receipts, budget_state, created_at, updated_at"
)


def _json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def _record(r: Any) -> StartupRecord:
    return StartupRecord(
        tenant_id=str(r[0]), project_id=str(r[1]), generation=r[2], phase=r[3], status=r[4],
        repo_id=r[5], repo_sha=r[6], baseline_ref=r[7], reason=r[8], block_kind=r[9],
        retry_at=r[10], successor_receipt=_json(r[11]), created_at=r[12], updated_at=r[13],
    )  # fmt: skip


def _operation(r: Any) -> StartupOperation:
    outcome = _json(r[9])
    return StartupOperation(
        id=str(r[0]), tenant_id=str(r[1]), project_id=str(r[2]), generation=r[3], phase=r[4],
        attempt=r[5], attempt_token=str(r[6]) if r[6] is not None else None,
        lease_until=r[7], committed_at=r[8],
        outcome=Outcome.model_validate(outcome) if outcome else None,
        receipts=_json(r[10]) or [], budget_state=_json(r[11]) or {},
        created_at=r[12], updated_at=r[13],
    )  # fmt: skip


class PostgresStartupStore:
    @contextmanager
    def _tx(self, conn: Any | None) -> Iterator[Any]:
        """A cursor in the caller's transaction, or in a new one committed on exit."""
        if conn is not None:
            with conn.cursor() as cur:
                yield cur
            return
        with connect() as own, own.cursor() as cur:
            yield cur

    # ---- records ----------------------------------------------------------

    def ensure_record(
        self, tenant_id: str, project_id: str, generation: int, *, conn: Any | None = None
    ) -> StartupRecord:
        with self._tx(conn) as cur:
            cur.execute(
                "INSERT INTO project_startup (tenant_id, project_id, generation) "
                "VALUES (%s, %s, %s) ON CONFLICT (tenant_id, project_id, generation) DO NOTHING",
                (tenant_id, project_id, generation),
            )
            cur.execute(
                f"SELECT {_REC_COLS} FROM project_startup "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (tenant_id, project_id, generation),
            )
            return _record(cur.fetchone())

    def get_record(self, tenant_id: str, project_id: str, generation: int) -> StartupRecord | None:
        with self._tx(None) as cur:
            cur.execute(
                f"SELECT {_REC_COLS} FROM project_startup "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (tenant_id, project_id, generation),
            )
            r = cur.fetchone()
        return _record(r) if r else None

    # ---- operations -------------------------------------------------------

    def get_operation(self, op_id: str) -> StartupOperation | None:
        with self._tx(None) as cur:
            cur.execute(f"SELECT {_OP_COLS} FROM startup_operations WHERE id = %s", (op_id,))
            r = cur.fetchone()
        return _operation(r) if r else None

    def open_operation(
        self,
        tenant_id: str,
        project_id: str,
        generation: int,
        phase: OperationPhase,
        *,
        conn: Any | None = None,
    ) -> tuple[StartupOperation, bool]:
        op_id = operation_id(tenant_id, project_id, generation, phase)
        with self._tx(conn) as cur:
            cur.execute(
                "INSERT INTO startup_operations (id, tenant_id, project_id, generation, phase) "
                "VALUES (%s, %s, %s, %s, %s) "
                # No conflict target: the deterministic id and the
                # one-per-phase key are both unique, and two triggers racing
                # can hit either one first (found by the 8-trigger test).
                "ON CONFLICT DO NOTHING",
                (op_id, tenant_id, project_id, generation, phase),
            )
            created = cur.rowcount == 1
            if created:
                cur.execute(
                    "UPDATE project_startup SET status = 'queued', updated_at = NOW() "
                    "WHERE tenant_id = %s AND project_id = %s AND generation = %s "
                    "AND status = 'awaiting_completion' AND phase = %s",
                    (tenant_id, project_id, generation, phase),
                )
            cur.execute(
                f"SELECT {_OP_COLS} FROM startup_operations "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s AND phase = %s",
                (tenant_id, project_id, generation, phase),
            )
            return _operation(cur.fetchone()), created

    def _locked(self, cur: Any, op_id: str) -> tuple[StartupOperation, StartupRecord] | None:
        cur.execute(f"SELECT {_OP_COLS} FROM startup_operations WHERE id = %s FOR UPDATE", (op_id,))
        r = cur.fetchone()
        if r is None:
            return None
        op = _operation(r)
        cur.execute(
            f"SELECT {_REC_COLS} FROM project_startup "
            "WHERE tenant_id = %s AND project_id = %s AND generation = %s FOR UPDATE",
            (op.tenant_id, op.project_id, op.generation),
        )
        return op, _record(cur.fetchone())

    def claim(self, op_id: str, *, now: datetime, lease: timedelta) -> StartupOperation | None:
        with self._tx(None) as cur:
            got = self._locked(cur, op_id)
            if got is None:
                return None
            op, rec = got
            if op.committed or op.lease_live(now) or rec.status not in CLAIMABLE:
                return None
            token = str(uuid.uuid4())
            cur.execute(
                "UPDATE startup_operations SET attempt = attempt + 1, attempt_token = %s, "
                "lease_until = %s, updated_at = %s WHERE id = %s",
                (token, now + lease, now, op_id),
            )
            cur.execute(
                "UPDATE project_startup SET status = 'running', updated_at = %s "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (now, op.tenant_id, op.project_id, op.generation),
            )
            cur.execute(f"SELECT {_OP_COLS} FROM startup_operations WHERE id = %s", (op_id,))
            return _operation(cur.fetchone())

    def finish(self, op_id: str, attempt_token: str, outcome: Outcome, *, now: datetime) -> bool:
        with self._tx(None) as cur:
            got = self._locked(cur, op_id)
            if got is None:
                return False
            op, rec = got
            if op.committed or op.attempt_token != attempt_token or not op.lease_live(now):
                return False
            if rec.status == "superseded":
                return False
            final = outcome.status in FINAL_OUTCOMES
            cur.execute(
                "UPDATE startup_operations SET committed_at = %s, outcome = %s::jsonb, "
                "attempt_token = NULL, lease_until = NULL, updated_at = %s WHERE id = %s",
                (now if final else None, outcome.model_dump_json(), now, op_id),
            )
            cur.execute(
                "UPDATE project_startup SET status = %s, reason = %s, block_kind = %s, "
                "retry_at = %s, baseline_ref = COALESCE(%s, baseline_ref), "
                "repo_sha = COALESCE(%s, repo_sha), "
                "successor_receipt = COALESCE(%s::jsonb, successor_receipt), updated_at = %s "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (
                    outcome.status, outcome.reason, outcome.block_kind, outcome.retry_at,
                    outcome.baseline_ref, outcome.repo_sha,
                    json.dumps(outcome.successor_receipt)
                    if outcome.successor_receipt is not None else None,
                    now, op.tenant_id, op.project_id, op.generation,
                ),
            )  # fmt: skip
            return True

    def reopen(self, op_id: str, *, now: datetime) -> StartupOperation | None:
        with self._tx(None) as cur:
            got = self._locked(cur, op_id)
            if got is None:
                return None
            op, rec = got
            if op.committed or rec.status not in STOP_OUTCOMES:
                return None
            cur.execute(
                "UPDATE project_startup SET status = 'queued', retry_at = NULL, updated_at = %s "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (now, op.tenant_id, op.project_id, op.generation),
            )
            cur.execute("UPDATE startup_operations SET updated_at = %s WHERE id = %s", (now, op_id))
            cur.execute(f"SELECT {_OP_COLS} FROM startup_operations WHERE id = %s", (op_id,))
            return _operation(cur.fetchone())

    def supersede(self, tenant_id: str, project_id: str, generation: int) -> bool:
        with self._tx(None) as cur:
            cur.execute(
                "UPDATE project_startup SET status = 'superseded', updated_at = NOW() "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s "
                "AND status <> 'superseded'",
                (tenant_id, project_id, generation),
            )
            changed = bool(cur.rowcount == 1)
            if changed:
                # Fence the old generation: its outstanding tokens stop validating.
                cur.execute(
                    "UPDATE startup_operations SET attempt_token = NULL, lease_until = NULL, "
                    "updated_at = NOW() WHERE tenant_id = %s AND project_id = %s "
                    "AND generation = %s AND committed_at IS NULL",
                    (tenant_id, project_id, generation),
                )
            return changed
