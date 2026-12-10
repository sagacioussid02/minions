"""Incident store backend selector (self-healing-ops D3)."""

from __future__ import annotations

import logging
import os

from minions.db.connection import has_database_url
from minions.incidents.diagnosis_store import DiagnosisStore, InMemoryDiagnosisStore
from minions.incidents.store import IncidentStore, InMemoryIncidentStore

logger = logging.getLogger(__name__)


def make_incident_store() -> IncidentStore:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.incidents.store_postgres import PostgresIncidentStore

        return PostgresIncidentStore()
    logger.warning("no database configured: incidents are kept in memory only")
    return InMemoryIncidentStore()


def make_diagnosis_store() -> DiagnosisStore:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.incidents.diagnosis_store_postgres import PostgresDiagnosisStore

        return PostgresDiagnosisStore()
    return InMemoryDiagnosisStore()
