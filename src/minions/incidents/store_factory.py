"""Incident store backend selector (self-healing-ops D3)."""

from __future__ import annotations

import logging
import os

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.incidents.diagnosis_store import DiagnosisStore, InMemoryDiagnosisStore
from minions.incidents.fix_store import FixStore, InMemoryFixStore
from minions.incidents.lessons import LessonStore
from minions.incidents.store import IncidentStore, InMemoryIncidentStore

logger = logging.getLogger(__name__)


def make_incident_store() -> IncidentStore:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.incidents.store_postgres import PostgresIncidentStore

        return PostgresIncidentStore()
    guard_store_fallback("incidents", backend="memory", reason=fallback_reason(backend))
    logger.warning("no database configured: incidents are kept in memory only")
    return InMemoryIncidentStore()


def make_diagnosis_store() -> DiagnosisStore:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.incidents.diagnosis_store_postgres import PostgresDiagnosisStore

        return PostgresDiagnosisStore()
    guard_store_fallback("incident_diagnoses", backend="memory", reason=fallback_reason(backend))
    return InMemoryDiagnosisStore()


def make_fix_store() -> FixStore:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.incidents.fix_store_postgres import PostgresFixStore

        return PostgresFixStore()
    guard_store_fallback("incident_fixes", backend="memory", reason=fallback_reason(backend))
    return InMemoryFixStore()


def make_lesson_store() -> LessonStore:
    """The org's agent-learning store (Postgres when configured), where
    fixed incidents leave their lessons (D7)."""
    from pathlib import Path

    from minions.learning.store_factory import make_agent_learning_store

    root = Path(__file__).resolve().parents[3]
    return make_agent_learning_store(root / "data" / "local" / "agent_learning.json")
