"""Order claim store backend selector. Same pattern as ``approval_store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.orders.claim_store import ClaimStore, ClaimStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "order_attempts.json"


def make_claim_store(json_path: Path = DEFAULT_JSON_PATH) -> ClaimStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.orders.claim_store_postgres import PostgresClaimStore

        return PostgresClaimStore()
    guard_store_fallback("order_attempts", backend="json", reason=fallback_reason(backend))
    return ClaimStore(json_path)
