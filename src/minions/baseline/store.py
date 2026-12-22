"""Baseline store interface and the JSON backend. Always go through the factory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from minions.baseline.model import ProjectBaseline


class BaselineStoreLike(Protocol):
    def get(self, tenant_id: str, project: str) -> ProjectBaseline | None:
        """The project's baseline, if it has one."""
        ...

    def save_if_absent(self, baseline: ProjectBaseline) -> bool:
        """Store it unless the project already has one. True when written.
        A baseline is written once and never rewritten."""
        ...


class BaselineStore:
    """JSON backend: ``data/local/project_baselines.json`` by default."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> list[ProjectBaseline]:
        if not self.path.exists():
            return []
        return [
            ProjectBaseline.model_validate(r) for r in json.loads(self.path.read_text() or "[]")
        ]

    def get(self, tenant_id: str, project: str) -> ProjectBaseline | None:
        for b in self._load():
            if b.tenant_id == tenant_id and b.project == project:
                return b
        return None

    def save_if_absent(self, baseline: ProjectBaseline) -> bool:
        rows = self._load()
        if any(b.tenant_id == baseline.tenant_id and b.project == baseline.project for b in rows):
            return False
        rows.append(baseline)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([b.model_dump(mode="json") for b in rows], indent=2))
        return True
