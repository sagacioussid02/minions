"""JSON-backed QuestionStore. Same pattern as DecisionStore."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from minions.models.question import (
    LIVE_STATUSES,
    QuestionRecord,
    QuestionStatus,
    freeze_question_text,
)

# One in-process lock per questions file, shared by every QuestionStore
# instance pointing at it (#833 r6). Two stores on one file are two doors
# into the same room: a threading.RLock per path serializes this process's
# writers (and re-enters for a writer nested inside another's write,
# which the red team's probes do deliberately), while the flock taken at
# the outermost hold serializes across processes.
_PATH_LOCKS: dict[str, threading.RLock] = {}
_PATH_LOCKS_GUARD = threading.Lock()
_FLOCK_DEPTH = threading.local()


def _path_lock(path: Path) -> threading.RLock:
    key = os.path.abspath(path)
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.RLock())


def _preserve_settled_fields(disk_row: dict, outgoing_row: dict) -> dict:
    """Compare-and-swap at the write boundary (#833 r6).

    A whole-file write carries the writer's snapshot of EVERY row, so a
    snapshot taken before a concurrent write landed would silently
    revert that write for the rows it never meant to touch. Two fields
    are settled once written and never un-written by a stale snapshot:

    - the answer: a row the disk already shows answered keeps its
      status, answer, answerer and answer time over an outgoing copy
      that carries no answer (an explicit new answer still wins — only
      the no-answer-over-an-answer shape is a stale snapshot);
    - ``snoozed_until``: the overlay's web-owned snooze, the r3 rule,
      applied here so it holds for every write path, not just save().
    """
    merged = dict(outgoing_row)
    if disk_row.get("answer") is not None and merged.get("answer") is None:
        for field in ("status", "answer", "answered_by", "answered_at"):
            if field in disk_row:
                merged[field] = disk_row[field]
    if disk_row.get("snoozed_until") is not None and merged.get("snoozed_until") != disk_row.get(
        "snoozed_until"
    ):
        merged["snoozed_until"] = disk_row["snoozed_until"]
    return merged


class QuestionStore:
    """JSON file at ``data/local/questions.json`` keyed by question id."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("{}")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """An exclusive lock around a read-modify-write of the file,
        shared by every writer on this file in or out of this process
        (#833 r6, the pattern of approval/store.py #808).

        The r5 writes were unlocked whole-file read-modify-writes: an
        owner answer landing between one writer's load and its save —
        in another instance, another process, or nested inside the
        write itself — was reverted by the older snapshot. The flock
        makes the load and the save one step for separate processes;
        the per-path RLock does the same for threads and instances in
        this process, and its re-entrancy keeps a write nested inside
        another write (a probe's interposition) from deadlocking — the
        write-boundary CAS in :meth:`_save_all` is what keeps such a
        nested write from being reverted.
        """
        rlock = _path_lock(self.path)
        with rlock:
            depths: dict[str, int] = getattr(_FLOCK_DEPTH, "depths", None)
            if depths is None:
                depths = _FLOCK_DEPTH.depths = {}
            key = os.path.abspath(self.path)
            if depths.get(key, 0) > 0:
                depths[key] += 1
                try:
                    yield
                finally:
                    depths[key] -= 1
                return
            lock_path = self.path.with_suffix(self.path.suffix + ".lock")
            with lock_path.open("a") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                depths[key] = 1
                try:
                    yield
                finally:
                    depths[key] = 0
                    fcntl.flock(fh, fcntl.LOCK_UN)

    def _load_all(self) -> dict[str, dict]:
        text = self.path.read_text()
        if not text.strip():
            return {}
        return json.loads(text)

    def _save_all(self, data: dict[str, dict]) -> None:
        # CAS at the write boundary (#833 r6): re-read the file as it
        # stands NOW and settle each outgoing row against it (see
        # _preserve_settled_fields), and carry over rows a nested or
        # concurrent writer added since the caller's snapshot — a
        # whole-file write must never unwrite what it never read. Rows
        # are never deleted from this store, so carrying them over can
        # only preserve work, never resurrect a removal.
        try:
            disk = self._load_all()
        except Exception:  # noqa: BLE001 — an unreadable file settles nothing
            disk = {}
        merged: dict[str, dict] = {}
        for key, row in data.items():
            disk_row = disk.get(key)
            merged[key] = _preserve_settled_fields(disk_row, row) if disk_row is not None else row
        for key, row in disk.items():
            if key not in merged:
                merged[key] = row
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(merged, indent=2, default=str))
        tmp.replace(self.path)

    def save(self, question: QuestionRecord) -> None:
        with self._locked():
            data = self._load_all()
            raw_existing = data.get(str(question.id))
            if raw_existing is not None:
                existing = QuestionRecord.model_validate(raw_existing)
                # #423: a notified question's text is frozen on every save.
                question = freeze_question_text(existing, question)
                # #833 r3: snoozed_until is web-owned (the overlay's "Not
                # now"). A whole-record save from a snapshot taken before
                # the snooze landed must not erase it: the stored row's
                # live snooze wins over whatever this (stale) copy
                # carries. Only the field is carried — the incoming
                # record's status and every other field stand, so settled
                # rows still settle and disappear as before. (The same
                # rule runs at the write boundary in _save_all, for the
                # write paths that never come through here.)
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
        still exactly ``expected_filed`` (#833 r3) — and no other incident
        is live for the decision (#833 r6).

        The count and the insert happen inside this one locked
        load/save, so a competing filing that landed after the caller's
        read refuses this one instead of minting a second follow-up. The
        count mirrors the filer's own incident accounting: rows stamped
        with the same incident key, except copies the sweep withdrew as
        duplicates of a standing row (they never asked anything
        themselves).

        The r3 count was per-incident only: two DISTINCT incidents for
        one decision could both insert live rows when a filer's read was
        stale (it had seen no live row, so it filed instead of adding
        its evidence to the standing question). The live guard the filer
        itself applies — while any guardrail question for the decision
        is live, file nothing new — is therefore re-checked here, in the
        same write: a live row stamped with a DIFFERENT incident key
        refuses the filing. The incident's own live rows are the count's
        business, not the guard's. Returns True when the question was
        filed.
        """
        with self._locked():
            data = self._load_all()
            filed = 0
            for raw in data.values():
                q = QuestionRecord.model_validate(raw)
                if (
                    str(q.related_decision_id) != str(question.related_decision_id)
                    or q.asker_role != question.asker_role
                ):
                    continue
                if (
                    q.status in LIVE_STATUSES
                    and str(q.id) != str(question.id)
                    and (q.filed_snapshot or {}).get("incident_key") != incident_key
                ):
                    return False
                if (q.filed_snapshot or {}).get("incident_key") == incident_key and not (
                    q.status == QuestionStatus.WITHDRAWN
                    and "same question as" in (q.withdrawn_reason or "")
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
        The whole read-modify-write runs under the store's file lock
        (#833 r6), and the write itself settles settled fields against
        the file as it stands at write time, so an answer landing at any
        point — even inside the write — is never reverted by it.
        Returns True when the note stands in the row's context afterwards
        (appended now, or already there); False when the row has settled,
        been answered, or is not the addressed question — the caller must
        not fall back to a whole-record save.
        """
        with self._locked():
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
