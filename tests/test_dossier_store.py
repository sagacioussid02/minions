"""Tests for src/minions/dossiers/store.py (JSON backend)."""

from __future__ import annotations

import fcntl
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.dossiers import DossierDraftStore
from minions.models.dossier import DossierDraft, DossierSection, DossierStatus


def _make(
    project: str = "demo_five",
    status: DossierStatus = DossierStatus.DRAFTED,
    sha: str = "abc1234",
    generated_at: datetime | None = None,
) -> DossierDraft:
    return DossierDraft(
        project=project,
        commit_sha=sha,
        status=status,
        markdown="# Architecture\nSee `src/x.py:1` for entry.\n",
        sections_present=[DossierSection.ARCHITECTURE],
        generated_at=generated_at or datetime.now(UTC),
    )


def test_save_and_get(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    d = _make()
    store.save(d)
    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.project == "demo_five"
    assert fetched.commit_sha == "abc1234"
    assert fetched.status is DossierStatus.DRAFTED
    assert DossierSection.ARCHITECTURE in fetched.sections_present


def test_list_for_project_filters_and_orders(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    now = datetime.now(UTC)
    older = _make(sha="111", generated_at=now - timedelta(days=2))
    newer = _make(sha="222", generated_at=now)
    other = _make(project="demo_four", sha="999", generated_at=now)
    store.save(older)
    store.save(newer)
    store.save(other)

    rows = store.list_for_project("demo_five")
    assert [r.commit_sha for r in rows] == ["222", "111"]
    assert all(r.project == "demo_five" for r in rows)


def test_list_for_project_status_filter(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    store.save(_make(status=DossierStatus.DRAFTED, sha="d1"))
    store.save(_make(status=DossierStatus.MERGED, sha="m1"))
    store.save(_make(status=DossierStatus.REJECTED, sha="r1"))

    merged = store.list_for_project("demo_five", status=DossierStatus.MERGED)
    assert [r.commit_sha for r in merged] == ["m1"]


def test_latest_merged(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    now = datetime.now(UTC)
    store.save(_make(status=DossierStatus.MERGED, sha="old", generated_at=now - timedelta(days=5)))
    store.save(_make(status=DossierStatus.MERGED, sha="new", generated_at=now))
    store.save(
        _make(status=DossierStatus.DRAFTED, sha="draft", generated_at=now + timedelta(seconds=1))
    )

    latest = store.latest_merged("demo_five")
    assert latest is not None
    assert latest.commit_sha == "new"


def test_latest_merged_none_when_no_merged(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    store.save(_make(status=DossierStatus.DRAFTED))
    assert store.latest_merged("demo_five") is None


def test_corrupt_file_returns_empty(tmp_path: Path) -> None:
    p = tmp_path / "dossier_drafts.json"
    p.write_text("{ not json")
    store = DossierDraftStore(p)
    assert store.list_all() == []
    store.save(_make())
    assert len(store.list_all()) == 1


def test_save_updates_existing(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    d = _make()
    store.save(d)
    d.status = DossierStatus.PR_OPEN
    d.pr_url = "https://github.com/o/r/pull/42"
    d.pr_number = 42
    store.save(d)

    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.status is DossierStatus.PR_OPEN
    assert fetched.pr_number == 42
    assert len(store.list_all()) == 1


# ---- transition_lifecycle: one conditional lifecycle write (#534 r5) --------


def _receipted(store: DossierDraftStore, **over: object) -> DossierDraft:
    """A pr_open draft holding a stamped merged receipt for PR 7."""
    d = _make(status=DossierStatus.PR_OPEN)
    d.pr_number = 7
    d.pr_url = "https://github.test/pr/7"
    d.gh_pr_state = "merged"
    d.last_synced_at = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    for k, v in over.items():
        setattr(d, k, v)
    store.save(d)
    return d


def _transition(store: DossierDraftStore, d: DossierDraft, **over: object) -> bool:
    kwargs: dict[str, Any] = {
        "project": d.project,
        "pr_number": 7,
        "pr_url": "https://github.test/pr/7",
        "gh_pr_state": "merged",
        "status": DossierStatus.MERGED,
    }
    kwargs.update(over)
    return store.transition_lifecycle(str(d.id), **kwargs)


def test_transition_lifecycle_lands_on_the_verified_record(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    d = _receipted(store)
    merged_at = datetime(2026, 12, 8, 12, 5, tzinfo=UTC)
    assert _transition(store, d, merged_at=merged_at) is True
    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.status is DossierStatus.MERGED
    assert fetched.merged_at == merged_at
    # Evidence fields are not the transition's to rewrite.
    assert fetched.gh_pr_state == "merged"
    assert fetched.last_synced_at == datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    # Idempotent: already at the target status, the write still lands.
    assert _transition(store, d) is True


def test_transition_lifecycle_merged_at_is_first_wins(tmp_path: Path) -> None:
    """Regression (#534 r7, Claude point 4): a repeat transition — the
    idempotent retry after a lost settle — used to rewrite merged_at
    with its own pass time. The first recorded merge time holds."""
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    d = _receipted(store)
    first = datetime(2026, 12, 8, 12, 5, tzinfo=UTC)
    later = datetime(2026, 12, 8, 13, 5, tzinfo=UTC)
    assert _transition(store, d, merged_at=first) is True
    assert _transition(store, d, merged_at=later) is True
    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.status is DossierStatus.MERGED
    assert fetched.merged_at == first


def test_transition_lifecycle_refuses_a_reassigned_record(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    d = _receipted(store)
    # The same draft id now names PR #8 with a newer open stamp.
    moved = store.get(str(d.id))
    assert moved is not None
    store.save(
        moved.model_copy(
            update={
                "pr_number": 8,
                "pr_url": "https://github.test/pr/8",
                "gh_pr_state": "open",
                "last_synced_at": datetime(2026, 12, 8, 12, 1, tzinfo=UTC),
            }
        )
    )
    assert _transition(store, d) is False
    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.pr_number == 8 and fetched.status is DossierStatus.PR_OPEN


class _InterleavingStore(DossierDraftStore):
    """While this store's lifecycle transition is mid-write, a second
    store instance over the same file reassigns the draft to PR #8 —
    Dot's deterministic interleave (#534 r6). The hook sits on both
    write seams (the public save and the locked internal write) so it
    fires whichever one the transition routes through."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.interleave: dict[str, Any] | None = None
        self.second_save_finished = threading.Event()
        self.thread: threading.Thread | None = None

    def _interleave_once(self, draft: DossierDraft) -> None:
        if self.interleave is None:
            return
        update, self.interleave = self.interleave, None

        def _second_writer() -> None:
            other = DossierDraftStore(self.path)
            current = other.get(str(draft.id))
            assert current is not None
            other.save(current.model_copy(update=update))
            self.second_save_finished.set()

        self.thread = threading.Thread(target=_second_writer, daemon=True)
        self.thread.start()
        # Give the second writer its chance to land mid-transition. On
        # a store whose save ignores the transition's lock it finishes
        # here and is then overwritten by the transition's stale write;
        # on the shared lock it is still waiting, and lands afterwards.
        self.second_save_finished.wait(timeout=0.5)

    def save(self, draft: DossierDraft) -> DossierDraft:
        self._interleave_once(draft)
        return super().save(draft)

    def _save_unlocked(self, draft: DossierDraft) -> DossierDraft:
        self._interleave_once(draft)
        return super()._save_unlocked(draft)


def test_a_second_instances_save_is_never_overwritten_by_a_transition(
    tmp_path: Path,
) -> None:
    """Regression (#534 r6, Dot probe): transition_lifecycle held the
    file lock, but save/record_* did not participate, so a second
    instance's reassignment to PR #8 landed mid-transition and was then
    overwritten by the transition's stale PR #7 write, which reported
    success. All read-modify-writes now share the one lock: the second
    save is serialized after the transition, and its record stands."""
    store = _InterleavingStore(tmp_path / "dossier_drafts.json")
    d = _receipted(store)
    store.interleave = {
        "pr_number": 8,
        "pr_url": "https://github.test/pr/8",
        "gh_pr_state": "open",
        "last_synced_at": datetime(2026, 12, 8, 12, 1, tzinfo=UTC),
        "status": DossierStatus.PR_OPEN,
    }
    assert _transition(store, d) is True
    assert store.thread is not None
    store.thread.join(timeout=15)
    assert store.second_save_finished.is_set()
    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.pr_number == 8 and fetched.pr_url == "https://github.test/pr/8"
    assert fetched.status is DossierStatus.PR_OPEN
    assert fetched.gh_pr_state == "open"


def test_the_file_lock_wait_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared lock must never wait indefinitely (#534 r6): with the
    lock file held by someone else, a write gives up with a TimeoutError
    once the bound is reached instead of blocking the sweep forever."""
    import minions.dossiers.store as store_module

    monkeypatch.setattr(store_module, "_LOCK_TIMEOUT_SECONDS", 0.2)
    path = tmp_path / "dossier_drafts.json"
    store = DossierDraftStore(path)
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(TimeoutError):
            store.save(_make())
        fcntl.flock(fh, fcntl.LOCK_UN)
    # And with the lock free the same write lands.
    store.save(_make())
    assert len(store.list_all()) == 1


def test_transition_lifecycle_refuses_without_a_stamped_receipt(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "dossier_drafts.json")
    # A bare terminal state with no observation stamp is a claim, not a
    # receipt (#534 r4): the lifecycle must not follow it.
    d = _receipted(store, last_synced_at=None)
    assert _transition(store, d) is False
    # And a draft settled by another path (kept) is not flipped either.
    d2 = _receipted(store, status=DossierStatus.KEPT)
    assert _transition(store, d2) is False
    fetched = store.get(str(d2.id))
    assert fetched is not None and fetched.status is DossierStatus.KEPT
