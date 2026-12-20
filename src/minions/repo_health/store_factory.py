"""Clone-health store backend selector. Same pattern as the other stores."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.repo_health.store import CloneHealthStore, CloneHealthStoreLike


def make_clone_health_store(json_path: Path) -> CloneHealthStoreLike:
    """Pick a clone-health backend per env. ``json_path`` is JSON fallback."""
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres":
        from minions.repo_health.store_postgres import PostgresCloneHealthStore

        return PostgresCloneHealthStore()
    if backend == "json":
        guard_store_fallback("clone_health", backend="json", reason="explicit_json")
        return CloneHealthStore(json_path)
    if has_database_url():
        from minions.repo_health.store_postgres import PostgresCloneHealthStore

        return PostgresCloneHealthStore()
    guard_store_fallback("clone_health", backend="json", reason="no_database_url")
    return CloneHealthStore(json_path)
