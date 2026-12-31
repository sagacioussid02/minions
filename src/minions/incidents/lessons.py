"""What the org learns from a fixed incident (openspec self-healing-ops D7).

When an incident resolves as ``fixed`` (its fix PR merged, then 24 h with
no failures), the sweep writes one ``risk`` lesson per role that would act
on it: the Principal, who reviews, and the engineer, who writes the code.
Both are scoped to the platform project, so planning and review see them
through the existing ``list_relevant``.

The lesson is the signature, the cause, the fix PR, and the guard that
would have caught it, taken from the incident's diagnosis when there is one.
Diagnoses are written from private evidence, so the text is redacted with
the affected tenants' known identifiers first: lessons are read by agents
working on other projects.

An incident that merely stopped (``stopped_occurring``) teaches nothing
certain and gets no lesson.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Protocol
from uuid import UUID

from minions.incidents.diagnosis import PLATFORM_PROJECT
from minions.incidents.diagnosis_store import DiagnosisStore
from minions.incidents.models import Incident
from minions.incidents.redaction import redact
from minions.models.learning import AgentLearningRecord
from minions.models.roles import Role

logger = logging.getLogger(__name__)

LESSON_ROLES = (Role.PRINCIPAL, Role.ENGINEER)
AGENT_ID = "oncall"
MAX_PART = 400


class LessonStore(Protocol):
    def save(self, record: AgentLearningRecord) -> AgentLearningRecord: ...
    def get(self, record_id: UUID | str) -> AgentLearningRecord | None: ...


def lesson_fact(inc: Incident, diagnosis: dict[str, object], known: Iterable[str]) -> str:
    known = list(known)

    def part(key: str) -> str:
        value = str(diagnosis.get(key) or "").strip()
        return redact(value, known)[:MAX_PART] if value else ""

    cause = part("cause") or f"jobs failed with: {inc.summary}"
    guard = part("test") or "a regression test that reproduces this failure"
    return (
        f"Incident {inc.signature} ({inc.summary}). Cause: {cause} "
        f"Fixed in {inc.fix_pr}. Guard: {guard}"
    )


def record_lessons(
    incidents: Iterable[Incident],
    *,
    diagnoses: DiagnosisStore,
    lessons: LessonStore,
    known: Iterable[str],
    now: datetime,
    save: Callable[[Incident], None],
) -> list[UUID]:
    """Write the lesson for every fixed incident that has none yet. Returns
    the incidents' new lesson ids."""
    known = list(known)
    written: list[UUID] = []
    for inc in incidents:
        if inc.status != "resolved" or inc.resolution != "fixed" or inc.lesson_id is not None:
            continue
        rec = diagnoses.get(str(inc.id))
        fact = lesson_fact(inc, rec.result if rec else {}, known)
        first: UUID | None = None
        for role in LESSON_ROLES:
            saved = lessons.save(
                AgentLearningRecord(
                    agent_id=AGENT_ID,
                    role=role.value,
                    project=PLATFORM_PROJECT,
                    kind="risk",
                    fact=fact,
                    source_type="incident",
                    source_id=str(inc.id),
                    confidence="high",
                    created_at=now,
                )
            )
            first = first or saved.id
        inc.lesson_id = first
        save(inc)
        if first is not None:
            written.append(first)
    return written


def lesson_text(lessons: LessonStore) -> Callable[[UUID], str | None]:
    def _text(lesson_id: UUID) -> str | None:
        try:
            rec = lessons.get(lesson_id)
        except Exception as e:  # noqa: BLE001 - the email still goes without it
            logger.warning("could not read lesson %s: %s", lesson_id, e)
            return None
        return rec.fact if rec else None

    return _text
