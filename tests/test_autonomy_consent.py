"""Autonomy consent, notifier proof and the gates that read them (task 8a)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from minions.activity import ActivityEntry
from minions.autonomy import consent as c
from minions.autonomy import notifier_check as nc
from minions.autonomy.gates import GateInputs, evaluate
from minions.models.manifest import load_active_manifests

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SRC = {"filename": "src/app.py", "additions": 5, "deletions": 1, "patch": "+x = 1"}
TEST = {"filename": "tests/test_app.py", "additions": 5, "deletions": 0, "patch": "+assert 1"}


def _m(**over: Any) -> Any:
    base = next(iter(load_active_manifests(REPO_ROOT / "projects").values()))
    return base.model_copy(update={"tenant_id": "t1", **over})


def test_consent_is_off_until_granted() -> None:
    m = _m()
    assert c.consent_state(m, NOW) == "none"
    assert c.notifier_proven(m) is False
    assert "never merges" in c.describe("none")


def test_grant_lasts_thirty_days_then_expires_and_asks_again() -> None:
    patch = c.grant_patch(NOW)
    assert patch["autonomy_paused"] is False
    m = _m(
        autonomy_consented_at=datetime.fromisoformat(patch["autonomy_consented_at"]),
        autonomy_expires_at=datetime.fromisoformat(patch["autonomy_expires_at"]),
    )
    assert c.consent_state(m, NOW + timedelta(days=29, hours=23)) == "active"
    assert c.consent_state(m, NOW + timedelta(days=30)) == "expired"
    assert "renew" in c.describe("expired")
    assert "30 days" in c.describe("active") and "low and medium" in c.describe("active")


def test_pause_and_withdraw() -> None:
    m = _m(
        autonomy_consented_at=NOW,
        autonomy_expires_at=NOW + timedelta(days=30),
        autonomy_paused=True,
    )
    assert c.consent_state(m, NOW) == "paused"
    withdrawn = _m(**c.withdraw_patch())
    assert c.consent_state(withdrawn, NOW) == "none"


def test_a_consent_with_no_expiry_is_treated_as_expired() -> None:
    assert c.consent_state(_m(autonomy_consented_at=NOW), NOW) == "expired"


def _inputs(**kw: Any) -> GateInputs:
    base: dict[str, Any] = {
        "mode": "shadow",
        "planner_risk": "low",
        "files": [SRC, TEST],
        "head_sha": "abc",
        "reviewed_head_sha": "abc",
        "reviewers_approved": True,
        "ci_conclusion": "success",
        "labels": [],
        "owner_must_merge": False,
        "budget_ok": True,
        "scope_mismatch": False,
        "merges_today": 0,
        "notify_failed": False,
    }
    base.update(kw)
    return GateInputs(**base)


def _gate(v: Any, name: str) -> Any:
    return next(g for g in v.gates if g.name == name)


def test_shadow_records_would_merge_whatever_the_consent_but_says_so() -> None:
    v = evaluate(_inputs(consent="none", notifier_verified=False))
    assert v.outcome == "would_merge"
    assert _gate(v, "autonomy").deferred and "consent none" in _gate(v, "autonomy").detail
    assert _gate(v, "notifier").deferred and "no test notification" in _gate(v, "notifier").detail


def test_a_real_merge_needs_active_consent_and_a_proven_notifier() -> None:
    ok = evaluate(_inputs(mode="on", consent="active", notifier_verified=True))
    assert ok.outcome == "merge" and ok.failed == []
    for kw, gate in [
        ({"consent": "none"}, "autonomy"),
        ({"consent": "expired"}, "autonomy"),
        ({"consent": "paused"}, "autonomy"),
        ({"notifier_verified": False}, "notifier"),
    ]:
        args: dict[str, Any] = {"mode": "on", "consent": "active", "notifier_verified": True}
        args.update(kw)
        v = evaluate(_inputs(**args))
        assert v.outcome == "left_for_owner", kw
        assert gate in [g.name for g in v.failed], kw


def test_unread_consent_or_notifier_blocks_a_real_merge() -> None:
    assert (
        evaluate(_inputs(mode="on", consent=None, notifier_verified=True)).outcome
        == "left_for_owner"
    )
    assert evaluate(_inputs(mode="on", consent="active", notifier_verified=None)).outcome == (
        "left_for_owner"
    )


def test_the_kill_switch_beats_consent() -> None:
    v = evaluate(_inputs(mode="off", consent="active", notifier_verified=True))
    assert v.outcome == "left_for_owner" and "kill switch" in _gate(v, "autonomy").detail


def test_a_test_is_pending_until_attempted() -> None:
    assert nc.pending(_m()) is False
    asked = _m(notifier_test_requested_at=NOW)
    assert nc.pending(asked) is True
    assert nc.pending(asked.model_copy(update={"notifier_test_attempted_at": NOW})) is False
    again = asked.model_copy(
        update={
            "notifier_test_attempted_at": NOW,
            "notifier_test_requested_at": NOW + timedelta(minutes=5),
        }
    )
    assert nc.pending(again) is True


def test_a_delivered_test_proves_the_notifier() -> None:
    sent: list[tuple[str, str]] = []
    saved: list[tuple[str, str, dict[str, Any]]] = []
    events: list[ActivityEntry] = []
    m = _m(notifier_test_requested_at=NOW)
    out = nc.run_test(
        m,
        send=lambda s, b: sent.append((s, b)),
        save=lambda t, n, p: saved.append((t, n, p)) or True,
        record=events.append,
        now=NOW,
    )
    assert out == "sent" and len(sent) == 1
    (tenant, name, patch) = saved[0]
    assert tenant == "t1" and name == m.name
    assert patch["notifier_verified_at"] == NOW.isoformat()
    assert patch["notifier_test_attempted_at"] == NOW.isoformat()
    assert events[0].event == "notifier_test" and events[0].extra["delivered"] is True
    assert events[0].tenant_id == "t1"


def test_a_failed_test_is_recorded_with_its_reason_and_proves_nothing() -> None:
    saved: list[dict[str, Any]] = []
    events: list[ActivityEntry] = []

    def broken(_s: str, _b: str) -> None:
        raise RuntimeError("smtp auth failed")

    out = nc.run_test(
        _m(notifier_test_requested_at=NOW),
        send=broken,
        save=lambda t, n, p: saved.append(p) or True,
        record=events.append,
        now=NOW,
    )
    assert out == "failed"
    assert "notifier_verified_at" not in saved[0] and "notifier_test_attempted_at" in saved[0]
    assert events[0].extra["delivered"] is False
    assert "smtp auth failed" in (events[0].error or "")
    assert "ask again" in events[0].extra["summary"]
