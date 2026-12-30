"""Order claim store backend selector. Same pattern as ``approval_store_factory``."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.db.identity import fallback_reason
from minions.models.question import QuestionRecord
from minions.orders.approval_store import ApprovalStore
from minions.orders.approval_store_factory import DEFAULT_JSON_PATH as APPROVALS_JSON_PATH
from minions.orders.claim_store import ClaimStore, ClaimStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "order_attempts.json"


def _local_question(tenant_id: str, question_id: str) -> QuestionRecord | None:
    from minions.questions.store_factory import make_question_store

    path = Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
    return make_question_store(path).get(question_id)


def make_claim_store(
    json_path: Path = DEFAULT_JSON_PATH, approvals_path: Path = APPROVALS_JSON_PATH
) -> ClaimStoreLike:
    """The claim store for this environment. The JSON backend reads authority
    from the JSON approval store beside it, never from a caller."""
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres" or (backend != "json" and has_database_url()):
        from minions.orders.claim_store_postgres import PostgresClaimStore

        return PostgresClaimStore()
    guard_store_fallback("order_attempts", backend="json", reason=fallback_reason(backend))
    return ClaimStore(json_path, approvals=ApprovalStore(approvals_path), questions=_local_question)
