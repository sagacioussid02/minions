"""The one budget-check rule: committed = effective spend + live holds.

Every check that decides whether money may be spent uses this, so the
operator's daily cap and a project's own budget can't disagree about what
has been committed:

- **effective spend** is the canonical ledger definition from
  :mod:`minions.cost`: every cost-log row counts except an estimate that a
  final supersedes;
- **held** is what is left of each live hold (``open`` or ``unknown``),
  never below zero, whatever its age.

The rule exists twice, in Python (:func:`committed_usd`, over entries and
holds already read) and in SQL (:func:`effective_cost_sql`,
:func:`held_sql`), which the Postgres paths use so a reservation can check
and write in one transaction. A parity test runs both over the same rows.

A hold's ``project`` is the cost log's project name (the manifest name), so
the two sides add up per project.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from minions.budget_holds.model import Hold
from minions.cost import CostEntry, effective_entries


def held_usd(
    holds: Iterable[Hold], *, tenant_id: str | None = None, project: str | None = None
) -> float:
    """What live holds keep from the headroom, optionally for one scope."""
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
    """Effective spend in the window plus every live hold in scope."""
    return spent_usd(entries, tenant_id=tenant_id, project=project, since=since) + held_usd(
        holds, tenant_id=tenant_id, project=project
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


def held_sql(alias: str = "h") -> str:
    """The expression for what live hold ``alias`` keeps, and its filter."""
    return f"GREATEST({alias}.amount_usd - {alias}.consumed_usd, 0)"


LIVE_SQL = "status IN ('open', 'unknown')"


__all__ = [
    "LIVE_SQL",
    "committed_usd",
    "effective_cost_sql",
    "held_sql",
    "held_usd",
    "spent_usd",
]
