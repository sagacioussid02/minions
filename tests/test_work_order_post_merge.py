"""work-orders-plan-gate task 7: work-order checks re-run on main.

The post-deploy sweep visits merged crew runs whose task carries a work
order, re-evaluates the order's checks against main, and surfaces a
failure (or an unverifiable check, once a main test record exists)
through the sweep's Decision surfacing + an activity record. A pass is
recorded on the run's record; runs without work orders are untouched.
"""

from __future__ import annotations

import copy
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

HEAD_SHA = "c" * 40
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


def _key_is(key: str | None, verdict: str) -> bool:
    """Repair A keys: ``<merge_sha>:<order_rev>:<verdict>``."""
    parts = (key or "").split(":")
    return len(parts) == 3 and parts[0] == MERGE_SHA and parts[2] == verdict


class _FakeGitHub:
    """The slice of GitHubClient the work-order sweep reads."""

    def __init__(
        self,
        *,
        files: dict[str, str],
        check_runs: list[dict[str, Any]] | None = None,
        merge_sha: str = MERGE_SHA,
        repo: str = "o/demo",
    ) -> None:
        # Repair A: a client must say which repo it reads.
        self.repo = repo
        self._files = files
        self._check_runs = check_runs or []
        self._merge_sha = merge_sha

    def bound(self, repo: str) -> _FakeGitHub:
        """The same fake, reading ``repo`` (one client per manifest)."""
        twin = copy.copy(self)
        twin.repo = repo
        return twin

    def __enter__(self) -> _FakeGitHub:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def list_files(self, *, branch: str) -> list[str]:
        return sorted(self._files)

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self._files.get(path)

    def get_pull_request(self, number: int) -> SimpleNamespace:
        return SimpleNamespace(
            number=number, merged=True, merge_commit_sha=self._merge_sha, head_sha=HEAD_SHA
        )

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
        decision_id=str(task.decision_id),
        task_id=str(task.id),
        project=PROJECT,
        completed_at=now,
        pr_url="https://github.com/o/demo/pull/7",
        pr_number=7,
        pr_state="merged",
        merged_at=now,
        # Repair A round 2: verified delivery needs the reviewed head.
        reviewed_head_sha=HEAD_SHA,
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
        open_github_client=lambda m: github.bound(m.source.repo),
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
    assert _key_is(stored.work_order_checked_key, "failed")
    assert stored.work_order_failure_decision_id == str(failures[0].id)

    # Idempotent: a second sweep files nothing new for the same merge.
    report2, store2, _ = _sweep(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        runs=[runs_store.runs[run.decision_id]],
        tasks=[task],
        github=github,
    )
    # Repair A round 2: a later pass reports the earlier verdict as
    # history, not as a failure verified again without a read.
    assert report2.work_order_outcomes[0].status == "recorded"
    assert "recorded earlier as failed" in (report2.work_order_outcomes[0].reason or "")
    assert len(_failures(store2)) == 1  # same store file: still exactly one
    assert len(activity_entries) == 1


# (b) all checks pass on main: pass recorded on the run, nothing filed.
# The post-merge receipt lands in its own field — the PR-time lines in
# ``work_order_check_results`` are a separate receipt and survive
# untouched (test-evidence fix, Dec 28).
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
    run.work_order_check_results = ["exports format_money: pass — PR-time receipt"]
    github = _FakeGitHub(files={"src/money.py": "def format_money():\n    pass\n"})
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )

    assert _failures(store) == []
    assert activity_entries == []
    assert report.work_order_outcomes[0].status == "passed"
    stored = runs_store.runs[run.decision_id]
    assert _key_is(stored.work_order_checked_key, "pass")
    assert any("pass" in line for line in stored.work_order_post_merge_results)
    assert stored.work_order_check_results == ["exports format_money: pass — PR-time receipt"]


# (c) test_passes against main's CI record: failing record fails the
# check; no record leaves the run pending and unmarked.
def test_post_merge_test_check_with_failing_main_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    # Repair A (Dot, Dec 28): a failed suite is not a receipt that THIS
    # test failed (it may never have run). The named check stays
    # unknown, nothing is filed, and the run is not finalized.
    task = _task([{"kind": "test_passes", "arg": "test_format_money"}])
    run = _run(task)
    github = _FakeGitHub(
        files={"tests/test_money.py": "def test_format_money():\n    pass\n"},
        check_runs=[{"name": "tests", "status": "completed", "conclusion": "failure"}],
    )
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )
    assert _failures(store) == []
    assert report.work_order_outcomes[0].status == "pending"
    assert runs_store.runs[run.decision_id].work_order_checked_key is None


def test_post_merge_base_check_with_failing_main_record_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    # The suite-level check is still decided by a failed suite.
    task = _task([{"kind": "base_tests_pass"}])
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
    assert _key_is(runs_store.runs[run.decision_id].work_order_checked_key, "failed")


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


# (e) unknown WITH a completed main record: stays PENDING (Dot #747
# point 2 — evidence statuses are preserved end to end; an unknown is
# never terminalized into a failure merely because a record exists).
def test_post_merge_unknown_with_record_stays_pending(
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
    assert _failures(store) == []
    assert activity_entries == []
    assert report.work_order_outcomes[0].status == "pending"
    assert runs_store.runs[run.decision_id].work_order_checked_key is None


# ---------------------------------------------------------------------------
# Test-evidence fix (Dec 28): tenant coverage, fair cursor, honest evidence.
# ---------------------------------------------------------------------------

TENANT = "tenant-abc"
TPROJECT = "tenantproj"


def _tenant_manifest() -> Manifest:
    return Manifest.model_validate(
        {
            "name": TPROJECT,
            "description": "t",
            "source": {"kind": "github", "repo": "o/tenantproj", "default_branch": "main"},
            "weekly_budget_usd": 1,
            "monthly_budget_usd": 4,
            "owner": "o@example.com",
            "deploy": {"target": "none"},
            "tenant_id": TENANT,
        }
    )


def _tenant_task(checks: list[dict[str, Any]] | None) -> Task:
    task = _task(checks)
    return task.model_copy(update={"project": TPROJECT})


def _tenant_run(task: Task) -> EngineerRunRecord:
    # The fixture must model a MATCHING identity (Dot #747 point 3):
    # the run's PR lives on the tenant manifest's own repo.
    return _run(task).model_copy(
        update={
            "project": TPROJECT,
            "tenant_id": TENANT,
            "pr_url": "https://github.com/o/tenantproj/pull/7",
        }
    )


def _sweep_manifests(
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifests: dict[str, Manifest],
    runs: list[EngineerRunRecord],
    tasks: list[Task],
    github: _FakeGitHub,
    work_order_limit: int = 20,
) -> tuple[
    post_deploy_verify.DeploymentSweepReport,
    DecisionStore,
    _FakeRunsStore,
    _RecordingNotifier,
]:
    monkeypatch.setattr(post_deploy_verify, "load_active_manifests", lambda _dir: manifests)
    decision_store = DecisionStore(tmp_path / "decisions.json")
    runs_store = _FakeRunsStore(runs)
    notifier = _RecordingNotifier()
    report = run_post_deploy_verify(
        projects_dir=tmp_path,
        deployment_store=None,  # type: ignore[arg-type]
        decision_store=decision_store,
        notifier=notifier,  # type: ignore[arg-type]
        open_github_client=lambda m: github.bound(m.source.repo),
        dry_run=False,
        runs_store=runs_store,  # type: ignore[arg-type]
        task_store=_FakeTaskStore(tasks),  # type: ignore[arg-type]
        work_order_limit=work_order_limit,
    )
    return report, decision_store, runs_store, notifier


# (f) a tenant project's merged work order IS re-evaluated post-merge
# (before the fix the sweep filtered tenant manifests and tenant runs
# out entirely — zero outcomes, no GitHub call), while the deploy
# probes stay founder-only.
def test_tenant_work_order_is_evaluated_post_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _tenant_task([{"kind": "exports", "arg": "format_money"}])
    run = _tenant_run(task)
    github = _FakeGitHub(files={"src/money.py": "def format_money():\n    pass\n"})
    report, store, runs_store, _notifier = _sweep_manifests(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests={PROJECT: _manifest(), TPROJECT: _tenant_manifest()},
        runs=[run],
        tasks=[task],
        github=github,
    )
    tenant_outcomes = [o for o in report.work_order_outcomes if o.project == TPROJECT]
    assert len(tenant_outcomes) == 1
    assert tenant_outcomes[0].status == "passed"
    stored = runs_store.runs[run.decision_id]
    assert _key_is(stored.work_order_checked_key, "pass")
    assert any("pass" in line for line in stored.work_order_post_merge_results)
    # Deploy probes remain founder-only: no deployment outcome for the
    # tenant project.
    assert [o.project for o in report.outcomes] == [PROJECT]
    assert _failures(store) == []


# (g) a tenant failure is recorded on the run + the tenant's activity
# feed, but files NO owner Decision and sends no approval request —
# the sweep must not widen owner asks for tenant machinery.
def test_tenant_failure_is_recorded_not_filed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _tenant_task([{"kind": "exports", "arg": "format_money"}])
    run = _tenant_run(task)
    github = _FakeGitHub(files={"src/money.py": "def other():\n    pass\n"})
    report, store, runs_store, notifier = _sweep_manifests(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests={TPROJECT: _tenant_manifest()},
        runs=[run],
        tasks=[task],
        github=github,
    )
    assert report.work_order_outcomes[0].status == "failed"
    stored = runs_store.runs[run.decision_id]
    assert _key_is(stored.work_order_checked_key, "failed")
    assert stored.work_order_failure_decision_id is None
    assert _failures(store) == []
    assert notifier.requests == []
    assert len(activity_entries) == 1
    entry = activity_entries[0]
    assert entry.event == "work_order_check_failed"
    assert entry.tenant_id == TENANT
    assert entry.extra is not None
    assert "failure_decision_id" not in entry.extra


# (h) fair cursor: finalized runs and checkless runs do not consume
# the evaluation window, so an older unresolved run is serviced even
# when the newest window slot would have been spent on a settled one.
def test_finalized_runs_do_not_consume_the_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    checks = [{"kind": "exports", "arg": "format_money"}]
    settled_task = _task(checks)
    settled = _run(settled_task)
    settled.work_order_checked_key = f"{MERGE_SHA}:pass"
    older_task = _task(checks)
    older = _run(older_task)
    older.merged_at = datetime(2020, 1, 1, tzinfo=UTC)
    github = _FakeGitHub(files={"src/money.py": "def format_money():\n    pass\n"})
    report, store, runs_store, _n = _sweep_manifests(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests={PROJECT: _manifest()},
        runs=[settled, older],
        tasks=[settled_task, older_task],
        github=github,
        work_order_limit=1,
    )
    by_pr = {o.task_id: o for o in report.work_order_outcomes}
    assert by_pr[str(older_task.id)].status == "passed"
    assert by_pr[str(older_task.id)].reason != "already evaluated for this merge"
    assert by_pr[str(settled_task.id)].status == "recorded"
    assert "not re-verified" in (by_pr[str(settled_task.id)].reason or "")
    assert _key_is(runs_store.runs[older.decision_id].work_order_checked_key, "pass")


# (i) the evidence traps Dot replayed against the old MainTestEvidence:
# a skipped check run is not a test record, and a name mentioned in a
# comment is not a passed test.
def test_skipped_only_check_runs_are_no_record() -> None:
    evidence = post_deploy_verify.MainTestEvidence(
        [{"name": "lint", "status": "completed", "conclusion": "skipped"}],
        read_file=lambda _p: "def test_format_money():\n    pass\n",
        files=["tests/test_money.py"],
    )
    assert evidence.has_record is False
    assert evidence.base_tests_passed() is None
    assert evidence.test_passed("test_format_money") is None


def test_comment_mention_is_not_a_passed_test() -> None:
    files = {"tests/test_money.py": "# test_format_money is planned here\n"}
    evidence = post_deploy_verify.MainTestEvidence(
        [{"name": "tests", "status": "completed", "conclusion": "success"}],
        read_file=files.get,
        files=list(files),
        required_suites=["tests"],
    )
    assert evidence.has_record is True
    assert evidence.base_tests_passed() is True
    assert evidence.test_passed("test_format_money") is None


def test_defined_test_with_green_record_passes() -> None:
    # Dot #747 point 2, tightened by repair A (Dot, Dec 28): neither a
    # definition with a green aggregate nor a check run TITLED like the
    # test is execution. Only a per-test receipt decides.
    files = {"tests/test_money.py": "def test_format_money():\n    pass\n"}
    evidence = post_deploy_verify.MainTestEvidence(
        [{"name": "tests", "status": "completed", "conclusion": "success"}],
        read_file=files.get,
        files=list(files),
    )
    assert evidence.test_passed("test_format_money") is None
    titled = post_deploy_verify.MainTestEvidence(
        [
            {"name": "tests", "status": "completed", "conclusion": "success"},
            {"name": "test_format_money", "status": "completed", "conclusion": "success"},
        ],
        read_file=files.get,
        files=list(files),
    )
    assert titled.test_passed("test_format_money") is None
    received = post_deploy_verify.MainTestEvidence(
        [{"name": "tests", "status": "completed", "conclusion": "success"}],
        read_file=files.get,
        files=list(files),
        test_receipts={"test_format_money": "passed"},
    )
    assert received.test_passed("test_format_money") is True


def test_skipped_only_record_leaves_the_run_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    activity_entries: list[activity.ActivityEntry],
) -> None:
    task = _task([{"kind": "test_passes", "arg": "test_format_money"}])
    run = _run(task)
    github = _FakeGitHub(
        files={"tests/test_money.py": "def test_format_money():\n    pass\n"},
        check_runs=[{"name": "lint", "status": "completed", "conclusion": "skipped"}],
    )
    report, store, runs_store = _sweep(
        tmp_path=tmp_path, monkeypatch=monkeypatch, runs=[run], tasks=[task], github=github
    )
    assert _failures(store) == []
    assert report.work_order_outcomes[0].status == "pending"
    assert runs_store.runs[run.decision_id].work_order_checked_key is None
