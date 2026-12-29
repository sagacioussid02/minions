"""Baseline store interface and the JSON backend. Always go through the factory."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from minions.baseline.model import ProjectBaseline


class BaselineStoreLike(Protocol):
    def get(
        self, tenant_id: str, project: str, generation: int | None = None
    ) -> ProjectBaseline | None:
        """The project's baseline for ``generation``, or for its current
        generation when None. Never an older generation's snapshot."""
        ...

    def save_if_absent(self, baseline: ProjectBaseline, *, conn: Any | None = None) -> bool:
        """Store it unless that generation already has one. True when written.
        A baseline is written once and never rewritten. With ``conn`` the
        write joins the caller's transaction (it commits or rolls back with
        it); errors then propagate instead of being swallowed."""
        ...


def _one_generation(_tenant_id: str, _project: str) -> int:
    return 1


class BaselineStore:
    """JSON backend: ``data/local/project_baselines.json`` by default.

    ``current_generation_for`` says which generation is current; the
    default (every project at generation 1) matches a database where no
    repo has been replaced."""

    def __init__(
        self,
        path: Path,
        current_generation_for: Callable[[str, str], int] = _one_generation,
    ) -> None:
        self.path = path
        self.current_generation_for = current_generation_for

    def _load(self) -> list[ProjectBaseline]:
        if not self.path.exists():
            return []
        return [
            ProjectBaseline.model_validate(r) for r in json.loads(self.path.read_text() or "[]")
        ]

    def get(
        self, tenant_id: str, project: str, generation: int | None = None
    ) -> ProjectBaseline | None:
        want = (
            generation
            if generation is not None
            else self.current_generation_for(tenant_id, project)
        )
        for b in self._load():
            if b.tenant_id == tenant_id and b.project == project and b.generation == want:
                return b
        return None

    def save_if_absent(self, baseline: ProjectBaseline, *, conn: Any | None = None) -> bool:
        _ = conn  # the JSON backend has no transaction to join
        rows = self._load()
        if any(
            b.tenant_id == baseline.tenant_id
            and b.project == baseline.project
            and b.generation == baseline.generation
            for b in rows
        ):
            return False
        rows.append(baseline)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([b.model_dump(mode="json") for b in rows], indent=2))
        return True
