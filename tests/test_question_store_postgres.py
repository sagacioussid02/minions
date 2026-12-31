"""Native PostgreSQL checks for the question store's r3 contracts (#833).

The guardrail filer's incident bound and the overlay's snooze are only as
strong as the store writes underneath them: one coherent scoped read, a
conditional filing that re-counts atomically at insert, and whole-payload
saves that never erase the web-owned ``snoozed_until``. The JSON store
proves the same contracts in tests/test_question_loop.py; this file proves
them against the Postgres backend's actual SQL.

No production database is resolved: supply MINIONS_TEST_DATABASE_URL
explicitly for a disposable scratch server with rights to create a
temporary schema and role.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.store_postgres import PostgresQuestionStore

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATION = next(Path("src/minions/db/migrations").glob("0003_*.sql"))
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


@pytest.fixture
def store(monkeypatch):  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "questions_" + uuid4().hex
    assert PG
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
            conn.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO minions_app"
            )
            conn.execute(MIGRATION.read_text())
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-csearch_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            yield PostgresQuestionStore()
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def _q(**kw) -> QuestionRecord:  # type: ignore[no-untyped-def]
    fields: dict = {
        "project": "sidspace",
        "asker_role": "engineer_guardrail",
        "asker_agent_id": "engineer@sidspace",
        "target_role": "operator",
        "question": "The engineer was stopped and opened no PR.",
        "status": QuestionStatus.ESCALATED,
        "related_decision_id": uuid4(),
        "created_at": NOW,
    }
    fields.update(kw)
    return QuestionRecord.model_validate(fields)


def test_scoped_read_returns_the_decisions_records_across_statuses(store) -> None:  # type: ignore[no-untyped-def]
    decision_id = uuid4()
    a = _q(related_decision_id=decision_id, status=QuestionStatus.ANSWERED, answer="Drop it.")
    b = _q(related_decision_id=decision_id, status=QuestionStatus.ASKED)
    other = _q()  # a different decision
    wrong_role = _q(related_decision_id=decision_id, asker_role="product_owner")
    for q in (a, b, other, wrong_role):
        store.save(q)

    rows = store.list_for_decision(decision_id, "engineer_guardrail")
    assert {r.id for r in rows} == {a.id, b.id}


def test_conditional_filing_recounts_at_insert(store) -> None:  # type: ignore[no-untyped-def]
    decision_id = uuid4()
    first = _q(
        related_decision_id=decision_id,
        status=QuestionStatus.ANSWERED,
        answer="Can you explain?",
        filed_snapshot={"incident_key": "inc-1", "follow_up": False},
    )
    store.save(first)

    follow_up = _q(
        related_decision_id=decision_id,
        filed_snapshot={"incident_key": "inc-1", "follow_up": True},
    )
    assert store.file_guardrail_question(follow_up, incident_key="inc-1", expected_filed=1)
    # A second filer working from the same read is refused: the count moved.
    rival = _q(
        related_decision_id=decision_id,
        filed_snapshot={"incident_key": "inc-1", "follow_up": True},
    )
    assert not store.file_guardrail_question(rival, incident_key="inc-1", expected_filed=1)
    assert len(store.list_for_decision(decision_id, "engineer_guardrail")) == 2

    # A copy the sweep withdrew as a duplicate never asked anything and
    # does not spend the incident's count.
    dup = _q(
        related_decision_id=decision_id,
        status=QuestionStatus.WITHDRAWN,
        withdrawn_reason="same question as abcd1234",
        filed_snapshot={"incident_key": "inc-1", "follow_up": True},
    )
    store.save(dup)
    third = _q(
        related_decision_id=decision_id,
        filed_snapshot={"incident_key": "inc-2", "follow_up": False},
    )
    assert store.file_guardrail_question(third, incident_key="inc-2", expected_filed=0)


def test_a_stale_sweep_save_preserves_the_snooze_postgres(store) -> None:  # type: ignore[no-untyped-def]
    """Dot r3 fixture 4 (Postgres store): the sweep transitions a question
    ESCALATED -> ASKED from a snapshot taken before the owner snoozed it;
    the upsert must merge the current row's snoozed_until in the same
    statement rather than replace the payload wholesale."""
    q = _q()
    store.save(q)
    stale = store.get(q.id)
    assert stale is not None

    snooze_at = NOW + timedelta(hours=12)
    fresh = store.get(q.id)
    assert fresh is not None
    fresh.snoozed_until = snooze_at
    store.save(fresh)

    stale.status = QuestionStatus.ASKED  # the sweep's adoption, from the stale snapshot
    store.save(stale)
    after = store.get(q.id)
    assert after is not None
    assert after.status == QuestionStatus.ASKED
    assert after.snoozed_until == snooze_at

    # A settled save still settles the row: the merge carries one field,
    # it does not resurrect the question.
    settled = store.get(q.id)
    assert settled is not None
    settled.status = QuestionStatus.ANSWERED
    settled.answer = "Drop it."
    store.save(settled)
    final = store.get(q.id)
    assert final is not None and final.status == QuestionStatus.ANSWERED
