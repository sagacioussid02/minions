"""Postgres-backed QuestionStore. Same interface as ``QuestionStore``."""

from __future__ import annotations

import json
from uuid import UUID

from psycopg.types.json import Jsonb

from minions.db.connection import connect
from minions.db.tolerant import parse_rows
from minions.models.question import QuestionRecord, QuestionStatus, freeze_question_text


class PostgresQuestionStore:
    """Backed by the ``questions`` table. Drop-in for ``QuestionStore``."""

    def save(self, question: QuestionRecord) -> None:
        with connect() as conn, conn.cursor() as cur:
            # #423: a notified question's text is frozen on every save.
            cur.execute(
                "SELECT payload FROM questions WHERE id = %s",
                (str(question.id),),
            )
            row = cur.fetchone()
            if row is not None:
                raw = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                question = freeze_question_text(QuestionRecord.model_validate(raw), question)
        payload = question.model_dump(mode="json")
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO questions (
                    id, project, status, target_role, created_at, payload
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    project = EXCLUDED.project,
                    status = EXCLUDED.status,
                    target_role = EXCLUDED.target_role,
                    payload = EXCLUDED.payload
                """,
                (
                    str(question.id),
                    question.project,
                    question.status.value,
                    question.target_role,
                    question.created_at,
                    Jsonb(payload),
                ),
            )

    def append_context_if_live(
        self,
        question_id: UUID | str,
        note: str,
        *,
        related_decision_id: UUID | str,
        asker_role: str,
    ) -> bool:
        """Atomically append ``note`` to a question's context (#833 r2).

        One UPDATE, guarded on the row as it stands at write time: same id,
        still live, still unanswered, still bound to the same decision +
        asker role. The new context is computed from the row's own current
        payload inside the statement, so a concurrent owner write (an
        answer, a snooze) is never overwritten by a stale snapshot — the
        append either lands on the current row or does not land at all.
        Returns True when the note stands in the row's context afterwards
        (appended now, or already there); False otherwise.
        """
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE questions
                SET payload = payload || jsonb_build_object(
                    'context',
                    CASE WHEN COALESCE(payload->>'context', '') = ''
                         THEN 'Why it stopped: ' || %s
                         ELSE payload->>'context'
                              || '\n\nAdditional blocked-run context: ' || %s
                    END)
                WHERE id = %s
                  AND status IN ('open', 'escalated', 'asked')
                  AND payload->>'answer' IS NULL
                  AND payload->>'related_decision_id' = %s
                  AND payload->>'asker_role' = %s
                  AND position(%s in COALESCE(payload->>'context', '')) = 0
                RETURNING id
                """,
                (
                    note,
                    note,
                    str(question_id),
                    str(related_decision_id),
                    asker_role,
                    note,
                ),
            )
            if cur.fetchone() is not None:
                return True
            # No row updated: either the note was already recorded (the
            # position guard above), or the row is no longer the live,
            # unanswered question it was addressed to. Tell them apart with
            # a read — it writes nothing, so it cannot clobber anything.
            cur.execute(
                "SELECT status, payload FROM questions WHERE id = %s",
                (str(question_id),),
            )
            row = cur.fetchone()
        if row is None:
            return False
        payload = row[1] if isinstance(row[1], dict) else json.loads(row[1])
        q = QuestionRecord.model_validate(payload)
        return (
            row[0] in ("open", "escalated", "asked")
            and q.answer is None
            and str(q.related_decision_id) == str(related_decision_id)
            and q.asker_role == asker_role
            and note in (q.context or "")
        )

    def get(self, question_id: UUID | str) -> QuestionRecord | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM questions WHERE id = %s",
                (str(question_id),),
            )
            row = cur.fetchone()
        if row is None:
            return None
        payload = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        return QuestionRecord.model_validate(payload)

    def list_all(self) -> list[QuestionRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT payload FROM questions ORDER BY created_at DESC")
            rows = cur.fetchall()
        return parse_rows(
            "questions",
            rows,
            lambda r: QuestionRecord.model_validate(
                r[0] if isinstance(r[0], dict) else json.loads(r[0])
            ),
        )

    def list_by_status(self, status: QuestionStatus) -> list[QuestionRecord]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM questions WHERE status = %s ORDER BY created_at DESC",
                (status.value,),
            )
            rows = cur.fetchall()
        return parse_rows(
            "questions",
            rows,
            lambda r: QuestionRecord.model_validate(
                r[0] if isinstance(r[0], dict) else json.loads(r[0])
            ),
        )
