"""beta-startup-lifecycle task 4: the one transition table and resumption (S-3).

The store half of resumption (same operation, new attempt, receipts kept)
is in tests/test_startup_records.py; this file covers the table and the
triggers, plus one end-to-end walk through the JSON store.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

import pytest

from minions.startup.model import StartupRecord
from minions.startup.store import StartupStore
from minions.startup.transitions import (
    ALPHA_INTENT_TYPE,
    BetaResult,
    BetaResultKind,
    Trigger,
    beta_transition,
    may_reopen,
)

T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
NOW = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
LEASE = timedelta(minutes=10)


def rec(status: str, block_kind: str | None = None) -> StartupRecord:
    return StartupRecord(
        tenant_id=T,
        project_id=P,
        generation=1,
        status=status,
        block_kind=block_kind,  # type: ignore[arg-type]
    )


def test_every_result_is_decided_and_none_queues_planning() -> None:
    """No row falls through to planning: the only successor is one Alpha intent."""
    for kind in get_args(BetaResultKind):
        t = beta_transition(BetaResult(kind=kind))
        assert t.action in ("commit", "retry", "nothing")
        if t.outcome is not None and t.outcome.successor_receipt is not None:
            assert t.outcome.successor_receipt["type"] == ALPHA_INTENT_TYPE
        if t.outcome is not None and t.outcome.status in ("blocked", "failed"):
            assert t.outcome.successor_receipt is None
            assert t.outcome.reason


def test_verified_commits_a_baseline_and_one_full_alpha_intent() -> None:
    t = beta_transition(BetaResult(kind="verified", baseline_ref="b1", repo_sha="abc"))
    assert t.action == "commit" and t.outcome is not None
    assert (t.outcome.status, t.outcome.baseline_ref) == ("verified", "b1")
    assert t.outcome.successor_receipt == {"type": ALPHA_INTENT_TYPE, "mode": "full"}


def test_partial_limits_alpha_to_the_named_gaps() -> None:
    t = beta_transition(BetaResult(kind="partial", gaps=("ci", "deploys"), baseline_ref="b1"))
    assert t.outcome is not None and t.outcome.status == "partial"
    assert t.outcome.successor_receipt == {
        "type": ALPHA_INTENT_TYPE,
        "mode": "verify_gaps",
        "gaps": ["ci", "deploys"],
    }
    untrusted = beta_transition(BetaResult(kind="partial", identity_trusted=False))
    assert untrusted.outcome is not None and untrusted.outcome.status == "blocked"


def test_empty_repository_gets_a_read_only_direction_intent() -> None:
    """Scenario: Empty repository."""
    t = beta_transition(BetaResult(kind="empty_repository", baseline_ref="b0"))
    assert t.outcome is not None
    assert (t.outcome.status, t.outcome.repo_sha) == ("verified", "empty")
    assert t.outcome.successor_receipt is not None
    assert t.outcome.successor_receipt["mode"] == "direction_readonly"
    assert t.outcome.successor_receipt["bootstrap_write"] is False


def test_machinery_and_token_retry_then_block() -> None:
    assert beta_transition(BetaResult(kind="machinery_error", attempts_left=True)).action == "retry"
    last = beta_transition(BetaResult(kind="machinery_error"))
    assert last.outcome is not None and last.outcome.block_kind == "machinery"
    assert (
        beta_transition(BetaResult(kind="token_unavailable", attempts_left=True)).action == "retry"
    )
    tok = beta_transition(BetaResult(kind="token_unavailable"))
    assert tok.outcome is not None and tok.outcome.block_kind == "auth_transient"


@pytest.mark.parametrize("kind", ["grant_revoked", "repo_not_in_installation", "identity_mismatch"])
def test_a_lost_grant_blocks_and_never_falls_back_to_a_public_clone(kind: BetaResultKind) -> None:
    """Scenario: Revoked grant on a public repository."""
    t = beta_transition(BetaResult(kind=kind))
    assert t.outcome is not None and (t.outcome.status, t.outcome.block_kind) == (
        "blocked",
        "grant",
    )
    assert t.outcome.baseline_ref is None


def test_grounding_failure_fails_with_its_reason() -> None:
    """Scenario: Grounding failure."""
    t = beta_transition(BetaResult(kind="grounding_failure", reason="3 citations missing"))
    assert t.outcome is not None and (t.outcome.status, t.outcome.reason) == (
        "failed",
        "3 citations missing",
    )


@pytest.mark.parametrize("kind", ["dry_run", "stale_token", "superseded"])
def test_dry_run_stale_and_superseded_change_nothing(kind: BetaResultKind) -> None:
    """Scenario: Stale result."""
    t = beta_transition(BetaResult(kind=kind, baseline_ref="b1"))
    assert t.action == "nothing" and t.outcome is None


# ---- Resumption triggers ----------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind", "opens", "stays"),
    [
        ("blocked", "grant", "grant_restored", "headroom_raised"),
        ("blocked", "budget", "headroom_raised", "grant_restored"),
        ("blocked", "auth_transient", "token_available", "owner_retry"),
        ("blocked", "machinery", "reconcile", "grant_restored"),
        ("failed", None, "owner_retry", "reconcile"),
    ],
)
def test_each_stop_reopens_only_on_its_own_trigger(
    status: str, kind: str | None, opens: Trigger, stays: Trigger
) -> None:
    """Scenarios: Grant restored; Budget raised."""
    assert may_reopen(rec(status, kind), opens) is True
    assert may_reopen(rec(status, kind), stays) is False


def test_nothing_reopens_a_running_or_finished_generation() -> None:
    for status in ("awaiting_completion", "queued", "running", "verified", "partial", "superseded"):
        for trigger in get_args(Trigger):
            assert may_reopen(rec(status), trigger) is False


def test_grant_restored_resumes_the_same_operation_end_to_end(tmp_path: Path) -> None:
    """Scenario: Grant restored, walked through the store."""
    store = StartupStore(tmp_path / "s.json")
    store.ensure_record(T, P, 1)
    op, _ = store.open_operation(T, P, 1, "beta")
    first = store.claim(op.id, now=NOW, lease=LEASE)
    assert first is not None
    t = beta_transition(BetaResult(kind="grant_revoked"))
    assert t.outcome is not None
    assert store.finish(op.id, first.attempt_token or "", t.outcome, now=NOW)
    stopped = store.get_record(T, P, 1)
    assert stopped is not None and not may_reopen(stopped, "headroom_raised")
    assert may_reopen(stopped, "grant_restored")
    assert store.reopen(op.id, now=NOW + timedelta(hours=1)) is not None
    second = store.claim(op.id, now=NOW + timedelta(hours=1), lease=LEASE)
    assert second is not None and second.id == op.id and second.attempt == 2
    done = beta_transition(BetaResult(kind="verified", baseline_ref="b1"))
    assert done.outcome is not None
    assert store.finish(
        op.id, second.attempt_token or "", done.outcome, now=NOW + timedelta(hours=1)
    )
    final = store.get_record(T, P, 1)
    assert final is not None and final.status == "verified" and final.successor_receipt


def test_duplicate_completion_after_release_changes_nothing(tmp_path: Path) -> None:
    """Scenario: Duplicate completion after release."""
    store = StartupStore(tmp_path / "s.json")
    store.ensure_record(T, P, 1)
    op, _ = store.open_operation(T, P, 1, "beta")
    c = store.claim(op.id, now=NOW, lease=LEASE)
    assert c is not None
    out = beta_transition(BetaResult(kind="verified", baseline_ref="b1")).outcome
    assert out is not None and store.finish(op.id, c.attempt_token or "", out, now=NOW)
    again, created = store.open_operation(T, P, 1, "beta")
    assert created is False and again.committed
    assert store.claim(op.id, now=NOW + timedelta(hours=2), lease=LEASE) is None
