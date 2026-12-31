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
            existing = QuestionRecord.model_validate(raw_existing)
            # #423: a notified question's text is frozen on every save.
            question = freeze_question_text(existing, question)
            # #833 r3: snoozed_until is web-owned (the overlay's "Not now").
            # A whole-record save from a snapshot taken before the snooze
            # landed must not erase it: the stored row's live snooze wins
            # over whatever this (stale) copy carries. Only the field is
            # carried — the incoming record's status and every other field
            # stand, so settled rows still settle and disappear as before.
            if (
                existing.snoozed_until is not None
                and question.snoozed_until != existing.snoozed_until
            ):
                question = question.model_copy(update={"snoozed_until": existing.snoozed_until})
        data[str(question.id)] = question.model_dump(mode="json")
        self._save_all(data)

    def list_for_decision(
        self, related_decision_id: UUID | str, asker_role: str
    ) -> list[QuestionRecord]:
        """Every question filed for one decision by one asker role, from ONE
        load of the file (#833 r3).

        The guardrail filer used to read the store once per status; a row
        that changed status between two reads (the owner answering the
        follow-up at exactly that moment) appeared in NEITHER list and the
        filer minted another question. One load is one coherent snapshot:
        every matching row appears exactly once, in whatever status it held
        at the load.
        """
        return [
            q
            for q in self.list_all()
            if str(q.related_decision_id) == str(related_decision_id) and q.asker_role == asker_role
        ]

    def file_guardrail_question(
        self,
        question: QuestionRecord,
        *,
        incident_key: str,
        expected_filed: int,
    ) -> bool:
        """File a guardrail question only if its incident's filed count is
        still exactly ``expected_filed`` (#833 r3).

        The count and the insert happen inside this one load/save, so a
        competing filing that landed after the caller's read refuses this
        one instead of minting a second follow-up. The count mirrors the
        filer's own incident accounting: rows stamped with the same
        incident key, except copies the sweep withdrew as duplicates of a
        standing row (they never asked anything themselves). Returns True
        when the question was filed.
        """
        data = self._load_all()
        filed = 0
        for raw in data.values():
            q = QuestionRecord.model_validate(raw)
            if (
                str(q.related_decision_id) == str(question.related_decision_id)
                and q.asker_role == question.asker_role
                and (q.filed_snapshot or {}).get("incident_key") == incident_key
                and not (
                    q.status == QuestionStatus.WITHDRAWN
                    and "same question as" in (q.withdrawn_reason or "")
                )
            ):
                filed += 1
        if filed != expected_filed:
            return False
        data[str(question.id)] = question.model_dump(mode="json")
        self._save_all(data)
        return True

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
