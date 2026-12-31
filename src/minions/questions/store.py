"""JSON-backed QuestionStore. Same pattern as DecisionStore."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

from minions.models.question import (
    LIVE_STATUSES,
    QuestionRecord,
    QuestionStatus,
    freeze_question_text,
)


class QuestionStore:
    """JSON file at ``data/local/questions.json`` keyed by question id."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("{}")

    def _load_all(self) -> dict[str, dict]:
        text = self.path.read_text()
        if not text.strip():
            return {}
        return json.loads(text)

    def _save_all(self, data: dict[str, dict]) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.replace(self.path)

    def save(self, question: QuestionRecord) -> None:
        data = self._load_all()
        raw_existing = data.get(str(question.id))
        if raw_existing is not None:
            # #423: a notified question's text is frozen on every save.
            question = freeze_question_text(QuestionRecord.model_validate(raw_existing), question)
        data[str(question.id)] = question.model_dump(mode="json")
        self._save_all(data)

    def append_context_if_live(
        self,
        question_id: UUID | str,
        note: str,
        *,
        related_decision_id: UUID | str,
        asker_role: str,
    ) -> bool:
        """Atomically append ``note`` to a question's context (#833 r2).

        The filer's old flow listed the row, mutated its in-memory copy and
        saved the whole record back — a full-payload overwrite from a stale
        snapshot: an owner answer (or a fresh snooze) landing between the
        list and the save was silently reverted. This append instead
        re-reads the row inside the write, touches ONLY ``context``, and
        lands only while the row is still the same live, unanswered
        question it was addressed to (id + related decision + asker role).
        Returns True when the note stands in the row's context afterwards
        (appended now, or already there); False when the row has settled,
        been answered, or is not the addressed question — the caller must
        not fall back to a whole-record save.
        """
        data = self._load_all()
        raw = data.get(str(question_id))
        if raw is None:
            return False
        q = QuestionRecord.model_validate(raw)
        if (
            q.status not in LIVE_STATUSES
            or q.answer is not None
            or str(q.related_decision_id) != str(related_decision_id)
            or q.asker_role != asker_role
        ):
            return False
        if note in (q.context or ""):
            return True
        q.context = (
            f"{q.context}\n\nAdditional blocked-run context: {note}"
            if q.context
            else f"Why it stopped: {note}"
        )
        data[str(q.id)] = q.model_dump(mode="json")
        self._save_all(data)
        return True

    def get(self, question_id: UUID | str) -> QuestionRecord | None:
        raw = self._load_all().get(str(question_id))
        if raw is None:
            return None
        return QuestionRecord.model_validate(raw)

    def list_all(self) -> list[QuestionRecord]:
        return [QuestionRecord.model_validate(raw) for raw in self._load_all().values()]

    def list_by_status(self, status: QuestionStatus) -> list[QuestionRecord]:
        return [q for q in self.list_all() if q.status == status]
