"""Persistence for preflight profile adjustments (#428).

When a preflight step proves inapplicable to a project (tool absent,
script missing), the correction is learned once and kept: this store
holds one :class:`ProfileAdjustment` per (tenant, project, step,
command) so the next engineer run's derived profile excludes the step
from the start instead of re-discovering the failure.

JSON file, same pattern as ``crews/engineer_runs_store``: a single file
keyed by ``"<tenant>::<project>"``. Deliberately small — adjustments are
rare, append-only, and deduped on write.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from minions.preflight.models import ProfileAdjustment

logger = logging.getLogger(__name__)


def default_adjustments_path() -> Path:
    """``data/local/preflight_adjustments.json`` beside the clone cache."""
    return Path(__file__).resolve().parents[3] / "data" / "local" / "preflight_adjustments.json"


class ProfileAdjustmentStore:
    """JSON file store for learned profile adjustments."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @staticmethod
    def _key(tenant_id: str | None, project: str) -> str:
        return f"{tenant_id or ''}::{project}"

    def _load_all(self) -> dict[str, list[dict[str, Any]]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_all(self, data: dict[str, list[dict[str, Any]]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    def list_for(self, tenant_id: str | None, project: str) -> list[ProfileAdjustment]:
        rows = self._load_all().get(self._key(tenant_id, project), [])
        out: list[ProfileAdjustment] = []
        for row in rows:
            try:
                out.append(ProfileAdjustment.model_validate(row))
            except Exception:  # noqa: BLE001 — one bad row must not lose the rest
                logger.warning("preflight adjustments: skipping malformed row %r", row)
        return out

    def record(self, adjustment: ProfileAdjustment) -> bool:
        """Persist ``adjustment``; True iff it was new.

        Deduped on (tenant, project, step, command): re-discovering the
        same inapplicable step in a later run is not a new adjustment.
        If the command for a step changes, that IS a new adjustment —
        the old one simply stops matching at derivation time.
        """
        data = self._load_all()
        key = self._key(adjustment.tenant_id, adjustment.project)
        rows = data.setdefault(key, [])
        for row in rows:
            if row.get("step") == adjustment.step and row.get("command") == adjustment.command:
                return False
        rows.append(adjustment.model_dump(mode="json"))
        self._save_all(data)
        logger.warning(
            "PROFILE ADJUSTMENT recorded for %s: %s",
            adjustment.project,
            adjustment.describe(),
        )
        return True


def default_store() -> ProfileAdjustmentStore:
    return ProfileAdjustmentStore(default_adjustments_path())


__all__ = ["ProfileAdjustmentStore", "default_adjustments_path", "default_store"]
