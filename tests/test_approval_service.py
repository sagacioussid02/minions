import pytest

from minions.approval.service import NotificationError, resolve, submit_for_approval
from minions.approval.store import DecisionStore
from minions.models.decision import Decision, DecisionStatus, DecisionType


class _RecordingNotifier:
    def __init__(self) -> None:
        self.requests: list[Decision] = []
        self.resolutions: list[Decision] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.requests.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        self.resolutions.append(decision)


def _make_decision() -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="Sprint test",
        rationale="for unit test",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
    )


def test_submit_persists_and_notifies(tmp_path):
    store = DecisionStore(tmp_path / "d.json")
    notifier = _RecordingNotifier()
    d = _make_decision()
    submit_for_approval(d, store=store, notifier=notifier)
    assert store.get(d.id) is not None
    assert notifier.requests == [d]
    assert notifier.resolutions == []


def test_submit_reports_saved_decision_when_notification_fails(tmp_path):
    class FailingNotifier(_RecordingNotifier):
        def notify_approval_request(self, decision: Decision) -> None:
            raise ConnectionError("Connection unexpectedly closed")

    store = DecisionStore(tmp_path / "d.json")
    decision = _make_decision()
    slept: list[float] = []
    with pytest.raises(RuntimeError, match="was saved as pending, but notification failed") as exc:
        submit_for_approval(decision, store=store, notifier=FailingNotifier(), sleep=slept.append)
    assert str(decision.id) in str(exc.value)
    assert "Connection unexpectedly closed" in str(exc.value)
    stored = store.get(decision.id)
    assert stored.status is DecisionStatus.PENDING
    # #226: retried before giving up, and the failure is kept for HQ.
    assert slept == [2.0, 10.0]
    assert stored.notification_error == "ConnectionError: Connection unexpectedly closed"
    assert isinstance(exc.value, NotificationError)


def test_a_transient_notification_failure_is_retried_and_succeeds(tmp_path):
    class FlakyNotifier(_RecordingNotifier):
        calls = 0

        def notify_approval_request(self, decision: Decision) -> None:
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("Connection unexpectedly closed")
            super().notify_approval_request(decision)

    store = DecisionStore(tmp_path / "d.json")
    decision = _make_decision()
    notifier = FlakyNotifier()
    submit_for_approval(decision, store=store, notifier=notifier, sleep=lambda s: None)
    assert notifier.requests == [decision]
    assert store.get(decision.id).notification_error is None


def test_resolve_approve_updates_status_and_notifies(tmp_path):
    store = DecisionStore(tmp_path / "d.json")
    notifier = _RecordingNotifier()
    d = _make_decision()
    submit_for_approval(d, store=store, notifier=notifier)
    resolved = resolve(d.id, store=store, notifier=notifier, action="approve", reason="ok")
    assert resolved.status is DecisionStatus.APPROVED
    assert resolved.resolved_reason == "ok"
    assert len(notifier.resolutions) == 1


def test_resolve_reject_updates_status(tmp_path):
    store = DecisionStore(tmp_path / "d.json")
    notifier = _RecordingNotifier()
    d = _make_decision()
    submit_for_approval(d, store=store, notifier=notifier)
    resolved = resolve(d.id, store=store, notifier=notifier, action="reject", reason="no")
    assert resolved.status is DecisionStatus.REJECTED
    assert resolved.resolved_reason == "no"


def test_resolve_invalid_action_raises(tmp_path):
    store = DecisionStore(tmp_path / "d.json")
    notifier = _RecordingNotifier()
    d = _make_decision()
    submit_for_approval(d, store=store, notifier=notifier)
    try:
        resolve(d.id, store=store, notifier=notifier, action="merge")
    except ValueError as e:
        assert "approve" in str(e)
    else:
        raise AssertionError("expected ValueError")
