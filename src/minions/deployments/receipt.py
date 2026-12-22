"""Deployment receipt store (crew-ships-end-to-end D8, blocker B4).

A receipt is not a ``DeploymentRecord``: a record is one verification
pass keyed by (project, sha) and is rewritten in place on re-runs,
while a receipt is an immutable acceptance artefact keyed by the
merge it proves — (project, PR, merge commit SHA), with the reviewed
head recorded separately. Keeping receipts in their own small JSON
store beside the deployment store means the sweep's records can keep
their update-in-place semantics without ever mutating, or being
mistaken for, an issued receipt.

The store follows the repo's JSON-file pattern (see
``deployments/store.py`` and ``crews/repair_lease.py``): one JSON
object keyed by receipt id.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from minions.models.deployment import DeploymentReceipt


class DeploymentReceiptStore:
    """JSON file at ``data/local/deployment_receipts.json`` keyed by id."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load_all(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_all(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    def save(self, receipt: DeploymentReceipt) -> DeploymentReceipt:
        all_data = self._load_all()
        all_data[str(receipt.id)] = json.loads(receipt.model_dump_json())
        self._save_all(all_data)
        return receipt

    def get(self, receipt_id: str) -> DeploymentReceipt | None:
        raw = self._load_all().get(receipt_id)
        return DeploymentReceipt.model_validate(raw) if raw else None

    def list_all(self) -> list[DeploymentReceipt]:
        return [DeploymentReceipt.model_validate(v) for v in self._load_all().values()]

    def find_by_merge(
        self, project: str, pr_number: int, merge_commit_sha: str
    ) -> DeploymentReceipt | None:
        for r in self.list_all():
            if (
                r.project == project
                and r.pr_number == pr_number
                and r.merge_commit_sha == merge_commit_sha
            ):
                return r
        return None

    def list_for_project(self, project: str) -> list[DeploymentReceipt]:
        rows = [r for r in self.list_all() if r.project == project]
        rows.sort(key=lambda r: r.issued_at, reverse=True)
        return rows


__all__ = ["DeploymentReceiptStore"]
