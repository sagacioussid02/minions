"""KPI definitions and values (leadership-kpis D1, D2)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Good = Literal["up", "down"]
STALE_AFTER_HOURS = 36  # leadership-kpis D2 freshness


class KpiDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    project: str
    key: str
    kind: Literal["technical", "outcome"] = "technical"
    label: str
    unit: str
    good: Good
    target: float | None = None
    set_by: str = "principal_engineer"
    source: Literal["computed", "owner_reported"] = "computed"
    active: bool = True


class KpiValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    project: str
    key: str
    day: date
    value: float | None = None  # None: not measured, never zero
    samples: int = 0
    reason: str | None = None  # why it is not measured
    evidence: list[str] = Field(default_factory=list)
    computed_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


# key -> (label, unit, good, default for the PE, computable today)
CATALOGUE: dict[str, tuple[str, str, Good, bool, bool]] = {
    "ci_pass_rate": ("CI pass rate", "%", "up", True, True),
    "ci_duration": ("CI duration", "min", "down", True, True),
    "changes_with_tests": ("Code changes that include tests", "%", "up", True, True),
    "rework_rate": ("PRs that needed rework", "%", "down", True, True),
    "defect_rate": ("Bugs filed per merged PR", "per PR", "down", False, False),
    "red_merges": ("Merges whose commit went red", "count", "down", False, False),
}


def default_defs(tenant_id: str, project: str) -> list[KpiDef]:
    return [
        KpiDef(tenant_id=tenant_id, project=project, key=k, label=label, unit=unit, good=good)
        for k, (label, unit, good, default, _computable) in CATALOGUE.items()
        if default
    ]


def is_stale(computed_at: datetime | None, now: datetime) -> bool:
    return computed_at is None or (now - computed_at).total_seconds() > STALE_AFTER_HOURS * 3600
