"""KPI store backend selector. Same pattern as ``sprint_audit/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.kpis.store import KpiStore, KpiStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "kpis.json"


def make_kpi_store(json_path: Path = DEFAULT_JSON_PATH) -> KpiStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.kpis.store_postgres import PostgresKpiStore

        return PostgresKpiStore()
    guard_store_fallback("kpis", backend="json", reason=fallback_reason(backend))
    return KpiStore(json_path)
