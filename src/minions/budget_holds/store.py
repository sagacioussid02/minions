"""Budget hold store: interface and JSON backend (task 5).

Same 3-file pattern as every store: this file, ``store_postgres``
(migration ``0067_budget_holds.sql``) and ``store_factory``. The rules live
in :mod:`minions.budget_holds.model` and the one budget-check rule in
:mod:`minions.budget_holds.committed`; the stores only apply them
atomically.

The JSON backend is for development and tests. It serializes with a
process lock, which is enough for one process; the Postgres store is the
one that holds across workers.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from minions.budget_holds import model
from minions.budget_holds.committed import committed_usd, with_allocations
from minions.budget_holds.model import BudgetExhaustedError, Hold, HoldRefusedError
from minions.cost import CostEntry


class HoldStoreLike(Protocol):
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
        """Check the headroom and write the hold in one step, or raise
        :class:`BudgetExhaustedError`. ``cap_usd`` is the project's limit for the
        window that starts at ``since``."""
        ...

    def record_spend(self, hold_id: str, entry: CostEntry, *, now: datetime) -> None:
        """Write the cost row, stamped with the hold it belongs to, in one
        write. The same entry recorded again identically writes nothing; the
        same entry id with other content is refused."""
        ...

    def settle(self, hold_id: str, *, now: datetime) -> Hold: ...

    def mark_unknown(self, hold_id: str, reason: str, *, now: datetime) -> Hold: ...

    def release(self, hold_id: str, reason: str, *, now: datetime) -> Hold: ...

    def get(self, hold_id: str) -> Hold | None: ...

    def live(self, *, tenant_id: str | None = None, project: str | None = None) -> list[Hold]: ...


def _to_row(h: Hold) -> dict[str, Any]:
    d = asdict(h)
    for k in ("created_at", "updated_at", "closed_at"):
        if d[k] is not None:
            d[k] = d[k].isoformat()
    return d


def _from_row(d: dict[str, Any]) -> Hold:
    return Hold(
        id=d["id"],
        tenant_id=d["tenant_id"],
        project=d["project"],
        operation=d["operation"],
        amount_usd=float(d["amount_usd"]),
        consumed_usd=float(d.get("consumed_usd", 0.0)),
        status=d.get("status", "open"),
        reason=d.get("reason"),
        run_id=d.get("run_id"),
        created_at=datetime.fromisoformat(d["created_at"]),
        updated_at=datetime.fromisoformat(d["updated_at"]),
        closed_at=datetime.fromisoformat(d["closed_at"]) if d.get("closed_at") else None,
    )


class HoldStore:
    """JSON-file holds; the cost rows go to the JSONL cost log at ``cost_log_path``."""

    def __init__(self, path: Path, *, cost_log_path: Path | None = None) -> None:
        self._path = path
        self._cost_log_path = cost_log_path
        self._lock = threading.Lock()

    # -- file -----------------------------------------------------------------

    def _read(self) -> dict[str, Hold]:
        if not self._path.exists():
            return {}
        raw = json.loads(self._path.read_text() or "{}")
        return {k: _from_row(v) for k, v in raw.items()}

    def _write(self, holds: dict[str, Hold]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: _to_row(v) for k, v in holds.items()}, indent=2))
        tmp.replace(self._path)

    def _cost_path(self) -> Path:
        from minions.cost import get_log_path

        return self._cost_log_path or get_log_path()

    def _change(self, hold_id: str, fn: Any) -> Hold:
        with self._lock:
            holds = self._read()
            h = holds.get(hold_id)
            if h is None:
                raise HoldRefusedError(f"no budget hold {hold_id}")
            new = fn(h)
            holds[hold_id] = new
            self._write(holds)
            return new  # type: ignore[no-any-return]

    # -- interface ------------------------------------------------------------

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
        from minions.cost import read_log

        with self._lock:
            holds = self._read()
            committed = committed_usd(
                read_log(self._cost_path(), tenant_id=str(tenant_id)),
                holds.values(),
                tenant_id=str(tenant_id),
                project=project,
                since=since,
            )
            headroom = cap_usd - committed
            if amount_usd > headroom:
                raise BudgetExhaustedError(
                    f"{project}'s budget can't cover ${amount_usd:.2f} for {operation}: "
                    f"${max(headroom, 0.0):.2f} of ${cap_usd:.2f} is left",
                    headroom_usd=max(headroom, 0.0),
                    asked_usd=amount_usd,
                )
            hold = Hold(
                id=str(uuid4()),
                tenant_id=str(tenant_id),
                project=project,
                operation=operation,
                amount_usd=amount_usd,
                run_id=run_id,
                created_at=now,
                updated_at=now,
            )
            holds[hold.id] = hold
            self._write(holds)
            return hold

    def record_spend(self, hold_id: str, entry: CostEntry, *, now: datetime) -> None:
        from dataclasses import replace

        from minions.cost import read_log

        with self._lock:
            holds = self._read()
            h = holds.get(hold_id)
            belongs = h is not None and h.live and model.matches(h, entry.tenant_id, entry.project)
            row = replace(entry, hold_id=hold_id) if belongs else entry
            p = self._cost_path()
            if row.entry_id:
                for old in read_log(p):
                    if old.entry_id == row.entry_id and str(old.tenant_id or "") == str(
                        row.tenant_id or ""
                    ):
                        if old.to_dict() == row.to_dict():
                            return  # an identical replay: already recorded once
                        raise HoldRefusedError(
                            f"cost entry {row.entry_id} is already recorded with other content"
                        )
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a") as f:
                f.write(json.dumps(row.to_dict()) + "\n")
            if belongs and h is not None:
                # The gross amount observed, for display; headroom reads the
                # ledger (budget_holds.committed).
                holds[hold_id] = model.consume(h, entry.cost_usd, now=now)
                self._write(holds)

    def _exact(self, holds: list[Hold]) -> list[Hold]:
        """The holds with their consumption read from the ledger."""
        from minions.cost import read_log

        if not holds:
            return []
        return with_allocations(holds, read_log(self._cost_path()))

    def settle(self, hold_id: str, *, now: datetime) -> Hold:
        return self._change(hold_id, lambda h: model.settle(h, now=now))

    def mark_unknown(self, hold_id: str, reason: str, *, now: datetime) -> Hold:
        return self._change(hold_id, lambda h: model.mark_unknown(h, reason, now=now))

    def release(self, hold_id: str, reason: str, *, now: datetime) -> Hold:
        return self._change(hold_id, lambda h: model.release(h, reason, now=now))

    def get(self, hold_id: str) -> Hold | None:
        h = self._read().get(hold_id)
        return None if h is None else self._exact([h])[0]

    def live(self, *, tenant_id: str | None = None, project: str | None = None) -> list[Hold]:
        mine = sorted(
            (
                h
                for h in self._read().values()
                if h.live
                and (tenant_id is None or h.tenant_id == str(tenant_id))
                and (project is None or h.project == project)
            ),
            key=lambda h: h.created_at,
        )
        return self._exact(mine)


__all__ = ["HoldStore", "HoldStoreLike"]
