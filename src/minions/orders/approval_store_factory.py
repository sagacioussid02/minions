"""Approved plan store backend selector. Same pattern as ``stage_receipts``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.orders.approval_store import ApprovalStore, ApprovalStoreLike

DEFAULT_JSON_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "local" / "order_plan_approvals.json"
)


def make_approval_store(json_path: Path = DEFAULT_JSON_PATH) -> ApprovalStoreLike:
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.orders.approval_store_postgres import PostgresApprovalStore

        return PostgresApprovalStore()
    guard_store_fallback("order_plan_approvals", backend="json", reason=fallback_reason(backend))
    return ApprovalStore(json_path)
