"""Outcome KPIs: one per target the owner set (leadership-kpis D5).

The Product Owner's KPI for a target is that target's own words, with the
value the owner reports (users, signups, a milestone count). Nothing is
computed from the repo yet, so every one is "reported by you". A target
that is removed switches its KPI off and keeps its history.
"""

from __future__ import annotations

import hashlib

from minions.kpis.model import KpiDef
from minions.kpis.store import KpiStoreLike

PO = "product_owner"


def outcome_key(target: str) -> str:
    return "outcome:" + hashlib.sha1(" ".join(target.split()).lower().encode()).hexdigest()[:10]


def sync_outcome_defs(
    store: KpiStoreLike, tenant_id: str, project: str, targets: list[str]
) -> tuple[int, int]:
    """Make the project's outcome KPIs match its targets. Returns (added, switched).

    A KPI the owner turned off stays off: only one the PO's own sync switched
    off (still ``set_by`` the PO) comes back when its target returns."""
    wanted = {outcome_key(t): " ".join(t.split()) for t in targets}
    have = {d.key: d for d in store.defs(tenant_id, project) if d.kind == "outcome"}
    new = [
        KpiDef(
            tenant_id=tenant_id,
            project=project,
            key=k,
            kind="outcome",
            label=label[:200],
            unit="",
            good="up",
            set_by=PO,
            source="owner_reported",
        )  # fmt: skip
        for k, label in wanted.items()
        if k not in have
    ]
    if new:
        store.ensure_defs(new)
    switched = 0
    for k, d in have.items():
        if k not in wanted and d.active:
            store.set_active(tenant_id, project, k, False)
            switched += 1
        elif k in wanted and not d.active and d.set_by == PO:
            store.set_active(tenant_id, project, k, True)
            switched += 1
    return len(new), switched
