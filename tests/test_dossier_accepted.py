"""The dossier the crew works from (dossier-at-onboarding D6; task 5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.dossiers.accepted import accepted_dossier, pick_accepted
from minions.dossiers.store import DossierDraftStore
from minions.models.dossier import DossierDraft, DossierStatus

NOW = datetime(2026, 12, 8, tzinfo=UTC)


def _d(status: DossierStatus, age: int, version: str = "discoverer/v2") -> DossierDraft:
    return DossierDraft(
        project="demo", commit_sha=f"sha{age}", markdown=f"{status.value}-{age}",
        status=status, crew_version=version, generated_at=NOW - timedelta(days=age),
    )  # fmt: skip


def test_merged_or_kept_wins_newest_first() -> None:
    merged = _d(DossierStatus.MERGED, 9)
    kept = _d(DossierStatus.KEPT, 4)
    waiting = _d(DossierStatus.PR_OPEN, 1)
    assert pick_accepted([merged, kept, waiting]) is kept
    assert pick_accepted([merged, waiting]) is merged


def test_until_one_is_settled_the_newest_verified_draft_is_used() -> None:
    drafted = _d(DossierStatus.DRAFTED, 3)
    waiting = _d(DossierStatus.PR_OPEN, 1)
    assert pick_accepted([drafted, waiting]) is waiting


def test_rejected_drafts_and_the_owners_qa_never_count() -> None:
    qa = _d(DossierStatus.DRAFTED, 0, version="onboarding-qa/v1")
    rejected = _d(DossierStatus.REJECTED, 0)
    superseded = _d(DossierStatus.SUPERSEDED, 0)
    assert pick_accepted([qa, rejected, superseded]) is None
    old = _d(DossierStatus.DRAFTED, 5)
    assert pick_accepted([qa, rejected, old]) is old


def test_read_through_the_store(tmp_path: Path) -> None:
    store = DossierDraftStore(tmp_path / "d.json")
    assert accepted_dossier(store, "demo") is None
    kept = _d(DossierStatus.KEPT, 2)
    store.save(_d(DossierStatus.PR_OPEN, 1))
    store.save(kept)
    got = accepted_dossier(store, "demo")
    assert got is not None and got.id == kept.id
