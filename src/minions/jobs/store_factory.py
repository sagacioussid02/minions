"""Job store backend selector (design C2).

Unlike the other stores there is no JSON backend: a queue that many
workers share needs Postgres. Without a database the factory returns the
in-memory fake and logs a warning, so local commands still import and run.
``minions worker`` checks ``is_durable()`` and refuses to start against it.
"""

from __future__ import annotations

import logging
import os

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.jobs.store import JobStore

logger = logging.getLogger(__name__)


def make_job_store() -> JobStore:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.jobs.store_postgres import PostgresJobStore

        return PostgresJobStore()
    from minions.jobs.fake import FakeJobStore

    guard_store_fallback("jobs", backend="memory", reason=fallback_reason(backend))
    logger.warning("no database configured: using the in-memory job store (not durable)")
    return FakeJobStore()


def is_durable(store: JobStore) -> bool:
    """True when jobs written to ``store`` survive the process."""
    from minions.jobs.store_postgres import PostgresJobStore

    return isinstance(store, PostgresJobStore)
