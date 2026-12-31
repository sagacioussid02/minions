"""Lesson state store backend selector. Same pattern as ``orders.approval_store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.lessons.store import LessonStore, LessonStoreLike
from minions.retro.store import RetroStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "lesson_state.json"


def make_lesson_store(
    json_path: Path = DEFAULT_JSON_PATH, retros: RetroStoreLike | None = None
) -> LessonStoreLike:
    """The Postgres store reads retros itself, in its own transaction; the
    JSON store reads them from the JSON retro store (``retros`` for tests)."""
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.lessons.store_postgres import PostgresLessonStore

        return PostgresLessonStore()
    guard_store_fallback("lesson_state", backend="json", reason=fallback_reason(backend))
    if retros is None:
        from minions.retro.store_factory import make_retro_store

        retros = make_retro_store()
    return LessonStore(json_path, retros)
