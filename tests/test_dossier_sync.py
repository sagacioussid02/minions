"""Tests for src/minions/dossiers/sync.py."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.dossiers.refresh import (
    COMMIT_SHA_KEY,
    DRAFT_ID_KEY,
    TARGET_PATH_KEY,
)
from minions.dossiers.store import DossierDraftStore
from minions.dossiers.sync import sync_dossier_drafts
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.dossier import DossierDraft, DossierStatus


def _decision_linked_to(draft: DossierDraft, *, status: DecisionStatus) -> Decision:
    d = Decision(
        project=draft.project,
        type=DecisionType.DOSSIER_REFRESH,
        risk="low",
        summary="dossier refresh",
        rationale="x",
        proposer_role="cloud_devops",
        proposer_agent_id=f"discoverer@{draft.project}",
    )
    d.status = status
    d.__pydantic_extra__ = {
        DRAFT_ID_KEY: str(draft.id),
        TARGET_PATH_KEY: "PROJECT_DOSSIER.md",
        COMMIT_SHA_KEY: draft.commit_sha,
    }
    return d


def _draft(project: str, sha: str = "abc", **kw) -> DossierDraft:
    return DossierDraft(
        project=project,
        commit_sha=sha,
        markdown="# x",
        generated_at=kw.pop("generated_at", datetime.now(UTC)),
        status=kw.pop("status", DossierStatus.DRAFTED),
        **kw,
    )


def _run(
    decision: Decision,
    *,
    pr_state: str | None = None,
    pr_url: str = "https://x/p/1",
) -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id=str(decision.id),
        project=decision.project,
        completed_at=datetime.now(UTC),
        pr_url=pr_url,
        pr_state=pr_state,
    )


def test_merge_flips_draft_to_merged(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    draft = _draft("p1", status=DossierStatus.PR_OPEN)
    drafts.save(draft)
    decision = _decision_linked_to(draft, status=DecisionStatus.EXECUTED)
    decisions.save(decision)
    runs.update(_run(decision, pr_state="merged"))

    report = sync_dossier_drafts(
        dossier_store=drafts,
        decision_store=decisions,
        engineer_runs_store=runs,
    )

    assert report.merged == 1
    fetched = drafts.get(str(draft.id))
    assert fetched is not None
    assert fetched.status is DossierStatus.MERGED
    assert fetched.merged_at is not None


def test_rejected_decision_flips_draft(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    draft = _draft("p")
    drafts.save(draft)
    decision = _decision_linked_to(draft, status=DecisionStatus.REJECTED)
    decisions.save(decision)

    report = sync_dossier_drafts(
        dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs
    )

    assert report.rejected == 1
    assert drafts.get(str(draft.id)).status is DossierStatus.REJECTED  # type: ignore[union-attr]


def test_pr_closed_without_merge_flips_to_rejected(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    draft = _draft("p")
    drafts.save(draft)
    decision = _decision_linked_to(draft, status=DecisionStatus.EXECUTED)
    decisions.save(decision)
    runs.update(_run(decision, pr_state="closed"))

    report = sync_dossier_drafts(
        dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs
    )

    assert report.rejected == 1


def test_pending_decision_is_noop(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    draft = _draft("p")
    drafts.save(draft)
    decision = _decision_linked_to(draft, status=DecisionStatus.PENDING)
    decisions.save(decision)

    report = sync_dossier_drafts(
        dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs
    )

    assert report.transitions == []
    assert drafts.get(str(draft.id)).status is DossierStatus.DRAFTED  # type: ignore[union-attr]


def test_executed_with_open_pr_flips_drafted_to_pr_open(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    draft = _draft("p")
    drafts.save(draft)
    decision = _decision_linked_to(draft, status=DecisionStatus.EXECUTED)
    decisions.save(decision)
    runs.update(_run(decision, pr_state="open"))

    report = sync_dossier_drafts(
        dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs
    )

    assert len(report.transitions) == 1
    assert report.transitions[0].to_status is DossierStatus.PR_OPEN


def test_older_drafts_superseded_when_newer_in_flight(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    now = datetime.now(UTC)
    older = _draft("p", sha="old", generated_at=now - timedelta(days=2))
    newer = _draft("p", sha="new", generated_at=now)
    drafts.save(older)
    drafts.save(newer)

    report = sync_dossier_drafts(
        dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs
    )

    assert report.superseded == 1
    fetched_older = drafts.get(str(older.id))
    fetched_newer = drafts.get(str(newer.id))
    assert fetched_older is not None
    assert fetched_older.status is DossierStatus.SUPERSEDED
    assert fetched_newer is not None
    assert fetched_newer.status is DossierStatus.DRAFTED


def test_terminal_drafts_skipped(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    draft = _draft("p", status=DossierStatus.MERGED)
    drafts.save(draft)

    report = sync_dossier_drafts(
        dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs
    )
    assert report.transitions == []


def test_sync_is_idempotent(tmp_path: Path) -> None:
    drafts = DossierDraftStore(tmp_path / "dr.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    runs = EngineerRunStore(tmp_path / "runs.json")

    draft = _draft("p")
    drafts.save(draft)
    decision = _decision_linked_to(draft, status=DecisionStatus.EXECUTED)
    decisions.save(decision)
    runs.update(_run(decision, pr_state="merged"))

    sync_dossier_drafts(dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs)
    second = sync_dossier_drafts(
        dossier_store=drafts, decision_store=decisions, engineer_runs_store=runs
    )
    assert second.transitions == []


# ---- PR 5 task 1: GitHub reconciliation of dossier PRs ----------------------


def _gh_client(handler):
    import httpx

    from minions.github.client import GitHubClient

    return GitHubClient(token="t", repo="o/r", transport=httpx.MockTransport(handler))


def _gh_manifest():
    from minions.models.manifest import Manifest

    return Manifest.model_validate(
        {
            "name": "p",
            "description": "test",
            "source": {"kind": "github", "path": "/tmp", "repo": "o/r", "default_branch": "main"},
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 4.0,
            "owner": "o@o",
        }
    )


def _pr_open_draft(**kw) -> DossierDraft:
    return _draft(
        "p",
        status=DossierStatus.PR_OPEN,
        pr_url="https://github.com/o/r/pull/7",
        pr_number=7,
        **kw,
    )


def test_dossier_github_external_close_rejects(tmp_path: Path) -> None:
    from minions.dossiers.sync import sync_dossier_prs_with_github

    store = DossierDraftStore(tmp_path / "d.json")
    store.save(_pr_open_draft())

    def handler(req):
        import httpx

        return httpx.Response(
            200,
            json={
                "number": 7,
                "title": "dossier",
                "body": "",
                "state": "closed",
                "head": {"ref": "x"},
                "base": {"ref": "main"},
                "draft": False,
                "html_url": "u",
                "merged": False,
                "merged_at": None,
            },
        )

    report = sync_dossier_prs_with_github(
        dossier_store=store,
        manifests={"p": _gh_manifest()},
        open_github_client=lambda m: _gh_client(handler),
    )
    assert len(report.transitions) == 1
    after = store.list_all()[0]
    assert after.status is DossierStatus.REJECTED
    assert after.gh_pr_state == "closed"


def test_dossier_github_reopen_only_restores_gh_closed(tmp_path: Path) -> None:
    from minions.dossiers.sync import sync_dossier_prs_with_github

    store = DossierDraftStore(tmp_path / "d.json")
    store.save(
        _draft(
            "p",
            status=DossierStatus.REJECTED,
            pr_url="https://github.com/o/r/pull/7",
            pr_number=7,
            gh_pr_state="closed",
        )
    )
    # A decision-rejected draft (no gh close) must NOT be resurrected.
    store.save(
        _draft(
            "p",
            sha="zzz",
            status=DossierStatus.REJECTED,
            pr_url="https://github.com/o/r/pull/8",
            pr_number=8,
        )
    )

    def handler(req):
        import httpx

        return httpx.Response(
            200,
            json={
                "number": 7,
                "title": "dossier",
                "body": "",
                "state": "open",
                "head": {"ref": "x"},
                "base": {"ref": "main"},
                "draft": False,
                "html_url": "u",
                "merged": False,
                "merged_at": None,
            },
        )

    sync_dossier_prs_with_github(
        dossier_store=store,
        manifests={"p": _gh_manifest()},
        open_github_client=lambda m: _gh_client(handler),
    )
    by_number = {d.pr_number: d for d in store.list_all()}
    assert by_number[7].status is DossierStatus.PR_OPEN
    assert by_number[8].status is DossierStatus.REJECTED


def test_dossier_github_404_is_terminal_nonexistent(tmp_path: Path) -> None:
    from minions.dossiers.sync import sync_dossier_prs_with_github

    store = DossierDraftStore(tmp_path / "d.json")
    store.save(_pr_open_draft())

    def handler(req):
        import httpx

        return httpx.Response(404, json={"message": "Not Found"})

    sync_dossier_prs_with_github(
        dossier_store=store,
        manifests={"p": _gh_manifest()},
        open_github_client=lambda m: _gh_client(handler),
    )
    after = store.list_all()[0]
    assert after.status is DossierStatus.REJECTED
    assert after.gh_pr_state == "nonexistent"


def test_dossier_github_open_observation_refreshes_title_and_time(tmp_path: Path) -> None:
    from minions.dossiers.sync import sync_dossier_prs_with_github

    store = DossierDraftStore(tmp_path / "d.json")
    store.save(_pr_open_draft())
    titles = iter(["Initial dossier", "Edited dossier"])

    def handler(req):
        import httpx

        return httpx.Response(
            200,
            json={
                "number": 7,
                "title": next(titles),
                "body": "",
                "state": "open",
                "head": {"ref": "x"},
                "base": {"ref": "main"},
                "draft": False,
                "html_url": "https://github.com/o/r/pull/7",
                "merged": False,
            },
        )

    for title in ("Initial dossier", "Edited dossier"):
        sync_dossier_prs_with_github(
            dossier_store=store,
            manifests={"p": _gh_manifest()},
            open_github_client=lambda m: _gh_client(handler),
        )
        saved = store.list_all()[0]
        assert saved.gh_pr_state == "open"
        assert saved.last_synced_at is not None
        assert saved.pr_title == title
        assert saved.status is DossierStatus.PR_OPEN


def test_open_observation_does_not_revert_concurrent_owner_decline(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    store = DossierDraftStore(tmp_path / "d.json")
    original = store.save(_pr_open_draft())
    stale = original.model_copy(
        update={"last_synced_at": datetime.now(UTC), "pr_title": "old read"}
    )
    original.status = DossierStatus.REJECTED
    store.save(original)
    assert not store.record_open_observation(stale)
    saved = store.get(str(original.id))
    assert saved is not None and saved.status is DossierStatus.REJECTED
    assert saved.last_synced_at is None


def test_terminal_observation_reconciles_a_settled_draft(tmp_path: Path) -> None:
    """#534 r2: a draft the crew already merged locally can still take the
    terminal GitHub evidence, so its stale "open" stamp does not outlive
    the PR; and "merged" is final — a later "closed" read never
    downgrades it, and an older stamp never overwrites a newer one."""
    from datetime import UTC, datetime, timedelta

    store = DossierDraftStore(tmp_path / "d.json")
    t0 = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    original = store.save(_pr_open_draft(gh_pr_state="open", last_synced_at=t0))
    original.status = DossierStatus.MERGED
    store.save(original)
    merged = original.model_copy(
        update={"gh_pr_state": "merged", "last_synced_at": t0 + timedelta(minutes=15)}
    )
    assert store.record_terminal_observation(merged)
    saved = store.get(str(original.id))
    assert saved is not None and saved.gh_pr_state == "merged"
    assert saved.last_synced_at == t0 + timedelta(minutes=15)
    assert saved.status is DossierStatus.MERGED

    downgrade = original.model_copy(
        update={"gh_pr_state": "closed", "last_synced_at": t0 + timedelta(minutes=30)}
    )
    assert not store.record_terminal_observation(downgrade)
    older = original.model_copy(
        update={"gh_pr_state": "merged", "last_synced_at": t0 + timedelta(minutes=5)}
    )
    assert not store.record_terminal_observation(older)
    saved = store.get(str(original.id))
    assert saved is not None and saved.gh_pr_state == "merged"
    assert saved.last_synced_at == t0 + timedelta(minutes=15)


def test_terminal_observation_refuses_identity_and_state_mismatch(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    store = DossierDraftStore(tmp_path / "d.json")
    t0 = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    original = store.save(_pr_open_draft())
    wrong_pr = original.model_copy(
        update={"gh_pr_state": "closed", "last_synced_at": t0, "pr_number": 8}
    )
    assert not store.record_terminal_observation(wrong_pr)
    # A superseded draft's evidence is history; the CAS does not touch it.
    store.save(original.model_copy(update={"status": DossierStatus.SUPERSEDED}))
    closed = original.model_copy(update={"gh_pr_state": "closed", "last_synced_at": t0})
    assert not store.record_terminal_observation(closed)
    saved = store.get(str(original.id))
    assert saved is not None and saved.gh_pr_state is None


def test_open_observation_never_reopens_terminal_evidence_at_an_equal_stamp(
    tmp_path: Path,
) -> None:
    """#534 r3: on an equal timestamp the terminal state wins — a closed
    receipt at T is not overwritten by an open observation at T (the JSON
    store let it through; Postgres used <= with no terminal tie-break).
    A strictly newer open observation is a genuine reopen and still
    lands, but "merged" is final at any stamp."""
    store = DossierDraftStore(tmp_path / "d.json")
    t0 = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    original = store.save(_pr_open_draft(gh_pr_state="open", last_synced_at=t0))
    closed = original.model_copy(update={"gh_pr_state": "closed", "last_synced_at": t0})
    # The terminal observation itself lands on an equal stamp (terminal
    # beats open), in both directions of the tie.
    assert store.record_terminal_observation(closed)
    reopen_equal = original.model_copy(update={"gh_pr_state": "open", "last_synced_at": t0})
    assert not store.record_open_observation(reopen_equal)
    saved = store.get(str(original.id))
    assert saved is not None and saved.gh_pr_state == "closed" and saved.last_synced_at == t0
    # Strictly newer: a genuine reopen, handled explicitly.
    reopen_newer = original.model_copy(
        update={"gh_pr_state": "open", "last_synced_at": t0 + timedelta(minutes=5)}
    )
    assert store.record_open_observation(reopen_newer)
    saved = store.get(str(original.id))
    assert saved is not None and saved.gh_pr_state == "open"
    # "merged" is final even against a strictly newer open observation.
    merged = original.model_copy(
        update={"gh_pr_state": "merged", "last_synced_at": t0 + timedelta(minutes=10)}
    )
    assert store.record_terminal_observation(merged)
    reopen_after_merge = original.model_copy(
        update={"gh_pr_state": "open", "last_synced_at": t0 + timedelta(minutes=15)}
    )
    assert not store.record_open_observation(reopen_after_merge)
    saved = store.get(str(original.id))
    assert saved is not None and saved.gh_pr_state == "merged"
