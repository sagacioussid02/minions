"""The one budget-check rule: committed = effective spend + live holds.

Every check that decides whether money may be spent uses this, so the
operator's daily cap and a project's own budget can't disagree about what
has been committed:

- **effective spend** is the canonical ledger definition from
  :mod:`minions.cost`: every cost-log row counts except an estimate that a
  final supersedes;
- **held** is what is left of each live hold (``open`` or ``unknown``),
  never below zero and never above its amount, whatever its age.

**What a hold has consumed is read from the ledger, exactly (#166).** Each
cost row's owner is settled once, when it is written, by the one writer
rule (:mod:`minions.budget_holds.lineage`): a parentless row belongs to the
live hold it was written under, and a final or correction belongs to
whatever its parent belongs to, transitively, whichever hold is active. A
hold has consumed the effective rows of its tenant and project that it owns
and whose lineage is not ambiguous, never below zero. So an estimate and its
final count once, a negative correction gives headroom back to the hold that
owns the corrected row, and nothing is inferred from a run id, a time or a
caller's stamp. A hold's stored ``consumed_usd`` is the gross amount
observed at write time, kept for display; no headroom decision uses it. A
live hold that owns no rows (one written before ownership was recorded)
keeps its whole amount, conservatively.

**Budget checks only trust what the writer verified** (Dot, #796 r2). Two
rules separate a budget check from a reported total:

- an estimate leaves a budget check only when a *verified* final of its
  own tenant and project supersedes it (``admission_entries`` /
  ``admission_effective_sql``); an ambiguous, foreign or unverified final
  doesn't take it out, so its cost keeps counting until it is reconciled;
- a negative row gives headroom back only when it is verified: a correction
  or final whose parent the writer found exactly once (``admission_cost``).
  An ambiguous row, a correction naming nothing, and a legacy row the writer
  never checked count zero when negative.

Reported totals (``cost.effective_entries``) keep the ledger's own
definition, so no historical charge or correction disappears from a report.
Every rule here can only overstate what is committed, never understate it.

The rule exists in Python (:func:`committed_usd`, over entries and holds
already read) and in SQL (:func:`effective_cost_sql`, :func:`admission_cost_sql`,
:func:`held_sql`), which the Postgres paths use so a reservation can check
and write in one transaction, and HQ reads holds with the same SQL. Native
tests run the Python rule, this SQL and HQ's query over the same rows.

A hold's ``project`` is the cost log's project name (the manifest name), so
the two sides add up per project.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime

from minions.budget_holds.model import Hold
from minions.cost import CostEntry, canonical_tenant, effective_entries


def owns(hold: Hold, e: CostEntry) -> bool:
    """``hold`` owns row ``e`` (its tenant and project, its owner stamp, and
    a lineage that is not ambiguous)."""
    from minions.budget_holds.lineage import AMBIGUOUS

    return (
        e.hold_id == hold.id
        and e.lineage != AMBIGUOUS
        and canonical_tenant(e.tenant_id) == canonical_tenant(hold.tenant_id)
        and e.project == hold.project
    )


def admission_entries(entries: Iterable[CostEntry]) -> list[CostEntry]:
    """The rows a budget check counts: all of them, except an estimate that a
    verified final of its own tenant and project supersedes."""
    from minions.budget_holds.lineage import AMBIGUOUS, VERIFIED

    rows = list(entries)
    replaced = {
        (canonical_tenant(e.tenant_id), e.project, e.supersedes)
        for e in rows
        if e.kind == "final" and e.supersedes and e.lineage == VERIFIED
    }
    # An ambiguous estimate (a colliding duplicate of a replaced one, say)
    # is never taken out by its namesake's replacement (Dot, #796 r3).
    return [
        e
        for e in rows
        if not (
            e.kind == "estimate"
            and e.entry_id is not None
            and e.lineage != AMBIGUOUS
            and (canonical_tenant(e.tenant_id), e.project, e.entry_id) in replaced
        )
    ]


def admission_cost(e: CostEntry) -> float:
    """What row ``e`` counts for a budget check: its cost, except that a
    negative cost counts only when the writer verified the row's lineage."""
    from minions.budget_holds.lineage import VERIFIED

    return 0.0 if e.cost_usd < 0 and e.lineage != VERIFIED else e.cost_usd


def allocated_usd(hold: Hold, entries: Iterable[CostEntry]) -> float:
    """What ``hold`` has consumed: the rows it owns that a budget check
    counts (see the module docstring), never below zero. ``entries`` must be
    the hold's tenant's whole ledger, so supersession is read across it."""
    total = sum(admission_cost(e) for e in admission_entries(entries) if owns(hold, e))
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
        if tenant_id is not None and canonical_tenant(h.tenant_id) != canonical_tenant(tenant_id):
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
    admission: bool = False,
) -> float:
    """Effective spend, optionally for one scope and window; with
    ``admission``, as a budget check counts it (``admission_cost``)."""
    total = 0.0
    rows = admission_entries(entries) if admission else effective_entries(list(entries))
    for e in rows:
        if tenant_id is not None and canonical_tenant(e.tenant_id) != canonical_tenant(tenant_id):
            continue
        if project is not None and e.project != project:
            continue
        if since is not None and e.timestamp < since:
            continue
        total += admission_cost(e) if admission else e.cost_usd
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
    spent = spent_usd(
        all_entries, tenant_id=tenant_id, project=project, since=since, admission=True
    )
    return spent + held_usd(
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


def admission_cost_sql(alias: str = "c") -> str:
    """The SQL twin of :func:`admission_cost` for cost-log row ``alias``."""
    a = alias
    return (
        f"CASE WHEN {a}.cost_usd < 0 AND {a}.payload->>'lineage' IS DISTINCT FROM 'verified' "
        f"THEN 0 ELSE {a}.cost_usd END"
    )


def admission_effective_sql(alias: str = "c") -> str:
    """The SQL twin of :func:`admission_entries`: a WHERE fragment, row
    ``alias`` counts toward a budget check."""
    a = alias
    return (
        f"NOT (COALESCE({a}.payload->>'kind', 'final') = 'estimate' "
        f"AND {a}.payload->>'lineage' IS DISTINCT FROM 'ambiguous' AND EXISTS ("
        f"SELECT 1 FROM cost_log f WHERE f.tenant_id IS NOT DISTINCT FROM {a}.tenant_id "
        f"AND f.project IS NOT DISTINCT FROM {a}.project "
        f"AND f.payload->>'supersedes' = {a}.payload->>'entry_id' "
        "AND COALESCE(f.payload->>'kind', 'final') = 'final' "
        "AND f.payload->>'lineage' = 'verified'))"
    )


def owns_sql(hold: str, row: str) -> str:
    """The SQL twin of :func:`owns`: hold ``hold`` owns cost-log row ``row``."""
    return (
        f"{row}.tenant_id = {hold}.tenant_id AND {row}.project = {hold}.project "
        f"AND {row}.payload->>'hold_id' = {hold}.id::text "
        f"AND {row}.payload->>'lineage' IS DISTINCT FROM 'ambiguous'"
    )


def allocated_sql(alias: str = "h") -> str:
    """What hold ``alias`` has consumed, read from the ledger: the SQL twin
    of :func:`allocated_usd`."""
    return (
        f"GREATEST(COALESCE((SELECT SUM({admission_cost_sql('x')}) FROM cost_log x "
        f"WHERE {owns_sql(alias, 'x')} AND {admission_effective_sql('x')}), 0), 0)"
    )


def held_sql(alias: str = "h") -> str:
    """The expression for what live hold ``alias`` keeps: its amount less
    what the ledger says it consumed, between 0 and the amount."""
    return f"GREATEST({alias}.amount_usd - {allocated_sql(alias)}, 0)"


LIVE_SQL = "status IN ('open', 'unknown')"


__all__ = [
    "LIVE_SQL",
    "admission_cost",
    "admission_cost_sql",
    "admission_effective_sql",
    "admission_entries",
    "owns",
    "owns_sql",
    "allocated_sql",
    "allocated_usd",
    "with_allocations",
    "committed_usd",
    "effective_cost_sql",
    "held_sql",
    "held_usd",
    "spent_usd",
]
