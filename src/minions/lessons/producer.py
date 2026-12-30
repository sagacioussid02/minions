"""The first K-5 producer: lessons from a written retro (company-knowledge K-5).

A written retro (K-4) carries at most five deterministic lesson candidates
per seat, each with its receipt ids. This producer turns each candidate into
one learning record and binds it to its source in the lesson store, so the
lesson has a trusted scope (tenant, canonical project, generation, seat,
version) before anything presents or cites it.

- **Deterministic and idempotent.** A record's id is derived from its
  retro source id (``provenance.retro_source_id``), and its content only from
  the candidate, so every close-path visit for the same retro writes the same
  records: the first visit writes them, later visits find them and only make
  sure each is bound. A stored record that says something else under the same
  id is never overwritten; it is reported and left unbound.
- **The lesson store reads the retro itself.** Binding goes through
  ``LessonStoreLike.bind``, which reads the retro from the retro store and
  refuses anything the candidate does not say (``bind_from_retro``).
- **Never part of the close.** ``produce`` never raises; a failure is a count
  in its report and the next close-path visit tries again. It runs only on
  the K-4 hook, which is active only for projects in the knowledge cohort.
- **Presents nothing.** Retro lessons are left out of the legacy planning
  learning note (``learning.sprint_close.learning_rows_for_project``), which
  matches by project name. They reach a prompt only through the scoped
  presentation step, which records a ``presented`` event.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from minions.db.connection import tenant_scope
from minions.learning.store_factory import AgentLearningStoreLike
from minions.lessons.provenance import RETRO_SOURCE, retro_source_id
from minions.lessons.store import LessonStoreLike
from minions.models.learning import AgentLearningRecord, LearningConfidence, LearningKind
from minions.retro.model import LessonCandidate, Retro

logger = logging.getLogger(__name__)

#: A retro lesson is about how the crew works.
KIND: LearningKind = "process"
CONFIDENCE: LearningConfidence = "medium"


def _seat(seat: str) -> str:
    return seat.strip().lower().replace("-", "_").replace(" ", "_")


def lesson_id(retro: Retro, candidate: LessonCandidate) -> UUID:
    """The one id a candidate's lesson ever has."""
    return uuid5(
        NAMESPACE_URL,
        "minions:lesson:" + retro_source_id(retro.id, candidate.seat, candidate.cause),
    )


def record_for(retro: Retro, candidate: LessonCandidate) -> AgentLearningRecord:
    """The learning record for one candidate of a written retro."""
    if retro.status != "written" or retro.written_at is None:
        raise ValueError("only a written retro has lessons")
    seat = _seat(candidate.seat)
    return AgentLearningRecord(
        id=lesson_id(retro, candidate),
        agent_id=f"{seat}@{retro.project}",
        role=seat,
        project=retro.project,
        kind=KIND,
        fact=candidate.text,
        source_type=RETRO_SOURCE,
        source_id=retro_source_id(retro.id, candidate.seat, candidate.cause),
        confidence=CONFIDENCE,
        created_at=retro.written_at,
    )


def _same(a: AgentLearningRecord, b: AgentLearningRecord) -> bool:
    keys = (
        "id",
        "agent_id",
        "role",
        "project",
        "kind",
        "fact",
        "source_type",
        "source_id",
        "themes",
    )
    return all(getattr(a, k) == getattr(b, k) for k in keys)


@dataclass
class ProduceReport:
    """What one visit did with one retro's lessons."""

    written: int = 0
    found: int = 0
    bound: int = 0
    already_bound: int = 0
    conflicts: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    def code(self) -> str:
        """A short outcome code for the close visit report."""
        parts = [f"lessons:{self.written}w/{self.bound}b"]
        if self.conflicts:
            parts.append(f"{len(self.conflicts)}conflict")
        if self.failed:
            parts.append(f"{len(self.failed)}failed")
        return "+".join(parts)


def produce(
    retro: Retro,
    *,
    learning: AgentLearningStoreLike,
    lessons: LessonStoreLike,
    now: datetime,
) -> ProduceReport:
    """Record and bind every lesson candidate of ``retro``. Never raises."""
    report = ProduceReport()
    try:
        if retro.status != "written" or retro.written_at is None:
            return report
        with tenant_scope(retro.tenant_id):
            for c in retro.lessons:
                ref = f"{_seat(c.seat)}:{c.cause}"
                try:
                    want = record_for(retro, c)
                    have = learning.get(want.id)
                    if have is None:
                        learning.save(want)
                        report.written += 1
                    elif not _same(have, want):
                        report.conflicts.append(ref)
                        continue
                    else:
                        report.found += 1
                    _, result = lessons.bind(have or want, bound_at=now)
                    if result == "written":
                        report.bound += 1
                    else:
                        report.already_bound += 1
                except Exception:  # noqa: BLE001 - one lesson never stops the others
                    logger.warning(
                        "lesson %s of retro %s not produced", ref, retro.id, exc_info=True
                    )
                    report.failed.append(ref)
    except Exception:  # noqa: BLE001 - never part of the close
        logger.warning("lessons of retro %s not produced", retro.id, exc_info=True)
        report.failed.append("*")
    return report


__all__ = ["CONFIDENCE", "KIND", "ProduceReport", "lesson_id", "produce", "record_for"]
