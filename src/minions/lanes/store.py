"""Lane sweep store interface and the JSON backend. Always go through the factory."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from minions.lanes.model import LaneSweep

# Sweeps older than this are dropped on write; the latest per lane is all HQ
# needs, and the history only feeds the launch report.
RETENTION_DAYS = 14


class LaneSweepStoreLike(Protocol):
    def record(self, sweeps: list[LaneSweep]) -> None:
        """Save these sweeps and drop the project's sweeps past retention."""
        ...

    def latest(self, tenant_id: str, project: str) -> list[LaneSweep]:
        """The newest sweep of each lane that has one."""
        ...


class LaneSweepStore:
    """JSON backend: ``data/local/lane_sweeps.json`` by default."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> list[LaneSweep]:
        if not self.path.exists():
            return []
        raw = json.loads(self.path.read_text() or "[]")
        return [LaneSweep.model_validate(r) for r in raw]

    def _write(self, sweeps: list[LaneSweep]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([s.model_dump(mode="json") for s in sweeps], indent=2))

    def record(self, sweeps: list[LaneSweep]) -> None:
        if not sweeps:
            return
        cutoff = datetime.now(UTC) - timedelta(days=RETENTION_DAYS)
        keep = [s for s in self._load() if s.swept_at >= cutoff]
        self._write([*keep, *sweeps])

    def latest(self, tenant_id: str, project: str) -> list[LaneSweep]:
        newest: dict[str, LaneSweep] = {}
        for s in self._load():
            if s.tenant_id != tenant_id or s.project != project:
                continue
            if s.lane not in newest or s.swept_at > newest[s.lane].swept_at:
                newest[s.lane] = s
        return list(newest.values())
