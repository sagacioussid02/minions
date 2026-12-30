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
- **Presents nothing.** The learning store's legacy reads (``list_all``,
  ``list_by_agent``, ``list_relevant``) and the HQ, seat-chat and initiative
  readers leave retro lessons out in SQL, before any limit
  (``learning.store.LEGACY_HIDDEN_SOURCES``), so no name-keyed read returns
  one and none starves another. They reach a prompt only through the scoped
  presentation step, which records a ``presented`` event.
- **The caller's scope, never the retro's.** ``produce`` runs only inside the
  tenant scope of the retro it is given: no scope, or another tenant's, and
  nothing is written. A retro object never opens a scope for itself.
- **Insert if absent.** A record is written only when its id is free, in one
  step (``save_if_absent``), so a racing visit can never overwrite a record
  that says something else; a conflict is reported and left unbound.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from minions.db.connection import active_tenant
from minions.learning.store_factory import AgentLearningStoreLike
from minions.lessons.provenance import (
    RETRO_SOURCE,
    candidate_seat,
    lesson_uuid,
    retro_source_id,
)
from minions.lessons.store import LessonStoreLike
from minions.models.learning import AgentLearningRecord, LearningConfidence, LearningKind
from minions.retro.model import LessonCandidate, Retro
from minions.retro.store import RetroStoreLike

logger = logging.getLogger(__name__)

#: A written retro's lessons are produced for this long after it was written,
#: then never (#815 r3): the scheduler stops owing them, and a direct or
#: late close-path visit is refused here too, with its own disposition.
PRODUCE_FOR = timedelta(days=30)

#: A retro lesson is about how the crew works.
KIND: LearningKind = "process"
CONFIDENCE: LearningConfidence = "medium"


def _seat(seat: str) -> str:
    return seat.strip().lower().replace("-", "_").replace(" ", "_")


def lesson_id(retro: Retro, candidate: LessonCandidate) -> UUID:
    """The one id a candidate's lesson ever has."""
    return lesson_uuid(retro_source_id(retro.id, candidate.seat, candidate.cause))


def record_for(retro: Retro, candidate: LessonCandidate) -> AgentLearningRecord:
    """The learning record for one candidate of a written retro."""
    if retro.status != "written" or retro.written_at is None:
        raise ValueError("only a written retro has lessons")
    seat = candidate_seat(candidate.seat)
    if seat is None:
        # #815 r5: a seat the two stores would canonicalize differently is
        # unbindable, so no record is written for it (no orphan lesson).
        raise ValueError("the candidate's seat is not one both stores read alike")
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
    #: Past ``PRODUCE_FOR``: nothing written, and none is owed any more.
    expired: bool = False

    def code(self) -> str:
        """A short outcome code for the close visit report."""
        if self.expired:
            return "lessons:expired"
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
    retros: RetroStoreLike,
    now: datetime,
) -> ProduceReport:
    """Record and bind every lesson candidate of the persisted retro that
    ``retro`` names. Never raises."""
    report = ProduceReport()
    try:
        if retro.status != "written" or retro.written_at is None:
            return report
        scope = active_tenant()
        if scope is None or str(UUID(str(scope))) != str(UUID(str(retro.tenant_id))):
            # #815 r2 (Dot): the trusted scope is the caller's; a retro object
            # never opens one for itself.
            report.failed.append("scope")
            return report
        # #815 r3 (Dot): the candidates come only from the retro as stored,
        # read here; a supplied copy that differs (stale, or someone else's)
        # writes nothing, before any record is written.
        stored = retros.get(retro.id)
        if stored is None:
            report.failed.append("retro_unreadable")
            return report
        if stored.model_dump(mode="json") != retro.model_dump(mode="json"):
            report.failed.append("retro_mismatch")
            return report
        retro = stored
        if retro.written_at is None or now - retro.written_at > PRODUCE_FOR:
            # #815 r3 (Dot): past its window, on every path, not only the
            # scheduler's query.
            report.expired = True
            return report
        for c in retro.lessons:
            ref = f"{_seat(c.seat)}:{c.cause}"
            try:
                want = record_for(retro, c)
                have, wrote = learning.save_if_absent(want)
                if not _same(have, want):
                    report.conflicts.append(ref)
                    continue
                if wrote:
                    report.written += 1
                else:
                    report.found += 1
                _, result = lessons.bind(have, bound_at=now)
                if result == "written":
                    report.bound += 1
                else:
                    report.already_bound += 1
            except Exception:  # noqa: BLE001 - one lesson never stops the others
                logger.warning("lesson %s of retro %s not produced", ref, retro.id, exc_info=True)
                report.failed.append(ref)
    except Exception:  # noqa: BLE001 - never part of the close
        logger.warning("lessons of retro %s not produced", retro.id, exc_info=True)
        report.failed.append("*")
    return report


__all__ = [
    "CONFIDENCE",
    "KIND",
    "PRODUCE_FOR",
    "ProduceReport",
    "lesson_id",
    "produce",
    "record_for",
]
