"""Suggestion pass store: JSON backend and interface (3-file pattern)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from pydantic import TypeAdapter

from minions.suggestions.model import PassRecord


class PassStoreLike(Protocol):
    def last(self, tenant_id: str, project: str) -> PassRecord | None: ...
    def add(self, record: PassRecord) -> None: ...


_ROWS = TypeAdapter(list[PassRecord])


class PassStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    def _load(self) -> list[PassRecord]:
        return (
            _ROWS.validate_python(json.loads(self._path.read_text())) if self._path.exists() else []
        )

    def last(self, tenant_id: str, project: str) -> PassRecord | None:
        rows = [r for r in self._load() if r.tenant_id == tenant_id and r.project == project]
        return max(rows, key=lambda r: r.ran_at, default=None)

    def add(self, record: PassRecord) -> None:
        rows = self._load() + [record]
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_bytes(_ROWS.dump_json(rows, indent=2))
