"""Window correction records: the JSON store and the shared interface.

Insert only. A sprint gets at most one correction per rules version; a
second insert of the same id returns the record already stored. The
correction never touches the sprint's original audit, floor, lead or
terminal records: it is a new record that names both windows.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field


class WindowCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tenant_id: str
    project: str
    decision_id: str
    sprint_number: int | None = None
    rules_version: str
    reason: str
    original_start: datetime
    original_end: datetime
    corrected_start: datetime
    corrected_end: datetime
    # What the original close recorded, copied for comparison only.
    original: dict[str, Any] = Field(default_factory=dict)
    # The re-judged close on the corrected window.
    corrected: dict[str, Any] = Field(default_factory=dict)
    applied_by: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


class WindowCorrectionStoreLike(Protocol):
    def insert(self, correction: WindowCorrection) -> WindowCorrection: ...

    def for_decision(self, tenant_id: str, decision_id: str) -> list[WindowCorrection]: ...

    def list_all(self) -> list[WindowCorrection]: ...


class WindowCorrectionStore:
    """JSON file backend for dev and tests."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> list[WindowCorrection]:
        if not self.path.exists():
            return []
        return [WindowCorrection.model_validate(r) for r in json.loads(self.path.read_text())]

    def _write(self, rows: list[WindowCorrection]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([r.model_dump(mode="json") for r in rows], indent=2))

    def insert(self, correction: WindowCorrection) -> WindowCorrection:
        with self._lock:
            rows = self._load()
            for r in rows:
                if r.id == correction.id:
                    return r
            rows.append(correction)
            self._write(rows)
            return correction

    def for_decision(self, tenant_id: str, decision_id: str) -> list[WindowCorrection]:
        rows = [
            r for r in self._load() if r.tenant_id == tenant_id and r.decision_id == decision_id
        ]
        return sorted(rows, key=lambda r: r.created_at)

    def list_all(self) -> list[WindowCorrection]:
        return sorted(self._load(), key=lambda r: r.created_at)
