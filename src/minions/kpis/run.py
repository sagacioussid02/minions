"""Compute a project's technical KPIs once a day (leadership-kpis D2).

Runs inside the execute sweep, which has the GitHub clients and the engineer
runs. A project is computed at most once every ``MIN_GAP``; the time is
stamped even when no value changed, so the panel can tell fresh from stale.
A failure of one project never stops another.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Any

from minions.kpis import rules
from minions.kpis.model import CATALOGUE, KpiDef, KpiValue, default_defs
from minions.kpis.store import KpiStoreLike

logger = logging.getLogger(__name__)
MIN_GAP = timedelta(hours=20)


def compute_project(
    defs: Iterable[KpiDef],
    *,
    ci_runs: Callable[[], list[dict[str, Any]]],
    runs: list[rules.RunLike],
    now: datetime,
) -> list[KpiValue]:
    """One value per active computed KPI. A KPI that can't be read is not
    measured, with the reason; it never stops the others."""
    out: list[KpiValue] = []
    cache: dict[str, list[dict[str, Any]]] = {}
    for d in defs:
        if not d.active or d.source != "computed":
            continue
        if d.key not in CATALOGUE or not CATALOGUE[d.key][4]:
            m = rules.Measured(None, 0, "no source for this KPI is stored yet")
        else:
            try:
                if d.key in ("ci_pass_rate", "ci_duration"):
                    if "ci" not in cache:
                        cache["ci"] = ci_runs()
                    fn = rules.ci_pass_rate if d.key == "ci_pass_rate" else rules.ci_duration
                    m = fn(cache["ci"], now)
                elif d.key == "changes_with_tests":
                    m = rules.changes_with_tests(runs, now)
                else:
                    m = rules.rework_rate(runs, now)
            except Exception as e:  # noqa: BLE001 - this KPI only
                m = rules.Measured(None, 0, f"could not read its source: {type(e).__name__}")
        out.append(
            KpiValue(
                tenant_id=d.tenant_id,
                project=d.project,
                key=d.key,
                day=now.date(),
                value=m.value,
                samples=m.samples,
                reason=m.reason,
                evidence=list(m.evidence),
                computed_at=now,
            )  # fmt: skip
        )
    return out


def compute_due(
    projects: Iterable[tuple[str, str]],
    *,
    store: KpiStoreLike,
    ci_runs_for: Callable[[str, str], Callable[[], list[dict[str, Any]]]],
    runs_for: Callable[[str, str], list[rules.RunLike]],
    now: datetime,
) -> list[tuple[str, str]]:
    """Compute every (tenant, project) not computed in the last ``MIN_GAP``.
    Returns those computed. Never raises."""
    done: list[tuple[str, str]] = []
    for tenant_id, project in projects:
        try:
            last = store.computed_at(tenant_id, project)
            if last is not None and now - last < MIN_GAP:
                continue
            store.ensure_defs(default_defs(tenant_id, project))
            values = compute_project(
                store.defs(tenant_id, project),
                ci_runs=ci_runs_for(tenant_id, project),
                runs=runs_for(tenant_id, project),
                now=now,
            )
            store.save_values(values)
            store.mark_computed(tenant_id, project, now)
            done.append((tenant_id, project))
        except Exception:  # noqa: BLE001 - one project must not stop the rest
            logger.warning("KPIs for %s/%s failed", tenant_id, project, exc_info=True)
    return done
