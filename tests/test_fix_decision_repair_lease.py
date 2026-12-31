"""Task 4 (crew-ships-end-to-end D3): fix decision + one repair lease.

Covers the task's named test list:
* the ts-tally #3 shape dispatches;
* sweep and fix decision racing the same PR produce exactly one repair;
* a head change mid-repair starts no second repair;
* a scope-exceeding fix parks;
* a second request during an active lease files nothing;
* a third changes-requested review escalates to the owner;
* a lease holder crashing mid-repair loses the lease at TTL expiry, and
  the takeover re-reads the head before any second repair runs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.crews.repair_lease import RepairLeaseStore, revalidate_before_push
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.notify.base import Notifier
from minions.questions.store import QuestionStore
from minions.scheduled.fix_decision import dispatch_fix_decision, note_repair_pushed
from minions.scheduled.pr_owner_sweep import run_pr_owner_sweep

REPO_ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)

_DECISION_ID = "00000000-0000-4000-8000-0000000000aa"


class _SilentNotifier(Notifier):
    def notify_approval_request(self, decision: Decision) -> None: ...
    def notify_decision_resolved(self, decision: Decision) -> None: ...
    def notify_text(self, *, subject: str, body: str) -> None: ...


class _FakeGH:
    def __init__(self, head_sha: str | None = "head-1") -> None:
        self.head_sha = head_sha
        self.comments: list[str] = []
        self.labels: list[str] = []

    def __enter__(self) -> _FakeGH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels.extend(labels)

    def get_pull_request(self, _number: int) -> Any:
        return SimpleNamespace(head_sha=self.head_sha)

    def get_pr_check_status(self, _n: int) -> tuple[str | None, str | None]:
        return "success", None

    def get_pr_merge_state(self, _n: int) -> str | None:
        return "clean"


def _record(**kw: Any) -> EngineerRunRecord:
    defaults: dict[str, Any] = {
        "decision_id": _DECISION_ID,
        "project": "ts-tally",
        "completed_at": T0,
        "pr_url": "https://github.com/minionsy/ts-tally/pull/3",
        "pr_number": 3,
        "branch_name": "minions/eng/ts-tally-3",
        "pr_state": "open",
        "owner_agent_id": "engineer@ts-tally",
        "review_status": "changes_requested",
        "gh_review_state": "changes_requested",
        "reviewed_head_sha": "head-1",
        "files_changed": ["src/index.ts", "src/tally.ts"],
    }
    defaults.update(kw)
    return EngineerRunRecord(**defaults)


def _stores(tmp_path: Path, record: EngineerRunRecord | None = None):
    runs = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    questions = QuestionStore(tmp_path / "q.json")
    leases = RepairLeaseStore(tmp_path / "leases.json")
    rec = record or _record()
    runs.update(rec)
    return runs, decisions, questions, leases, rec


def _dispatch(
    *,
    runs: EngineerRunStore,
    decisions: DecisionStore,
    questions: QuestionStore,
    leases: RepairLeaseStore,
    rec: EngineerRunRecord,
    gh: _FakeGH | None = None,
    **kw: Any,
) -> Any:
    kw.setdefault("review_id", "review-1")
    kw.setdefault("reviewed_head_sha", "head-1")
    kw.setdefault("current_head_sha", "head-1")
    kw.setdefault("now", T0)
    return dispatch_fix_decision(
        record=rec,
        store=decisions,
        engineer_runs_store=runs,
        lease_store=leases,
        repo="minionsy/ts-tally",
        github=gh or _FakeGH(),  # type: ignore[arg-type]
        questions_store=questions,
        notifier=_SilentNotifier(),
        **kw,
    )


def _fix_decisions(decisions: DecisionStore) -> list[Decision]:
    return [d for d in decisions.list_all() if d.proposer_role == "fix_decision"]


# --- the ts-tally #3 shape -------------------------------------------------


def test_ts_tally_shape_dispatches(tmp_path: Path) -> None:
    """ts-tally PR #3: a changes-requested review on a PR whose sprint
    decision already has its one engineer run. The tenant path used to
    terminal on "engineer run already exists"; now it files a distinct
    fix decision against the PR's existing branch, under the lease, and
    posts the outcome on the PR."""
    runs, decisions, questions, leases, rec = _stores(tmp_path)
    gh = _FakeGH()
    outcome = _dispatch(
        runs=runs, decisions=decisions, questions=questions, leases=leases, rec=rec, gh=gh
    )

    assert outcome.status == "dispatched"
    assert outcome.fix_decision_id is not None
    assert outcome.fix_decision_id != rec.decision_id

    fixes = _fix_decisions(decisions)
    assert len(fixes) == 1
    fix = fixes[0]
    assert fix.status == DecisionStatus.APPROVED
    extras = fix.model_extra or {}
    assert extras["existing_pr_number"] == 3
    assert extras["existing_pr_branch"] == "minions/eng/ts-tally-3"
    assert extras["triggering_review_id"] == "review-1"
    assert extras["repair_lease_id"] == outcome.lease_id

    # The lease is held by the fix-decision path, bound to the review + head.
    lease = leases.active("minionsy/ts-tally", 3, now=T0)
    assert lease is not None
    assert lease.holder == "fix_decision"
    assert lease.triggering_review_id == "review-1"
    assert lease.bound_head_sha == "head-1"

    # Outcome posted on the PR; the round counters moved.
    assert gh.comments and "Fix decision filed" in gh.comments[0]
    updated = runs.get(_DECISION_ID)
    assert updated is not None
    assert updated.review_round == 1
    assert updated.followup_attempts == 1


# --- one repair, whichever dispatcher gets there first ---------------------


def test_sweep_and_fix_decision_race_produces_exactly_one_repair(tmp_path: Path) -> None:
    """The fix decision holds the lease; the owner sweep reaching the
    same PR stands down and dispatches no second engineer repair."""
    runs, decisions, questions, leases, rec = _stores(
        tmp_path, _record(project="Demo", pr_url="https://github.com/your-org/demo-app/pull/3")
    )
    from uuid import UUID

    decisions.save(
        Decision(
            id=UUID(_DECISION_ID),
            project="Demo",
            type=DecisionType.FEATURE,
            summary="x",
            rationale="y",
            proposer_role="manager",
            proposer_agent_id="manager@Demo",
            status=DecisionStatus.EXECUTED,
        )
    )
    outcome = dispatch_fix_decision(
        record=rec,
        store=decisions,
        engineer_runs_store=runs,
        lease_store=leases,
        repo="your-org/demo-app",
        github=_FakeGH(),  # type: ignore[arg-type]
        questions_store=questions,
        review_id="review-1",
        reviewed_head_sha="head-1",
        current_head_sha="head-1",
        now=T0,
        # The sweep reads the lease on the real clock; keep it live a week
        # past today, not a week past T0, or the test expires on its own.
        ttl_seconds=int((datetime.now(tz=UTC) - T0).total_seconds()) + 7 * 24 * 3600,
    )
    assert outcome.status == "dispatched"

    gh = _FakeGH()
    runner_calls = {"n": 0}

    def _runner(*a: Any, **k: Any) -> EngineerResult:
        runner_calls["n"] += 1
        return EngineerResult(decision_id=_DECISION_ID, dry_run=False)

    report = run_pr_owner_sweep(
        projects_dir=REPO_ROOT / "projects",
        store=decisions,
        engineer_runs_store=runs,
        questions_store=questions,
        open_github_client=lambda _m: gh,
        notifier=_SilentNotifier(),
        dry_run=False,
        runner=_runner,
        repair_lease_store=leases,
    )
    assert runner_calls["n"] == 0  # no second repair
    assert len(report.outcomes) == 1
    assert report.outcomes[0].status == "skipped"
    assert report.outcomes[0].reason_code == "repair_leased"
    assert "fix_decision" in (report.outcomes[0].reason or "")
    assert len(_fix_decisions(decisions)) == 1


def test_fix_decision_stands_down_when_sweep_holds_lease(tmp_path: Path) -> None:
    runs, decisions, questions, leases, rec = _stores(tmp_path)
    leases.acquire(
        repo="minionsy/ts-tally",
        pr_number=3,
        holder="pr_owner_sweep",
        holder_token="sweep-token",
        reviewed_head_sha="head-1",
        current_head_sha="head-1",
        now=T0,
    )
    outcome = _dispatch(runs=runs, decisions=decisions, questions=questions, leases=leases, rec=rec)
    assert outcome.status == "leased"
    assert outcome.lease_holder == "pr_owner_sweep"
    assert _fix_decisions(decisions) == []
    updated = runs.get(_DECISION_ID)
    assert updated is not None
    assert updated.repair_lease_holder == "pr_owner_sweep"


# --- head changes ------------------------------------------------------------


def test_head_change_mid_repair_starts_no_second_repair(tmp_path: Path) -> None:
    """The lease is per PR, not per head: a push landing mid-repair does
    not free the PR, and the holder's pre-push revalidation stops it."""
    runs, decisions, questions, leases, rec = _stores(tmp_path)
    first = _dispatch(runs=runs, decisions=decisions, questions=questions, leases=leases, rec=rec)
    assert first.status == "dispatched"

    # Head moves to head-2 while the lease (bound to head-1) is active.
    second = _dispatch(
        runs=runs,
        decisions=decisions,
        questions=questions,
        leases=leases,
        rec=rec,
        review_id="review-2",
        reviewed_head_sha="head-2",
        current_head_sha="head-2",
    )
    assert second.status == "leased"
    assert len(_fix_decisions(decisions)) == 1

    lease = leases.active("minionsy/ts-tally", 3, now=T0)
    assert lease is not None
    ok, reason = revalidate_before_push(
        leases,
        repo="minionsy/ts-tally",
        pr_number=3,
        holder_token=lease.holder_token,
        current_head_sha="head-2",
        now=T0,
    )
    assert not ok
    assert reason is not None and "head moved" in reason
    ok, _ = revalidate_before_push(
        leases,
        repo="minionsy/ts-tally",
        pr_number=3,
        holder_token=lease.holder_token,
        current_head_sha="head-1",
        now=T0,
    )
    assert ok


# --- scope / risk ------------------------------------------------------------


def test_scope_exceeding_fix_parks(tmp_path: Path) -> None:
    runs, decisions, questions, leases, rec = _stores(tmp_path)
    gh = _FakeGH()
    outcome = _dispatch(
        runs=runs,
        decisions=decisions,
        questions=questions,
        leases=leases,
        rec=rec,
        gh=gh,
        repair_files=["src/index.ts", "src/other/feature.ts"],
    )
    assert outcome.status == "parked"
    assert outcome.reason is not None and "outside the reviewed change" in outcome.reason
    assert "minions:needs-approval" in gh.labels
    assert _fix_decisions(decisions) == []
    # Nothing runs under the old review: the lease is released.
    assert leases.active("minionsy/ts-tally", 3, now=T0) is None


def test_risk_raising_fix_parks(tmp_path: Path) -> None:
    runs, decisions, questions, leases, rec = _stores(tmp_path)
    outcome = _dispatch(
        runs=runs,
        decisions=decisions,
        questions=questions,
        leases=leases,
        rec=rec,
        repair_risk="high",
        reviewed_risk="low",
    )
    assert outcome.status == "parked"
    assert outcome.reason is not None and "risk" in outcome.reason
    assert _fix_decisions(decisions) == []


# --- second request during an active lease -----------------------------------


def test_second_request_during_active_lease_files_nothing(tmp_path: Path) -> None:
    runs, decisions, questions, leases, rec = _stores(tmp_path)
    first = _dispatch(runs=runs, decisions=decisions, questions=questions, leases=leases, rec=rec)
    assert first.status == "dispatched"

    second = _dispatch(
        runs=runs,
        decisions=decisions,
        questions=questions,
        leases=leases,
        rec=rec,
        review_id="review-2",
    )
    assert second.status == "leased"
    assert second.fix_decision_id is None
    assert len(_fix_decisions(decisions)) == 1
    updated = runs.get(_DECISION_ID)
    assert updated is not None
    assert updated.review_round == 1  # the second request burned no round


# --- the cap -------------------------------------------------------------------


def test_two_repair_attempts_escalate_to_owner(tmp_path: Path) -> None:
    """Two repair attempts are the cap: the next changes-requested review
    dispatches nothing and escalates."""
    runs, decisions, questions, leases, rec = _stores(
        tmp_path, _record(review_round=2, followup_attempts=2)
    )
    gh = _FakeGH()
    outcome = _dispatch(
        runs=runs, decisions=decisions, questions=questions, leases=leases, rec=rec, gh=gh
    )
    assert outcome.status == "escalated"
    assert outcome.question_id is not None
    assert _fix_decisions(decisions) == []
    assert len(questions.list_all()) == 1
    q = questions.list_all()[0]
    assert "Repair attempts used: 2/2" in (q.context or "")
    assert leases.active("minionsy/ts-tally", 3, now=T0) is None
    assert rec.escalated_at_head == "head-1"  # the ruling is pinned to this head


def test_review_passes_alone_do_not_end_the_fix_loop(tmp_path: Path) -> None:
    """wordtally #5: review_round reached 2 after ONE repair, because review
    passes also bump it. Only repair attempts count toward the cap."""
    runs, decisions, questions, leases, rec = _stores(
        tmp_path, _record(review_round=2, followup_attempts=1)
    )
    outcome = _dispatch(runs=runs, decisions=decisions, questions=questions, leases=leases, rec=rec)
    assert outcome.status == "dispatched"
    assert len(_fix_decisions(decisions)) == 1


def test_retry_cap_also_ends_the_fix_loop(tmp_path: Path) -> None:
    """Whichever cap is reached first: max_retries_per_pr (3) with
    review rounds still available still escalates."""
    runs, decisions, questions, leases, rec = _stores(
        tmp_path, _record(review_round=0, followup_attempts=3)
    )
    outcome = _dispatch(runs=runs, decisions=decisions, questions=questions, leases=leases, rec=rec)
    assert outcome.status == "escalated"
    assert _fix_decisions(decisions) == []


# --- crash + takeover ------------------------------------------------------------


def test_lease_holder_crash_takeover_rereads_head(tmp_path: Path) -> None:
    """The holder dies mid-repair (no heartbeat): at TTL expiry the
    lease is lost, and a takeover binds only to a freshly re-read head,
    with the takeover recorded — no second repair before it."""
    runs, decisions, questions, leases, rec = _stores(tmp_path)
    dead = leases.acquire(
        repo="minionsy/ts-tally",
        pr_number=3,
        holder="pr_owner_sweep",
        holder_token="dead-holder",
        reviewed_head_sha="head-1",
        current_head_sha="head-1",
        now=T0,
        ttl_seconds=60,
    )
    assert dead.acquired

    # Before expiry, even a fresh head read cannot take the lease over.
    early = _dispatch(
        runs=runs,
        decisions=decisions,
        questions=questions,
        leases=leases,
        rec=rec,
        current_head_sha="head-2",
        now=T0 + timedelta(seconds=30),
    )
    assert early.status == "leased"
    assert _fix_decisions(decisions) == []

    # At TTL expiry, a takeover without a re-read head is refused.
    with pytest.raises(ValueError, match="re-reading"):
        leases.acquire(
            repo="minionsy/ts-tally",
            pr_number=3,
            holder="fix_decision",
            holder_token="taker",
            now=T0 + timedelta(seconds=61),
        )

    # The real takeover path: the dispatcher re-reads the head (head-2)
    # and only then does the second repair dispatch, bound to head-2.
    outcome = _dispatch(
        runs=runs,
        decisions=decisions,
        questions=questions,
        leases=leases,
        rec=rec,
        current_head_sha="head-2",
        now=T0 + timedelta(seconds=61),
    )
    assert outcome.status == "dispatched"
    assert outcome.took_over_lease is True
    lease = leases.active("minionsy/ts-tally", 3, now=T0 + timedelta(seconds=61))
    assert lease is not None
    assert lease.holder == "fix_decision"
    assert lease.bound_head_sha == "head-2"
    assert lease.took_over_from == "pr_owner_sweep"
    assert lease.took_over_at is not None


def test_heartbeat_keeps_lease_alive(tmp_path: Path) -> None:
    leases = RepairLeaseStore(tmp_path / "leases.json")
    acq = leases.acquire(
        repo="minionsy/ts-tally",
        pr_number=3,
        holder="fix_decision",
        holder_token="tok",
        current_head_sha="head-1",
        now=T0,
        ttl_seconds=60,
    )
    assert acq.acquired and acq.lease is not None
    beat = leases.heartbeat(
        "minionsy/ts-tally", 3, holder_token="tok", now=T0 + timedelta(seconds=50), ttl_seconds=60
    )
    assert beat is not None
    assert leases.active("minionsy/ts-tally", 3, now=T0 + timedelta(seconds=100)) is not None
    # A non-holder cannot heartbeat someone else's lease.
    assert (
        leases.heartbeat(
            "minionsy/ts-tally", 3, holder_token="other", now=T0 + timedelta(seconds=55)
        )
        is None
    )


# --- new head needs fresh gates ---------------------------------------------------


def test_pushed_new_head_needs_fresh_review_and_ci(tmp_path: Path) -> None:
    rec = _record(review_status="crew_approved", crew_approved_at=T0, reviewed_head_sha="head-1")
    note_repair_pushed(rec, new_head_sha="head-2")
    assert rec.reviewed_head_sha is None
    assert rec.review_status == "not_started"
    assert rec.crew_approved_at is None
    assert rec.reviewers == []
