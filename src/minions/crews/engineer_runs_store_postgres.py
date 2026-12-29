"""Postgres-backed EngineerRunStore. Drop-in for ``EngineerRunStore``."""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunRecord, check_pr_url
from minions.db.connection import active_tenant, connect


def _task_key(task_id: str | None) -> str:
    """Primary-key component for ``task_id``: empty string when it is NULL.

    The table's primary key is ``(decision_id, task_key)`` (migration
    0012_engineer_runs_composite_key). A NOT NULL ``task_key`` lets the
    legacy single-task case share that key without relying on Postgres's
    "NULL is never equal to NULL" rule.
    """
    return task_id or ""


def _record(raw: object) -> EngineerRunRecord:
    """Build a record from a row's payload, owning tenant filled in.

    A row written without the tenant in its payload (the org repo's issue
    work queue writes runs that way) still carries the tenant in its
    ``tenant_id`` column, set by the column DEFAULT from the session's
    tenant. Inside a ``tenant_scope``, RLS returns only the active tenant's
    rows, so a payload with no tenant belongs to that tenant. Without this,
    PR sync looked the run up as a founder run and failed with "manifest not
    found for project" (#254).
    """
    data = dict(raw) if isinstance(raw, dict) else json.loads(str(raw))
    tenant = active_tenant()
    if tenant is not None and not data.get("tenant_id"):
        data["tenant_id"] = tenant
    return EngineerRunRecord.model_validate(data)


class PostgresEngineerRunStore:
    """Backed by ``engineer_runs``, keyed by (decision_id, task_key).

    The upsert must name the table's real primary key. An ``ON CONFLICT``
    target that matches no unique constraint is a hard SQL error, and every
    caller wraps ``save`` in ``suppress(Exception)``. That combination lost
    every engineer run after the composite key landed in production: the
    PR opened, but no row recorded it, so HQ could never see it merge
    (issue #198).
    """

    def _upsert(self, record: EngineerRunRecord) -> EngineerRunRecord:
        payload = record.model_dump(mode="json")
        with connect() as conn, conn.cursor() as cur:
            if record.tenant_id is not None:
                # Stamp the owning tenant explicitly. Relying on the column
                # DEFAULT (the app.tenant_id GUC) misfiles tenant runs that
                # are written from an unscoped process, such as the shared
                # PR sync, under the founder tenant.
                cur.execute(
                    """
                    INSERT INTO engineer_runs (
                        decision_id, task_key, project, pr_url, pr_state,
                        completed_at, payload, tenant_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (decision_id, task_key) DO UPDATE SET
                        project = EXCLUDED.project,
                        pr_url = EXCLUDED.pr_url,
                        pr_state = EXCLUDED.pr_state,
                        completed_at = EXCLUDED.completed_at,
                        payload = EXCLUDED.payload
                    """,
                    (
                        record.decision_id,
                        _task_key(record.task_id),
                        record.project,
                        record.pr_url,
                        record.pr_state,
                        record.completed_at,
                        Jsonb(payload),
                        record.tenant_id,
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO engineer_runs (
                        decision_id, task_key, project, pr_url, pr_state,
                        completed_at, payload
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (decision_id, task_key) DO UPDATE SET
                        project = EXCLUDED.project,
                        pr_url = EXCLUDED.pr_url,
                        pr_state = EXCLUDED.pr_state,
                        completed_at = EXCLUDED.completed_at,
                        payload = EXCLUDED.payload
                    """,
                    (
                        record.decision_id,
                        _task_key(record.task_id),
                        record.project,
                        record.pr_url,
                        record.pr_state,
                        record.completed_at,
                        Jsonb(payload),
                    ),
                )
        with suppress(Exception):
            from minions.learning.capture import capture_engineer_run
            from minions.learning.store_postgres import PostgresAgentLearningStore

            capture_engineer_run(record, PostgresAgentLearningStore())
        return record

    def save(
        self,
        result: EngineerResult,
        *,
        project: str,
        tenant_id: str | None = None,
        repo: str | None = None,
    ) -> EngineerRunRecord:
        record = EngineerRunRecord(
            decision_id=result.decision_id,
            task_id=result.task_id,
            project=project,
            tenant_id=tenant_id,
            completed_at=datetime.now(tz=UTC),
            pr_url=result.pr_url,
            pr_number=result.pr_number,
            branch_name=result.branch_name,
            files_changed=list(result.files_changed),
            files_rejected=list(result.files_rejected),
            operator_comment_posted=result.operator_comment_posted,
            skipped=result.skipped,
            skip_reason=result.skip_reason,
            dry_run=result.dry_run,
            preflight_adjustments=list(getattr(result, "preflight_adjustments", None) or []),
            suite_counts_base=getattr(result, "suite_counts_base", None),
            suite_counts_head=getattr(result, "suite_counts_head", None),
            tested_sha=getattr(result, "tested_sha", None),
            # The claim gate's PR-time work-order results (work-orders-plan-gate
            # D5). The floor reads them to count a merged PR; without them
            # every merged PR with a work order counted as unchecked.
            work_order_check_results=list(getattr(result, "work_order_checks", None) or []),
            work_order_check_receipts=list(
                getattr(result, "work_order_check_receipts", None) or []
            ),
            work_order_receipts_stamp=getattr(result, "work_order_receipts_stamp", None),
            # The JSON store's default: without it no run had an owner, so no
            # crew member's profile showed the work (#335).
            owner_agent_id=result.owner_agent_id or f"engineer@{project}",
            pr_url_unverified=check_pr_url(result, project=project, repo=repo),
        )
        return self._upsert(record)

    def get(self, decision_id: str) -> EngineerRunRecord | None:
        with connect() as conn, conn.cursor() as cur:
            # A multi-task sprint has one row per task. Return the most
            # recent, so the answer does not depend on physical row order.
            cur.execute(
                "SELECT payload FROM engineer_runs WHERE decision_id = %s "
                "ORDER BY completed_at DESC LIMIT 1",
                (decision_id,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return _record(row[0])

    def list_all(self) -> list[EngineerRunRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT payload FROM engineer_runs ORDER BY completed_at DESC")
            rows = cur.fetchall()
        return [_record(r[0]) for r in rows]

    def list_by_project(self, project: str) -> list[EngineerRunRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM engineer_runs WHERE project = %s ORDER BY completed_at DESC",
                (project,),
            )
            rows = cur.fetchall()
        return [_record(r[0]) for r in rows]

    def update(self, record: EngineerRunRecord) -> EngineerRunRecord:
        return self._upsert(record)
