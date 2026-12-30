"""Postgres budget hold store (migration ``0067_budget_holds.sql``).

- **reserve** is one transaction: it takes a per-project advisory lock, adds
  the project's effective spend in the window to its live holds with the
  shared rule, and writes the hold only if the headroom covers it. Two
  reservations for one project can't both take the same headroom.
- **record_spend** is one transaction: the cost row (through
  :func:`minions.cost.pg_insert`, the one cost-row writer), stamped with the
  hold it belongs to, and the hold's observed gross amount change together.
  An identical replay of an entry writes nothing; the same entry id with
  other content is refused. What a hold has *consumed* for headroom is read
  from the stamped ledger rows (``committed.allocated_sql``), never from the
  stored gross amount (#166).
- settle, mark_unknown and release lock the row (``FOR UPDATE``) and apply
  the rule from :mod:`minions.budget_holds.model`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from minions.budget_holds import model
from minions.budget_holds.committed import LIVE_SQL, allocated_sql, effective_cost_sql, held_sql
from minions.budget_holds.model import BudgetExhaustedError, Hold, HoldRefusedError
from minions.cost import CostEntry, pg_insert
from minions.db.connection import connect

_COLS = (
    "id, tenant_id, project, operation, amount_usd, consumed_usd, status, reason, "
    "run_id, created_at, updated_at, closed_at"
)


#: The same columns with consumption read from the ledger, for reads.
_EXACT_COLS = _COLS.replace("consumed_usd", f"{allocated_sql('budget_holds')} AS consumed_usd")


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


def _lock_key(tenant_id: object, project: str) -> str:
    """The per-project lock key, in one spelling (#166): a tenant UUID in
    any case or form gives the same key, so reserve() and record_spend()
    always take the same lock for the same project."""
    return f"budget_hold:{UUID(str(tenant_id))}:{project}"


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
                (_lock_key(tenant_id, project),),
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
                    (_lock_key(scope[0], scope[1]),),
                )
            cur.execute(f"SELECT {_COLS} FROM budget_holds WHERE id = %s FOR UPDATE", (hold_id,))
            row = cur.fetchone()
            hold = _hold(row) if row is not None else None
            belongs = (
                hold is not None
                and hold.live
                and model.matches(hold, entry.tenant_id, entry.project)
            )
            stamped = replace(entry, hold_id=hold_id) if belongs else entry
            if stamped.entry_id:
                cur.execute(
                    "SELECT payload FROM cost_log WHERE tenant_id IS NOT DISTINCT FROM %s "
                    "AND payload->>'entry_id' = %s",
                    (stamped.tenant_id, stamped.entry_id),
                )
                prior = [r[0] for r in cur.fetchall()]
                if prior:
                    if all(p == stamped.to_dict() for p in prior):
                        return  # an identical replay: already recorded once
                    raise HoldRefusedError(
                        f"cost entry {stamped.entry_id} is already recorded with other content"
                    )
            pg_insert(cur, stamped)
            if hold is None or not belongs:
                return
            # The gross amount observed, for display; headroom reads the
            # stamped ledger rows.
            new = model.consume(hold, entry.cost_usd, now=now)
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
            cur.execute(f"SELECT {_EXACT_COLS} FROM budget_holds WHERE id = %s", (hold_id,))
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
                f"SELECT {_EXACT_COLS} FROM budget_holds WHERE {' AND '.join(where)} "
                "ORDER BY created_at",
                tuple(params),
            )
            return [_hold(r) for r in cur.fetchall()]


__all__ = ["PostgresHoldStore", "committed_in"]
