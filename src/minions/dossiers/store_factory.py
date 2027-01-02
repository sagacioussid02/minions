"""DossierDraftStore backend selector. Mirrors ``audit/store_factory.py``."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Protocol

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.models.dossier import DossierDraft, DossierStatus


class DossierStoreLike(Protocol):
    def save(self, draft: DossierDraft) -> DossierDraft: ...
    def record_open_observation(self, draft: DossierDraft) -> bool: ...
    def record_terminal_observation(self, draft: DossierDraft) -> bool: ...

    def transition_lifecycle(
        self,
        draft_id: str,
        *,
        project: str,
        pr_number: int | None,
        pr_url: str | None,
        gh_pr_state: str,
        status: DossierStatus,
        merged_at: datetime | None = None,
    ) -> bool: ...
    def get(self, draft_id: str) -> DossierDraft | None: ...
    def list_all(self) -> list[DossierDraft]: ...
    def list_for_project(
        self, project: str, status: DossierStatus | None = None, limit: int = 100
    ) -> list[DossierDraft]: ...
    def latest_merged(self, project: str) -> DossierDraft | None: ...


def make_dossier_store(json_path: Path) -> DossierStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres":
        from minions.dossiers.store_postgres import PostgresDossierDraftStore

        return PostgresDossierDraftStore()
    if backend == "json":
        from minions.dossiers.store import DossierDraftStore

        guard_store_fallback("dossiers", backend="json", reason="explicit_json")
        return DossierDraftStore(json_path)
    if has_database_url():
        from minions.dossiers.store_postgres import PostgresDossierDraftStore

        return PostgresDossierDraftStore()
    from minions.dossiers.store import DossierDraftStore

    guard_store_fallback("dossiers", backend="json", reason="no_database_url")
    return DossierDraftStore(json_path)
