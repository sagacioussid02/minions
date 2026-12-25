"""KPI steering: targets steer planning; the close report shows the change.

Delivery-floor-owner-feedback D7. ``KpiDef`` already carries ``target``;
what was missing is consumption. This module is the consumption, kept
pure over injected defs/values so it is unit-testable without a store:

- :func:`compute_statuses` — per targeted KPI, off_target / on_target /
  unmeasured. A KPI with no current value (no row, or the latest row's
  value is None) is unmeasured: never off-target, never zero.
- :func:`kpi_context_block` — the planning-context section.
- :func:`kpi_violations` — the plan rule: at least one plan item must
  name each off-target KPI in its ``kpi`` field.
- :func:`kpi_changes` — the sprint-close record: for each KPI named by
  a shipped order, its value at window start and its latest value.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from minions.kpis.model import KpiDef, KpiValue
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

KpiStatusKind = Literal["off_target", "on_target", "unmeasured"]

_EPOCH = date(1970, 1, 1)


@dataclass(frozen=True)
class KpiStatus:
    key: str
    label: str
    unit: str
    good: str
    target: float
    current: float | None
    status: KpiStatusKind

    @property
    def off_target(self) -> bool:
        return self.status == "off_target"


def _latest_by_key(values: Iterable[KpiValue]) -> dict[str, KpiValue]:
    """The latest row per key (max day; a later row wins a same-day tie)."""
    latest: dict[str, KpiValue] = {}
    for v in sorted(values, key=lambda v: v.day):
        latest[v.key] = v
    return latest


def compute_statuses(defs: Sequence[KpiDef], values: Sequence[KpiValue]) -> list[KpiStatus]:
    """One status per active def that carries a target, in def order.

    Defs without a target and inactive defs are excluded entirely.
    """
    latest = _latest_by_key(values)
    out: list[KpiStatus] = []
    for d in defs:
        if not d.active or d.target is None:
            continue
        row = latest.get(d.key)
        current = row.value if row is not None else None
        if current is None:
            status: KpiStatusKind = "unmeasured"
        elif d.good == "up":
            status = "off_target" if current < d.target else "on_target"
        else:  # good == "down"
            status = "off_target" if current > d.target else "on_target"
        out.append(
            KpiStatus(
                key=d.key,
                label=d.label,
                unit=d.unit,
                good=d.good,
                target=d.target,
                current=current,
                status=status,
            )
        )
    return out


def _fmt(value: float) -> str:
    return f"{value:g}"


def kpi_context_block(statuses: Sequence[KpiStatus]) -> str:
    """The planning-context KPI section; empty when nothing is targeted."""
    if not statuses:
        return ""
    lines = [
        "KPI targets for this project (set by the owner / PE). Each plan item "
        'must name the KPI it moves in its "kpi" field, or "none". An '
        "off-target KPI must be named by at least one item."
    ]
    for s in statuses:
        unit = f" {s.unit}" if s.unit else ""
        if s.status == "unmeasured":
            lines.append(
                f"- {s.key} ({s.label}): unmeasured vs target {_fmt(s.target)}{unit} "
                f"(good: {s.good}) — UNMEASURED"
            )
        else:
            mark = "OFF TARGET" if s.off_target else "on target"
            lines.append(
                f"- {s.key} ({s.label}): current {_fmt(s.current or 0)}{unit} vs target "
                f"{_fmt(s.target)}{unit} (good: {s.good}) — {mark}"
            )
    return "\n".join(lines)


def _walk(items: Iterable[PlanItem]) -> Iterable[PlanItem]:
    for item in items:
        yield item
        yield from _walk(item.subtasks)


def plan_kpi_keys(plan: StructuredSprintPlan) -> set[str]:
    """Every KPI key named by any plan item (subtasks included)."""
    keys: set[str] = set()
    for section in (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs):
        for item in _walk(section):
            if item.kpi:
                keys.add(item.kpi)
    return keys


def kpi_violations(plan: StructuredSprintPlan, statuses: Sequence[KpiStatus]) -> list[str]:
    """One violation per off-target KPI no plan item names."""
    named = plan_kpi_keys(plan)
    return [
        f'KPI "{s.key}" is off target (current {_fmt(s.current or 0)} vs target '
        f"{_fmt(s.target)}, good: {s.good}) but no plan item names it: add an item "
        f'with "kpi": "{s.key}" that moves it, or revise the plan so one does.'
        for s in statuses
        if s.off_target and s.key not in named
    ]


def kpi_changes(
    keys: Sequence[str], values: Sequence[KpiValue], window_start: date
) -> list[dict[str, Any]]:
    """Start/latest values for each named KPI, in the order named.

    Start = the value on the last day <= ``window_start``; latest = the
    most recent value. A KPI with no row at/before the start, or no row
    at all, records None for that side — never zero.
    """
    by_key: dict[str, list[KpiValue]] = {}
    for v in values:
        by_key.setdefault(v.key, []).append(v)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        rows = sorted(by_key.get(key, []), key=lambda v: v.day)
        start_row = next((r for r in reversed(rows) if r.day <= window_start), None)
        latest_row = rows[-1] if rows else None
        out.append(
            {
                "kpi": key,
                "start": start_row.value if start_row is not None else None,
                "start_day": start_row.day.isoformat() if start_row is not None else None,
                "latest": latest_row.value if latest_row is not None else None,
                "latest_day": latest_row.day.isoformat() if latest_row is not None else None,
            }
        )
    return out


def kpi_statuses_for(store: object | None, tenant_id: str | None, project: str) -> list[KpiStatus]:
    """Statuses from a KPI store. Never raises: planning goes ahead
    without KPI steering when the store can't be read, like the audit."""
    if store is None or tenant_id is None:
        return []
    try:
        defs = store.defs(tenant_id, project)  # type: ignore[attr-defined]
        values = store.values_since(tenant_id, project, _EPOCH)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return []
    return compute_statuses(defs, values)
