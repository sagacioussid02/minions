"""Baseline store backend selector. Same pattern as ``lanes/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.baseline.store import BaselineStore, BaselineStoreLike
from minions.db.connection import has_database_url

DEFAULT_JSON_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "local" / "project_baselines.json"
)


def make_baseline_store(json_path: Path = DEFAULT_JSON_PATH) -> BaselineStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.baseline.store_postgres import PostgresBaselineStore

        return PostgresBaselineStore()
    return BaselineStore(json_path)
