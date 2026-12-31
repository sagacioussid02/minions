"""Persistence for ``DossierDraft`` records.

JSON file at ``data/local/dossier_drafts.json`` keyed by draft id. The Postgres
counterpart lives in ``store_postgres.py``; pick a backend via
``store_factory.make_dossier_store``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from minions.models.dossier import DossierDraft, DossierStatus


class DossierDraftStore:
    """JSON-file store for DossierDraft records."""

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

    def save(self, draft: DossierDraft) -> DossierDraft:
        all_data = self._load_all()
        all_data[str(draft.id)] = json.loads(draft.model_dump_json())
        self._save_all(all_data)
        return draft

    def record_open_observation(self, draft: DossierDraft) -> bool:
        """Update only GitHub read evidence, not the local lifecycle."""
        current = self.get(str(draft.id))
        if (
            current is None
            or current.status is not DossierStatus.PR_OPEN
            or current.project != draft.project
            or current.pr_url != draft.pr_url
            or current.pr_number != draft.pr_number
            or draft.last_synced_at is None
            or (
                current.last_synced_at is not None and current.last_synced_at > draft.last_synced_at
            )
            # Terminal evidence is never silently re-opened (#534 r3):
            # "merged" and "nonexistent" are final at any stamp, and a
            # "closed" receipt yields only to a strictly newer open
            # observation — on an equal stamp the terminal state wins.
            or current.gh_pr_state in ("merged", "nonexistent")
            or (
                current.gh_pr_state == "closed"
                and current.last_synced_at is not None
                and current.last_synced_at >= draft.last_synced_at
            )
        ):
            return False
        current.gh_pr_state = "open"
        current.last_synced_at = draft.last_synced_at
        current.pr_title = draft.pr_title
        self.save(current)
        return True

    def record_terminal_observation(self, draft: DossierDraft) -> bool:
        """Update only GitHub read evidence for a terminal PR state.

        The terminal counterpart of ``record_open_observation`` (#534 r2):
        a verified merged/closed read reconciles the draft's evidence even
        after the local lifecycle has settled, so a stale "open" stamp can
        never outlive the PR it described. Same discipline — identity must
        match, the stamp only moves forward, metadata only — plus two
        terminal rules: "merged" is final (a later "closed" read never
        downgrades it) and a "nonexistent" record (a 404 the founder sync
        settled) is never overwritten from a sweep read. The local status
        must still be live (``pr_open``) or already agree with the observed
        terminal state, so this cannot rewrite a settled draft's history.
        """
        state = draft.gh_pr_state
        if state not in ("merged", "closed"):
            return False
        current = self.get(str(draft.id))
        if (
            current is None
            or current.project != draft.project
            or current.pr_url != draft.pr_url
            or current.pr_number != draft.pr_number
            or draft.last_synced_at is None
            or (
                current.last_synced_at is not None and current.last_synced_at > draft.last_synced_at
            )
            or current.gh_pr_state == "nonexistent"
            or (current.gh_pr_state == "merged" and state != "merged")
        ):
            return False
        agrees = (
            current.status is DossierStatus.PR_OPEN
            or (state == "merged" and current.status is DossierStatus.MERGED)
            or (
                state == "closed" and current.status in (DossierStatus.KEPT, DossierStatus.REJECTED)
            )
        )
        if not agrees:
            return False
        current.gh_pr_state = state
        current.last_synced_at = draft.last_synced_at
        current.pr_title = draft.pr_title
        self.save(current)
        return True

    def get(self, draft_id: str) -> DossierDraft | None:
        raw = self._load_all().get(draft_id)
        return DossierDraft.model_validate(raw) if raw else None

    def list_all(self) -> list[DossierDraft]:
        return [DossierDraft.model_validate(v) for v in self._load_all().values()]

    def list_for_project(
        self, project: str, status: DossierStatus | None = None, limit: int = 100
    ) -> list[DossierDraft]:
        rows = [d for d in self.list_all() if d.project == project]
        if status is not None:
            rows = [d for d in rows if d.status == status]
        rows.sort(key=lambda d: d.generated_at, reverse=True)
        return rows[:limit]

    def latest_merged(self, project: str) -> DossierDraft | None:
        merged = self.list_for_project(project, status=DossierStatus.MERGED, limit=1)
        return merged[0] if merged else None
