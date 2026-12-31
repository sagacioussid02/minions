"""Question outcomes as planning input (question-deadlines D5, D5b).

A crew decision's follow-ups are not filed as work directly: they reach the
next sprint plan as guidance, so they go through the same planning crew and
the same approval policy as every other item. An override replaces the
crew's decision here (its follow-ups disappear before anything starts), and
a dropped question tells planning not to plan the work that waited on it.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

from minions.models.question import QuestionRecord, QuestionStatus

LOOKBACK = timedelta(days=30)
MAX_NOTES = 12


def _when(q: QuestionRecord) -> datetime:
    return q.answered_at or q.meeting_at or q.decide_at or q.created_at


def planning_notes(questions: Iterable[QuestionRecord], project: str, now: datetime) -> str:
    """Recent answers, crew decisions and drops for ``project``, newest
    first, as a guidance block. Empty when there are none."""
    recent = [
        q for q in questions
        if q.project == project
        and q.status in (QuestionStatus.ANSWERED, QuestionStatus.DECIDED, QuestionStatus.DROPPED)
        and now - _when(q) <= LOOKBACK
    ]  # fmt: skip
    if not recent:
        return ""
    recent.sort(key=_when, reverse=True)
    lines = [
        "Answers to the crew's questions (newest first). Plan from these; an owner's "
        "answer always wins over a crew decision:"
    ]
    for q in recent[:MAX_NOTES]:
        text = q.question.strip()[:200]
        if q.status is QuestionStatus.DROPPED:
            lines.append(f'- DROPPED, unanswered: "{text}". Do not plan work that depends on it.')
        elif q.status is QuestionStatus.DECIDED:
            who = "the CTO" if q.decided_by == "cto" else "the PO"
            lines.append(f'- Decided by {who} (owner silent): "{text}" -> {q.decision}')
            if q.follow_ups:
                lines.append("  Follow-ups to plan: " + "; ".join(q.follow_ups[:5]))
        else:
            note = " (overrides the crew's decision)" if q.overridden_decision else ""
            lines.append(f'- The owner answered{note}: "{text}" -> {(q.answer or "")[:300]}')
    return "\n".join(lines)


def read_outcomes(tenant_id: str, project: str) -> list[QuestionRecord]:
    """One workspace's settled questions for one project. Filtered by tenant
    in SQL, so it is safe outside a tenant scope."""
    import json

    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT payload FROM questions
            WHERE tenant_id = %s AND project = %s
              AND status IN ('answered', 'decided', 'dropped')
              AND created_at > now() - interval '180 days'
            """,
            (tenant_id, project),
        )
        rows = cur.fetchall()
    out = []
    for (payload,) in rows:
        raw = payload if isinstance(payload, dict) else json.loads(payload)
        try:
            out.append(QuestionRecord.model_validate(raw))
        except Exception:  # noqa: BLE001, S112 - one bad row must not block planning
            continue
    return out
