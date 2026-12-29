"""Postgres budget hold store (migration ``0067_budget_holds.sql``).

- **reserve** is one transaction: it takes a per-project advisory lock, adds
  the project's effective spend in the window to its live holds with the
  shared rule, and writes the hold only if the headroom covers it. Two
  reservations for one project can't both take the same headroom.
- **record_spend** is one transaction: the cost row (through
  :func:`minions.cost.pg_insert`, the one cost-row writer) and the hold's
  consumed amount change together, so a call is never counted twice or
  missed.
- settle, mark_unknown and release lock the row (``FOR UPDATE``) and apply
  the rule from :mod:`minions.budget_holds.model`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import uuid4

from minions.budget_holds import model
from minions.budget_holds.committed import LIVE_SQL, effective_cost_sql, held_sql
from minions.budget_holds.model import BudgetExhaustedError, Hold, HoldRefusedError
from minions.cost import CostEntry, pg_insert
from minions.db.connection import connect

_COLS = (
    "id, tenant_id, project, operation, amount_usd, consumed_usd, status, reason, "
    "run_id, created_at, updated_at, closed_at"
)


def _hold(r: Any) -> Hold:
    return Hold(
        id=str(r[0]),
        tenant_id=str(r[1]),
        project=r[2],
        operation=r[3],
        amount_usd=float(r[4]),
        consumed_usd=float(r[5]),
        status=r[6],
        reason=r[7],
        run_id=r[8],
        created_at=r[9],
        updated_at=r[10],
        closed_at=r[11],
    )


def committed_in(cur: Any, *, tenant_id: str, project: str, since: datetime) -> float:
    """The shared rule in SQL for one project: effective spend since
    ``since`` plus its live holds."""
    # One statement, so one snapshot (#166): two SELECTs under READ COMMITTED
    # could see the ledger before a concurrent settlement and the holds
    # after it, and undercount what is committed.
    cur.execute(
        "SELECT (SELECT COALESCE(SUM(c.cost_usd), 0) FROM cost_log c "
        "WHERE c.tenant_id = %s AND c.project = %s AND c.ts >= %s AND "
        f"{effective_cost_sql('c')}) + "
        f"(SELECT COALESCE(SUM({held_sql('h')}), 0) FROM budget_holds h "
        f"WHERE h.tenant_id = %s AND h.project = %s AND h.{LIVE_SQL})",
        (tenant_id, project, since, tenant_id, project),
    )
    return float(cur.fetchone()[0] or 0.0)


def _replaces(cur: Any, hold: Hold, entry: CostEntry) -> float:
    """What ``entry`` replaces of this hold's consumption (see
    :func:`model.superseded_under`), read in the same transaction."""
    if entry.kind != "final" or not entry.supersedes:
        return 0.0
    cur.execute(
        "SELECT ts, project, cost_usd, tenant_id, run_id, payload FROM cost_log "
        "WHERE tenant_id = %s AND payload->>'entry_id' = %s "
        "AND COALESCE(payload->>'kind', 'final') = 'estimate'",
        (entry.tenant_id, entry.supersedes),
    )
    rows = cur.fetchall()
    if len(rows) != 1:
        return 0.0
    ts, project, cost, tenant, run_id, payload = rows[0]
    payload = payload or {}
    estimate = CostEntry(
        timestamp=ts,
        project=project or "",
        decision_id="",
        role="",
        model="",
        input_tokens=0,
        output_tokens=0,
        cost_usd=float(cost or 0.0),
        tenant_id=str(tenant) if tenant is not None else None,
        run_id=payload.get("run_id") or (str(run_id) if run_id is not None else None),
        entry_id=payload.get("entry_id") or None,
        kind="estimate",
    )
    return model.superseded_under(hold, entry, estimate)


class PostgresHoldStore:
    def reserve(
        self,
        *,
        tenant_id: str,
        project: str,
        operation: str,
        amount_usd: float,
        cap_usd: float,
        since: datetime,
        now: datetime,
        run_id: str | None = None,
    ) -> Hold:
        model.check_new(tenant_id, project, operation, amount_usd)
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"budget_hold:{tenant_id}:{project}",),
            )
            committed = committed_in(cur, tenant_id=str(tenant_id), project=project, since=since)
            headroom = cap_usd - committed
            if amount_usd > headroom:
                raise BudgetExhaustedError(
                    f"{project}'s budget can't cover ${amount_usd:.2f} for {operation}: "
                    f"${max(headroom, 0.0):.2f} of ${cap_usd:.2f} is left",
                    headroom_usd=max(headroom, 0.0),
                    asked_usd=amount_usd,
                )
            cur.execute(
                "INSERT INTO budget_holds (id, tenant_id, project, operation, amount_usd, "
                "run_id, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                f"RETURNING {_COLS}",
                (str(uuid4()), str(tenant_id), project, operation, amount_usd, run_id, now, now),
            )
            return _hold(cur.fetchone())

    def record_spend(self, hold_id: str, entry: CostEntry, *, now: datetime) -> None:
        with connect() as conn, conn.cursor() as cur:
            # The same per-project lock reserve() takes, before the hold's row
            # lock (#166), so a settlement and a reservation for one project
            # never interleave. The lock key comes from the hold itself.
            cur.execute("SELECT tenant_id, project FROM budget_holds WHERE id = %s", (hold_id,))
            scope = cur.fetchone()
            if scope is not None:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"budget_hold:{scope[0]}:{scope[1]}",),
                )
            cur.execute(f"SELECT {_COLS} FROM budget_holds WHERE id = %s FOR UPDATE", (hold_id,))
            row = cur.fetchone()
            pg_insert(cur, entry)
            if row is None:
                return
            hold = _hold(row)
            if not model.matches(hold, entry.tenant_id, entry.project):
                return
            new = model.consume(
                hold, entry.cost_usd, now=now, replaces_usd=_replaces(cur, hold, entry)
            )
            if new is hold:
                return
            cur.execute(
                "UPDATE budget_holds SET consumed_usd = %s, updated_at = %s WHERE id = %s",
                (new.consumed_usd, now, hold_id),
            )

    def _change(self, hold_id: str, fn: Callable[[Hold], Hold]) -> Hold:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLS} FROM budget_holds WHERE id = %s FOR UPDATE", (hold_id,))
            row = cur.fetchone()
            if row is None:
                raise HoldRefusedError(f"no budget hold {hold_id}")
            old = _hold(row)
            new = fn(old)
            if new == old:
                return old
            cur.execute(
                "UPDATE budget_holds SET status = %s, reason = %s, closed_at = %s, "
                f"updated_at = %s WHERE id = %s RETURNING {_COLS}",
                (new.status, new.reason, new.closed_at, new.updated_at, hold_id),
            )
            return _hold(cur.fetchone())

    def settle(self, hold_id: str, *, now: datetime) -> Hold:
        return self._change(hold_id, lambda h: model.settle(h, now=now))

    def mark_unknown(self, hold_id: str, reason: str, *, now: datetime) -> Hold:
        return self._change(hold_id, lambda h: model.mark_unknown(h, reason, now=now))

    def release(self, hold_id: str, reason: str, *, now: datetime) -> Hold:
        return self._change(hold_id, lambda h: model.release(h, reason, now=now))

    def get(self, hold_id: str) -> Hold | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {_COLS} FROM budget_holds WHERE id = %s", (hold_id,))
            row = cur.fetchone()
        return _hold(row) if row is not None else None

    def live(self, *, tenant_id: str | None = None, project: str | None = None) -> list[Hold]:
        where = [LIVE_SQL]
        params: list[Any] = []
        if tenant_id is not None:
            where.append("tenant_id = %s")
            params.append(str(tenant_id))
        if project is not None:
            where.append("project = %s")
            params.append(project)
        with connect() as conn, conn.cursor() as cur:
            # Until migration 0067 has run there is no table and so no holds;
            # every budget check reads this, so a missing table must not fail it.
            cur.execute("SELECT to_regclass('budget_holds') IS NOT NULL")
            present = cur.fetchone()
            if not (present and present[0]):
                return []
            cur.execute(
                f"SELECT {_COLS} FROM budget_holds WHERE {' AND '.join(where)} ORDER BY created_at",
                tuple(params),
            )
            return [_hold(r) for r in cur.fetchall()]


__all__ = ["PostgresHoldStore", "committed_in"]
