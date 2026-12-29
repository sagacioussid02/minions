"""Tests for src/minions/activity.py."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions import activity
from minions.activity import (
    RUNNING_WINDOW_SECONDS,
    ActivityEntry,
    append,
    crew_run,
    history_for_role,
    is_role_running,
    read_log,
    running_now,
    set_log_path,
)


@pytest.fixture(autouse=True)
def _isolated_log(tmp_path: Path) -> Path:
    p = tmp_path / "activity.jsonl"
    set_log_path(p)
    yield p
    activity._log_path_override = None


def _entry(**kwargs):
    base = {
        "timestamp": datetime.now(tz=UTC),
        "event": "crew_started",
        "run_id": "r1",
        "crew": "planning",
        "project": "p",
        "decision_id": "",
        "agents": ("manager",),
    }
    base.update(kwargs)
    return ActivityEntry(**base)


# ---- read/write -------------------------------------------------------------


def test_append_and_read_round_trip() -> None:
    e = _entry(
        crew="engineer",
        agents=("engineer", "tech_team_lead"),
        tenant_id="tenant-a",
    )
    append(e)
    out = read_log()
    assert len(out) == 1
    assert out[0].crew == "engineer"
    assert out[0].agents == ("engineer", "tech_team_lead")
    assert out[0].tenant_id == "tenant-a"


def test_read_log_skips_malformed() -> None:
    p = activity.get_log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("not json\n" + str({"event": "crew_started"}) + "\n")
    assert read_log() == []


# ---- running_now ------------------------------------------------------------


def test_running_now_includes_unclosed_starts() -> None:
    append(_entry(run_id="r1"))
    assert len(running_now()) == 1


def test_running_now_excludes_finished_runs() -> None:
    now = datetime.now(tz=UTC)
    append(_entry(run_id="r1", timestamp=now - timedelta(seconds=10)))
    append(_entry(run_id="r1", event="crew_finished", timestamp=now))
    assert running_now() == []


def test_running_now_excludes_failed_runs() -> None:
    now = datetime.now(tz=UTC)
    append(_entry(run_id="r1", timestamp=now - timedelta(seconds=10)))
    append(_entry(run_id="r1", event="crew_failed", timestamp=now))
    assert running_now() == []


def test_running_now_skips_expired_starts() -> None:
    """Stale starts (older than the window) shouldn't paint the dashboard."""
    expired = datetime.now(tz=UTC) - timedelta(seconds=RUNNING_WINDOW_SECONDS + 60)
    append(_entry(run_id="r1", timestamp=expired))
    assert running_now() == []


# ---- is_role_running --------------------------------------------------------


def test_is_role_running_matches_project_and_role() -> None:
    append(_entry(run_id="r1", project="demo_five", agents=("engineer",)))
    assert is_role_running("demo_five", "engineer") is True
    assert is_role_running("demo_five", "manager") is False
    assert is_role_running("demo", "engineer") is False


# ---- history_for_role -------------------------------------------------------


def test_history_for_role_returns_newest_first() -> None:
    now = datetime.now(tz=UTC)
    append(
        _entry(run_id="r0", project="p", agents=("manager",), timestamp=now - timedelta(hours=2))
    )
    append(
        _entry(run_id="r1", project="p", agents=("manager",), timestamp=now - timedelta(hours=1))
    )
    append(_entry(run_id="r2", project="p", agents=("engineer",), timestamp=now))

    history = history_for_role("p", "manager")
    assert len(history) == 2
    assert history[0].run_id == "r1"  # newest first


def test_history_for_role_respects_limit() -> None:
    now = datetime.now(tz=UTC)
    for i in range(30):
        append(_entry(run_id=f"r{i}", timestamp=now - timedelta(minutes=i)))
    assert len(history_for_role("p", "manager", limit=5)) == 5


# ---- crew_run context manager ----------------------------------------------


def test_crew_run_emits_start_and_finish_on_success() -> None:
    with crew_run(crew="planning", project="p", agents=["manager"]) as run_id:
        assert run_id  # uuid hex
    log = read_log()
    assert [e.event for e in log] == ["crew_started", "crew_finished"]
    assert log[0].run_id == log[1].run_id


def test_crew_run_emits_start_and_failed_on_exception() -> None:
    with pytest.raises(RuntimeError, match="boom"):
        with crew_run(crew="planning", project="p", agents=["manager"]):
            raise RuntimeError("boom")
    log = read_log()
    assert [e.event for e in log] == ["crew_started", "crew_failed"]
    assert log[1].error == "boom"


def test_crew_run_with_decision_id() -> None:
    with crew_run(crew="engineer", project="p", agents=["engineer"], decision_id="dec-1"):
        pass
    log = read_log()
    assert log[0].decision_id == "dec-1"
    assert log[1].decision_id == "dec-1"


def test_crew_run_yields_unique_ids() -> None:
    with crew_run(crew="planning", project="p", agents=["manager"]) as id1:
        pass
    with crew_run(crew="planning", project="p", agents=["manager"]) as id2:
        pass
    assert id1 != id2


class _FakeCursor:
    def __init__(self, sink: list[tuple[str, tuple]]) -> None:
        self._sink = sink

    def execute(self, sql: str, params: tuple) -> None:
        self._sink.append((sql, params))

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *_exc) -> None:
        return None


class _FakeConn:
    def __init__(self, sink: list[tuple[str, tuple]]) -> None:
        self._sink = sink

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._sink)

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *_exc) -> None:
        return None


def test_pg_append_includes_tenant_id_column_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tenant entries get tenant_id explicitly inserted; founder entries omit
    the column entirely so the DB's own DEFAULT (-> founder tenant) applies."""
    sink: list[tuple[str, tuple]] = []

    from contextlib import contextmanager

    @contextmanager
    def _fake_connect():
        yield _FakeConn(sink)

    import minions.db.connection as db_conn

    monkeypatch.setattr(db_conn, "connect", _fake_connect)
    import minions.activity as activity_mod

    tenant_entry = _entry(tenant_id="11111111-1111-1111-1111-111111111111")
    activity_mod._pg_append(tenant_entry)
    sql, params = sink[-1]
    assert "tenant_id" in sql
    assert params[-1] == "11111111-1111-1111-1111-111111111111"

    founder_entry = _entry()
    activity_mod._pg_append(founder_entry)
    sql, params = sink[-1]
    assert "tenant_id" not in sql


def test_pg_read_log_preserves_tenant_id(monkeypatch: pytest.MonkeyPatch) -> None:
    timestamp = datetime.now(tz=UTC)
    queries: list[str] = []
    row = (
        timestamp,
        "ritual_missed",
        "missed-run",
        "cadence_watch",
        "alpha",
        None,
        {"agents": []},
        None,
        "tenant-a",
    )

    class ReadCursor:
        def execute(self, sql: str) -> None:
            queries.append(sql)

        def fetchall(self) -> list[tuple]:
            return [row]

        def __enter__(self) -> ReadCursor:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    class ReadConn:
        def cursor(self) -> ReadCursor:
            return ReadCursor()

        def __enter__(self) -> ReadConn:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    from contextlib import contextmanager

    @contextmanager
    def fake_connect():
        yield ReadConn()

    import minions.db.connection as db_conn

    monkeypatch.setattr(db_conn, "connect", fake_connect)
    entries = activity._pg_read_log()

    assert "tenant_id" in queries[0]
    assert entries[0].tenant_id == "tenant-a"


# ---- Postgres failure path + the enforcement guard (RCA-2 R5) ---------------


def _break_pg(monkeypatch: pytest.MonkeyPatch) -> None:
    """Select the Postgres path with every PG op raising (transient DB error)."""
    monkeypatch.setattr(activity, "_use_postgres", lambda: True)

    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("pg connection reset")

    monkeypatch.setattr(activity, "_pg_append", _boom)
    monkeypatch.setattr(activity, "_pg_read_log", _boom)
    monkeypatch.setattr(activity, "_pg_read_events", _boom)


def test_pg_failure_falls_back_to_jsonl_when_enforcement_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Observe mode: a PG error still diverts to JSONL — the guard only
    logs, so behavior is unchanged until the flip."""
    _break_pg(monkeypatch)
    append(_entry())
    out = read_log()
    assert [x.run_id for x in out] == ["r1"]
    events = activity.read_events(["crew_started"])
    assert [x.run_id for x in events] == ["r1"]


def test_pg_failure_raises_when_enforcement_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforcement on: the exception-path JSONL fallback is refused loudly
    (StoreUnavailableError) on all three paths — append, read_events,
    read_log — instead of silently diverting to a per-process file."""
    from minions.db.enforcement import StoreUnavailableError, reset_enforcement

    _break_pg(monkeypatch)
    monkeypatch.setenv("MINIONS_ENFORCE_SOURCE_OF_TRUTH", "1")
    reset_enforcement()
    try:
        with pytest.raises(StoreUnavailableError):
            append(_entry())
        with pytest.raises(StoreUnavailableError):
            read_log()
        with pytest.raises(StoreUnavailableError):
            activity.read_events(["crew_started"])
    finally:
        # Remove the env var BEFORE the last cache reset, or the next
        # enforcement_enabled() call re-caches True and poisons later tests.
        monkeypatch.delenv("MINIONS_ENFORCE_SOURCE_OF_TRUTH", raising=False)
        reset_enforcement()
    # The refused append never reached the JSONL file either.
    assert read_log() == []
