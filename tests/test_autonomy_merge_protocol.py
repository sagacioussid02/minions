"""Task 6 (D2, blocker B2): the two-write merge protocol + reserved slot.

Failure-injection tests named by the task: crash between ready and
merge; lost merge response including the settling read; two workers
racing the last slot; lost response + TTL expiry + a second contender
combined; consent revoked between ready and merge; ready triggering a
new required check that fails the recheck.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.activity import ActivityEntry
from minions.autonomy.act import merge_and_tell, reconcile_attempted_reservation
from minions.autonomy.gates import GateInputs, Verdict, evaluate
from minions.autonomy.merge_slot import MergeSlotStore
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.github.client import GitHubError
from minions.github.models import PullRequest

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
SRC = {"filename": "src/app.py", "additions": 5, "deletions": 1, "patch": "+x = 1"}


def _verdict() -> Verdict:
    return evaluate(
        GateInputs(
            mode="on", planner_risk="low", files=[SRC], head_sha="abc",
            reviewed_head_sha="abc", reviewers_approved=True, ci_conclusion="success",
            labels=[], owner_must_merge=False, budget_ok=True, scope_mismatch=False,
            consent="active", notifier_verified=True, merges_today=0, notify_failed=False,
        )
    )  # fmt: skip


def _rec(number: int = 7, decision: str = "d1") -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id=decision, project="Demo", completed_at=NOW,
        pr_url=f"https://github.com/x/Demo/pull/{number}", pr_number=number,
        pr_state="open", review_status="crew_approved", reviewed_head_sha="abc",
    )  # fmt: skip


def _pr(
    number: int = 7, *, draft: bool = True, merged: bool = False, state: str = "open"
) -> PullRequest:
    return PullRequest(
        number=number, title="t", state=state, head="b", head_sha="abc",
        base="main", draft=draft, html_url="u", labels=[], merged=merged,
    )  # fmt: skip


class FakeGitHub:
    """Scriptable GitHub double for the protocol.

    ``states`` is the sequence of PR states successive ``get_pull_request``
    calls return (the last one repeats); ``merge_error`` is raised by the
    merge call; ``on_merge`` runs inside the merge call (write-ahead and
    contender probes hook in there / in reads).
    """

    def __init__(
        self,
        *,
        states: list[PullRequest] | None = None,
        merge_error: Exception | None = None,
        ci: str = "success",
        on_read: Any = None,
    ) -> None:
        self.states = states or [_pr(draft=False)]
        self.merge_error = merge_error
        self.ci = ci
        self.on_read = on_read
        self.reads = 0
        self.writes: list[str] = []
        self.merge_calls: list[dict[str, Any]] = []

    def mark_pull_request_ready(self, *, number: int) -> None:
        self.writes.append("ready")

    def get_pull_request(self, number: int) -> PullRequest:
        self.reads += 1
        if self.on_read is not None:
            self.on_read(self.reads)
        return self.states[min(self.reads - 1, len(self.states) - 1)]

    def get_pr_check_status(self, number: int) -> tuple[str, None]:
        return self.ci, None

    def get_pull_request_review_state(self, number: int) -> str:
        return "approved"

    def merge_pull_request(self, **kw: Any) -> bool:
        self.writes.append("merge")
        self.merge_calls.append(kw)
        if self.merge_error is not None:
            raise self.merge_error
        return True


def _run(
    store: MergeSlotStore,
    gh: FakeGitHub,
    *,
    rec: EngineerRunRecord | None = None,
    cap: int = 1,
    token: str = "worker-a",
    stop_check: Any = None,
    recheck: Any = None,
    now: datetime = NOW,
) -> tuple[str, EngineerRunRecord, list[ActivityEntry]]:
    rec = rec or _rec()
    events: list[ActivityEntry] = []
    out = merge_and_tell(
        tenant_id="t1", rec=rec, pr=_pr(rec.pr_number or 7), verdict=_verdict(),
        github=gh, record_activity=events.append,
        notify=lambda _s, _b: None, set_notify_failed=lambda _f: None,
        now=lambda: now, reservation_store=store, daily_cap=cap,
        worker_token=token, stop_check=stop_check, recheck=recheck,
    )  # fmt: skip
    return out, rec, events


@pytest.fixture
def store(tmp_path: Path) -> MergeSlotStore:
    return MergeSlotStore(tmp_path / "merge_slots.json")


# ---- the happy protocol -------------------------------------------------


def test_protocol_reserves_marks_ready_rechecks_and_merges_pinned(store: MergeSlotStore) -> None:
    gh = FakeGitHub()
    out, rec, _ = _run(store, gh)
    assert out == "merged" and rec.pr_state == "merged"
    assert gh.writes == ["ready", "merge"]  # two writes, in order
    assert gh.merge_calls[0]["sha"] == "abc"  # pinned to the reviewed SHA
    reservation = store.for_pr("Demo", "2026-12-22", 7)
    assert reservation is not None and reservation.state == "consumed"
    assert store.charged_count("Demo", "2026-12-22", now=NOW) == 1


def test_the_attempt_is_persisted_before_the_merge_request_is_sent(store: MergeSlotStore) -> None:
    seen: dict[str, Any] = {}

    class GH(FakeGitHub):
        def merge_pull_request(self, **kw: Any) -> bool:
            r = store.for_pr("Demo", "2026-12-22", 7)
            seen["state_at_merge"] = r.state if r else None
            seen["attempted_at"] = r.merge_attempted_at if r else None
            return super().merge_pull_request(**kw)

    out, _, _ = _run(store, GH())
    assert out == "merged"
    assert seen == {"state_at_merge": "attempted", "attempted_at": NOW}  # write-ahead


def test_a_refused_merge_releases_the_slot(store: MergeSlotStore) -> None:
    gh = FakeGitHub(merge_error=GitHubError("405: required reviews", status_code=405))
    out, rec, _ = _run(store, gh)
    assert out == "handed_to_owner" and rec.owner_must_merge
    assert store.for_pr("Demo", "2026-12-22", 7) is None
    assert store.charged_count("Demo", "2026-12-22", now=NOW) == 0


# ---- failure injection: crash between ready and merge -------------------


def test_crash_between_ready_and_merge_recovers_without_double_merge(
    store: MergeSlotStore,
) -> None:
    class Crash(BaseException):
        pass

    def dying_recheck() -> tuple[bool, str | None]:
        raise Crash

    gh1 = FakeGitHub()
    with pytest.raises(Crash):
        _run(store, gh1, recheck=dying_recheck)
    assert gh1.writes == ["ready"]  # died after ready, before merge
    held = store.for_pr("Demo", "2026-12-22", 7)
    assert held is not None and held.state == "reserved"  # slot still held, no merge attempted

    # Restart: the same worker resumes under the live reservation,
    # rechecks, and merges exactly once.
    gh2 = FakeGitHub()
    out, rec, _ = _run(store, gh2)
    assert out == "merged" and rec.pr_state == "merged"
    assert len(gh1.merge_calls) + len(gh2.merge_calls) == 1
    assert store.for_pr("Demo", "2026-12-22", 7).state == "consumed"  # type: ignore[union-attr]


def test_crash_after_the_attempt_settles_from_github_on_recovery(store: MergeSlotStore) -> None:
    # Worker attempted the merge, response lost, then died. On recovery
    # the attempted reservation is settled from GitHub, not re-merged.
    claim = store.claim(
        project="Demo", pr_number=7, holder_token="worker-a", daily_cap=1,
        reviewed_head_sha="abc", now=NOW,
    )  # fmt: skip
    assert claim.reservation is not None
    store.mark_attempted(claim.reservation.reservation_id, now=NOW)
    gh = FakeGitHub(states=[_pr(merged=True, state="closed")])
    result = reconcile_attempted_reservation(
        store=store, github=gh, reservation=claim.reservation, now=lambda: NOW
    )
    assert result == "consumed"
    assert store.charged_count("Demo", "2026-12-22", now=NOW) == 1


# ---- failure injection: lost merge response, settling read --------------


def test_lost_response_settling_read_open_then_merged_slot_charged_throughout(
    store: MergeSlotStore,
) -> None:
    contender_results: list[bool] = []

    def probe(_read: int) -> None:
        # While the outcome is settling, a contender tries for the slot.
        claim = store.claim(
            project="Demo", pr_number=9, holder_token="worker-b", daily_cap=1,
            reviewed_head_sha="zzz", now=NOW,
        )  # fmt: skip
        contender_results.append(claim.acquired)

    gh = FakeGitHub(
        states=[_pr(), _pr(merged=True, state="closed")],  # open first, then merged
        merge_error=GitHubError("network error: response lost"),  # no status = ambiguous
        on_read=probe,
    )
    out, rec, _ = _run(store, gh)
    assert out == "merged" and rec.pr_state == "merged"  # adopted, not "failed"
    assert contender_results and not any(contender_results)  # never acquired in between
    assert store.for_pr("Demo", "2026-12-22", 7).state == "consumed"  # type: ignore[union-attr]


def test_lost_response_still_unproven_keeps_the_slot_charged(store: MergeSlotStore) -> None:
    gh = FakeGitHub(
        states=[_pr()],  # reads keep showing open: nothing is proven
        merge_error=GitHubError("network error: response lost"),
    )
    out, rec, _ = _run(store, gh)
    assert out == "handed_to_owner"
    assert "unproven" in (rec.merge_blocked_reason or "")
    held = store.for_pr("Demo", "2026-12-22", 7)
    assert held is not None and held.state == "attempted"  # NOT released


# ---- failure injection: two workers racing the last slot -----------------


def test_two_workers_racing_the_last_slot_exactly_one_wins(store: MergeSlotStore) -> None:
    gh_a, gh_b = FakeGitHub(), FakeGitHub()
    out_a, _, _ = _run(store, gh_a, rec=_rec(7, "d1"), token="worker-a")
    out_b, rec_b, _ = _run(store, gh_b, rec=_rec(8, "d2"), token="worker-b")
    assert out_a == "merged"
    assert out_b == "handed_to_owner"
    assert "daily merge cap of 1" in (rec_b.merge_blocked_reason or "")
    assert gh_b.writes == []  # the loser never marks ready speculatively


# ---- failure injection: lost response + TTL expiry + contender ----------


def test_lost_response_ttl_expiry_and_contender_combined(store: MergeSlotStore) -> None:
    gh = FakeGitHub(
        states=[_pr()],  # outcome unproven
        merge_error=GitHubError("network error: response lost"),
    )
    out, _, _ = _run(store, gh)
    assert out == "handed_to_owner"
    later = NOW + timedelta(hours=2)  # the reservation's TTL has passed
    claim = store.claim(
        project="Demo", pr_number=9, holder_token="worker-b", daily_cap=1,
        reviewed_head_sha="zzz", now=later,
    )  # fmt: skip
    assert not claim.acquired  # attempted slot never expires back into the pool
    assert "daily merge cap" in (claim.reason or "")
    # Only GitHub proof frees it: the PR is shown closed-unmerged.
    held = store.for_pr("Demo", "2026-12-22", 7)
    assert held is not None
    result = reconcile_attempted_reservation(
        store=store, github=FakeGitHub(states=[_pr(state="closed")]),
        reservation=held, now=lambda: later,
    )  # fmt: skip
    assert result == "released"
    claim2 = store.claim(
        project="Demo", pr_number=9, holder_token="worker-b", daily_cap=1,
        reviewed_head_sha="zzz", now=later,
    )  # fmt: skip
    assert claim2.acquired  # the contender proceeds only after the proof


def test_ttl_releases_only_an_untouched_reservation(store: MergeSlotStore) -> None:
    claim = store.claim(
        project="Demo", pr_number=7, holder_token="worker-a", daily_cap=1, now=NOW,
        ttl_seconds=60,
    )  # fmt: skip
    assert claim.acquired
    later = NOW + timedelta(minutes=5)
    claim2 = store.claim(
        project="Demo", pr_number=9, holder_token="worker-b", daily_cap=1, now=later
    )
    assert claim2.acquired  # untouched + lapsed = released back to the pool


# ---- failure injection: stop states between the writes -------------------


def test_consent_revoked_between_ready_and_merge_stops_the_merge(store: MergeSlotStore) -> None:
    calls: list[str] = []

    def stop_check(write: str) -> str | None:
        calls.append(write)
        if write == "merge":
            return "consent is no longer live for Demo (read as saved:paused)"
        return None

    gh = FakeGitHub()
    out, rec, _ = _run(store, gh, stop_check=stop_check)
    assert out == "handed_to_owner"
    assert "consent is no longer live" in (rec.merge_blocked_reason or "")
    assert gh.writes == ["ready"]  # the merge write never happens
    assert calls == ["ready", "merge"]  # re-read before EACH write
    assert store.charged_count("Demo", "2026-12-22", now=NOW) == 0  # slot released


def test_kill_switch_before_ready_stops_both_writes(store: MergeSlotStore) -> None:
    gh = FakeGitHub()
    out, rec, _ = _run(store, gh, stop_check=lambda _w: "the fleet kill switch is off")
    assert out == "handed_to_owner" and gh.writes == []
    assert store.charged_count("Demo", "2026-12-22", now=NOW) == 0


# ---- failure injection: ready triggers a failing required check ----------


def test_ready_triggering_a_new_required_check_fails_the_recheck(store: MergeSlotStore) -> None:
    class ReadyTriggersCheck(FakeGitHub):
        def mark_pull_request_ready(self, *, number: int) -> None:
            super().mark_pull_request_ready(number=number)
            self.ci = "pending"  # ready-for-review starts a new required check

    gh = ReadyTriggersCheck()
    out, rec, _ = _run(store, gh)
    assert out == "handed_to_owner"
    assert "required CI" in (rec.merge_blocked_reason or "") and "pending" in (
        rec.merge_blocked_reason or ""
    )
    assert gh.writes == ["ready"]  # no merge
    assert store.charged_count("Demo", "2026-12-22", now=NOW) == 0  # slot released


def test_head_moved_at_the_recheck_aborts_and_releases(store: MergeSlotStore) -> None:
    moved = _pr(draft=False)
    moved.head_sha = "moved"
    gh = FakeGitHub(states=[moved])
    out, rec, _ = _run(store, gh)
    assert out == "handed_to_owner" and "head moved" in (rec.merge_blocked_reason or "")
    assert gh.merge_calls == []
    assert store.charged_count("Demo", "2026-12-22", now=NOW) == 0


def test_the_client_marks_ready_through_graphql() -> None:
    import json

    import httpx

    from minions.github.client import GitHubClient

    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/graphql"
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"data": {"markPullRequestReadyForReview": {"pullRequest": {"number": 7}}}}
        )

    client = GitHubClient(token="t", repo="x/Demo", transport=httpx.MockTransport(handler))
    client.mark_pull_request_ready(number=7, node_id="PR_kw7")
    assert "markPullRequestReadyForReview" in bodies[0]["query"]
    assert bodies[0]["variables"]["id"] == "PR_kw7"


def test_daily_cap_reached_leaves_the_pr_for_the_owner_with_the_cap_named(
    store: MergeSlotStore,
) -> None:
    first = store.claim(project="Demo", pr_number=3, holder_token="worker-a", daily_cap=1, now=NOW)
    assert first.reservation is not None
    store.consume(first.reservation.reservation_id, now=NOW)
    gh = FakeGitHub()
    out, rec, _ = _run(store, gh)
    assert out == "handed_to_owner"
    assert "daily merge cap of 1" in (rec.merge_blocked_reason or "")
    assert gh.writes == []
