"""Settings store interface and the JSON backend. Always go through the factory.

Writes are compare-and-set on ``version``: ``save(..., expected_version=n)``
succeeds only when the stored version is still ``n`` (0 means "no record
yet"), so two people editing at once cannot overwrite each other. Every save
appends one history line per changed path.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from minions.settings.model import ProjectSettings, SettingsChange, StoredSettings, diff


class StaleSettingsError(RuntimeError):
    """The settings changed since they were read."""

    def __init__(self, project: str, expected: int, actual: int) -> None:
        super().__init__(
            f"The settings for {project} were changed by someone else (version {actual}, "
            f"you edited {expected}). Reload and try again."
        )
        self.expected = expected
        self.actual = actual


class SettingsStoreLike(Protocol):
    def get(self, tenant_id: str, project: str) -> StoredSettings | None: ...

    def save(
        self,
        tenant_id: str,
        project: str,
        settings: ProjectSettings,
        *,
        by: str,
        expected_version: int,
        now: datetime | None = None,
    ) -> StoredSettings:
        """Write ``settings`` as version ``expected_version + 1``. Raises
        ``StaleSettingsError`` when the stored version differs."""
        ...

    def history(self, tenant_id: str, project: str, limit: int = 10) -> list[SettingsChange]:
        """The newest changes first."""
        ...


class SettingsStore:
    """JSON backend: ``{"settings": {key: record}, "changes": [line, ...]}``."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any]:
        if not self._path.exists():
            return {"settings": {}, "changes": []}
        data: dict[str, Any] = json.loads(self._path.read_text() or "{}")
        data.setdefault("settings", {})
        data.setdefault("changes", [])
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.replace(self._path)

    @staticmethod
    def _key(tenant_id: str, project: str) -> str:
        return f"{tenant_id}/{project}"

    def get(self, tenant_id: str, project: str) -> StoredSettings | None:
        raw = self._read()["settings"].get(self._key(tenant_id, project))
        return StoredSettings.model_validate(raw) if raw else None

    def save(
        self,
        tenant_id: str,
        project: str,
        settings: ProjectSettings,
        *,
        by: str,
        expected_version: int,
        now: datetime | None = None,
    ) -> StoredSettings:
        now = now or datetime.now(tz=UTC)
        with self._lock:
            data = self._read()
            key = self._key(tenant_id, project)
            raw = data["settings"].get(key)
            current = StoredSettings.model_validate(raw) if raw else None
            actual = current.version if current else 0
            if actual != expected_version:
                raise StaleSettingsError(project, expected_version, actual)
            stored = StoredSettings(
                tenant_id=tenant_id, project=project, version=actual + 1,
                settings=settings, updated_at=now, updated_by=by,
            )  # fmt: skip
            data["settings"][key] = stored.model_dump(mode="json")
            for path, before, after in diff(current.settings if current else None, settings):
                change = SettingsChange(
                    tenant_id=tenant_id, project=project, version=stored.version,
                    at=now, by=by, path=path, before=before, after=after,
                )  # fmt: skip
                data["changes"].append(change.model_dump(mode="json"))
            self._write(data)
        return stored

    def history(self, tenant_id: str, project: str, limit: int = 10) -> list[SettingsChange]:
        lines = [
            SettingsChange.model_validate(c)
            for c in self._read()["changes"]
            if c.get("tenant_id") == tenant_id and c.get("project") == project
        ]
        lines.sort(key=lambda c: (c.at, c.version), reverse=True)
        return lines[:limit]
