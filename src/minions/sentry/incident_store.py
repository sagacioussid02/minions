"""Site-incident store — JSON backend + the shared protocol (#532).

One record per (tenant, project, check_path): the check's current
incident cycle and its probe streak. The lifecycle rules live in
``minions.sentry.incidents``; the backends here only persist the record
(same split as ``minions.repo_health``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from minions.sentry.incidents import SiteIncident


class SiteIncidentStoreLike(Protocol):
    def get(self, tenant_id: str, project: str, check_path: str) -> SiteIncident | None: ...

    def save(self, state: SiteIncident) -> None: ...

    def list_all(self) -> list[SiteIncident]: ...


def _key(tenant_id: str, project: str, check_path: str) -> str:
    return f"{tenant_id}|{project}|{check_path}"


class SiteIncidentStore:
    """JSON file backing for site-incident state. Atomic via file lock.

    File shape: ``{ "<tenant_id>|<project>|<check_path>": {…state…} }``.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    def _locked(self) -> Any:
        import filelock

        lock_path = str(self.path) + ".lock"
        Path(lock_path).parent.mkdir(parents=True, exist_ok=True)
        return filelock.FileLock(lock_path, timeout=10)

    def get(self, tenant_id: str, project: str, check_path: str) -> SiteIncident | None:
        record = self._load().get(_key(tenant_id, project, check_path))
        if not record:
            return None
        return SiteIncident.model_validate(record)

    def save(self, state: SiteIncident) -> None:
        with self._locked():
            data = self._load()
            data[_key(state.tenant_id, state.project, state.check_path)] = state.model_dump(
                mode="json"
            )
            self._save(data)

    def list_all(self) -> list[SiteIncident]:
        return [SiteIncident.model_validate(r) for r in self._load().values() if r]
