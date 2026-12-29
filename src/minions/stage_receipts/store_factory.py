"""Stage receipt store backend selector. Same pattern as ``retro/store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.stage_receipts.store import StageReceiptStore, StageReceiptStoreLike

DEFAULT_JSON_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "local" / "order_stage_receipts.json"
)


def make_stage_receipt_store(json_path: Path = DEFAULT_JSON_PATH) -> StageReceiptStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.stage_receipts.store_postgres import PostgresStageReceiptStore

        return PostgresStageReceiptStore()
    guard_store_fallback("order_stage_receipts", backend="json", reason=fallback_reason(backend))
    return StageReceiptStore(json_path)
