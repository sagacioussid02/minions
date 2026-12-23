"""Sprint lifecycle store selector. Same pattern as the other stores.

There is no JSON lifecycle store: the lifecycle is Postgres-shaped
(migration 0053). Without a database URL the factory hands back the
in-memory store — a process-local shadow that cannot outlive the run —
and routes the choice through PR 4's fallback guard, so with
enforcement on the factory refuses instead of silently shadowing into
thin air.
"""

from __future__ import annotations

import os

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.sprints.lifecycle import InMemorySprintStore, SprintStore


def make_sprint_lifecycle_store() -> SprintStore:
    """Pick the lifecycle store for shadow wiring (R8)."""
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.sprints.store_lifecycle_postgres import PostgresSprintStore

        return PostgresSprintStore()
    guard_store_fallback("sprints", backend="in_memory", reason="no_database_url")
    return InMemorySprintStore()
