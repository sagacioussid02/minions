"""Persistence for ``DossierDraft`` records.

JSON file at ``data/local/dossier_drafts.json`` keyed by draft id. The Postgres
counterpart lives in ``store_postgres.py``; pick a backend via
``store_factory.make_dossier_store``.
"""

from __future__ import annotations

import fcntl
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from minions.models.dossier import DossierDraft, DossierStatus

# The one file lock serializes every read-modify-write below (#534 r6);
# a writer that cannot get it within this bound fails instead of
# waiting indefinitely behind a stuck holder.
_LOCK_TIMEOUT_SECONDS = 10.0
_LOCK_POLL_SECONDS = 0.01


class DossierDraftStore:
    """JSON-file store for DossierDraft records."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """An exclusive lock around a read-modify-write of the file, so a
        conditional write is one step against any other writer of this
        store (same pattern as approval/store.py, #808).

        Every read-modify-write in this store takes this lock — save,
        both observation CASes and the lifecycle transition (#534 r6):
        when only the transition locked, another instance's plain save
        could land between the transition's predicate read and its
        write, and the stale write overwrote it. The wait is bounded:
        a holder that never releases surfaces as a TimeoutError, a
        transient refusal the callers already know how to retry, never
        an indefinite hang."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        with lock_path.open("a") as fh:
            deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"dossier store lock not acquired within "
                            f"{_LOCK_TIMEOUT_SECONDS:g}s: {lock_path}"
                        ) from None
                    time.sleep(_LOCK_POLL_SECONDS)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _load_all(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_all(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    def _save_unlocked(self, draft: DossierDraft) -> DossierDraft:
        """The save itself, with no lock acquisition — the internal half
        of every locked read-modify-write below. The flock is not
        re-entrant across file descriptions, so a locked section must
        write through this helper, never through :meth:`save`."""
        all_data = self._load_all()
        all_data[str(draft.id)] = json.loads(draft.model_dump_json())
        self._save_all(all_data)
        return draft

    def save(self, draft: DossierDraft) -> DossierDraft:
        with self._locked():
            return self._save_unlocked(draft)

    def record_open_observation(self, draft: DossierDraft) -> bool:
        """Update only GitHub read evidence, not the local lifecycle."""
        with self._locked():
            return self._record_open_observation_unlocked(draft)

    def _record_open_observation_unlocked(self, draft: DossierDraft) -> bool:
        current = self.get(str(draft.id))
        if (
            current is None
            or current.status is not DossierStatus.PR_OPEN
            or current.project != draft.project
            or current.pr_url != draft.pr_url
            or current.pr_number != draft.pr_number
            or draft.last_synced_at is None
            or (
                current.last_synced_at is not None and current.last_synced_at > draft.last_synced_at
            )
            # Terminal evidence is never silently re-opened (#534 r3):
            # "merged" and "nonexistent" are final at any stamp, and a
            # "closed" receipt yields only to a strictly newer open
            # observation — on an equal stamp the terminal state wins.
            or current.gh_pr_state in ("merged", "nonexistent")
            or (
                current.gh_pr_state == "closed"
                and current.last_synced_at is not None
                and current.last_synced_at >= draft.last_synced_at
            )
        ):
            return False
        current.gh_pr_state = "open"
        current.last_synced_at = draft.last_synced_at
        current.pr_title = draft.pr_title
        self._save_unlocked(current)
        return True

    def record_terminal_observation(self, draft: DossierDraft) -> bool:
        with self._locked():
            return self._record_terminal_observation_unlocked(draft)

    def _record_terminal_observation_unlocked(self, draft: DossierDraft) -> bool:
        """Update only GitHub read evidence for a terminal PR state.

        The terminal counterpart of ``record_open_observation`` (#534 r2):
        a verified merged/closed read reconciles the draft's evidence even
        after the local lifecycle has settled, so a stale "open" stamp can
        never outlive the PR it described. Same discipline — identity must
        match, the stamp only moves forward, metadata only — plus two
        terminal rules: "merged" is final (a later "closed" read never
        downgrades it) and a "nonexistent" record (a 404 the founder sync
        settled) is never overwritten from a sweep read. The local status
        must still be live (``pr_open``) or already agree with the observed
        terminal state, so this cannot rewrite a settled draft's history.
        """
        state = draft.gh_pr_state
        if state not in ("merged", "closed"):
            return False
        current = self.get(str(draft.id))
        if (
            current is None
            or current.project != draft.project
            or current.pr_url != draft.pr_url
            or current.pr_number != draft.pr_number
            or draft.last_synced_at is None
            or (
                current.last_synced_at is not None and current.last_synced_at > draft.last_synced_at
            )
            or current.gh_pr_state == "nonexistent"
            or (current.gh_pr_state == "merged" and state != "merged")
        ):
            return False
        agrees = (
            current.status is DossierStatus.PR_OPEN
            or (state == "merged" and current.status is DossierStatus.MERGED)
            or (
                state == "closed" and current.status in (DossierStatus.KEPT, DossierStatus.REJECTED)
            )
        )
        if not agrees:
            return False
        current.gh_pr_state = state
        current.last_synced_at = draft.last_synced_at
        current.pr_title = draft.pr_title
        self._save_unlocked(current)
        return True

    def transition_lifecycle(
        self,
        draft_id: str,
        *,
        project: str,
        pr_number: int | None,
        pr_url: str | None,
        gh_pr_state: str,
        status: DossierStatus,
        merged_at: datetime | None = None,
    ) -> bool:
        """Move a draft's local lifecycle to ``status`` in one conditional
        write (#534 r5).

        The lifecycle counterpart of the observation CASes: the write
        lands only when the stored draft still IS the record the caller
        verified — same project, PR number and PR URL exactly (a bound
        None matches only a record that itself carries no URL; identity
        is never wildcarded, #534 r6), still holding the durable
        terminal receipt the transition is based on (``gh_pr_state``
        with its observation stamp), and still live (``pr_open``) or
        already at the target status. Load, check and save happen under
        the file lock — the same lock every other read-modify-write in
        this store takes — so a reassignment, a newer receipt, or
        another path's settle landing between the evidence CAS and this
        write makes the predicate fail and nothing is written: a newer
        receipt or an owner decision is never overwritten by a stale
        lifecycle flip.

        ``merged_at`` is first-wins (#534 r7): a repeat transition —
        the idempotent retry after a lost settle — keeps the merge
        time the first transition recorded instead of rewriting it
        with its own pass time, in this store and in Postgres alike.
        """
        if gh_pr_state not in ("merged", "closed"):
            return False
        with self._locked():
            current = self.get(draft_id)
            if (
                current is None
                or current.project != project
                or current.pr_number != pr_number
                or current.pr_url != pr_url
                or current.gh_pr_state != gh_pr_state
                or current.last_synced_at is None
                or current.status not in (DossierStatus.PR_OPEN, status)
            ):
                return False
            update: dict[str, Any] = {"status": status}
            if merged_at is not None and current.merged_at is None:
                update["merged_at"] = merged_at
            self._save_unlocked(current.model_copy(update=update))
            return True

    def get(self, draft_id: str) -> DossierDraft | None:
        raw = self._load_all().get(draft_id)
        return DossierDraft.model_validate(raw) if raw else None

    def list_all(self) -> list[DossierDraft]:
        return [DossierDraft.model_validate(v) for v in self._load_all().values()]

    def list_for_project(
        self, project: str, status: DossierStatus | None = None, limit: int = 100
    ) -> list[DossierDraft]:
        rows = [d for d in self.list_all() if d.project == project]
        if status is not None:
            rows = [d for d in rows if d.status == status]
        rows.sort(key=lambda d: d.generated_at, reverse=True)
        return rows[:limit]

    def latest_merged(self, project: str) -> DossierDraft | None:
        merged = self.list_for_project(project, status=DossierStatus.MERGED, limit=1)
        return merged[0] if merged else None
