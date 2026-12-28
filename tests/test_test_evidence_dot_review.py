"""Dot's pre-merge review of PR #747 (comment 8160954286): fail-first probes.

Each test pins one of the six defect observations. On the pre-fix head
(4c15b13 / e7755d1) every probe fails for the stated reason; after the
fix, evidence is execution receipts only, bound to an exact tree/SHA,
joined to the tenant identity, read at the merge commit, fairly
rotated, and reachable from the tenant PR review sweep.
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
from minions.crews.base_test_check import BaseRun
from minions.crews.engineer import (
    FilePatch,
    _capture_head_test_evidence,
    _parse_pytest_junitxml,
    _reevaluate_work_order_checks,
)
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.db.connection import active_tenant
from minions.models.decision import Decision, DecisionType
from minions.models.manifest import Manifest, load_manifest
from minions.models.sprint_plan import WorkCheck
from minions.models.task import Task
from minions.scheduled import post_deploy_verify
from minions.scheduled.post_deploy_verify import MainTestEvidence, run_post_deploy_verify

REPO_ROOT = Path(__file__).resolve().parents[1]
HEAD_SHA = "c" * 40
MERGE_SHA = "b" * 40
PROJECT = "demo"
TENANT = "tenant-abc"
TPROJECT = "tenantproj"


def _decision() -> Decision:
    return Decision(
        project="Demo", type=DecisionType.FEATURE, summary="x", rationale="y",
        proposer_role="manager", proposer_agent_id="manager@Demo",
    )  # fmt: skip


def _manifest_demo():
    return load_manifest(REPO_ROOT / "projects" / "demo.yaml")


class _GH:
    def __init__(self, tree=None):
        self._tree = tree or {}
        self.reads: list[str] = []

    def list_files(self, *, branch: str) -> list[str]:
        return sorted(self._tree)

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        self.reads.append(path)
        return self._tree.get(path)


PATCHES = [
    FilePatch(
        path="format_money_test.go",
        operation="create",
        content="package tally\n\nfunc TestFormatMoney() {}\n",
    )
]


def _capture(*, preflight_state, run_head_tests, checks=None, github=None, patches=None):
    kwargs: dict[str, Any] = {}
    if checks is not None:
        kwargs["checks"] = checks
    return _capture_head_test_evidence(
        manifest=_manifest_demo(),
        decision=_decision(),
        github=github or _GH(),  # type: ignore[arg-type]
        allowed_files=PATCHES if patches is None else patches,
        read_branch="main",
        target_branch=None,
        # Repair A round 2: these fixtures model a clean pinned checkout.
        preflight_state={"tested_tree_clean": True, **preflight_state},
        run_head_tests=run_head_tests,
        **kwargs,
    )


# ---- Dot 1: definition+green fallback fabricates a pass --------------------


def test_dot1_junit_skipped_test_is_not_a_pass() -> None:
    xml = (
        '<testsuites><testsuite name="s">'
        '<testcase classname="tests.test_money" name="test_money">'
        "<skipped/></testcase>"
        '<testcase classname="tests.test_other" name="test_other"/>'
        "</testsuite></testsuites>"
    )
    run = _parse_pytest_junitxml(xml)
    assert run is not None
    assert list(run.passed) == ["test_other"]
    assert "test_money" in set(run.skipped)
    ev = _capture(
        preflight_state={
            "tested_sha": "abc123",
            "steps": [{"step": "test", "command": "pytest", "ok": True}],
        },
        run_head_tests=lambda: run,
        checks=[WorkCheck(kind="test_passes", arg="test_money")],
    )
    # Skipped is not execution-pass evidence, and a scoped run is not
    # the full base suite.
    assert ev.test_passed("test_money") is None
    assert ev.test_passed("test_other") is True
    assert ev.base_tests_passed() is None


def test_dot1_filtered_green_run_without_tested_sha_proves_nothing() -> None:
    ev = _capture(
        preflight_state={
            "tested_sha": None,
            "steps": [{"step": "test", "command": "pytest -k TestOther", "ok": True}],
        },
        run_head_tests=lambda: BaseRun(passed=["TestOther"]),
        checks=[
            WorkCheck(kind="test_passes", arg="TestFormatMoney"),
            WorkCheck(kind="base_tests_pass"),
        ],
    )
    assert ev.test_passed("TestFormatMoney") is None
    assert ev.base_tests_passed() is None


def test_dot1_no_scoped_run_or_scan_for_non_test_checks() -> None:
    called: list[bool] = []

    def runner():
        called.append(True)
        return BaseRun(passed=["TestFormatMoney"])

    gh = _GH({"x_test.go": "package x\n\nfunc TestFormatMoney() {}\n"})
    _capture(
        preflight_state={
            "tested_sha": "abc123",
            "steps": [{"step": "test", "command": "go test ./...", "ok": True}],
        },
        run_head_tests=runner,
        checks=[WorkCheck(kind="exports", arg="FormatMoney")],
        github=gh,
    )
    assert called == []
    assert gh.reads == []


def test_dot1_explicit_passing_receipt_on_same_tree_counts() -> None:
    ev = _capture(
        preflight_state={
            "tested_sha": "abc123",
            "steps": [{"step": "test", "command": "go test ./...", "ok": True}],
        },
        run_head_tests=lambda: BaseRun(passed=["TestFormatMoney"]),
        checks=[WorkCheck(kind="test_passes", arg="TestFormatMoney")],
    )
    assert ev.test_passed("TestFormatMoney") is True


# ---- Dot 2: MainTestEvidence / terminalizing unknowns -----------------------


def test_dot2_lint_success_with_tests_in_progress_is_no_record() -> None:
    ev = MainTestEvidence(
        [
            {"name": "lint", "status": "completed", "conclusion": "success"},
            {"name": "tests", "status": "in_progress", "conclusion": None},
        ],
        read_file=lambda _p: "def test_format_money():\n    pass\n",
        files=["tests/test_money.py"],
    )
    assert ev.has_record is False
    assert ev.base_tests_passed() is None
    assert ev.test_passed("test_format_money") is None


def test_dot2_explicit_named_successful_run_counts() -> None:
    # Repair A (Dot, Dec 28): a check run's TITLE is not a receipt that
    # the test was collected and passed. Only a per-test receipt counts.
    ev = MainTestEvidence(
        [
            {"name": "tests + lint + types", "status": "completed", "conclusion": "success"},
            {"name": "test_format_money", "status": "completed", "conclusion": "success"},
        ],
        read_file=lambda _p: None,
        files=[],
    )
    # Repair A round 2: green CI without the required suite inventory
    # is not proof of suite execution.
    assert ev.base_tests_passed() is None
    assert ev.test_passed("test_format_money") is None
    required = MainTestEvidence(
        [{"name": "tests + lint + types", "status": "completed", "conclusion": "success"}],
        required_suites=["tests + lint + types"],
    )
    assert required.base_tests_passed() is True
    received = MainTestEvidence(
        [{"name": "tests", "status": "completed", "conclusion": "success"}],
        read_file=lambda _p: None,
        files=[],
        test_receipts={"test_format_money": "passed"},
    )
    assert received.test_passed("test_format_money") is True


def test_dot2_definition_plus_green_suite_is_not_named_execution() -> None:
    ev = MainTestEvidence(
        [{"name": "tests", "status": "completed", "conclusion": "success"}],
        read_file=lambda _p: "def test_format_money():\n    pass\n",
        files=["tests/test_money.py"],
    )
    assert ev.base_tests_passed() is None  # no required suite inventory
    assert ev.test_passed("test_format_money") is None


# ---- shared sweep fakes -----------------------------------------------------


class _Notifier:
    def __init__(self) -> None:
        self.requests: list[Decision] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.requests.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        pass

    def notify_text(self, *, subject: str, body: str) -> None:
        pass


class _SweepGH:
    """Branch/ref-aware fake: ``trees`` maps ref -> {path: content}."""

    def __init__(self, *, trees, check_runs=None, merge_sha=MERGE_SHA, repo="o/demo"):
        self._trees = trees
        self._check_runs = check_runs or []
        self._merge_sha = merge_sha
        self.repo = repo
        self.refs_read: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def list_files(self, *, branch: str) -> list[str]:
        self.refs_read.append(branch)
        return sorted(self._trees.get(branch, {}))

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        self.refs_read.append(branch)
        return self._trees.get(branch, {}).get(path)

    def get_pull_request(self, number: int):
        return SimpleNamespace(
            number=number, merged=True, merge_commit_sha=self._merge_sha, head_sha=HEAD_SHA
        )

    def list_commit_check_runs(self, sha: str):
        assert sha == self._merge_sha
        return list(self._check_runs)


class _RunsStore:
    def __init__(self, runs):
        self.runs = {r.decision_id: r for r in runs}
        self.updates: list[EngineerRunRecord] = []
        self.scopes: list[str | None] = []

    def list_by_project(self, project: str):
        self.scopes.append(active_tenant())
        return [r for r in self.runs.values() if r.project == project]

    def list_all(self):
        return list(self.runs.values())

    def update(self, record):
        self.runs[record.decision_id] = record
        self.updates.append(record)
        return record


class _TaskStore:
    def __init__(self, tasks):
        self._tasks = {str(t.id): t for t in tasks}

    def get(self, task_id):
        return self._tasks.get(str(task_id))


def _manifest(name=PROJECT, repo="o/demo", tenant_id=None) -> Manifest:
    data: dict[str, Any] = {
        "name": name,
        "description": "t",
        "source": {"kind": "github", "repo": repo, "default_branch": "main"},
        "weekly_budget_usd": 1,
        "monthly_budget_usd": 4,
        "owner": "o@example.com",
        "deploy": {"target": "none"},
    }
    if tenant_id:
        data["tenant_id"] = tenant_id
    return Manifest.model_validate(data)


def _task(checks, project=PROJECT) -> Task:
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
        project=project,
        category="feature",
        title="t",
        description="d",
        owner_role="engineer",
        payload=payload,
    )


def _run(
    task,
    *,
    project=PROJECT,
    tenant_id=None,
    pr_url="https://github.com/o/demo/pull/7",
    merged_at=None,
) -> EngineerRunRecord:
    now = merged_at or datetime.now(tz=UTC)
    return EngineerRunRecord(
        decision_id=str(task.decision_id),
        task_id=str(task.id),
        project=project,
        tenant_id=tenant_id,
        completed_at=now,
        pr_url=pr_url,
        pr_number=7,
        pr_state="merged",
        merged_at=now,
        # Repair A round 2: verified delivery needs the reviewed head.
        reviewed_head_sha=HEAD_SHA,
    )


@pytest.fixture
def _activity(monkeypatch):
    entries: list[activity.ActivityEntry] = []
    monkeypatch.setattr(activity, "append", entries.append)
    return entries


def _sweep(*, tmp_path, monkeypatch, manifests, runs, tasks, opener, limit=20):
    monkeypatch.setattr(post_deploy_verify, "load_active_manifests", lambda _d: manifests)
    store = _RunsStore(runs)
    report = run_post_deploy_verify(
        projects_dir=tmp_path,
        deployment_store=None,  # type: ignore[arg-type]
        decision_store=DecisionStore(tmp_path / "decisions.json"),
        notifier=_Notifier(),  # type: ignore[arg-type]
        open_github_client=opener,
        dry_run=False,
        runs_store=store,  # type: ignore[arg-type]
        task_store=_TaskStore(tasks),  # type: ignore[arg-type]
        work_order_limit=limit,
    )
    return report, store


def test_dot2_unknown_stays_pending_when_only_lint_finished(tmp_path, monkeypatch, _activity):
    task = _task(
        [
            {"kind": "exports", "arg": "format_money"},
            {"kind": "test_passes", "arg": "test_format_money"},
        ]
    )
    run = _run(task)
    gh = _SweepGH(
        trees={MERGE_SHA: {"src/money.py": "def format_money():\n    pass\n"}},
        check_runs=[
            {"name": "lint", "status": "completed", "conclusion": "success"},
            {"name": "tests", "status": "in_progress", "conclusion": None},
        ],
    )
    report, store = _sweep(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests={PROJECT: _manifest()},
        runs=[run],
        tasks=[task],
        opener=lambda _m: gh,
    )
    assert report.work_order_outcomes[0].status == "pending"
    assert store.runs[run.decision_id].work_order_checked_key is None


# ---- Dot 3: tenant identity join + client-open isolation --------------------


def test_dot3_tenant_run_with_mismatched_repo_borrows_no_evidence(tmp_path, monkeypatch, _activity):
    task = _task([{"kind": "exports", "arg": "format_money"}], project=TPROJECT)
    # The PR's own fixture bug: run URL is o/demo#7, manifest is o/tenantproj.
    run = _run(task, project=TPROJECT, tenant_id=TENANT, pr_url="https://github.com/o/demo/pull/7")
    gh = _SweepGH(
        trees={MERGE_SHA: {"src/money.py": "def format_money():\n    pass\n"}},
        repo="o/tenantproj",
    )
    report, store = _sweep(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests={TPROJECT: _manifest(TPROJECT, "o/tenantproj", TENANT)},
        runs=[run],
        tasks=[task],
        opener=lambda _m: gh,
    )
    outcomes = [o for o in report.work_order_outcomes if o.project == TPROJECT]
    assert outcomes and outcomes[0].status != "passed"
    assert store.runs[run.decision_id].work_order_checked_key is None
    # The tenant project's stores were touched inside its tenant scope.
    assert store.scopes and all(s == TENANT for s in store.scopes)


def test_dot3_client_open_failure_is_isolated_per_project(tmp_path, monkeypatch, _activity):
    t1 = _task([{"kind": "exports", "arg": "format_money"}])
    r1 = _run(t1)
    other = "otherproj"
    t2 = _task([{"kind": "exports", "arg": "format_money"}], project=other)
    r2 = _run(t2, project=other, pr_url="https://github.com/o/other/pull/7")
    gh = _SweepGH(
        trees={MERGE_SHA: {"src/money.py": "def format_money():\n    pass\n"}}, repo="o/other"
    )

    def opener(manifest):
        if manifest.name == PROJECT:
            raise RuntimeError("installation revoked")
        return gh

    manifests = {PROJECT: _manifest(), other: _manifest(other, "o/other")}
    report, _store = _sweep(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests=manifests,
        runs=[r1, r2],
        tasks=[t1, t2],
        opener=opener,
    )
    by_project = {o.project: o for o in report.work_order_outcomes}
    assert by_project[other].status == "passed"
    assert by_project[PROJECT].status == "pending"


# ---- Dot 4: read at the merge commit; digest-bound re-evaluation ------------


def test_dot4_symbol_only_on_current_main_does_not_stamp_old_merge(
    tmp_path, monkeypatch, _activity
):
    task = _task([{"kind": "exports", "arg": "format_money"}])
    run = _run(task)
    gh = _SweepGH(
        trees={
            "main": {"src/money.py": "def format_money():\n    pass\n"},
            MERGE_SHA: {"src/money.py": "def other():\n    pass\n"},
        }
    )
    report, store = _sweep(
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
        manifests={PROJECT: _manifest()},
        runs=[run],
        tasks=[task],
        opener=lambda _m: gh,
    )
    assert report.work_order_outcomes[0].status == "failed"
    assert MERGE_SHA in gh.refs_read
    assert "main" not in gh.refs_read


def test_dot4_reevaluation_downgrades_when_the_tree_moved() -> None:
    ev = _capture(
        preflight_state={
            "tested_sha": "abc123",
            "steps": [{"step": "test", "command": "go test ./...", "ok": True}],
        },
        run_head_tests=lambda: BaseRun(passed=["TestFormatMoney"]),
        checks=[WorkCheck(kind="test_passes", arg="TestFormatMoney")],
    )
    moved = [
        FilePatch(
            path="format_money_test.go",
            operation="create",
            content="package tally\n\nfunc TestFormatMoney() { /* changed */ }\n",
        )
    ]
    results = _reevaluate_work_order_checks(
        github=_GH(),
        files=moved,
        branch="main",  # type: ignore[arg-type]
        checks=[WorkCheck(kind="test_passes", arg="TestFormatMoney")],
        evidence=ev,
    )
    assert results is not None
    assert [r.status for r in results] == ["unknown"]
    # The recorded line carries the evidence identity it was judged on.
    same = _reevaluate_work_order_checks(
        github=_GH(),
        files=PATCHES,
        branch="main",  # type: ignore[arg-type]
        checks=[WorkCheck(kind="test_passes", arg="TestFormatMoney")],
        evidence=ev,
    )
    assert same is not None and same[0].status == "pass"
    assert "abc123" in same[0].render()


# ---- Dot 5: fair rotation + tenant review-sweep entry ------------------------


def test_dot5_pending_newest_does_not_starve_older_ready(tmp_path, monkeypatch, _activity):
    pending_task = _task([{"kind": "test_passes", "arg": "test_format_money"}])
    pending_run = _run(pending_task, merged_at=datetime(2026, 12, 28, tzinfo=UTC))
    older_task = _task([{"kind": "exports", "arg": "format_money"}])
    older_run = _run(older_task, merged_at=datetime(2026, 12, 20, tzinfo=UTC))
    gh = _SweepGH(trees={MERGE_SHA: {"src/money.py": "def format_money():\n    pass\n"}})
    current = [pending_run, older_run]
    by_task: dict[str, Any] = {}
    for _attempt in range(2):
        report, store = _sweep(
            tmp_path=tmp_path,
            monkeypatch=monkeypatch,
            manifests={PROJECT: _manifest()},
            runs=current,
            tasks=[pending_task, older_task],
            opener=lambda _m: gh,
            limit=1,
        )
        by_task = {o.task_id: o for o in report.work_order_outcomes}
        if by_task[str(older_task.id)].status == "passed":
            break
        current = [store.runs[r.decision_id] for r in (pending_run, older_run)]
    assert by_task[str(older_task.id)].status == "passed"


def test_dot5_tenant_review_sweep_invokes_post_merge_check(tmp_path, monkeypatch, _activity):
    from minions.scheduled.pr_review_loop import run_pr_review_loop

    task = _task([{"kind": "exports", "arg": "format_money"}], project=TPROJECT)
    run = _run(
        task, project=TPROJECT, tenant_id=TENANT, pr_url="https://github.com/o/tenantproj/pull/7"
    )
    manifest = _manifest(TPROJECT, "o/tenantproj", TENANT)
    monkeypatch.setattr(
        "minions.scheduled.pr_review_loop.load_active_manifests",
        lambda _d: {f"{TENANT}:{TPROJECT}": manifest},
    )
    gh = _SweepGH(
        trees={MERGE_SHA: {"src/money.py": "def format_money():\n    pass\n"}},
        repo="o/tenantproj",
    )
    runs_store = _RunsStore([run])
    decisions = DecisionStore(tmp_path / "decisions.json")
    report = run_pr_review_loop(
        projects_dir=tmp_path,
        store=decisions,
        engineer_runs_store=runs_store,  # type: ignore[arg-type]
        open_github_client=lambda _m: gh,
        dry_run=False,
        allow_merge=False,
        tenant_id=TENANT,
        task_store=_TaskStore([task]),  # type: ignore[arg-type]
    )
    key = runs_store.runs[run.decision_id].work_order_checked_key or ""
    assert key.startswith(f"{MERGE_SHA}:") and key.endswith(":pass")
    assert any(o.status == "passed" for o in getattr(report, "work_order_outcomes", []))


def test_value_judgment_rename_only_pr_is_not_meaningful() -> None:
    # Evidence/KPI accuracy only: passing checks must not promote a
    # no-new-test rename/reorder PR in value judgment (judge_pr reads
    # the diff alone, and a reorder patch counts as no change).
    from minions.sprint_audit.rules import PrFile, SprintPR, judge_pr

    lines = "\n".join(
        [f"-old_name_{i} = {i}" for i in range(12)] + [f"+old_name_{i} = {i}" for i in range(12)]
    )
    pr = SprintPR(
        number=9,
        merged=True,
        files=(PrFile("src/money.py", 12, 12, lines),),
        task_id=None,
    )
    assert judge_pr(pr, "feature").meaningful is False
