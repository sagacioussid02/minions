"""#518: clone-failure backoff for planning — cooldown, dedup, recovery.

Unit tests for the pure rules and the JSON store, plus sweep-level tests:
an unreadable repo is recorded once per distinct error, planning does not
re-attempt the clone while the project is in cooldown, and a successful
read clears the state.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.approval.store import DecisionStore
from minions.models.decision import Decision
from minions.repo_health.store import (
    CloneFailureState,
    CloneHealthStore,
    apply_failure,
    cooldown_for,
    error_signature,
    in_cooldown,
)
from minions.scheduled import run_weekly_planning

NOW = datetime(2026, 12, 18, 21, 41, tzinfo=UTC)
ERR = "RuntimeError: clone failed: repository not found"


# ---- the pure rules ----------------------------------------------------------


def test_cooldown_doubles_from_an_hour_and_caps_at_a_day() -> None:
    assert cooldown_for(1) == timedelta(hours=1)
    assert cooldown_for(2) == timedelta(hours=2)
    assert cooldown_for(3) == timedelta(hours=4)
    assert cooldown_for(4) == timedelta(hours=8)
    assert cooldown_for(5) == timedelta(hours=16)
    assert cooldown_for(6) == timedelta(hours=24)
    assert cooldown_for(12) == timedelta(hours=24)


def test_error_signature_normalizes_and_defaults() -> None:
    assert error_signature("a  b\n c ") == "a b c"
    assert error_signature(None) == "unknown error"
    assert error_signature("") == "unknown error"


def test_first_failure_records_and_starts_the_cooldown() -> None:
    state, record = apply_failure(None, tenant_id="", project="alpha", error=ERR, now=NOW)
    assert record is True
    assert state.failures == 1
    assert state.error_signature == error_signature(ERR)
    assert state.first_failed_at == NOW
    assert state.next_attempt_at == NOW + timedelta(hours=1)
    assert in_cooldown(state, NOW + timedelta(minutes=59)) is True
    assert in_cooldown(state, NOW + timedelta(hours=1)) is False
    assert in_cooldown(None, NOW) is False


def test_identical_repeat_records_nothing_and_doubles_the_cooldown() -> None:
    state, _ = apply_failure(None, tenant_id="", project="alpha", error=ERR, now=NOW)
    later = NOW + timedelta(hours=1)
    state2, record = apply_failure(state, tenant_id="", project="alpha", error=ERR, now=later)
    assert record is False
    assert state2.failures == 2
    assert state2.error_signature == state.error_signature
    assert state2.first_failed_at == NOW
    assert state2.next_attempt_at == later + timedelta(hours=2)


def test_changed_error_records_anew_but_the_count_keeps_growing() -> None:
    state, _ = apply_failure(None, tenant_id="", project="alpha", error=ERR, now=NOW)
    other = "RuntimeError: clone failed: authentication failed"
    state2, record = apply_failure(
        state, tenant_id="", project="alpha", error=other, now=NOW + timedelta(hours=1)
    )
    assert record is True
    assert state2.failures == 2  # not reset
    assert state2.error_signature == error_signature(other)
    assert state2.last_error == other


# ---- the JSON store ------------------------------------------------------------


def test_json_store_persists_dedups_and_clears(tmp_path: Path) -> None:
    path = tmp_path / "clone_health.json"
    store = CloneHealthStore(path)
    state, record = store.record_failure("", "alpha", ERR, now=NOW)
    assert record is True
    assert state.failures == 1

    # A fresh instance over the same file sees the state (it survives sweeps).
    store2 = CloneHealthStore(path)
    loaded = store2.get("", "alpha")
    assert loaded is not None
    assert loaded.failures == 1
    assert loaded.next_attempt_at == NOW + timedelta(hours=1)

    _, record2 = store2.record_failure("", "alpha", ERR, now=NOW + timedelta(hours=1))
    assert record2 is False
    after = store2.get("", "alpha")
    assert after is not None and after.failures == 2

    store2.clear("", "alpha")
    assert store2.get("", "alpha") is None
    assert store2.list_all() == []


def test_json_store_keys_state_per_tenant_and_project(tmp_path: Path) -> None:
    store = CloneHealthStore(tmp_path / "clone_health.json")
    store.record_failure("", "alpha", ERR, now=NOW)
    store.record_failure("tenant-1", "alpha", ERR, now=NOW)
    store.record_failure("tenant-1", "beta", ERR, now=NOW)
    assert len(store.list_all()) == 3
    store.clear("tenant-1", "alpha")
    assert store.get("", "alpha") is not None
    assert store.get("tenant-1", "alpha") is None
    assert store.get("tenant-1", "beta") is not None


# ---- the sweep -----------------------------------------------------------------


class _RecordingNotifier:
    def __init__(self) -> None:
        self.approval_requests: list[Decision] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.approval_requests.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        pass

    def notify_text(self, *, subject: str, body: str) -> None:
        pass


def _write_manifest(projects_dir: Path, name: str, source_path: Path) -> None:
    yaml_text = (
        f"name: {name}\n"
        "description: test fixture\n"
        "source:\n"
        "  kind: local\n"
        f"  path: {source_path}\n"
        "  default_branch: main\n"
        "weekly_budget_usd: 1.0\n"
        "monthly_budget_usd: 4.0\n"
        "owner: t@t\n"
    )
    (projects_dir / f"{name}.yaml").write_text(yaml_text)


def _unreadable_entries(log: Path) -> list[dict]:
    if not log.exists():
        return []
    out = []
    for line in log.read_text().splitlines():
        entry = json.loads(line)
        # ActivityEntry.to_dict flattens `extra` into the top level.
        if entry["event"] == "sprint_skipped" and entry.get("reason") == "repo_unreadable":
            out.append(entry)
    return out


def _expire_cooldown(path: Path) -> None:
    """Rewind every stored next_attempt_at into the past (the file shape is
    the store's documented format)."""
    data = json.loads(path.read_text())
    for record in data.values():
        record["next_attempt_at"] = (NOW - timedelta(days=1)).isoformat()
    path.write_text(json.dumps(data))


@pytest.fixture
def one_project(tmp_path: Path) -> Path:
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()
    src = tmp_path / "alpha"
    src.mkdir()
    _write_manifest(projects_dir, "alpha", src)
    return projects_dir


def _run(projects_dir: Path, tmp_path: Path, store: CloneHealthStore, log: Path) -> object:
    return run_weekly_planning(
        projects_dir=projects_dir,
        store=DecisionStore(tmp_path / "decisions.json"),
        notifier=_RecordingNotifier(),
        dry_run=False,
        api_key="test",
        clone_health_store=store,
        activity_log_path=log,
    )


def test_sweep_records_once_then_backs_off_without_retrying(
    one_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.scheduled import weekly_planning as wp

    calls = 0

    def unreadable(*_a: object, **_k: object) -> object:
        nonlocal calls
        calls += 1
        raise RuntimeError("clone failed: repository not found")

    monkeypatch.setattr(wp, "build_profile", unreadable)
    store = CloneHealthStore(tmp_path / "clone_health.json")
    log = tmp_path / "activity.jsonl"

    report = _run(one_project, tmp_path, store, log)
    assert report.errored == 1
    assert "could not read the repo" in (report.outcomes[0].error or "")
    assert len(_unreadable_entries(log)) == 1
    assert calls == 1

    # Second sweep inside the cooldown: no clone attempt, no new entry,
    # and the outcome says the project is backing off, not newly failed.
    report2 = _run(one_project, tmp_path, store, log)
    assert report2.outcomes[0].status == "skipped"
    assert "backing off" in (report2.outcomes[0].error or "")
    assert calls == 1
    assert len(_unreadable_entries(log)) == 1


def test_sweep_after_cooldown_retries_but_identical_error_stays_unrecorded(
    one_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.scheduled import weekly_planning as wp

    calls = 0

    def unreadable(*_a: object, **_k: object) -> object:
        nonlocal calls
        calls += 1
        raise RuntimeError("clone failed: repository not found")

    monkeypatch.setattr(wp, "build_profile", unreadable)
    health_path = tmp_path / "clone_health.json"
    store = CloneHealthStore(health_path)
    log = tmp_path / "activity.jsonl"

    _run(one_project, tmp_path, store, log)
    _expire_cooldown(health_path)

    report = _run(one_project, tmp_path, store, log)
    assert report.errored == 1  # it did retry, and failed loudly as an outcome
    assert calls == 2
    assert len(_unreadable_entries(log)) == 1  # but Activity gained nothing
    state = store.get("", "alpha")
    assert state is not None and state.failures == 2

    # A *different* failure after the next cooldown is a new record.
    def unreadable_differently(*_a: object, **_k: object) -> object:
        raise RuntimeError("clone failed: authentication failed")

    monkeypatch.setattr(wp, "build_profile", unreadable_differently)
    _expire_cooldown(health_path)
    _run(one_project, tmp_path, store, log)
    assert len(_unreadable_entries(log)) == 2
    state = store.get("", "alpha")
    assert state is not None and state.failures == 3
    assert "authentication" in state.error_signature


def test_sweep_clears_the_state_when_the_repo_reads_again(
    one_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.scheduled import weekly_planning as wp
    from tests.test_plan_grounding import _profile

    def unreadable(*_a: object, **_k: object) -> object:
        raise RuntimeError("clone failed: repository not found")

    monkeypatch.setattr(wp, "build_profile", unreadable)
    health_path = tmp_path / "clone_health.json"
    store = CloneHealthStore(health_path)
    log = tmp_path / "activity.jsonl"

    _run(one_project, tmp_path, store, log)
    assert store.get("", "alpha") is not None
    _expire_cooldown(health_path)

    # The repo reads again; the crew itself runs in its dry-run form (the
    # offline path the existing sweep tests use).
    real_crew = wp.run_planning_crew
    monkeypatch.setattr(wp, "build_profile", lambda *_a, **_k: _profile(has_tests=True))
    monkeypatch.setattr(
        wp,
        "run_planning_crew",
        lambda *a, **k: real_crew(*a, **{**k, "dry_run": True}),
    )
    report = _run(one_project, tmp_path, store, log)
    assert report.submitted == 1
    assert store.get("", "alpha") is None

    # And the next failure is a first failure again: recorded, count from 1.
    monkeypatch.setattr(wp, "build_profile", unreadable)
    _run(one_project, tmp_path, store, log)
    assert len(_unreadable_entries(log)) == 2
    state = store.get("", "alpha")
    assert state is not None and state.failures == 1


def test_sweep_without_a_store_keeps_the_old_record_every_time_behavior(
    one_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.scheduled import weekly_planning as wp

    def unreadable(*_a: object, **_k: object) -> object:
        raise RuntimeError("clone failed: repository not found")

    monkeypatch.setattr(wp, "build_profile", unreadable)
    log = tmp_path / "activity.jsonl"
    for _ in range(2):
        report = run_weekly_planning(
            projects_dir=one_project,
            store=DecisionStore(tmp_path / "decisions.json"),
            notifier=_RecordingNotifier(),
            dry_run=False,
            api_key="test",
            activity_log_path=log,
        )
        assert report.errored == 1
    assert len(_unreadable_entries(log)) == 2


def test_state_model_round_trips() -> None:
    state, _ = apply_failure(None, tenant_id="t", project="p", error=ERR, now=NOW)
    clone = CloneFailureState.model_validate(state.model_dump(mode="json"))
    assert clone == state
