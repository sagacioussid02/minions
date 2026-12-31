"""Tests for src/minions/sync.py — PR merge state sync."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.github.client import GitHubClient
from minions.models.manifest import Manifest
from minions.sync import _pr_state_from_response, sync_pr_status, sync_record


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> GitHubClient:
    return GitHubClient(token="x", repo="o/r", transport=httpx.MockTransport(handler))


def _make_manifest(name: str = "p", repo: str = "o/r") -> Manifest:
    return Manifest.model_validate(
        {
            "name": name,
            "description": "test",
            "source": {"kind": "github", "path": "/tmp", "repo": repo, "default_branch": "main"},
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 4.0,
            "owner": "o@o",
        }
    )


def _saved_record(store: EngineerRunStore, **overrides):
    """Save a baseline EngineerResult through the store and return the record."""
    base = {
        "decision_id": "dec-1",
        "pr_url": "https://github.com/o/r/pull/1",
        "pr_number": 1,
        "branch_name": "minions/eng/x",
        "files_changed": ["a.py"],
        "files_rejected": [],
        "operator_comment_posted": True,
        "dry_run": False,
    }
    base.update(overrides)
    result = EngineerResult(**base)
    return store.save(result, project="p")


# ---- _pr_state_from_response -----------------------------------------------


def test_state_resolves_merged() -> None:
    assert _pr_state_from_response(merged=True, state="closed") == "merged"


def test_state_resolves_closed_without_merge() -> None:
    assert _pr_state_from_response(merged=False, state="closed") == "closed"


def test_state_resolves_open() -> None:
    assert _pr_state_from_response(merged=False, state="open") == "open"


# ---- sync_record -----------------------------------------------------------


def test_sync_record_marks_merged_and_writes_back(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/repos/o/r/pulls/1":
            return httpx.Response(
                200,
                json={
                    "number": 1,
                    "title": "x",
                    "body": "b",
                    "state": "closed",
                    "head": {"ref": "minions/eng/x"},
                    "base": {"ref": "main"},
                    "draft": False,
                    "html_url": "u",
                    "merged": True,
                    "merged_at": "2026-05-04T22:50:00Z",
                    "closed_at": "2026-05-04T22:50:00Z",
                },
            )
        return httpx.Response(404)

    outcome = sync_record(rec, github=_client(handler), store=store)
    assert outcome.before is None
    assert outcome.after == "merged"
    assert outcome.changed
    assert outcome.error is None

    after = store.get("dec-1")
    assert after is not None
    assert after.pr_state == "merged"
    assert after.merged_at is not None
    assert after.last_synced_at is not None


def test_sync_record_open_pr_unchanged_state(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "number": 1,
                "title": "x",
                "body": "",
                "state": "open",
                "head": {"ref": "x"},
                "base": {"ref": "main"},
                "draft": True,
                "html_url": "u",
                "merged": False,
                "merged_at": None,
            },
        )

    outcome = sync_record(rec, github=_client(handler), store=store)
    assert outcome.after == "open"
    assert store.get("dec-1").pr_state == "open"  # type: ignore[union-attr]


def test_sync_record_closed_without_merge(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "number": 1,
                "title": "x",
                "body": "",
                "state": "closed",
                "head": {"ref": "x"},
                "base": {"ref": "main"},
                "draft": False,
                "html_url": "u",
                "merged": False,
                "merged_at": None,
                "closed_at": "2026-05-04T22:00:00Z",
            },
        )

    outcome = sync_record(rec, github=_client(handler), store=store)
    assert outcome.after == "closed"


def test_sync_record_handles_api_error(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "down"})

    outcome = sync_record(rec, github=_client(handler), store=store)
    assert outcome.error is not None
    # Record should NOT be mutated on error.
    assert store.get("dec-1").pr_state is None  # type: ignore[union-attr]


def test_sync_record_no_pr_number(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store, pr_number=None)

    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError("must not call API when pr_number is None")

    outcome = sync_record(rec, github=_client(handler), store=store)
    assert outcome.error == "no pr_number on record"


# ---- sync_pr_status (multi-record) -----------------------------------------


def test_sync_pr_status_skips_already_merged(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)
    # Pretend a prior sync already marked it merged.
    store.update(rec.model_copy(update={"pr_state": "merged"}))

    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError("merged records must not be re-fetched")

    report = sync_pr_status(
        store=store,
        open_github_client=lambda m: _client(handler),
        manifests={"p": _make_manifest()},
    )
    assert len(report.outcomes) == 0


def test_sync_pr_status_skips_when_client_unavailable(tmp_path: Path) -> None:
    """Local-only project / TBD repo → client factory returns None → skipped with error."""
    store = EngineerRunStore(tmp_path / "runs.json")
    _saved_record(store)
    report = sync_pr_status(
        store=store,
        open_github_client=lambda m: None,
        manifests={"p": _make_manifest()},
    )
    assert len(report.outcomes) == 1
    assert report.outcomes[0].error is not None
    assert "GitHub client" in report.outcomes[0].error


def test_sync_backfills_pre_b2_executed_decisions(tmp_path: Path) -> None:
    """Decisions implemented before EngineerRunStore landed can still be synced."""
    from minions.approval.store import DecisionStore
    from minions.models.decision import Decision, DecisionStatus, DecisionType

    decision_store = DecisionStore(tmp_path / "decisions.json")
    d = Decision(
        project="p",
        type=DecisionType.FEATURE,
        summary="x",
        rationale="r",
        diff_or_plan="p",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="m@p",
        status=DecisionStatus.EXECUTED,
        pr_url="https://github.com/o/r/pull/42",
    )
    decision_store.save(d)

    runs_store = EngineerRunStore(tmp_path / "runs.json")
    assert runs_store.list_all() == []  # no record yet

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/o/r/pulls/42":
            return httpx.Response(
                200,
                json={
                    "number": 42,
                    "title": "x",
                    "body": "",
                    "state": "closed",
                    "head": {"ref": "x"},
                    "base": {"ref": "main"},
                    "draft": False,
                    "html_url": "u",
                    "merged": True,
                    "merged_at": "2026-05-05T10:00:00Z",
                },
            )
        return httpx.Response(404)

    report = sync_pr_status(
        store=runs_store,
        open_github_client=lambda m: _client(handler),
        manifests={"p": _make_manifest()},
        decision_store=decision_store,
    )
    # One outcome from the newly-backfilled record.
    assert len(report.outcomes) == 1
    assert report.outcomes[0].after == "merged"
    assert runs_store.get(str(d.id)) is not None  # record was created


def test_sync_pr_number_url_parser() -> None:
    """The URL → pr_number regex covers both http and trailing slashes."""
    from minions.sync import _pr_number_from_url

    assert _pr_number_from_url("https://github.com/owner/repo/pull/123") == 123
    assert _pr_number_from_url("http://x/owner/repo/pull/7/files") == 7
    assert _pr_number_from_url(None) is None
    assert _pr_number_from_url("https://github.com/owner/repo/issues/4") is None


def test_sync_pr_status_skips_records_without_pr_url(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    _saved_record(store, pr_url=None, decision_id="no-pr")
    report = sync_pr_status(
        store=store,
        open_github_client=lambda m: _client(lambda r: httpx.Response(500)),
        manifests={"p": _make_manifest()},
    )
    assert report.outcomes == []


def test_a_failed_refresh_is_recorded_on_the_run_and_cleared_by_the_next(tmp_path: Path) -> None:
    """#233: HQ must be able to say a PR's state is stale."""
    store = EngineerRunStore(tmp_path / "runs.json")
    _saved_record(store)
    failing = True

    def handler(req: httpx.Request) -> httpx.Response:
        if failing:
            return httpx.Response(502, json={"message": "Bad gateway"})
        return httpx.Response(
            200,
            json={
                "number": 1,
                "title": "x",
                "body": "b",
                "state": "closed",
                "merged": True,
                "merged_at": "2026-12-08T10:00:00Z",
                "html_url": "https://github.com/o/r/pull/1",
                "head": {"ref": "b", "sha": "s"},
                "base": {"ref": "main"},
            },
        )

    manifests = {"p": _make_manifest()}
    report = sync_pr_status(
        store=store, open_github_client=lambda m: _client(handler), manifests=manifests
    )
    assert report.errors == 1
    assert report.outcomes[0].pr_url == "https://github.com/o/r/pull/1"
    stale = store.get("dec-1")
    assert stale is not None
    assert stale.sync_error

    failing = False
    report = sync_pr_status(
        store=store, open_github_client=lambda m: _client(handler), manifests=manifests
    )
    assert report.errors == 0
    fresh = store.get("dec-1")
    assert fresh is not None
    assert fresh.sync_error is None
    assert fresh.pr_state == "merged"


def test_sync_record_stores_real_pr_title(tmp_path: Path) -> None:
    """The sync already fetches the PR — its real title lands on the run
    record, so HQ's PR list shows the PR's own title instead of the
    decision's summary (every PR of one sprint wore the proposal title)."""
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)
    assert rec.pr_title is None

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "number": 1,
                "title": "feat: add formatMoney helper with tests",
                "body": "",
                "state": "open",
                "head": {"ref": "x"},
                "base": {"ref": "main"},
                "draft": True,
                "html_url": "u",
                "merged": False,
                "merged_at": None,
            },
        )

    sync_record(rec, github=_client(handler), store=store)
    after = store.get("dec-1")
    assert after is not None
    assert after.pr_title == "feat: add formatMoney helper with tests"


# ---- PR 5 task 1: existence reconciliation ---------------------------------


def _pr_json(**overrides):
    body = {
        "number": 1,
        "title": "real title",
        "body": "",
        "state": "open",
        "head": {"ref": "x", "sha": "abc123"},
        "base": {"ref": "main"},
        "draft": False,
        "html_url": "https://github.com/o/r/pull/1",
        "merged": False,
        "merged_at": None,
        "updated_at": "2026-12-01T00:00:00Z",
    }
    body.update(overrides)
    return body


def test_sync_record_404_is_terminal_nonexistent(tmp_path: Path) -> None:
    """A GitHub 404 is not a transient error: the PR does not exist, the
    record becomes 'nonexistent', and later syncs never retry it."""
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    outcome = sync_record(rec, github=_client(handler), store=store)
    assert outcome.error is None
    assert outcome.after == "nonexistent"
    after = store.get("dec-1")
    assert after is not None
    assert after.pr_state == "nonexistent"
    assert after.sync_error is not None and "404" in after.sync_error
    assert after.last_synced_at is not None


def test_seed_a_phantom_never_survives_sync(tmp_path: Path) -> None:
    """Acceptance probe (PR 5 task 1): a fabricated engineer_runs row
    claiming an open PR that does not exist on GitHub must not remain an
    open PR anywhere after sync — it lands in the terminal nonexistent
    state and drops out of the open set permanently."""
    store = EngineerRunStore(tmp_path / "runs.json")
    _saved_record(
        store,
        decision_id="phantom-1",
        pr_url="https://github.com/o/r/pull/9999",
        pr_number=9999,
    )
    rec = store.get("phantom-1")
    assert rec is not None
    store.update(rec.model_copy(update={"pr_state": "open"}))

    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        return httpx.Response(404, json={"message": "Not Found"})

    manifests = {"p": _make_manifest()}
    report = sync_pr_status(
        store=store, open_github_client=lambda m: _client(handler), manifests=manifests
    )
    assert report.errors == 0
    after = store.get("phantom-1")
    assert after is not None and after.pr_state == "nonexistent"

    # Second pass: terminal — GitHub is not even asked again.
    calls.clear()
    sync_pr_status(store=store, open_github_client=lambda m: _client(handler), manifests=manifests)
    assert calls == []


def test_sync_skips_url_repo_mismatch_without_fetching(tmp_path: Path) -> None:
    """The row's pr_url names another repo: sync must not look the number
    up in the manifest's repo (it could 'confirm' a different project's
    PR). The mismatch becomes the row's sync_error — and, being a stable
    fact about the row, it is terminal like a 404 (RCA-2 R3): the row
    takes the nonexistent state and is never retried, instead of
    erroring on every pass (and failing the tenant's pr_sync job)."""
    store = EngineerRunStore(tmp_path / "runs.json")
    _saved_record(
        store,
        decision_id="wrong-repo",
        pr_url="https://github.com/other/project/pull/1",
        pr_number=1,
    )
    fetched: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        fetched.append(req.url.path)
        return httpx.Response(200, json=_pr_json())

    report = sync_pr_status(
        store=store,
        open_github_client=lambda m: _client(handler),
        manifests={"p": _make_manifest()},
    )
    assert fetched == []
    assert report.errors == 0  # resolved terminally — not an error outcome
    assert report.outcomes[0].after == "nonexistent"
    after = store.get("wrong-repo")
    assert after is not None
    assert after.pr_state == "nonexistent"
    assert after.sync_error is not None and "other/project" in after.sync_error
    assert after.last_synced_at is not None

    # Second pass: terminal — the row is skipped entirely, no outcome,
    # no error, no fetch.
    report2 = sync_pr_status(
        store=store,
        open_github_client=lambda m: _client(handler),
        manifests={"p": _make_manifest()},
    )
    assert report2.outcomes == []
    assert report2.errors == 0
    assert fetched == []


def test_sync_ignores_stale_result_older_than_recorded(tmp_path: Path) -> None:
    """Versioned sync: a result whose GitHub updated_at predates the one
    already applied must not resurrect the older state."""
    from datetime import UTC, datetime

    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)
    store.update(
        rec.model_copy(
            update={
                "pr_state": "merged",
                "pr_github_updated_at": datetime(2026, 12, 10, tzinfo=UTC),
            }
        )
    )
    rec = store.get("dec-1")
    assert rec is not None

    def handler(req: httpx.Request) -> httpx.Response:
        # An out-of-order older read claiming the PR is still open.
        return httpx.Response(200, json=_pr_json(updated_at="2026-12-01T00:00:00Z"))

    outcome = sync_record(rec, github=_client(handler), store=store)
    assert outcome.after == "merged"
    after = store.get("dec-1")
    assert after is not None and after.pr_state == "merged"


def test_sync_captures_github_review_and_check_state(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/o/r/pulls/1":
            return httpx.Response(200, json=_pr_json())
        if req.url.path == "/repos/o/r/pulls/1/reviews":
            return httpx.Response(
                200,
                json=[
                    {"state": "APPROVED", "user": {"login": "rev1"}},
                    {"state": "CHANGES_REQUESTED", "user": {"login": "rev2"}},
                ],
            )
        if req.url.path == "/repos/o/r/commits/abc123/check-runs":
            return httpx.Response(
                200,
                json={
                    "check_runs": [
                        {"status": "completed", "conclusion": "success"},
                        {"status": "completed", "conclusion": "failure"},
                    ]
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    sync_record(rec, github=_client(handler), store=store)
    after = store.get("dec-1")
    assert after is not None
    assert after.gh_review_state == "changes_requested"
    assert after.gh_check_conclusion == "failure"
    assert after.pr_github_updated_at is not None


def test_pr_sync_staleness_bound() -> None:
    from datetime import UTC, datetime, timedelta

    from minions.sync import PR_SYNC_FRESHNESS_BOUND, pr_sync_is_stale

    store_rec = _saved_record(EngineerRunStore(Path("/tmp/unused-runs.json")))
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    never = store_rec.model_copy(update={"pr_state": "open", "last_synced_at": None})
    assert pr_sync_is_stale(never, now=now) is True
    fresh = store_rec.model_copy(
        update={"pr_state": "open", "last_synced_at": now - timedelta(minutes=5)}
    )
    assert pr_sync_is_stale(fresh, now=now) is False
    old = store_rec.model_copy(
        update={
            "pr_state": "open",
            "last_synced_at": now - PR_SYNC_FRESHNESS_BOUND - timedelta(minutes=1),
        }
    )
    assert pr_sync_is_stale(old, now=now) is True
    merged = store_rec.model_copy(update={"pr_state": "merged", "last_synced_at": None})
    assert pr_sync_is_stale(merged, now=now) is False


# --- review of #602: review state from the whole ordered list ---------------


def _sync_with_reviews(tmp_path: Path, reviews: list[dict[str, Any]], *, head: str = "abc123"):
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/o/r/pulls/1":
            return httpx.Response(200, json={**_pr_json(), "head": {"sha": head, "ref": "b"}})
        if req.url.path == "/repos/o/r/pulls/1/reviews":
            return httpx.Response(200, json=reviews)
        return httpx.Response(404, json={"message": "Not Found"})

    sync_record(rec, github=_client(handler), store=store)
    after = store.get("dec-1")
    assert after is not None
    return after


def _review(rid: int, login: str, state: str, at: str, commit: str = "abc123") -> dict[str, Any]:
    return {
        "id": rid,
        "state": state,
        "user": {"login": login, "type": "User"},
        "submitted_at": at,
        "commit_id": commit,
        "body": "",
    }


def test_a_delayed_older_request_does_not_beat_a_newer_approval(tmp_path: Path) -> None:
    # Listed out of order (as a delayed or replayed delivery would arrive):
    # the 09:59 approval is the reviewer's standing review.
    after = _sync_with_reviews(
        tmp_path,
        [
            _review(2, "owner", "APPROVED", "2026-12-23T09:59:00Z"),
            _review(1, "owner", "CHANGES_REQUESTED", "2026-12-23T05:00:00Z"),
        ],
    )
    assert after.gh_review_state == "approved"
    assert after.gh_changes_requested_at is None


def test_same_reviewer_reversal_then_reversal_again(tmp_path: Path) -> None:
    after = _sync_with_reviews(
        tmp_path,
        [
            _review(1, "owner", "CHANGES_REQUESTED", "2026-12-23T05:00:00Z", "c1"),
            _review(2, "owner", "APPROVED", "2026-12-23T09:59:00Z", "c2"),
            _review(3, "owner", "CHANGES_REQUESTED", "2026-12-23T10:00:00Z", "c2"),
        ],
        head="c2",
    )
    assert after.gh_review_state == "changes_requested"
    assert after.gh_changes_requested_commit == "c2"
    assert after.gh_changes_requested_at is not None
    assert after.gh_changes_requested_at.hour == 10


def test_another_reviewer_still_requesting_changes_stands(tmp_path: Path) -> None:
    after = _sync_with_reviews(
        tmp_path,
        [
            _review(1, "teammate", "CHANGES_REQUESTED", "2026-12-23T05:00:00Z"),
            _review(2, "owner", "APPROVED", "2026-12-23T09:59:00Z"),
        ],
    )
    assert after.gh_review_state == "changes_requested"


def test_a_dismissed_request_clears(tmp_path: Path) -> None:
    after = _sync_with_reviews(tmp_path, [_review(1, "owner", "DISMISSED", "2026-12-23T05:00:00Z")])
    assert after.gh_review_state is None
    assert after.gh_changes_requested_commit is None


def test_a_new_head_after_the_request_is_recorded(tmp_path: Path) -> None:
    after = _sync_with_reviews(
        tmp_path,
        [_review(1, "owner", "CHANGES_REQUESTED", "2026-12-23T05:00:00Z", "old")],
        head="new",
    )
    assert after.gh_review_state == "changes_requested"
    assert after.gh_changes_requested_commit == "old"
    assert after.gh_head_sha == "new"


def test_an_older_concurrent_sync_result_does_not_overwrite_review_state(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    store = EngineerRunStore(tmp_path / "runs.json")
    rec = _saved_record(store)
    store.update(
        rec.model_copy(
            update={
                "gh_review_state": "approved",
                "pr_github_updated_at": datetime(2026, 12, 23, 10, tzinfo=UTC),
            }
        )
    )
    rec = store.get("dec-1")
    assert rec is not None

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/repos/o/r/pulls/1":
            return httpx.Response(200, json=_pr_json(updated_at="2026-12-23T05:00:00Z"))
        if req.url.path == "/repos/o/r/pulls/1/reviews":
            return httpx.Response(
                200, json=[_review(1, "owner", "CHANGES_REQUESTED", "2026-12-23T05:00:00Z")]
            )
        return httpx.Response(404, json={"message": "Not Found"})

    sync_record(rec, github=_client(handler), store=store)
    after = store.get("dec-1")
    assert after is not None and after.gh_review_state == "approved"
