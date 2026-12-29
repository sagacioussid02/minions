"""KPI store: JSON backend and the interface (3-file pattern, like sprint_audit)."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

from minions.kpis.model import KpiDef, KpiValue


class KpiStoreLike(Protocol):
    def ensure_defs(self, defs: list[KpiDef]) -> None: ...
    def defs(self, tenant_id: str, project: str) -> list[KpiDef]: ...
    def set_active(self, tenant_id: str, project: str, key: str, active: bool) -> None: ...
    def save_values(self, values: list[KpiValue]) -> None: ...
    def values_since(self, tenant_id: str, project: str, since: date) -> list[KpiValue]: ...
    def mark_computed(self, tenant_id: str, project: str, at: datetime) -> None: ...
    def computed_at(self, tenant_id: str, project: str) -> datetime | None: ...


class _File(BaseModel):
    defs: list[KpiDef] = Field(default_factory=list)
    values: list[KpiValue] = Field(default_factory=list)
    computed: dict[str, datetime] = Field(default_factory=dict)  # "tenant|project"


class KpiStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    def _load(self) -> _File:
        if not self._path.exists():
            return _File()
        return _File.model_validate(json.loads(self._path.read_text()))

    def _write(self, f: _File) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(f.model_dump_json(indent=2))

    def ensure_defs(self, defs: list[KpiDef]) -> None:
        f = self._load()
        have = {(d.tenant_id, d.project, d.key) for d in f.defs}
        f.defs += [d for d in defs if (d.tenant_id, d.project, d.key) not in have]
        self._write(f)

    def defs(self, tenant_id: str, project: str) -> list[KpiDef]:
        return [d for d in self._load().defs if d.tenant_id == tenant_id and d.project == project]

    def set_active(self, tenant_id: str, project: str, key: str, active: bool) -> None:
        f = self._load()
        for d in f.defs:
            if (d.tenant_id, d.project, d.key) == (tenant_id, project, key):
                d.active = active
        self._write(f)

    def save_values(self, values: list[KpiValue]) -> None:
        f = self._load()
        new = {(v.tenant_id, v.project, v.key, v.day): v for v in values}
        f.values = [v for v in f.values if (v.tenant_id, v.project, v.key, v.day) not in new]
        f.values += list(new.values())
        self._write(f)

    def values_since(self, tenant_id: str, project: str, since: date) -> list[KpiValue]:
        rows = [
            v for v in self._load().values
            if v.tenant_id == tenant_id and v.project == project and v.day >= since
        ]  # fmt: skip
        return sorted(rows, key=lambda v: (v.key, v.day))

    def mark_computed(self, tenant_id: str, project: str, at: datetime) -> None:
        f = self._load()
        f.computed[f"{tenant_id}|{project}"] = at
        self._write(f)

    def computed_at(self, tenant_id: str, project: str) -> datetime | None:
        return self._load().computed.get(f"{tenant_id}|{project}")
