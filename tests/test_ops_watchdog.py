"""Watching the watcher (self-healing-ops D1b): the watchdog's decisions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.incidents.watchdog import (
    Health,
    Outage,
    compose,
    problems,
    run_watchdog,
    step,
)
from minions.notify.operator import OWNER_ENV, operator_email

NOW = datetime(2026, 12, 10, 20, 0, tzinfo=UTC)


def _health(
    *,
    run: timedelta | None = timedelta(minutes=5),
    ok: timedelta | None = timedelta(minutes=5),
    error: str | None = None,
    unclaimed: timedelta | None = None,
    count: int = 0,
) -> Health:
    return Health(
        sweep_last_run=NOW - run if run is not None else None,
        sweep_last_ok=NOW - ok if ok is not None else None,
        sweep_error=error,
        oldest_unclaimed=NOW - unclaimed if unclaimed is not None else None,
        unclaimed_count=count,
    )


def test_healthy_platform_has_no_problems() -> None:
    assert problems(_health(), NOW) == []


def test_due_jobs_under_the_threshold_are_fine() -> None:
    assert problems(_health(unclaimed=timedelta(minutes=20), count=3), NOW) == []


def test_sweep_that_stopped_running_is_reported() -> None:
    found = problems(_health(run=timedelta(hours=2), ok=timedelta(hours=2)), NOW)
    assert len(found) == 1
    assert "hasn't run for 2 h" in found[0]
    assert "dispatcher may have stopped" in found[0]


def test_sweep_that_runs_but_fails_is_reported_with_its_error() -> None:
    found = problems(
        _health(run=timedelta(minutes=4), ok=timedelta(hours=3), error="KeyError: 'x'"), NOW
    )
    assert found == ["the incident sweep runs but hasn't succeeded for 3 h: KeyError: 'x'"]


def test_sweep_that_never_succeeded() -> None:
    found = problems(_health(run=timedelta(minutes=4), ok=None, error="boom"), NOW)
    assert found == ["the incident sweep runs but hasn't succeeded for ever: boom"]


def test_missing_heartbeat_is_reported() -> None:
    assert problems(_health(run=None, ok=None), NOW) == [
        "the incident sweep has never recorded a run"
    ]


def test_stuck_queue_is_reported() -> None:
    found = problems(_health(unclaimed=timedelta(minutes=45), count=7), NOW)
    assert found == [
        "7 due job(s) unclaimed, the oldest for 45 min: no worker is draining the queue"
    ]


def test_one_email_when_an_outage_starts_and_one_when_it_ends() -> None:
    sent: list[str] = []
    saved: list[Outage | None] = []
    state: Outage | None = None

    def notify(subject: str, body: str) -> None:
        sent.append(subject)

    def save(o: Outage | None) -> None:
        nonlocal state
        saved.append(o)
        state = o

    down = _health(run=timedelta(hours=1), ok=timedelta(hours=1))
    for hour in range(4):  # four hourly checks during one outage
        run_watchdog(down, state, NOW + timedelta(hours=hour), notify, save)
    assert sent == ["[minions] Ops watchdog: background work has stopped"]
    assert state is not None and state.started_at == NOW

    later = NOW + timedelta(hours=5)
    up = Health(later, later, None, None, 0)
    assert run_watchdog(up, state, later, notify, save) == "ended"
    assert run_watchdog(up, state, later + timedelta(minutes=10), notify, save) is None
    assert sent[-1] == "[minions] Ops watchdog: background work is running again"
    assert len(sent) == 2
    assert state is None


def test_failed_email_is_retried_next_check() -> None:
    saved: list[Outage | None] = []

    def broken(subject: str, body: str) -> None:
        raise RuntimeError("smtp down")

    down = _health(run=timedelta(hours=1), ok=timedelta(hours=1))
    with pytest.raises(RuntimeError):
        run_watchdog(down, None, NOW, broken, saved.append)
    assert saved == []  # nothing recorded, so the next check emails again
    sent: list[str] = []
    assert run_watchdog(down, None, NOW, lambda s, b: sent.append(s), saved.append) == "started"
    assert len(sent) == 1


def test_step_keeps_the_original_start_time() -> None:
    first = Outage(started_at=NOW - timedelta(hours=3), reason="queue stuck")
    new, event = step(first, ["anything"], NOW)
    assert new is first and event is None


def test_recovery_email_says_how_long_it_lasted() -> None:
    outage = Outage(started_at=NOW - timedelta(hours=3), reason="the sweep stopped")
    subject, body = compose("ended", outage, NOW, [])
    assert "running again" in subject
    assert "after 3 h" in body
    assert "the sweep stopped" in body


def test_operator_email_prefers_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = tmp_path / "portfolio.yaml"
    cfg.write_text("owner: someone@real.dev\n")
    monkeypatch.setenv(OWNER_ENV, "ops@real.dev")
    assert operator_email(cfg) == "ops@real.dev"


def test_operator_email_rejects_a_placeholder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(OWNER_ENV, raising=False)
    cfg = tmp_path / "portfolio.yaml"
    cfg.write_text("owner: operator@example.com\n")
    assert operator_email(cfg) is None


def test_operator_email_falls_back_to_portfolio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(OWNER_ENV, raising=False)
    cfg = tmp_path / "portfolio.yaml"
    cfg.write_text("owner: someone@real.dev\n")
    assert operator_email(cfg) == "someone@real.dev"


def test_recovery_email_states_the_start_in_utc() -> None:
    from zoneinfo import ZoneInfo

    local = datetime(2026, 12, 10, 5, 0, tzinfo=ZoneInfo("America/Denver"))  # 12:00 UTC
    _, body = compose("ended", Outage(started_at=local, reason="x"), NOW, [])
    assert "started 2026-12-10 12:00 UTC" in body


def test_gmail_without_an_address_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.incidents import watchdog

    monkeypatch.setenv("MINIONS_NOTIFIER", "gmail")
    monkeypatch.setenv("MINIONS_SECRET_GMAIL_APP_PASSWORD", "x")
    monkeypatch.delenv(OWNER_ENV, raising=False)
    monkeypatch.setattr("minions.notify.operator._portfolio_owner", lambda _p: "op@example.com")
    with pytest.raises(watchdog.NotConfiguredError, match="MINIONS_OWNER_EMAIL"):
        watchdog.operator_notify()
    monkeypatch.setattr(watchdog, "check", lambda *_a: pytest.fail("must not check"))
    assert watchdog.main() == 2


def test_console_mode_writes_to_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from minions.incidents import watchdog

    monkeypatch.delenv("MINIONS_NOTIFIER", raising=False)
    watchdog.operator_notify()("subject", "body\n")
    assert "subject" in capsys.readouterr().out
