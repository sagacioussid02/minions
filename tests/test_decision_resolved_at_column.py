"""The resolved_at column is the approval time of record.

The web console approves by writing the ``resolved_at`` column (and the
payload's status), not the payload's ``resolved_at``. Read from the
payload alone, the sprint's window started at its creation, so
quantumanic Sprint 13, approved 17 hours after it was filed, was judged
"window ended" 36 minutes after approval (Dec 27)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from minions.approval.store_postgres import _decision_from_row
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.sprints.window import sprint_window

CREATED = datetime(2026, 12, 26, 22, 22, tzinfo=UTC)
APPROVED = datetime(2026, 12, 27, 15, 42, tzinfo=UTC)


def _decision(status: DecisionStatus) -> Decision:
    return Decision(
        project="quantumanic",
        type=DecisionType.FEATURE,
        summary="Sprint 13 proposal for quantumanic",
        rationale="r",
        diff_or_plan="p",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="manager@quantumanic",
        status=status,
        created_at=CREATED,
    )


def test_a_console_approval_takes_its_time_from_the_column() -> None:
    payload = _decision(DecisionStatus.APPROVED).model_dump(mode="json")
    assert payload["resolved_at"] is None
    d = _decision_from_row(payload, None, APPROVED)
    assert d.resolved_at == APPROVED
    window = sprint_window(d, 24)
    assert window.start == APPROVED
    assert window.end == APPROVED + timedelta(hours=24)


def test_the_column_wins_when_both_hold_a_time() -> None:
    # A console approval writes only the column; an older payload time
    # (from an earlier resolution) must not shadow it.
    d0 = _decision(DecisionStatus.APPROVED)
    d0.resolved_at = APPROVED
    later = APPROVED + timedelta(hours=1)
    d = _decision_from_row(d0.model_dump(mode="json"), None, later)
    assert d.resolved_at == later


def test_equal_times_read_the_same() -> None:
    # What Python's own save produces: payload and column hold one value.
    d0 = _decision(DecisionStatus.APPROVED)
    d0.resolved_at = APPROVED
    d = _decision_from_row(d0.model_dump(mode="json"), None, APPROVED)
    assert d.resolved_at == APPROVED


def test_payload_time_stands_when_the_column_is_empty() -> None:
    d0 = _decision(DecisionStatus.APPROVED)
    d0.resolved_at = APPROVED
    d = _decision_from_row(d0.model_dump(mode="json"), None, None)
    assert d.resolved_at == APPROVED


def test_a_pending_decision_stays_unresolved() -> None:
    payload = _decision(DecisionStatus.PENDING).model_dump(mode="json")
    d = _decision_from_row(payload, None, APPROVED)
    assert d.resolved_at is None


def test_old_two_column_rows_still_read() -> None:
    payload = _decision(DecisionStatus.APPROVED).model_dump(mode="json")
    assert _decision_from_row(payload, None).resolved_at is None
