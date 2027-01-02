"""Decision Store backend selector.

Behavior:
- ``MINIONS_STORE_BACKEND=postgres`` → PostgresDecisionStore (raises if no URL).
- ``MINIONS_STORE_BACKEND=json`` → JSON DecisionStore at ``path``.
- unset → Postgres if a database URL resolves cleanly, else JSON.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol
from uuid import UUID

from minions.approval.store import NO_EXPECTATION
from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.models.decision import Decision, DecisionStatus


class DecisionStoreLike(Protocol):
    def save(self, decision: Decision) -> None: ...
    def get(self, decision_id: UUID | str) -> Decision | None: ...
    def list_all(self) -> list[Decision]: ...
    def list_by_status(self, status: DecisionStatus) -> list[Decision]: ...
    def update_status(
        self,
        decision_id: UUID | str,
        status: DecisionStatus,
        reason: str | None = None,
    ) -> Decision: ...
    def expire_pending(
        self,
        decision_id: UUID | str,
        reason: str,
        marks: dict[str, object] | None = None,
        *,
        expect_plan: dict[str, object] | None = None,
        expect_scope: tuple[str | None, str] | None = None,
        claim: str = "",
    ) -> Decision | None: ...
    def mark_pending(
        self, decision_id: UUID | str, marks: dict[str, object]
    ) -> Decision | None: ...
    def settle_marked(
        self,
        decision_id: UUID | str,
        *,
        mark_key: str,
        expect_mark: object,
        expect_tenant: str | None = None,
        origin_status: DecisionStatus | None = None,
        target_status: DecisionStatus | None = None,
        reason: str | None = None,
        also_clear: tuple[str, ...] = (),
        expect_extra: dict[str, object] | None = None,
        expect_pr_url: object = NO_EXPECTATION,
    ) -> Decision | None: ...
    def patch_extra(
        self,
        decision_id: UUID | str,
        changes: dict[str, object],
        *,
        expect_tenant: str | None,
        expect_status: DecisionStatus | None = None,
        expect_project: str | None = None,
        expect_extra: dict[str, object] | None = None,
        expect_absent: tuple[str, ...] = (),
        expect_pr_url: object = NO_EXPECTATION,
    ) -> Decision | None: ...
    def settle_guarded(
        self,
        decision_id: UUID | str,
        *,
        expect_tenant: str | None,
        origin_status: DecisionStatus,
        target_status: DecisionStatus,
        reason: str | None = None,
        clear_keys: tuple[str, ...] = (),
        expect_extra: dict[str, object] | None = None,
        expect_pr_url: object = NO_EXPECTATION,
    ) -> Decision | None: ...


def make_decision_store(json_path: Path) -> DecisionStoreLike:
    """Pick a Decision Store backend per env. ``json_path`` is the JSON fallback."""
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres":
        from minions.approval.store_postgres import PostgresDecisionStore

        return PostgresDecisionStore()
    if backend == "json":
        from minions.approval.store import DecisionStore

        guard_store_fallback("decisions", backend="json", reason="explicit_json")
        return DecisionStore(json_path)
    if has_database_url():
        from minions.approval.store_postgres import PostgresDecisionStore

        return PostgresDecisionStore()
    from minions.approval.store import DecisionStore

    guard_store_fallback("decisions", backend="json", reason="no_database_url")
    return DecisionStore(json_path)
