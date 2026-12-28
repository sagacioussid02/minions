"""Intelligence store: the shared interface and the JSON backend.

Always go through ``store_factory.make_intelligence_store``. Rules every
backend keeps:

- a version (baseline, its facts and its scores) is written once and never
  changed; the same version number cannot be written twice;
- every fact and score belongs to its baseline's tenant, project and
  generation, and a score's supporting facts belong to the same baseline;
- ``project_intelligence_current`` is the one mutable row, moved by a
  conditional write that names the baseline it replaces, so a late worker's
  older result never becomes current;
- a ``failed`` version is never promoted.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from minions.intelligence.model import Baseline, Current, Fact, Score


class IntegrityError(ValueError):
    """A write that would break the scoping or immutability rules."""


def check_version(baseline: Baseline, facts: Sequence[Fact], scores: Sequence[Score]) -> None:
    """Raise :class:`IntegrityError` unless every row belongs to ``baseline``."""
    scope = (baseline.tenant_id, baseline.project_id, baseline.generation)
    ids = {f.id for f in facts}
    for f in facts:
        if (f.tenant_id, f.project_id, f.generation) != scope or f.baseline_id != baseline.id:
            raise IntegrityError(f"fact {f.id} is not in this baseline's scope")
    for s in scores:
        if (s.tenant_id, s.project_id, s.generation) != scope or s.baseline_id != baseline.id:
            raise IntegrityError(f"score {s.dimension} is not in this baseline's scope")
        missing = [fid for fid in s.supporting_fact_ids if fid not in ids]
        if missing:
            raise IntegrityError(f"score {s.dimension} cites facts outside this version")


class IntelligenceStoreLike(Protocol):
    def insert_version(
        self,
        baseline: Baseline,
        facts: Sequence[Fact] = (),
        scores: Sequence[Score] = (),
        *,
        conn: Any | None = None,
    ) -> None: ...

    def promote(
        self,
        baseline: Baseline,
        *,
        expected_baseline_id: str | None,
        conn: Any | None = None,
    ) -> bool: ...

    def current(self, tenant_id: str, project_id: str, generation: int) -> Current | None: ...

    def get_version(self, baseline_id: str) -> tuple[Baseline, list[Fact], list[Score]] | None: ...

    def first_version(
        self, tenant_id: str, project_id: str, generation: int
    ) -> Baseline | None: ...


class IntelligenceStore:
    """JSON file backend for dev and tests."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"baselines": {}, "facts": {}, "scores": {}, "current": {}}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        for k in ("baselines", "facts", "scores", "current"):
            data.setdefault(k, {})
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    @staticmethod
    def _scope(tenant_id: str, project_id: str, generation: int) -> str:
        return f"{tenant_id}:{project_id}:{generation}"

    def insert_version(
        self,
        baseline: Baseline,
        facts: Sequence[Fact] = (),
        scores: Sequence[Score] = (),
        *,
        conn: Any | None = None,
    ) -> None:
        _ = conn
        check_version(baseline, facts, scores)
        with self._lock:
            data = self._load()
            if baseline.id in data["baselines"]:
                raise IntegrityError("a baseline version is written once")
            scope = self._scope(baseline.tenant_id, baseline.project_id, baseline.generation)
            for raw in data["baselines"].values():
                b = Baseline.model_validate(raw)
                if (
                    self._scope(b.tenant_id, b.project_id, b.generation) == scope
                    and b.version == baseline.version
                ):
                    raise IntegrityError(f"version {baseline.version} already exists")
            stamped = baseline.model_copy(
                update={"created_at": baseline.created_at or datetime.now(tz=UTC)}
            )
            data["baselines"][baseline.id] = stamped.model_dump(mode="json")
            data["facts"][baseline.id] = [f.model_dump(mode="json") for f in facts]
            data["scores"][baseline.id] = [s.model_dump(mode="json") for s in scores]
            self._save(data)

    def promote(
        self,
        baseline: Baseline,
        *,
        expected_baseline_id: str | None,
        conn: Any | None = None,
    ) -> bool:
        _ = conn
        if baseline.disposition == "failed":
            return False
        with self._lock:
            data = self._load()
            if baseline.id not in data["baselines"]:
                raise IntegrityError("promote a stored version")
            scope = self._scope(baseline.tenant_id, baseline.project_id, baseline.generation)
            now = data["current"].get(scope)
            if (now["baseline_id"] if now else None) != expected_baseline_id:
                return False
            data["current"][scope] = Current(
                tenant_id=baseline.tenant_id,
                project_id=baseline.project_id,
                generation=baseline.generation,
                baseline_id=baseline.id,
                version=baseline.version,
                input_fingerprint=baseline.input_fingerprint,
                updated_at=datetime.now(tz=UTC),
            ).model_dump(mode="json")
            self._save(data)
            return True

    def current(self, tenant_id: str, project_id: str, generation: int) -> Current | None:
        raw = self._load()["current"].get(self._scope(tenant_id, project_id, generation))
        return Current.model_validate(raw) if raw else None

    def get_version(self, baseline_id: str) -> tuple[Baseline, list[Fact], list[Score]] | None:
        data = self._load()
        raw = data["baselines"].get(baseline_id)
        if raw is None:
            return None
        return (
            Baseline.model_validate(raw),
            [Fact.model_validate(f) for f in data["facts"].get(baseline_id, [])],
            [Score.model_validate(s) for s in data["scores"].get(baseline_id, [])],
        )

    def first_version(self, tenant_id: str, project_id: str, generation: int) -> Baseline | None:
        found = [
            Baseline.model_validate(r)
            for r in self._load()["baselines"].values()
            if (r["tenant_id"], r["project_id"], r["generation"])
            == (tenant_id, project_id, generation)
        ]
        return min(found, key=lambda b: b.version, default=None)
