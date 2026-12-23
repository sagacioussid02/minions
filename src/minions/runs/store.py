"""Run store interface and the JSON backend. Always go through the factory."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from minions.db.identity import stamp_run
from minions.runs.model import LIVE, Run, RunEvent


class RunStoreLike(Protocol):
    def save(self, run: Run) -> None:
        """Insert or replace the run (keyed by id)."""
        ...

    def get(self, tenant_id: str, run_id: UUID) -> Run | None: ...

    def add_event(self, event: RunEvent) -> None:
        """Append one event. Events are never changed or removed."""
        ...

    def events(self, tenant_id: str, run_id: UUID) -> list[RunEvent]:
        """The run's events, oldest first."""
        ...

    def children(self, tenant_id: str, run_id: UUID) -> list[Run]: ...

    def live(self, tenant_id: str, project: str | None = None) -> list[Run]:
        """Queued, running and waiting runs, most recently updated first."""
        ...


class RunStore:
    """JSON backend: ``data/local/runs.json`` by default."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"runs": [], "events": []}
        data = json.loads(self.path.read_text() or "{}")
        return {"runs": data.get("runs", []), "events": data.get("events", [])}

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2))

    def _runs(self) -> list[Run]:
        return [Run.model_validate(r) for r in self._load()["runs"]]

    def save(self, run: Run) -> None:
        # Writer stamps (PR 1, D3): writer_db honestly reads "json" — this
        # run was written to a file, not to the database.
        stamp_run(run, backend="json")
        data = self._load()
        rows = [r for r in data["runs"] if r["id"] != str(run.id)]
        rows.append(run.model_dump(mode="json"))
        data["runs"] = rows
        self._write(data)

    def get(self, tenant_id: str, run_id: UUID) -> Run | None:
        return next((r for r in self._runs() if r.id == run_id and r.tenant_id == tenant_id), None)

    def add_event(self, event: RunEvent) -> None:
        data = self._load()
        data["events"].append(event.model_dump(mode="json"))
        self._write(data)

    def events(self, tenant_id: str, run_id: UUID) -> list[RunEvent]:
        rows = [RunEvent.model_validate(e) for e in self._load()["events"]]
        return sorted(
            (e for e in rows if e.run_id == run_id and e.tenant_id == tenant_id),
            key=lambda e: e.at,
        )

    def children(self, tenant_id: str, run_id: UUID) -> list[Run]:
        return sorted(
            (r for r in self._runs() if r.parent_id == run_id and r.tenant_id == tenant_id),
            key=lambda r: r.created_at,
        )

    def live(self, tenant_id: str, project: str | None = None) -> list[Run]:
        rows = [
            r
            for r in self._runs()
            if r.tenant_id == tenant_id
            and r.state in LIVE
            and (project is None or r.project == project)
        ]
        return sorted(rows, key=lambda r: r.updated_at, reverse=True)
