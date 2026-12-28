"""Ledger-truth regression pins: the autonomous_action ledger records
GitHub-verified outcomes, never intentions.

(a) a refused merge (GitHub 405) writes NO outcome="merge" row; the
    failure is recorded once, with the error — on both the pre-protocol
    and the two-write-protocol paths.
(b) a conflict-resolution attempt on a PR that stays dirty writes NO
    outcome="resolve" row.
(c) three sweeps over the same dirty PR at the same head stack at most
    one failed-attempt row.
(d) a verified merge writes exactly one outcome="merge" row carrying
    the merge commit sha; an unverifiable one is recorded as
    merge_unverified and never stalls the merge machinery.
(e) the two-write protocol's success and recovery paths still write
    their merge rows.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.activity import ActivityEntry
from minions.autonomy.act import merge_and_tell
from minions.autonomy.conflicts import (
    conflict_resolution_executed,
    conflict_resolution_pending,
    handle_conflicts,
)
from minions.autonomy.gates import GateInputs, Verdict, evaluate
from minions.autonomy.merge_slot import MergeSlotStore
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.github.client import GitHubError
from minions.github.models import PullRequest
from minions.models.decision import Decision, DecisionStatus, DecisionType

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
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


def _pr(number: int = 7, **kw: Any) -> PullRequest:
    base: dict[str, Any] = {
        "number": number,
        "title": "t",
        "state": "open",
        "head": "b",
        "head_sha": "abc",
        "base": "main",
        "draft": False,
        "html_url": "u",
        "labels": [],
    }
    base.update(kw)
    return PullRequest(**base)


def _merged_pr(number: int = 7) -> PullRequest:
    return _pr(number, state="closed", merged=True, merge_commit_sha="merge-sha-999")


def _outcomes(entries: list[ActivityEntry]) -> list[str | None]:
    return [(e.extra or {}).get("outcome") for e in entries]


# ---- (a) + (d): the merge path, no reservation store ---------------------


class _MergeGH:
    def __init__(self, *, merge: Any = True, after: Any = None) -> None:
        self._merge = merge
        self._after = after  # what the verification re-read returns / raises

    def merge_pull_request(self, **kw: Any) -> bool:
        if isinstance(self._merge, Exception):
            raise self._merge
        return bool(self._merge)

    def get_pull_request(self, n: int) -> Any:
        if isinstance(self._after, Exception):
            raise self._after
        return _merged_pr() if self._after is None else self._after


def _merge(gh: _MergeGH, **kw: Any) -> tuple[str, EngineerRunRecord, list[ActivityEntry]]:
    rec = _rec()
    entries: list[ActivityEntry] = []
    out = merge_and_tell(
        tenant_id="t1", rec=rec, pr=_pr(), verdict=_verdict(), github=gh,
        record_activity=entries.append, notify=lambda _s, _b: None,
        set_notify_failed=lambda _f: None, now=lambda: NOW, **kw,
    )  # fmt: skip
    return out, rec, entries


def test_a_refused_merge_writes_no_merge_row_and_one_failure_row() -> None:
    gh = _MergeGH(merge=GitHubError("405: required reviews", status_code=405), after=_pr())
    out, rec, entries = _merge(gh)
    assert out == "handed_to_owner"
    assert _outcomes(entries) == ["left_for_owner"]  # exactly one row
    assert "merge" not in _outcomes(entries)
    assert "405" in (entries[0].error or "")
    assert rec.owner_must_merge is True


def test_d_a_verified_merge_writes_exactly_one_merge_row_with_the_sha() -> None:
    out, rec, entries = _merge(_MergeGH())
    assert out == "merged" and rec.pr_state == "merged"
    assert _outcomes(entries) == ["merge"]
    extra = entries[0].extra or {}
    assert extra["merge_commit_sha"] == "merge-sha-999"
    assert extra["verified_at"]


def test_d_an_unverifiable_merge_is_recorded_unverified_and_never_stalls() -> None:
    out, rec, entries = _merge(_MergeGH(after=RuntimeError("github down")))
    # The merge machinery is not stalled by the failed verification…
    assert out == "merged" and rec.pr_state == "merged"
    # …but the ledger does not claim what it could not prove.
    assert _outcomes(entries) == ["merge_unverified"]
    assert "github down" in (entries[0].error or "")


def test_d_a_reread_showing_the_pr_open_is_unverified_not_merged() -> None:
    out, _rec_out, entries = _merge(_MergeGH(after=_pr()))
    assert out == "merged"
    assert _outcomes(entries) == ["merge_unverified"]
    assert "does not show the PR merged" in (entries[0].error or "")


# ---- (a) + (e): the two-write protocol path -------------------------------


class _ProtocolGH:
    """Open PR until the merge call lands; merged on every read after."""

    def __init__(self, *, merge_error: Exception | None = None) -> None:
        self.merge_error = merge_error
        self.landed = False
        self.writes: list[str] = []

    def mark_pull_request_ready(self, *, number: int) -> None:
        self.writes.append("ready")

    def get_pull_request(self, number: int) -> PullRequest:
        if self.landed:
            return _merged_pr(number)
        return _pr(number)

    def get_pr_check_status(self, number: int) -> tuple[str, None]:
        return "success", None

    def get_pull_request_review_state(self, number: int) -> str:
        return "approved"

    def merge_pull_request(self, **kw: Any) -> bool:
        self.writes.append("merge")
        if self.merge_error is not None:
            raise self.merge_error
        self.landed = True
        return True


def _protocol_merge(
    store: MergeSlotStore, gh: _ProtocolGH
) -> tuple[str, EngineerRunRecord, list[ActivityEntry]]:
    rec = _rec()
    entries: list[ActivityEntry] = []
    out = merge_and_tell(
        tenant_id="t1", rec=rec, pr=_pr(), verdict=_verdict(), github=gh,
        record_activity=entries.append, notify=lambda _s, _b: None,
        set_notify_failed=lambda _f: None, now=lambda: NOW,
        reservation_store=store, daily_cap=10, worker_token="worker-a",
    )  # fmt: skip
    return out, rec, entries


def test_a_refused_merge_under_the_protocol_writes_one_failure_row(
    tmp_path: Path,
) -> None:
    store = MergeSlotStore(tmp_path / "slots.json")
    gh = _ProtocolGH(merge_error=GitHubError("405: required reviews", status_code=405))
    out, _rec_out, entries = _protocol_merge(store, gh)
    assert out == "handed_to_owner"
    assert _outcomes(entries) == ["left_for_owner"]
    assert "405" in (entries[0].error or "")


def test_e_the_protocol_success_path_still_writes_its_merge_row(tmp_path: Path) -> None:
    store = MergeSlotStore(tmp_path / "slots.json")
    out, rec, entries = _protocol_merge(store, _ProtocolGH())
    assert out == "merged" and rec.pr_state == "merged"
    assert _outcomes(entries) == ["merge"]
    assert (entries[0].extra or {})["merge_commit_sha"] == "merge-sha-999"
    reservation = store.for_pr("Demo", "2026-12-26", 7)
    assert reservation is not None and reservation.state == "consumed"


def test_e_the_recovery_path_still_writes_its_merge_row(tmp_path: Path) -> None:
    store = MergeSlotStore(tmp_path / "slots.json")
    claim = store.claim(
        project="Demo", pr_number=7, holder_token="worker-a", daily_cap=10,
        reviewed_head_sha="abc", now=NOW,
    )  # fmt: skip
    assert claim.reservation is not None
    store.mark_attempted(claim.reservation.reservation_id, now=NOW)
    gh = _ProtocolGH()
    gh.landed = True  # the crashed attempt had in fact merged the PR
    out, _rec_out, entries = _protocol_merge(store, gh)
    assert out == "merged"
    assert _outcomes(entries) == ["merge"]
    assert (entries[0].extra or {})["merge_commit_sha"] == "merge-sha-999"
    assert gh.writes == []  # settled from GitHub, never re-merged


# ---- (b) + (c): the conflict path ------------------------------------------

LOW_FILES = [{"filename": "src/app.py", "additions": 1, "deletions": 0, "patch": "+z"}]


class _ConflictGH:
    def __init__(self, state: str = "dirty", head_sha: str = "h1") -> None:
        self.state = state
        self.head_sha = head_sha

    def __enter__(self) -> _ConflictGH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(
            mergeable_state=self.state, head_sha=self.head_sha, head="br", base="main"
        )

    def get_branch_ref(self, b: str) -> Any:
        return SimpleNamespace(sha="b1")

    def list_pull_request_files(self, n: int, per_page: int = 30) -> list[dict[str, Any]]:
        return LOW_FILES


def _conflict_decision(status: DecisionStatus) -> Decision:
    return Decision(
        project="demo",
        tenant_id="t1",
        type=DecisionType.BUG,
        summary="Resolve the merge conflict on PR #7",
        rationale="r",
        diff_or_plan="plan",
        risk="low",
        proposer_role="conflict_resolution",
        proposer_agent_id="conflict_resolution@demo",
        proposer_display_name="Conflict resolver",
        status=status,
        **{"existing_pr_number": 7, "existing_pr_branch": "br", "conflict_resolution": True},
    )


class _ConflictWorld:
    """One PR, a decisions store, and a ledger that persists across sweeps
    exactly as __main__ wires it (prior rows re-read every pass)."""

    def __init__(self, gh: _ConflictGH) -> None:
        self.gh = gh
        self.filed: list[Decision] = []
        self.entries: list[ActivityEntry] = []
        self.queued = 0

    def _queue(self, rec: EngineerRunRecord, risk: str) -> None:
        self.queued += 1
        self.filed.append(_conflict_decision(DecisionStatus.APPROVED))

    def sweep(self, decision_id: str) -> dict[str, int]:
        rec = EngineerRunRecord(
            decision_id=decision_id, project="demo", tenant_id="t1", completed_at=NOW,
            pr_number=7, pr_url="https://example.test/pr/7", branch_name="br",
            pr_state="open",
        )  # fmt: skip
        return handle_conflicts(
            tenant_id="t1",
            records=[rec],
            open_github=lambda _p: self.gh,
            mode="on",
            planner_risk=lambda _d: "low",
            consent=lambda _p: "active",
            frozen=lambda _p: False,
            planned_files=lambda _r: ["src/app.py"],
            operator_commits=lambda _g, _b: False,
            queue_resolution=self._queue,
            resolution_pending=lambda r: conflict_resolution_pending(
                self.filed, project=r.project, pr_number=r.pr_number
            ),
            resolution_executed=lambda r: conflict_resolution_executed(
                self.filed, project=r.project, pr_number=r.pr_number
            ),
            prior_entries=list(self.entries),
            save=lambda _r: None,
            record_activity=self.entries.append,
            notify=lambda _s, _b: None,
            set_notify_failed=lambda _f: None,
            now=lambda: NOW,
        )


def _conflict_outcomes(world: _ConflictWorld) -> list[str | None]:
    return [
        (e.extra or {}).get("outcome")
        for e in world.entries
        if (e.extra or {}).get("action") == "conflict_resolution"
    ]


def test_b_a_still_dirty_attempt_never_writes_a_resolve_row() -> None:
    world = _ConflictWorld(_ConflictGH())  # dirty at h1:b1 throughout
    world.sweep("d1")
    assert world.queued == 1
    world.filed[0].status = DecisionStatus.EXECUTED  # it ran; the PR stayed dirty
    world.sweep("d2")  # the fresh record the executed resolution spawned
    assert "resolve" not in _conflict_outcomes(world)
    assert _conflict_outcomes(world) == ["resolve_attempted", "resolve_failed"]


def test_c_three_sweeps_at_the_same_head_stack_one_failed_attempt_row() -> None:
    world = _ConflictWorld(_ConflictGH())
    world.sweep("d1")
    world.filed[0].status = DecisionStatus.EXECUTED
    world.sweep("d2")
    world.sweep("d3")
    outcomes = _conflict_outcomes(world)
    assert outcomes.count("resolve_failed") == 1
    assert outcomes.count("resolve_attempted") == 1
    assert "resolve" not in outcomes
    assert world.queued == 1  # the same pair is never queued twice


def test_a_resolve_row_is_written_only_from_a_clean_reread_after_execution() -> None:
    gh = _ConflictGH()
    world = _ConflictWorld(gh)
    world.sweep("d1")
    world.filed[0].status = DecisionStatus.EXECUTED
    gh.state = "blocked"  # the resolution landed; GitHub no longer says dirty
    counts = world.sweep("d2")
    assert counts["resolve"] == 1
    resolve_rows = [e for e in world.entries if (e.extra or {}).get("outcome") == "resolve"]
    assert len(resolve_rows) == 1
    extra = resolve_rows[0].extra or {}
    assert extra["mergeable_state"] == "blocked"
    assert extra["attempt_key"] == "h1:b1" and extra["verified_at"]
    # And it is written once: a further clean sweep adds nothing.
    world.sweep("d3")
    assert _conflict_outcomes(world).count("resolve") == 1


def test_a_clean_pr_the_owner_fixed_is_never_credited_to_the_crew() -> None:
    gh = _ConflictGH()
    world = _ConflictWorld(gh)
    world.sweep("d1")
    # The queued decision never executes — the owner resolves by hand.
    gh.state = "clean"
    world.sweep("d2")
    assert "resolve" not in _conflict_outcomes(world)


def test_two_failed_resolutions_in_a_row_leave_the_conflict_to_the_owner() -> None:
    # Each resolution pushes, so the head moves, yet the PR stays dirty
    # (ts-tally #3, Dec 26). The crew tries twice, then stops queueing.
    gh = _ConflictGH()
    world = _ConflictWorld(gh)
    world.sweep("d1")
    for n, head in enumerate(("h2", "h3", "h4"), start=2):
        world.filed[-1].status = DecisionStatus.EXECUTED
        gh.head_sha = head
        world.sweep(f"d{n}")
    assert world.queued == 2
    outcomes = _conflict_outcomes(world)
    assert outcomes.count("resolve_failed") == 2
    assert outcomes[-1] == "left_for_owner"
    left = [e for e in world.entries if (e.extra or {}).get("outcome") == "left_for_owner"]
    assert "leaves this one to the owner" in str(left[-1].extra)


def test_a_verified_resolution_resets_the_count() -> None:
    gh = _ConflictGH()
    world = _ConflictWorld(gh)
    world.sweep("d1")
    world.filed[-1].status = DecisionStatus.EXECUTED
    gh.head_sha = "h2"
    world.sweep("d2")  # h1 failed, h2 queued
    world.filed[-1].status = DecisionStatus.EXECUTED
    gh.state = "blocked"
    world.sweep("d3")  # h2 verified resolved
    gh.state, gh.head_sha = "dirty", "h3"  # the base moved again later
    world.sweep("d4")
    assert world.queued == 3
