"""Issue #224: tenant jobs died on another tenant's data.

The workers log in as a role with BYPASSRLS. A tenant scope only set the
``app.tenant_id`` GUC, so RLS never applied and a tenant's scrum loaded
*founder* decisions and questions. It then crashed on their legacy values
(a founder ``charter`` decision, founder ``withdrawn`` questions), and
retries could never succeed. The fix switches scoped connections into the
NOBYPASSRLS ``minions_app`` role.

Two kinds of test:
* against a real Postgres (``MINIONS_TEST_DATABASE_URL``), a scoped read
  can't see another tenant's rows, while an unscoped one still can;
* a round-trip of every enum value stored in production, so the schema
  matches what's in the data.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord, QuestionStatus

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
FOUNDER = UUID("22042ccc-806e-4a95-97d8-cc3339d23023")
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


# ---- isolation, against a real Postgres -------------------------------------


@pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
def test_a_tenant_scope_cannot_read_another_tenants_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    from minions.db.connection import connect, tenant_scope
    from minions.jobs import Job, JobKind
    from minions.jobs.store_postgres import PostgresJobStore

    assert TEST_DB is not None
    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute((MIGRATIONS / "0027_job_queue.sql").read_text())
        conn.execute((MIGRATIONS / "0028_tenant_app_role.sql").read_text())
        # The job store writes the writer stamps (0052); without them every
        # enqueue fails. This test never ran in CI before, so it had drifted.
        conn.execute((MIGRATIONS / "0052_job_writer_stamps.sql").read_text())
        conn.execute("TRUNCATE jobs")

    store = PostgresJobStore()
    for tenant in (A, FOUNDER):
        store.enqueue(Job(tenant_id=tenant, project="p", kind=JobKind.SCRUM, run_at=T0))

    # Unscoped (the worker's claim, the scheduler): every tenant.
    assert {j.tenant_id for j in store.claim_due(worker_id="w", now=T0, limit=10)} == {
        A,
        FOUNDER,
    }

    with tenant_scope(str(A)):
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT current_user, tenant_id FROM jobs")
            rows = cur.fetchall()
    # Even a query with no tenant filter only returns the scoped tenant's rows.
    assert rows and all(user == "minions_app" and tenant == A for user, tenant in rows)


# ---- every stored enum value parses ---------------------------------------------

# Every distinct value in production on 2026-12-08 (SELECT DISTINCT over
# decisions.type / decisions.status / questions.status, all tenants). If a
# producer starts storing a new value, add it here and to the model.
STORED_DECISION_TYPES = [
    "bug",
    "charter",
    "dossier_refresh",
    "feature",
    "other",
    "portfolio_review",
    "team_composition",
]
STORED_DECISION_STATUSES = ["approved", "executed", "pending", "rejected", "timed_out"]
STORED_QUESTION_STATUSES = ["answered", "escalated", "open", "withdrawn"]


def _decision(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "project": "p",
        "type": "feature",
        "summary": "s",
        "rationale": "r",
        "diff_or_plan": "d",
        "risk": "low",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@p",
    }
    base.update(overrides)
    return base


@pytest.mark.parametrize("value", STORED_DECISION_TYPES)
def test_every_stored_decision_type_round_trips(value: str) -> None:
    d = Decision.model_validate(_decision(type=value))
    assert d.type is DecisionType(value)
    assert Decision.model_validate(d.model_dump(mode="json")).type is DecisionType(value)


@pytest.mark.parametrize("value", STORED_DECISION_STATUSES)
def test_every_stored_decision_status_round_trips(value: str) -> None:
    d = Decision.model_validate(_decision(status=value))
    assert Decision.model_validate(d.model_dump(mode="json")).status is DecisionStatus(value)


@pytest.mark.parametrize("value", STORED_QUESTION_STATUSES)
def test_every_stored_question_status_round_trips(value: str) -> None:
    q = QuestionRecord.model_validate(
        {
            "project": "p",
            "asker_role": "engineer",
            "asker_agent_id": "engineer@p",
            "target_role": "manager",
            "question": "q?",
            "status": value,
        }
    )
    again = QuestionRecord.model_validate(q.model_dump(mode="json"))
    assert again.status is QuestionStatus(value)
