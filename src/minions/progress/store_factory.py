"""Summary store backend selector. Same pattern as ``lanes/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.progress.store import SummaryStore, SummaryStoreLike

DEFAULT_JSON_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "local" / "project_summaries.json"
)


def make_summary_store(json_path: Path = DEFAULT_JSON_PATH) -> SummaryStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.progress.store_postgres import PostgresSummaryStore

        return PostgresSummaryStore()
    guard_store_fallback("summaries", backend="json", reason=fallback_reason(backend))
    return SummaryStore(json_path)
