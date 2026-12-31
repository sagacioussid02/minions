"""The operator's cohort-wide daily cap (launch mode, task 7b)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.budget import BudgetBreachError, assert_can_run_engineer, evaluate
from minions.launch import operator_cap as oc
from minions.models.manifest import load_active_manifests

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_LAUNCH", "on")
    monkeypatch.delenv(oc.USD_ENV, raising=False)
    monkeypatch.delenv(oc.MINUTES_ENV, raising=False)
    oc._cache.update(at=0.0, key=None, status=None)


def _manifest(**over: Any) -> Any:
    base = next(iter(load_active_manifests(REPO_ROOT / "projects").values()))
    return base.model_copy(
        update={"tenant_id": "t1", "launch_eligible": True, "monthly_budget_usd": 1000.0, **over}
    )


def _decisions(m: Any, n: int) -> list[Any]:
    from types import SimpleNamespace

    return [
        SimpleNamespace(
            project=m.name,
            tenant_id=m.tenant_id,
            sprint_number=i + 1,
            status="approved",
            summary="",
        )
        for i in range(n)
    ]


def test_caps_read_positive_numbers_only() -> None:
    assert oc.caps({}) == (None, None)
    assert oc.caps({oc.USD_ENV: "25", oc.MINUTES_ENV: "300"}) == (25.0, 300.0)


def test_a_set_but_invalid_cap_is_an_error_not_a_silent_disable() -> None:
    # Audit Finding 4(b): "abc"/"0"/"-3" used to parse to None — the same
    # value as "not set" — so a typo silently removed the cap.
    for raw in ("abc", "0", "-3"):
        with pytest.raises(oc.CapConfigError):
            oc.caps({oc.USD_ENV: raw})
    s = oc.status(NOW, env={oc.USD_ENV: "abc"}, use_cache=False)
    assert s.reached and s.config_error is not None and "not a number" in s.config_error
    assert oc.pause_reason(NOW, env={oc.USD_ENV: "abc"}) is not None


def test_a_non_finite_cap_is_rejected() -> None:
    # Audit Finding 4(c): float("inf") passed the old `n > 0` check, so an
    # infinite cap was accepted and could never be reached.
    for raw in ("inf", "-inf", "Infinity", "nan"):
        with pytest.raises(oc.CapConfigError):
            oc.caps({oc.USD_ENV: raw})
    s = oc.evaluate_cap(oc.DayTotals(1e12, 0), day="d", usd_cap=float("inf"), minutes_cap=None)
    assert s.reached and s.config_error is not None and "finite" in s.config_error


def test_actions_minutes_are_runs_summed_and_rounded_up() -> None:
    rows = [("r1", 30.0), ("r1", 45.0), ("r2", 5.0), ("r3", 0.0)]
    # r1 = 75s -> 2 min, r2 = 5s -> 1 min, r3 -> 1 min (billed per started minute)
    assert oc.actions_minutes_from_jobs(rows) == 4
    assert oc.actions_minutes_from_jobs([]) == 0


def test_status_under_and_over_each_cap() -> None:
    under = oc.evaluate_cap(oc.DayTotals(9.99, 99), day="d", usd_cap=10.0, minutes_cap=100.0)
    assert not under.reached and under.enforced
    usd = oc.evaluate_cap(oc.DayTotals(10.0, 0), day="d", usd_cap=10.0, minutes_cap=None)
    assert usd.reached and "LLM cap" in usd.reasons[0]
    mins = oc.evaluate_cap(oc.DayTotals(0.0, 100), day="d", usd_cap=None, minutes_cap=100.0)
    assert mins.reached and "estimated" in mins.reasons[0]
    both = oc.evaluate_cap(oc.DayTotals(11.0, 200), day="d", usd_cap=10.0, minutes_cap=100.0)
    assert len(both.reasons) == 2


def test_no_cap_set_fails_closed_and_nothing_is_read() -> None:
    # Audit Finding 4(a): an unset cap used to mean silently unlimited, even
    # with arbitrary spend. Now launch work holds, with the reason visible.
    def boom(_since: datetime) -> oc.DayTotals:
        raise AssertionError("must not read when no cap is set")

    s = oc.status(NOW, reader=boom, env={}, use_cache=False)
    assert s.enforced and s.reached and s.config_error is not None
    assert "no operator daily cap set" in s.config_error
    assert "no operator daily cap set" in s.line() and "paused" in s.line()
    assert oc.pause_reason(NOW, env={}) is not None


def test_pause_reason_reads_fresh_totals_not_the_display_cache() -> None:
    # Audit Finding 4(d): pause_reason used the 60s status cache, so spend
    # crossing the cap stayed invisible to enforcement for up to a minute.
    calls = {"n": 0}

    def reader(_since: datetime) -> oc.DayTotals:
        calls["n"] += 1
        return oc.DayTotals(1.0 if calls["n"] == 1 else 999.0, 0)

    env = {oc.USD_ENV: "10"}
    cached = oc.status(NOW, reader=reader, env=env)  # display path: caches "under"
    assert not cached.reached and calls["n"] == 1
    assert oc.status(NOW, reader=reader, env=env).llm_usd == 1.0  # cache still serves display
    reason = oc.pause_reason(NOW, reader=reader, env=env)
    assert reason is not None and "daily LLM cap is reached" in reason and calls["n"] == 2


def test_an_unreadable_total_holds_launch_and_says_why() -> None:
    def broken(_since: datetime) -> oc.DayTotals:
        raise RuntimeError("db down")

    s = oc.status(NOW, reader=broken, env={oc.USD_ENV: "10"}, use_cache=False)
    assert s.reached and "could not be read" in s.reasons[0] and s.error == "RuntimeError"


def test_status_reads_from_the_start_of_the_utc_day() -> None:
    seen: list[datetime] = []

    def reader(since: datetime) -> oc.DayTotals:
        seen.append(since)
        return oc.DayTotals(1.0, 1)

    oc.status(NOW, reader=reader, env={oc.USD_ENV: "10"}, use_cache=False)
    assert seen == [datetime(2026, 12, 20, tzinfo=UTC)]


def test_the_cap_pauses_launch_projects_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(oc.USD_ENV, "10")
    monkeypatch.setattr(oc, "read_day_totals", lambda _s: oc.DayTotals(12.0, 0))
    launch = _manifest()
    st = evaluate(
        launch, now=NOW, decisions=_decisions(launch, 1), cost_log_path=Path("/nonexistent")
    )
    assert st.state == "breach" and st.operator_hold and "daily LLM cap" in st.operator_hold
    with pytest.raises(BudgetBreachError) as e:
        assert_can_run_engineer(st)
    assert "paused" in str(e.value) and "UTC day" in str(e.value)
    # The same tenant's project that is not in launch is untouched.
    plain = evaluate(
        _manifest(launch_eligible=False),
        now=NOW,
        decisions=[],
        cost_log_path=Path("/nonexistent"),
    )
    assert plain.state == "ok" and plain.operator_hold is None
    # So is a launch project once launch is over (three sprints approved).
    over = evaluate(
        launch, now=NOW, decisions=_decisions(launch, 3), cost_log_path=Path("/nonexistent")
    )
    assert over.operator_hold is None


def test_under_the_cap_launch_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(oc.USD_ENV, "10")
    monkeypatch.setattr(oc, "read_day_totals", lambda _s: oc.DayTotals(2.0, 0))
    m = _manifest()
    st = evaluate(m, now=NOW, decisions=_decisions(m, 0), cost_log_path=Path("/nonexistent"))
    assert st.state == "ok" and st.operator_hold is None


def test_the_operator_is_told_once_a_day() -> None:
    reached = oc.evaluate_cap(
        oc.DayTotals(11.0, 0), day="2026-12-20", usd_cap=10.0, minutes_cap=None
    )
    log: list[Any] = []
    sent: list[tuple[str, str]] = []
    kw: dict[str, Any] = {
        "read": lambda: list(log),
        "write": log.append,
        "send": lambda subject, body: sent.append((subject, body)),
        "now": NOW,
    }
    assert oc.announce(reached, **kw) is True
    assert oc.announce(reached, **kw) is False  # once
    assert len(log) == 1 and len(sent) == 1
    e = log[0]
    assert e.event == "operator_cap_reached" and e.tenant_id is None
    assert e.extra["emailed"] is True and "daily LLM cap" in e.extra["summary"]
    assert "not paused" in sent[0][1]
    # Next day it can announce again.
    tomorrow = oc.evaluate_cap(
        oc.DayTotals(11.0, 0), day="2026-12-21", usd_cap=10.0, minutes_cap=None
    )
    assert oc.announce(tomorrow, **kw) is True


def test_an_unsendable_email_is_recorded_not_hidden() -> None:
    reached = oc.evaluate_cap(
        oc.DayTotals(11.0, 0), day="2026-12-20", usd_cap=10.0, minutes_cap=None
    )
    log: list[Any] = []

    def no_mail(_s: str, _b: str) -> None:
        raise RuntimeError("gmail not configured")

    assert oc.announce(reached, read=list, write=log.append, send=no_mail, now=NOW) is True
    assert log[0].extra["emailed"] is False


def test_nothing_is_announced_under_the_cap() -> None:
    ok = oc.evaluate_cap(oc.DayTotals(1.0, 0), day="d", usd_cap=10.0, minutes_cap=None)
    assert oc.announce(ok, read=list, write=lambda _e: None, send=lambda *_a: None) is False


def test_autonomy_gate_9_follows_the_budget_and_fails_when_unreadable() -> None:
    from minions.autonomy.gates import GateInputs
    from minions.autonomy.gates import evaluate as gate_eval

    base: dict[str, Any] = {
        "mode": "shadow",
        "planner_risk": "low",
        "files": None,
        "head_sha": "a",
        "reviewed_head_sha": "a",
        "reviewers_approved": True,
        "ci_conclusion": "success",
        "labels": [],
        "owner_must_merge": False,
    }

    def gate(budget_ok: bool | None) -> Any:
        v = gate_eval(GateInputs(budget_ok=budget_ok, **base))
        return next(g for g in v.gates if g.name == "budget")

    assert gate(True).passed is True
    assert gate(False).passed is False
    assert gate(None).passed is False and "could not be read" in gate(None).detail
