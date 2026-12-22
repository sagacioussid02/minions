"""Sprint audit store backend selector. Same pattern as ``settings/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.sprint_audit.store import SprintAuditStore, SprintAuditStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "sprint_audits.json"


def make_sprint_audit_store(json_path: Path = DEFAULT_JSON_PATH) -> SprintAuditStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.sprint_audit.store_postgres import PostgresSprintAuditStore

        return PostgresSprintAuditStore()
    guard_store_fallback("sprint_audit", backend="json", reason=fallback_reason(backend))
    return SprintAuditStore(json_path)
