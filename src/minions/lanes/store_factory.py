"""Lane sweep store backend selector. Same pattern as ``initiative/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.lanes.store import LaneSweepStore, LaneSweepStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "lane_sweeps.json"


def make_lane_sweep_store(json_path: Path = DEFAULT_JSON_PATH) -> LaneSweepStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.lanes.store_postgres import PostgresLaneSweepStore

        return PostgresLaneSweepStore()
    guard_store_fallback("lane_sweeps", backend="json", reason=fallback_reason(backend))
    return LaneSweepStore(json_path)
