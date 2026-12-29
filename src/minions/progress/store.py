"""Summary store interface and the JSON backend. Always go through the factory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from minions.progress.model import ProgressSummary


class SummaryStoreLike(Protocol):
    def get(self, tenant_id: str, project: str) -> ProgressSummary | None:
        """The project's current summary, if any."""
        ...

    def save(self, summary: ProgressSummary) -> None:
        """Replace the project's current summary."""
        ...


class SummaryStore:
    """JSON backend: ``data/local/project_summaries.json`` by default."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> list[ProgressSummary]:
        if not self.path.exists():
            return []
        return [
            ProgressSummary.model_validate(r) for r in json.loads(self.path.read_text() or "[]")
        ]

    def get(self, tenant_id: str, project: str) -> ProgressSummary | None:
        for s in self._load():
            if s.tenant_id == tenant_id and s.project == project:
                return s
        return None

    def save(self, summary: ProgressSummary) -> None:
        rows = [
            s
            for s in self._load()
            if not (s.tenant_id == summary.tenant_id and s.project == summary.project)
        ]
        rows.append(summary)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([s.model_dump(mode="json") for s in rows], indent=2))
