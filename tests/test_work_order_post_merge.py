"""work-orders-plan-gate task 7: work-order checks re-run on main.

The post-deploy sweep visits merged crew runs whose task carries a work
order, re-evaluates the order's checks against main, and surfaces a
failure (or an unverifiable check, once a main test record exists)
through the sweep's Decision surfacing + an activity record. A pass is
recorded on the run's record; runs without work orders are untouched.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from minions import activity
from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.models.decision import Decision
from minions.models.manifest import Manifest
from minions.models.task import Task
from minions.scheduled import post_deploy_verify
from minions.scheduled.post_deploy_verify import run_post_deploy_verify

MERGE_SHA = "a" * 40
PROJECT = "demo"


class _RecordingNotifier:
    def __init__(self) -> None:
        self.requests: list[Decision] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.requests.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        pass

    def notify_text(self, *, subject: str, body: str) -> None:
        pass


class _FakeGitHub:
    """The slice of GitHubClient the work-order sweep reads."""

    def __init__(
        self,
        *,
        files: dict[str, str],
        check_runs: list[dict[str, Any]] | None = None,
        merge_sha: str = MERGE_SHA,
    ) -> None:
        self._files = files
        self._check_runs = check_runs or []
        self._merge_sha = merge_sha

    def __enter__(self) -> _FakeGitHub:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def list_files(self, *, branch: str) -> list[str]:
        return sorted(self._files)

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self._files.get(path)

    def get_pull_request(self, number: int) -> SimpleNamespace:
        return SimpleNamespace(number=number, merged=True, merge_commit_sha=self._merge_sha)

    def list_commit_check_runs(self, sha: str) -> list[dict[str, Any]]:
        assert sha == self._merge_sha
        return list(self._check_runs)


class _FakeRunsStore:
    def __init__(self, runs: list[EngineerRunRecord]) -> None:
        self.runs = {r.decision_id: r for r in runs}
        self.updates: list[EngineerRunRecord] = []

    def list_by_project(self, project: str) -> list[EngineerRunRecord]:
        return [r for r in self.runs.values() if r.project == project]

    def list_all(self) -> list[EngineerRunRecord]:
        return list(self.runs.values())

    def update(self, record: EngineerRunRecord) -> EngineerRunRecord:
        self.runs[record.decision_id] = record
        self.updates.append(record)
        return record


class _FakeTaskStore:
    def __init__(self, tasks: list[Task]) -> None:
        self._tasks = {str(t.id): t for t in tasks}

    def get(self, task_id: Any) -> Task | None:
        return self._tasks.get(str(task_id))


def _manifest() -> Manifest:
    return Manifest.model_validate(
        {
            "name": PROJECT,
            "description": "t",
            "source": {"kind": "github", "repo": "o/demo", "default_branch": "main"},
            "weekly_budget_usd": 1,
            "monthly_budget_usd": 4,
            "owner": "o@example.com",
            "deploy": {"target": "none"},
        }
    )


def _task(checks: list[dict[str, Any]] | None) -> Task:
    payload: dict[str, Any] = {}
    if checks is not None:
        payload["work_order"] = {
            "files": ["src/money.py"],
            "symbols": [],
            "adds_symbols": [],
            "checks": checks,
            "not_paths": [],
            "not_symbols": [],
        }
    return Task(
        decision_id=uuid4(),
        project=PROJECT,
        category="feature",
        title="add format_money",
        description="d",
        owner_role="engineer",
        payload=payload,
    )


def _run(task: Task) -> EngineerRunRecord:
    now = datetime.now(tz=UTC)
    return EngineerRunRecord(
        decision_id=str(uuid4()),
        task_id=str(task.id),
        project=PROJECT,
        completed_at=now,
        pr_url="https://github.com/o/demo/pull/7",
        pr_number=7,
        pr_state="merged",
        merged_at=now,
    )


@pytest.fixture
def activity_entries(monkeypatch: pytest.MonkeyPatch) -> list[activity.ActivityEntry]:
    entries: list[activity.ActivityEntry] = []
    monkeypatch.setattr(activity, "append", entries.append)
    return entries


def _sweep(
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runs: list[EngineerRunRecord],
    tasks: list[Task],
    github: _FakeGitHub,
) -> tuple[post_deploy_verify.DeploymentSweepReport, DecisionStore, _FakeRunsStore]:
    manifest = _manifest()
    monkeypatch.setattr(
        post_deploy_verify, "load_active_manifests", lambda _dir: {PROJECT: manifest}
    )
    decision_store = DecisionStore(tmp_path / "decisions.json")
    runs_store = _FakeRunsStore(runs)
    report = run_post_deploy_verify(
        projects_dir=tmp_path,
        deployment_store=None,  # type: ignore[arg-type]  # deploy.target=none: never touched
        decision_store=decision_store,
        notifier=_RecordingNotifier(),  # type: ignore[arg-type]
        open_github_client=lambda _m: github,
        dry_run=False,
        runs_store=runs_store,  # type: ignore[arg-type]
        task_store=_FakeTaskStore(tasks),  # type: ignore[arg-type]
    )
    return report, decision_store, runs_store


def _failures(store: DecisionStore) -> list[Decision]:
    return [
        d
        for d in store.list_all()
        if (getattr(d, "model_extra", None) or {}).get("kind")
        == post_deploy_verify.WORK_ORDER_FAILURE_KIND
    ]


# (a) a check that fails on main files a failure + an activity record.
def test_post_merge_break_is_filed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _task([{"kind": "exports", "arg": "format_money"}])
    run = _run(task)
    github = _FakeGitHub(files={"src/money.py": "def other():\n    pass\n"})
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )

    failures = _failures(store)
    assert len(failures) == 1
    assert "format_money" in failures[0].summary
    assert failures[0].risk == "high"

    assert len(activity_entries) == 1
    entry = activity_entries[0]
    assert entry.event == "work_order_check_failed"
    assert entry.extra is not None
    assert entry.extra["task_id"] == str(task.id)
    assert entry.extra["pr_number"] == 7
    assert "format_money" in str(entry.extra["check"])
    assert "format_money" in (entry.error or "")

    outcome = report.work_order_outcomes[0]
    assert outcome.status == "failed"
    stored = runs_store.runs[run.decision_id]
    assert stored.work_order_checked_key == f"{MERGE_SHA}:failed"
    assert stored.work_order_failure_decision_id == str(failures[0].id)

    # Idempotent: a second sweep files nothing new for the same merge.
    report2, store2, _ = _sweep(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        runs=[runs_store.runs[run.decision_id]],
        tasks=[task],
        github=github,
    )
    assert report2.work_order_outcomes[0].status == "failed"
    assert report2.work_order_outcomes[0].reason == "already evaluated for this merge"
    assert len(_failures(store2)) == 1  # same store file: still exactly one
    assert len(activity_entries) == 1


# (b) all checks pass on main: pass recorded on the run, nothing filed.
def test_post_merge_pass_is_recorded_not_filed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _task(
        [
            {"kind": "exports", "arg": "format_money"},
            {"kind": "file_contains", "arg": "src/money.py", "text": "format_money"},
        ]
    )
    run = _run(task)
    github = _FakeGitHub(files={"src/money.py": "def format_money():\n    pass\n"})
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )

    assert _failures(store) == []
    assert activity_entries == []
    assert report.work_order_outcomes[0].status == "passed"
    stored = runs_store.runs[run.decision_id]
    assert stored.work_order_checked_key == f"{MERGE_SHA}:pass"
    assert any("pass" in line for line in stored.work_order_check_results)


# (c) test_passes against main's CI record: failing record fails the
# check; no record leaves the run pending and unmarked.
def test_post_merge_test_check_with_failing_main_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _task([{"kind": "test_passes", "arg": "test_format_money"}])
    run = _run(task)
    github = _FakeGitHub(
        files={"tests/test_money.py": "def test_format_money():\n    pass\n"},
        check_runs=[{"name": "tests", "status": "completed", "conclusion": "failure"}],
    )
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )
    assert len(_failures(store)) == 1
    assert report.work_order_outcomes[0].status == "failed"
    assert runs_store.runs[run.decision_id].work_order_checked_key == f"{MERGE_SHA}:failed"


def test_post_merge_test_check_without_record_stays_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _task([{"kind": "test_passes", "arg": "test_format_money"}])
    run = _run(task)
    github = _FakeGitHub(
        files={"tests/test_money.py": "def test_format_money():\n    pass\n"},
        check_runs=[],  # no CI record for the merge commit yet
    )
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )
    assert _failures(store) == []
    assert activity_entries == []
    outcome = report.work_order_outcomes[0]
    assert outcome.status == "pending"
    stored = runs_store.runs[run.decision_id]
    # Not marked terminal: a later sweep re-checks once the record lands.
    assert stored.work_order_checked_key is None
    assert stored.work_order_failure_decision_id is None


# (d) no work order on the task: the sweep behaves exactly as before.
def test_run_without_work_order_is_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _task(None)
    run = _run(task)
    github = _FakeGitHub(files={"src/money.py": "def format_money():\n    pass\n"})
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )
    assert report.work_order_outcomes == []
    assert [o.status for o in report.outcomes] == ["skipped"]  # deploy.target=none
    assert _failures(store) == []
    assert activity_entries == []
    assert runs_store.updates == []
    assert runs_store.runs[run.decision_id].work_order_check_results == []


# (e) unknown WITH a completed main record: filed as unverifiable.
def test_post_merge_unknown_with_record_is_filed_as_unverifiable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _task([{"kind": "test_passes", "arg": "test_missing_test"}])
    run = _run(task)
    github = _FakeGitHub(
        files={"tests/test_money.py": "def test_format_money():\n    pass\n"},
        check_runs=[{"name": "tests", "status": "completed", "conclusion": "success"}],
    )
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )
    failures = _failures(store)
    assert len(failures) == 1
    assert "could not be verified on main" in failures[0].summary
    assert len(activity_entries) == 1
    assert activity_entries[0].extra is not None
    assert activity_entries[0].extra["check_status"] == "unknown"
    assert report.work_order_outcomes[0].status == "failed"
    assert runs_store.runs[run.decision_id].work_order_checked_key == f"{MERGE_SHA}:failed"
