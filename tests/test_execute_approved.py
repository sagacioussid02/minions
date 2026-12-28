"""Tests for the auto-execute-approved sweep."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minions.approval.service import resolve
from minions.approval.store import DecisionStore
from minions.budget import BudgetBreachError, BudgetState
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.models.decision import Decision, DecisionPriority, DecisionStatus, DecisionType
from minions.models.manifest import load_active_manifests
from minions.models.task import Task
from minions.scheduled.execute_approved import run_execute_approved
from minions.tasks.store import TaskStore

REPO_ROOT = Path(__file__).resolve().parents[1]
PROJECTS_DIR = REPO_ROOT / "projects"


def _decision(
    project: str,
    summary: str = "Real plan",
    status: DecisionStatus = DecisionStatus.APPROVED,
    priority: DecisionPriority = "p3",
    expedited: bool = False,
    tenant_id: str | None = None,
) -> Decision:
    return Decision(
        project=project,
        type=DecisionType.FEATURE,
        summary=summary,
        rationale="r",
        diff_or_plan="plan body",
        proposer_role="manager",
        proposer_agent_id=f"manager@{project}",
        proposer_display_name="m",
        status=status,
        priority=priority,
        expedited=expedited,
        tenant_id=tenant_id,
    )


def _fake_github_client(_manifest: Any) -> Any:
    class _FakeClient:
        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

    return _FakeClient()


def _success_runner(pr_url: str = "https://example/pr/1"):
    def runner(decision: Decision, manifest: Any, **_kw: Any) -> EngineerResult:
        return EngineerResult(
            decision_id=str(decision.id),
            pr_url=pr_url,
            pr_number=1,
            branch_name="minions/eng/x",
            files_changed=["README.md"],
            files_rejected=[],
            dry_run=False,
        )

    return runner


def test_skips_dry_run_decisions(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    d = _decision("Demo", summary="[DRY RUN] Sprint proposal for Demo")
    store.save(d)

    calls: list[str] = []

    def runner(decision: Decision, *_a: Any, **_k: Any) -> EngineerResult:
        calls.append(str(decision.id))
        return EngineerResult(decision_id=str(decision.id), pr_url="x", dry_run=False)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
    )

    assert calls == []  # runner never invoked
    assert report.executed == 0
    assert report.skipped == 1
    assert "dry-run" in (report.outcomes[0].reason or "")


def test_leaves_platform_incident_fixes_to_the_worker(tmp_path: Path) -> None:
    from minions.incidents.diagnosis import PLATFORM_PROJECT

    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    store.save(_decision(PLATFORM_PROJECT))
    calls: list[str] = []

    def runner(decision: Decision, *_a: Any, **_k: Any) -> EngineerResult:
        calls.append(str(decision.id))
        return EngineerResult(decision_id=str(decision.id), pr_url="x", dry_run=False)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
    )

    assert calls == []
    assert [o.status for o in report.outcomes] == ["skipped"]  # not "error"
    assert "incident fix" in (report.outcomes[0].reason or "")


def test_skips_decisions_that_already_have_engineer_run(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    d = _decision("Demo")
    store.save(d)
    # Pre-seed an engineer run for this decision.
    prior = EngineerResult(decision_id=str(d.id), pr_url="https://x", dry_run=False)
    runs.save(prior, project="Demo")

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_success_runner(),
    )

    assert report.executed == 0
    assert report.skipped == 1
    assert "already" in (report.outcomes[0].reason or "")


def test_executes_marks_decision_and_persists_run(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    d = _decision("Demo")
    store.save(d)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_success_runner("https://example/pr/7"),
    )

    assert report.executed == 1
    after = store.get(d.id)
    assert after is not None
    assert after.status is DecisionStatus.EXECUTED
    assert after.pr_url == "https://example/pr/7"
    assert runs.get(str(d.id)) is not None


def test_resolves_tenant_manifest_by_name_not_compound_key(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Decision.project stores manifest.name (plain), but tenant manifests
    are keyed "tenant_id:project" in load_active_manifests's dict — the sweep
    must resolve by name, not by dict key, or every tenant decision would
    silently error as "not found in active manifests"."""
    from minions.models.manifest import Manifest
    from minions.scheduled import execute_approved as mod

    tenant_manifest = Manifest.model_validate(
        {
            "name": "Acme",
            "description": "test",
            "source": {"kind": "github", "repo": "acme/repo", "default_branch": "main"},
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 4.0,
            "owner": "owner@example.com",
            "tenant_id": "11111111-1111-1111-1111-111111111111",
        }
    )
    monkeypatch.setattr(
        mod,
        "load_active_manifests",
        lambda _dir: {"11111111-1111-1111-1111-111111111111:acme": tenant_manifest},
    )

    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    d = _decision(
        "Acme", tenant_id="11111111-1111-1111-1111-111111111111"
    )  # matches manifest.name, not the compound dict key
    store.save(d)

    report = run_execute_approved(
        projects_dir=tmp_path,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_success_runner("https://example/pr/9"),
    )

    assert report.executed == 1
    assert store.get(d.id).status is DecisionStatus.EXECUTED  # type: ignore[union-attr]


def test_execute_approved_projects_filter_ignores_other_tenants(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A tenant-scoped dispatch (projects=[...]) only touches that tenant's
    own decisions, not every other pending approved decision globally --
    even when two different tenants independently picked the SAME project
    display name (e.g. both call it "demo"), which a name-only lookup would
    conflate and let one tenant's approval execute the other's manifest."""
    from minions.models.manifest import Manifest
    from minions.scheduled import execute_approved as mod

    def _m(name: str, tenant: str) -> Manifest:
        return Manifest.model_validate(
            {
                "name": name,
                "description": "test",
                "source": {"kind": "github", "repo": "acme/repo", "default_branch": "main"},
                "weekly_budget_usd": 1.0,
                "monthly_budget_usd": 4.0,
                "owner": "owner@example.com",
                "tenant_id": tenant,
            }
        )

    tenant_a, tenant_b = (
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    )
    monkeypatch.setattr(
        mod,
        "load_active_manifests",
        lambda _dir: {
            f"{tenant_a}:proj": _m("proj", tenant_a),  # same display name...
            f"{tenant_b}:proj": _m("proj", tenant_b),  # ...as this one
        },
    )

    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    decision_a = _decision("proj", tenant_id=tenant_a)
    decision_b = _decision("proj", tenant_id=tenant_b)
    store.save(decision_a)
    store.save(decision_b)

    report = run_execute_approved(
        projects_dir=tmp_path,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_success_runner(),
        projects=[f"{tenant_a}:proj"],
    )

    assert report.executed == 1
    # Only tenant_a's decision ran, despite the identical project name --
    # tenant_b's stays untouched (a name-only lookup would have run one of
    # them nondeterministically, possibly against the wrong tenant's repo).
    assert store.get(decision_a.id).status is DecisionStatus.EXECUTED  # type: ignore[union-attr]
    assert store.get(decision_b.id).status is DecisionStatus.APPROVED  # type: ignore[union-attr]


def test_dry_run_does_not_persist_run_or_mark_executed(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    d = _decision("Demo")
    store.save(d)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=True,
        runner=_success_runner("https://example/pr/7"),
    )

    assert report.executed == 1
    after = store.get(d.id)
    assert after is not None
    assert after.status is DecisionStatus.APPROVED
    assert after.pr_url is None
    assert runs.get(str(d.id)) is None


def test_caps_at_max_runs(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    manifests = load_active_manifests(PROJECTS_DIR)
    projects = list(manifests.keys())[:3]
    assert len(projects) >= 3, "needs at least 3 active projects to exercise the cap"

    for p in projects:
        store.save(_decision(p))

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_success_runner(),
        max_runs=2,
    )

    assert report.executed == 2
    assert report.capped is True


def test_budget_breach_is_per_decision_not_fatal(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    manifests = load_active_manifests(PROJECTS_DIR)
    p1, p2 = list(manifests.keys())[:2]
    store.save(_decision(p1, summary="First — will throttle"))
    store.save(_decision(p2, summary="Second — should still run"))

    calls: list[str] = []

    def runner(decision: Decision, *_a: Any, **_k: Any) -> EngineerResult:
        calls.append(decision.project)
        if decision.project == p1:
            raise BudgetBreachError(
                BudgetState(
                    project=p1,
                    monthly_cap_usd=10.0,
                    month_to_date_usd=10.5,
                    fraction=1.05,
                    state="breach",
                )
            )
        return EngineerResult(decision_id=str(decision.id), pr_url="https://ok", dry_run=False)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
    )

    assert report.executed == 1
    assert report.throttled == 1
    assert calls == [p1, p2]  # second decision still attempted after first throttled


def test_expedited_leadership_decisions_run_before_fifo_backlog(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    manifests = load_active_manifests(PROJECTS_DIR)
    project = list(manifests.keys())[0]
    older = _decision(project, summary="Older normal work")
    urgent = _decision(
        project,
        summary="Leadership deployment investigation",
        priority="p1",
        expedited=True,
    )
    store.save(older)
    store.save(urgent)
    calls: list[str] = []

    def runner(decision: Decision, *_a: Any, **_k: Any) -> EngineerResult:
        calls.append(decision.summary)
        return EngineerResult(decision_id=str(decision.id), pr_url="https://ok", dry_run=False)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        max_runs=1,
    )

    assert report.executed == 1
    assert calls == ["Leadership deployment investigation"]


def test_only_expedited_skips_non_expedited_backlog(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    manifests = load_active_manifests(PROJECTS_DIR)
    project = list(manifests.keys())[0]
    backlog = _decision(project, summary="Normal backlog work")
    fast = _decision(project, summary="CTO investigation", priority="p1", expedited=True)
    store.save(backlog)
    store.save(fast)
    calls: list[str] = []

    def runner(decision: Decision, *_a: Any, **_k: Any) -> EngineerResult:
        calls.append(decision.summary)
        return EngineerResult(decision_id=str(decision.id), pr_url="https://ok", dry_run=False)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        only_expedited=True,
    )

    assert report.executed == 1
    assert calls == ["CTO investigation"]
    # backlog Decision remains APPROVED — not skipped via outcome list, just filtered out
    assert store.get(backlog.id).status is DecisionStatus.APPROVED  # type: ignore[union-attr]


def test_task_aware_execute_processes_one_queued_task(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    tasks = TaskStore(tmp_path / "tasks.json")

    decision = _decision("Demo", summary="Sprint proposal for Demo")
    store.save(decision)
    first = tasks.save(_task(decision, "Add onboarding copy"))
    second = tasks.save(_task(decision, "Add pricing copy"))
    calls: list[str | None] = []

    def runner(decision: Decision, *_a: Any, task: Task | None = None, **_k: Any) -> EngineerResult:
        calls.append(str(task.id) if task else None)
        return EngineerResult(
            decision_id=str(decision.id),
            task_id=str(task.id) if task else None,
            pr_url="https://example/pr/12",
            pr_number=12,
            branch_name="minions/eng/task",
            files_changed=["README.md"],
            dry_run=False,
        )

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        task_store=tasks,
    )

    assert report.executed == 1
    assert calls == [str(first.id)]
    first_after = tasks.get(first.id)
    second_after = tasks.get(second.id)
    assert first_after is not None
    assert second_after is not None
    assert first_after.status == "review"
    assert first_after.pr_url == "https://example/pr/12"
    assert first_after.pr_number == 12
    assert second_after.status == "queued"
    assert runs.get(str(decision.id)) is not None
    assert runs.get(str(decision.id)).task_id == str(first.id)  # type: ignore[union-attr]
    assert store.get(decision.id).status is DecisionStatus.APPROVED  # type: ignore[union-attr]


def test_reject_decision_cancels_refined_tasks(tmp_path: Path) -> None:
    from minions.notify.base import Notifier

    class NoopNotifier(Notifier):
        def notify_approval_request(self, decision: Decision) -> None:
            return None

        def notify_decision_resolved(self, decision: Decision) -> None:
            return None

        def notify_text(self, *, subject: str, body: str) -> None:
            return None

    store = DecisionStore(tmp_path / "decisions.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    decision = _decision("Demo", status=DecisionStatus.PENDING)
    store.save(decision)
    task = tasks.save(_task(decision, "Cancel me"))

    resolve(
        decision.id,
        store=store,
        notifier=NoopNotifier(),
        action="reject",
        task_store=tasks,
    )

    assert tasks.get(task.id).status == "cancelled"  # type: ignore[union-attr]


def _task(decision: Decision, title: str) -> Task:
    return Task(
        decision_id=decision.id,
        project=decision.project,
        sprint_number=decision.sprint_number,
        category="feature",
        title=title,
        description=f"Implement {title}",
        acceptance_criteria="Visible in the app",
        owner_role="engineer",
        owner_agent_id=f"engineer@{decision.project}",
        owner_display_name="Eli",
    )


def test_in_place_fix_fields_pass_through_to_runner(tmp_path: Path) -> None:
    """A fix Decision stamped with existing_pr_branch + existing_pr_number
    is threaded into run_engineer_crew kwargs so the engineer commits
    on the original branch instead of opening a new PR."""
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    manifests = load_active_manifests(PROJECTS_DIR)
    project = list(manifests.keys())[0]
    fix = _decision(project, summary="Fix CI failure on PR #99")
    # Stamp the in-place fields directly into the model (extra='allow').
    fix.__pydantic_extra__["existing_pr_number"] = 99  # type: ignore[index]
    fix.__pydantic_extra__["existing_pr_branch"] = "minions/eng/some-feature"  # type: ignore[index]
    fix.__pydantic_extra__["retry_attempt"] = 2  # type: ignore[index]
    store.save(fix)

    captured: dict[str, Any] = {}

    def runner(decision: Decision, manifest: Any, **kw: Any) -> EngineerResult:
        captured.update(kw)
        return EngineerResult(
            decision_id=str(decision.id),
            pr_url="https://github.com/x/repo/pull/99",
            pr_number=99,
            dry_run=False,
        )

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        max_runs=1,
    )

    assert report.executed == 1
    assert captured.get("target_branch") == "minions/eng/some-feature"
    assert captured.get("existing_pr_number") == 99
    assert captured.get("retry_attempt") == 2


def test_fresh_pr_decision_has_no_in_place_fields(tmp_path: Path) -> None:
    """A regular sprint Decision without in-place fields passes None kwargs
    so the engineer crew takes the fresh-PR path."""
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")

    manifests = load_active_manifests(PROJECTS_DIR)
    project = list(manifests.keys())[0]
    d = _decision(project, summary="Sprint proposal for X")
    store.save(d)

    captured: dict[str, Any] = {}

    def runner(decision: Decision, manifest: Any, **kw: Any) -> EngineerResult:
        captured.update(kw)
        return EngineerResult(decision_id=str(decision.id), pr_url="https://x", dry_run=False)

    run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        max_runs=1,
    )

    assert captured.get("target_branch") is None
    assert captured.get("existing_pr_number") is None
    assert captured.get("retry_attempt") == 0


def test_a_claim_check_stop_is_kept_so_the_next_sweep_does_not_pay_again(
    tmp_path: Path,
) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    d = _decision("Demo")
    store.save(d)
    calls: list[str] = []

    def false_claims(decision: Decision, manifest: Any, **_kw: Any) -> EngineerResult:
        calls.append(str(decision.id))
        return EngineerResult(
            decision_id=str(decision.id),
            skipped=True,
            skip_reason="claim check failed twice; no PR opened: README describes CI",
            claim_violations=["`README.md` describes CI as running, but …"],
            dry_run=False,
        )

    kwargs: dict[str, Any] = {
        "projects_dir": PROJECTS_DIR,
        "store": store,
        "engineer_runs_store": runs,
        "open_github_client": _fake_github_client,
        "dry_run": False,
        "runner": false_claims,
    }
    first = run_execute_approved(**kwargs)
    assert first.skipped == 1
    kept = runs.get(str(d.id))
    assert kept is not None and kept.skipped and "claim check" in (kept.skip_reason or "")
    second = run_execute_approved(**kwargs)
    assert "already" in (second.outcomes[0].reason or "")
    assert len(calls) == 1


# ---- #410: an approved plan becomes tasks before the engineer runs -------------


def _planned(project: str = "Demo") -> Decision:
    from minions.models.sprint_plan import PlanItem, StructuredSprintPlan

    d = _decision(project, summary="Sprint 24 proposal")
    d.structured_plan = StructuredSprintPlan(
        goal="g",
        features=[PlanItem(title="Add pricing page"), PlanItem(title="Add signup flow")],
    )
    return d


def test_an_approved_plan_with_no_tasks_is_refined_before_it_runs(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    decision = _planned()
    store.save(decision)
    seen: list[str | None] = []

    def runner(decision: Decision, *_a: Any, task: Task | None = None, **_k: Any) -> EngineerResult:
        seen.append(task.title if task else None)
        return EngineerResult(
            decision_id=str(decision.id),
            task_id=str(task.id) if task else None,
            pr_url="https://example/pr/3",
            pr_number=3,
            branch_name="minions/eng/t",
            files_changed=["README.md"],
            dry_run=False,
        )

    run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        task_store=tasks,
    )

    assert {t.title for t in tasks.list_by_decision(decision.id)} == {
        "Add pricing page",
        "Add signup flow",
    }
    assert len(seen) == 1 and seen[0] in {"Add pricing page", "Add signup flow"}


def test_a_dry_run_creates_no_tasks(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    decision = _planned()
    store.save(decision)
    run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=EngineerRunStore(tmp_path / "engineer_runs.json"),
        open_github_client=_fake_github_client,
        dry_run=True,
        runner=_success_runner(),
        task_store=tasks,
    )
    assert tasks.list_by_decision(decision.id) == []


def test_a_failed_refinement_is_reported_and_the_decision_does_not_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    decision = _planned()
    store.save(decision)

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("store down")

    monkeypatch.setattr("minions.crews.refinement.refine_decision", boom)
    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=EngineerRunStore(tmp_path / "engineer_runs.json"),
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")),
        task_store=TaskStore(tmp_path / "tasks.json"),
    )
    assert [o.status for o in report.outcomes] == ["error"]
    assert "store down" in (report.outcomes[0].reason or "")


# ---- #410: a guardrail stop reaches the owner --------------------------------


def _blocked_runner(decision: Decision, manifest: Any, **_kw: Any) -> EngineerResult:
    return EngineerResult(
        decision_id=str(decision.id),
        skipped=True,
        skip_reason="claim check failed twice; no PR opened: README describes CI",
        claim_violations=["`README.md` describes CI as running, but …"],
        dry_run=False,
    )


def _run_blocked(tmp_path: Path, *, dry_run: bool = False) -> tuple[Any, Decision]:
    from minions.questions.store import QuestionStore

    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision("Demo")
    store.save(d)
    questions = QuestionStore(tmp_path / "questions.json")
    kwargs: dict[str, Any] = {
        "projects_dir": PROJECTS_DIR,
        "store": store,
        "engineer_runs_store": EngineerRunStore(tmp_path / "engineer_runs.json"),
        "open_github_client": _fake_github_client,
        "dry_run": dry_run,
        "runner": _blocked_runner,
        "questions_store": questions,
    }
    run_execute_approved(**kwargs)
    return questions, d


def test_a_blocked_sprint_files_one_question_for_the_owner(tmp_path: Path) -> None:
    from minions.models.question import QuestionStatus

    questions, d = _run_blocked(tmp_path)
    (q,) = questions.list_by_status(QuestionStatus.ESCALATED)
    assert q.related_decision_id == d.id
    assert q.authority == "owner" and q.target_role == "operator"
    assert "README describes CI" in (q.context or "")
    assert "opened no PR" in q.question


def test_a_dry_run_files_no_question(tmp_path: Path) -> None:
    questions, _ = _run_blocked(tmp_path, dry_run=True)
    assert questions.list_all() == []


def test_the_same_blocked_decision_is_not_escalated_twice(tmp_path: Path) -> None:
    from minions.models.question import QuestionStatus

    questions, d = _run_blocked(tmp_path)
    from minions.scheduled.execute_approved import _escalate_blocked_run

    _escalate_blocked_run(questions, d, None, "again")
    assert len(questions.list_by_status(QuestionStatus.ESCALATED)) == 1


# ---- crew-ships-end-to-end D5: every skip names its reason -------------------


def test_skip_exits_carry_stable_reason_codes(tmp_path: Path) -> None:
    from minions.incidents.diagnosis import PLATFORM_PROJECT

    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    store.save(_decision("Demo", summary="[DRY RUN] Sprint proposal for Demo"))
    store.save(_decision(PLATFORM_PROJECT))

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_success_runner(),
    )
    by_project = {o.project: o for o in report.outcomes}
    assert by_project["Demo"].reason_code == "dry_run_decision"
    assert by_project[PLATFORM_PROJECT].reason_code == "platform_incident_elsewhere"
    # The summary can no longer aggregate to a bare "skipped N".
    assert report.skips_by_reason() == {
        "dry_run_decision": 1,
        "platform_incident_elsewhere": 1,
    }
    assert "dry_run_decision ×1" in report.skip_breakdown()
    # The platform skip (a pre-run skip) is recorded on the decision record.
    platform = store.get(by_project[PLATFORM_PROJECT].decision_id)
    assert platform is not None
    extra = platform.__pydantic_extra__ or {}
    assert extra["last_dispatch_skip"]["code"] == "platform_incident_elsewhere"


def test_run_already_exists_skip_names_the_existing_run(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    d = _decision("Demo")
    store.save(d)
    runs.save(
        EngineerResult(decision_id=str(d.id), pr_url="https://x/pr/3", dry_run=False),
        project="Demo",
    )

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_success_runner(),
    )
    (outcome,) = report.outcomes
    assert outcome.status == "skipped"
    assert outcome.reason_code == "run_already_exists"
    assert str(d.id) in (outcome.reason_detail or "")
    assert "https://x/pr/3" in (outcome.reason_detail or "")
    after = store.get(d.id)
    assert after is not None
    extra = after.__pydantic_extra__ or {}
    assert extra["last_dispatch_skip"]["code"] == "run_already_exists"


def test_tasks_not_queued_skip_names_states_and_stamps_tasks(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    decision = _decision("Demo", summary="Sprint proposal for Demo")
    store.save(decision)
    blocked = _task(decision, "Wire the export")
    blocked.status = "blocked"
    blocked.payload["blocked_reason"] = "engineer produced no allowed file changes"
    tasks.save(blocked)
    in_flight = _task(decision, "Write the README")
    in_flight.status = "in_progress"
    tasks.save(in_flight)

    def runner(decision: Decision, *_a: Any, **_k: Any) -> EngineerResult:
        raise AssertionError("runner must not run when no task is queued")

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        task_store=tasks,
    )
    (outcome,) = report.outcomes
    assert outcome.status == "skipped"
    assert outcome.reason_code == "tasks_not_queued"
    detail = outcome.reason_detail or ""
    assert "Wire the export: blocked" in detail
    assert "engineer produced no allowed file changes" in detail
    assert "Write the README: in_progress" in detail
    # The pre-run skip is recorded on the task records HQ reads.
    for task_id in (blocked.id, in_flight.id):
        after = tasks.get(task_id)
        assert after is not None
        assert after.payload["last_dispatch_skip"]["code"] == "tasks_not_queued"


def test_engineer_skip_outcome_carries_the_classified_code(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    d = _decision("Demo")
    store.save(d)

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=_blocked_runner,
    )
    (outcome,) = report.outcomes
    assert outcome.status == "skipped"
    assert outcome.reason_code == "guardrail_claims"
    assert report.skips_by_reason() == {"guardrail_claims": 1}


def test_held_in_place_repair_closes_the_attempt_and_asks_no_one(tmp_path: Path) -> None:
    """A repair whose checks were red pushed nothing (beta design rule 2).
    The fix decision is closed so the repair loop can try again under its
    cap; it is not left APPROVED (which read as "repair queued" forever),
    re-run every sweep, or turned into an owner question."""
    from minions.questions.store import QuestionStore

    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    questions = QuestionStore(tmp_path / "q.json")

    manifests = load_active_manifests(PROJECTS_DIR)
    project = list(manifests.keys())[0]
    fix = _decision(project, summary="Fix changes requested on PR #99")
    fix.__pydantic_extra__["existing_pr_number"] = 99  # type: ignore[index]
    fix.__pydantic_extra__["existing_pr_branch"] = "minions/eng/some-feature"  # type: ignore[index]
    store.save(fix)

    def runner(decision: Decision, manifest: Any, **kw: Any) -> EngineerResult:
        return EngineerResult(
            decision_id=str(decision.id),
            skipped=True,
            skip_reason="preflight failed on step 'test' after 1 correction attempts",
            skip_reason_code="preflight_failed",
            dry_run=False,
        )

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        max_runs=1,
        questions_store=questions,
    )

    saved = store.get(fix.id)
    assert saved is not None and saved.status == DecisionStatus.EXECUTED
    held = runs.get(str(fix.id))
    assert held is not None and held.skipped is True
    assert questions.list_all() == []
    assert [o.reason_code for o in report.outcomes] == ["preflight_failed"]


def _github_returning_pr(pr: Any) -> Any:
    def factory(_manifest: Any) -> Any:
        class _Client:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *_: Any) -> None:
                return None

            def get_pull_request(self, _number: int) -> Any:
                if isinstance(pr, BaseException):
                    raise pr
                return pr

        return _Client()

    return factory


def _in_place_fix(store: DecisionStore, project: str) -> Decision:
    fix = _decision(project, summary="Fix changes requested on PR #99")
    fix.__pydantic_extra__["existing_pr_number"] = 99  # type: ignore[index]
    fix.__pydantic_extra__["existing_pr_branch"] = "minions/eng/some-feature"  # type: ignore[index]
    store.save(fix)
    return fix


def _run_in_place_fix(
    tmp_path: Path, github_factory: Any
) -> tuple[Any, Decision, DecisionStore, EngineerRunStore, list[str]]:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    manifests = load_active_manifests(PROJECTS_DIR)
    fix = _in_place_fix(store, list(manifests.keys())[0])
    calls: list[str] = []

    def runner(decision: Decision, manifest: Any, **_kw: Any) -> EngineerResult:
        calls.append(str(decision.id))
        return EngineerResult(
            decision_id=str(decision.id),
            pr_url="https://github.com/x/repo/pull/99",
            pr_number=99,
            dry_run=False,
        )

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=github_factory,
        dry_run=False,
        runner=runner,
        max_runs=1,
    )
    return report, fix, store, runs, calls


def test_a_repair_for_a_merged_pr_is_skipped_and_closed_out(tmp_path: Path) -> None:
    from types import SimpleNamespace

    report, fix, store, runs, calls = _run_in_place_fix(
        tmp_path, _github_returning_pr(SimpleNamespace(merged=True, state="closed"))
    )
    assert calls == []  # the engineer never ran
    (outcome,) = report.outcomes
    assert outcome.status == "skipped" and outcome.reason_code == "pr_already_closed"
    assert "merged" in (outcome.reason or "")
    assert runs.get(str(fix.id)) is None  # no run record: not a repair attempt
    saved = store.get(fix.id)
    assert saved is not None and saved.status is DecisionStatus.EXECUTED
    stamp = (saved.model_extra or {}).get("last_dispatch_skip") or {}
    assert stamp.get("code") == "pr_already_closed" and "merged" in stamp.get("reason", "")


def test_a_repair_for_a_closed_pr_is_skipped_and_closed_out(tmp_path: Path) -> None:
    from types import SimpleNamespace

    report, fix, store, runs, calls = _run_in_place_fix(
        tmp_path, _github_returning_pr(SimpleNamespace(merged=False, state="closed"))
    )
    assert calls == []
    (outcome,) = report.outcomes
    assert outcome.status == "skipped" and outcome.reason_code == "pr_already_closed"
    assert "closed" in (outcome.reason or "")
    assert runs.get(str(fix.id)) is None
    saved = store.get(fix.id)
    assert saved is not None and saved.status is DecisionStatus.EXECUTED


def test_a_repair_for_an_open_pr_executes_as_before(tmp_path: Path) -> None:
    from types import SimpleNamespace

    report, fix, _store, _runs, calls = _run_in_place_fix(
        tmp_path, _github_returning_pr(SimpleNamespace(merged=False, state="open"))
    )
    assert calls == [str(fix.id)] and report.executed == 1


def test_a_failed_live_pr_check_falls_through_to_execution(tmp_path: Path) -> None:
    report, fix, _store, _runs, calls = _run_in_place_fix(
        tmp_path, _github_returning_pr(RuntimeError("api down"))
    )
    assert calls == [str(fix.id)] and report.executed == 1


def test_a_successful_in_place_repair_closes_its_task_run(tmp_path: Path, monkeypatch: Any) -> None:
    """The stalled-at-resume leak, end to end: the repair succeeds, its
    row is stripped of the PR, and its task run must end terminal —
    not flipped back to running by the mirror."""
    from minions.runs.mirror import MirroredEngineerRunStore, task_run_id
    from minions.runs.store import RunStore

    tenant = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", tenant)
    store = DecisionStore(tmp_path / "decisions.json")
    run_store = RunStore(tmp_path / "runs.json")
    runs = MirroredEngineerRunStore(EngineerRunStore(tmp_path / "eng.json"), run_store)

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = list(manifests.values())[0]
    runs.save(
        EngineerResult(
            decision_id="orig-decision",
            pr_url="https://github.com/x/repo/pull/99",
            pr_number=99,
            branch_name="minions/eng/some-feature",
            dry_run=False,
        ),
        project=manifest.name,
        tenant_id=None,
    )
    fix = _in_place_fix(store, list(manifests.keys())[0])

    def runner(decision: Decision, _manifest: Any, **_kw: Any) -> EngineerResult:
        return EngineerResult(
            decision_id=str(decision.id),
            pr_url="https://github.com/x/repo/pull/99",
            pr_number=99,
            branch_name="minions/eng/some-feature",
            dry_run=False,
        )

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        max_runs=1,
    )

    assert report.executed == 1
    repair = runs.get(str(fix.id))
    assert repair is not None and repair.pr_url is None
    assert repair.repair_of_decision_id == "orig-decision"
    run = run_store.get(tenant, task_run_id(tenant, str(fix.id), None))
    assert run is not None and run.state == "succeeded"


def test_execute_assigns_the_backlog_before_it_dispatches(tmp_path: Path) -> None:
    """Beta design rule 5: an unassigned task becomes queued in the same pass
    that dispatches, instead of waiting for a cron the hosted path never runs."""
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    tasks = TaskStore(tmp_path / "tasks.json")
    decision = _decision("Demo")
    store.save(decision)
    waiting = _task(decision, "Add the changelog")
    waiting.owner_agent_id = None
    waiting.owner_display_name = None
    waiting.status = "unassigned"
    tasks.save(waiting)

    ran: list[str] = []

    def runner(d: Decision, manifest: Any, **kw: Any) -> EngineerResult:
        ran.append(kw["task"].title if kw.get("task") else "")
        return EngineerResult(decision_id=str(d.id), pr_url="https://x/pull/1", dry_run=False)

    run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=store,
        engineer_runs_store=runs,
        open_github_client=_fake_github_client,
        dry_run=False,
        runner=runner,
        task_store=tasks,
        assign_backlog=True,
        max_runs=1,
    )

    assert ran == ["Add the changelog"]
    assert tasks.get(waiting.id).status != "unassigned"  # type: ignore[union-attr]


# ---- #751: a deterministic block on a task-less decision is not re-paid -----------


def test_a_taskless_block_is_kept_so_the_next_sweep_does_not_pay_again(
    tmp_path: Path,
) -> None:
    """twin a9cfe4c5 (Dec 28): an approved order that is not a code change
    produced no allowed file changes, had no task to mark blocked, and was
    picked, paid for and blocked again every hourly sweep."""
    from minions.crews.skip_reasons import NO_ALLOWED_CHANGES, RUN_ALREADY_EXISTS
    from minions.models.question import QuestionStatus
    from minions.questions.store import QuestionStore

    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    questions = QuestionStore(tmp_path / "questions.json")
    d = _decision("Demo")
    store.save(d)
    calls: list[str] = []

    def runner(decision: Decision, manifest: Any, **_kw: Any) -> EngineerResult:
        calls.append(str(decision.id))
        return EngineerResult(
            decision_id=str(decision.id),
            skipped=True,
            skip_reason="engineer produced no allowed file changes",
            dry_run=False,
        )

    kwargs: dict[str, Any] = {
        "projects_dir": PROJECTS_DIR, "store": store, "engineer_runs_store": runs,
        "open_github_client": _fake_github_client, "dry_run": False, "runner": runner,
        "questions_store": questions,
    }  # fmt: skip
    first = run_execute_approved(**kwargs)
    (o,) = first.outcomes
    assert o.blocked and o.reason_code == NO_ALLOWED_CHANGES
    second = run_execute_approved(**kwargs)
    (again,) = second.outcomes
    assert again.reason_code == RUN_ALREADY_EXISTS and not again.blocked
    assert "no allowed file changes" in (again.reason_detail or "")
    assert calls == [str(d.id)]  # paid once, not every sweep
    assert len(questions.list_by_status(QuestionStatus.ESCALATED)) == 1


def test_a_taskless_preflight_failure_is_still_retried(tmp_path: Path) -> None:
    """A preflight failure can be a flaky step, so the next sweep may try again."""
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    d = _decision("Demo")
    store.save(d)
    calls: list[str] = []

    def runner(decision: Decision, manifest: Any, **_kw: Any) -> EngineerResult:
        calls.append(str(decision.id))
        return EngineerResult(
            decision_id=str(decision.id),
            skipped=True,
            skip_reason="preflight failed on step 'test' after 1 correction attempts",
            preflight_attempted=True,
            preflight_ok=False,
            dry_run=False,
        )

    kwargs: dict[str, Any] = {
        "projects_dir": PROJECTS_DIR, "store": store, "engineer_runs_store": runs,
        "open_github_client": _fake_github_client, "dry_run": False, "runner": runner,
    }  # fmt: skip
    run_execute_approved(**kwargs)
    run_execute_approved(**kwargs)
    assert calls == [str(d.id), str(d.id)]
    assert runs.get(str(d.id)) is None


def test_a_dry_run_block_keeps_nothing(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "engineer_runs.json")
    d = _decision("Demo")
    store.save(d)
    run_execute_approved(
        projects_dir=PROJECTS_DIR, store=store, engineer_runs_store=runs,
        open_github_client=_fake_github_client, dry_run=True,
        runner=lambda decision, manifest, **_k: EngineerResult(
            decision_id=str(decision.id), skipped=True,
            skip_reason="engineer produced no allowed file changes", dry_run=True,
        ),
    )  # fmt: skip
    assert runs.get(str(d.id)) is None
