"""The one budget-check rule: committed = effective spend + live holds.

Every check that decides whether money may be spent uses this, so the
operator's daily cap and a project's own budget can't disagree about what
has been committed:

- **effective spend** is the canonical ledger definition from
  :mod:`minions.cost`: every cost-log row counts except an estimate that a
  final supersedes;
- **held** is what is left of each live hold (``open`` or ``unknown``),
  never below zero and never above its amount, whatever its age.

**What a hold has consumed is read from the ledger, exactly (#166).** A cost
row written under a hold carries its ``hold_id``. A hold has consumed the
*effective* rows allocated to it: rows stamped with its id, and an
unstamped final or correction that supersedes or corrects one of its rows.
So an estimate then its final count once, a negative correction gives
headroom back to the hold it corrects, and an estimate under one hold
superseded by a final under another stops counting against the first
(which keeps its whole reservation again, never less). Nothing is inferred
from a run id or a time. A hold's stored ``consumed_usd`` is the gross
amount observed at write time, kept for display; no headroom decision uses
it. A live hold with no stamped rows (one written before stamping) keeps
its whole amount, conservatively.

The rule exists twice, in Python (:func:`committed_usd`, over entries and
holds already read) and in SQL (:func:`effective_cost_sql`,
:func:`held_sql`), which the Postgres paths use so a reservation can check
and write in one transaction. A parity test runs both over the same rows.

A hold's ``project`` is the cost log's project name (the manifest name), so
the two sides add up per project.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime

from minions.budget_holds.model import Hold
from minions.cost import CostEntry, effective_entries


def allocated_usd(hold: Hold, entries: Iterable[CostEntry]) -> float:
    """What ``hold`` has consumed: the effective ledger rows allocated to it
    (see the module docstring), never below zero. ``entries`` must be the
    hold's tenant's whole ledger, so supersession is read across it."""
    all_entries = list(entries)
    tagged = {e.entry_id: e.hold_id for e in all_entries if e.entry_id and e.hold_id}
    total = 0.0
    for e in effective_entries(all_entries):
        if str(e.tenant_id or "") != hold.tenant_id or e.project != hold.project:
            continue
        owner = e.hold_id or tagged.get(e.supersedes or "") or tagged.get(e.corrects or "")
        if owner == hold.id:
            total += e.cost_usd
    return max(total, 0.0)


def with_allocations(holds: Iterable[Hold], entries: Iterable[CostEntry]) -> list[Hold]:
    """The holds with ``consumed_usd`` read from the ledger, exactly."""
    all_entries = list(entries)
    return [replace(h, consumed_usd=allocated_usd(h, all_entries)) for h in holds]


def held_usd(
    holds: Iterable[Hold], *, tenant_id: str | None = None, project: str | None = None
) -> float:
    """What live holds keep from the headroom, optionally for one scope.
    The holds must carry their exact consumption (``with_allocations``, or a
    store's ``live()``, which reads it from the ledger)."""
    total = 0.0
    for h in holds:
        if tenant_id is not None and h.tenant_id != str(tenant_id):
            continue
        if project is not None and h.project != project:
            continue
        total += h.remaining_usd
    return total


def spent_usd(
    entries: Iterable[CostEntry],
    *,
    tenant_id: str | None = None,
    project: str | None = None,
    since: datetime | None = None,
) -> float:
    """Effective spend, optionally for one scope and window."""
    total = 0.0
    for e in effective_entries(list(entries)):
        if tenant_id is not None and str(e.tenant_id or "") != str(tenant_id):
            continue
        if project is not None and e.project != project:
            continue
        if since is not None and e.timestamp < since:
            continue
        total += e.cost_usd
    return total


def committed_usd(
    entries: Iterable[CostEntry],
    holds: Iterable[Hold],
    *,
    tenant_id: str | None = None,
    project: str | None = None,
    since: datetime | None = None,
) -> float:
    """Effective spend in the window plus every live hold in scope, each
    hold's consumption read from ``entries`` (the tenant's whole ledger)."""
    all_entries = list(entries)
    return spent_usd(all_entries, tenant_id=tenant_id, project=project, since=since) + held_usd(
        with_allocations(holds, all_entries), tenant_id=tenant_id, project=project
    )


def effective_cost_sql(alias: str = "c") -> str:
    """A WHERE fragment: the cost-log row ``alias`` counts toward a total.

    The same definition as :func:`minions.cost.effective_entries` and
    ``web/lib/runs.ts``: an estimate superseded by a final never counts."""
    return (
        f"NOT (COALESCE({alias}.payload->>'kind', 'final') = 'estimate' AND EXISTS ("
        f"SELECT 1 FROM cost_log f WHERE f.tenant_id IS NOT DISTINCT FROM {alias}.tenant_id "
        f"AND f.payload->>'supersedes' = {alias}.payload->>'entry_id' "
        "AND COALESCE(f.payload->>'kind', 'final') = 'final'))"
    )


def allocated_sql(alias: str = "h") -> str:
    """What hold ``alias`` has consumed, read from the ledger: the SQL twin
    of :func:`allocated_usd`."""
    a = alias
    return (
        "GREATEST(COALESCE((SELECT SUM(x.cost_usd) FROM cost_log x "
        f"WHERE x.tenant_id = {a}.tenant_id AND x.project = {a}.project "
        f"AND {effective_cost_sql('x')} "
        f"AND (x.payload->>'hold_id' = {a}.id::text "
        "OR (x.payload->>'hold_id' IS NULL AND EXISTS (SELECT 1 FROM cost_log o "
        f"WHERE o.tenant_id = x.tenant_id AND o.payload->>'hold_id' = {a}.id::text "
        "AND o.payload->>'entry_id' IN (x.payload->>'supersedes', x.payload->>'corrects'))))"
        "), 0), 0)"
    )


def held_sql(alias: str = "h") -> str:
    """The expression for what live hold ``alias`` keeps: its amount less
    what the ledger says it consumed, between 0 and the amount."""
    return f"GREATEST({alias}.amount_usd - {allocated_sql(alias)}, 0)"


LIVE_SQL = "status IN ('open', 'unknown')"


__all__ = [
    "LIVE_SQL",
    "allocated_sql",
    "allocated_usd",
    "with_allocations",
    "committed_usd",
    "effective_cost_sql",
    "held_sql",
    "held_usd",
    "spent_usd",
]
