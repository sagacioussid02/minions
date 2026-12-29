"""Tests for the scheduled (cron) entrypoints."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions import activity
from minions.activity import ActivityEntry, append, read_log, set_log_path
from minions.agile.store import AgileStore
from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.store import QuestionStore
from minions.scheduled import (
    run_crew_heartbeat,
    run_daily_monitor,
    run_friday_digest,
    run_scrum,
    run_weekly_planning,
)


class _RecordingNotifier:
    def __init__(self) -> None:
        self.approval_requests: list[Decision] = []
        self.resolutions: list[Decision] = []
        self.texts: list[tuple[str, str]] = []

    def notify_approval_request(self, decision: Decision) -> None:
        self.approval_requests.append(decision)

    def notify_decision_resolved(self, decision: Decision) -> None:
        self.resolutions.append(decision)

    def notify_text(self, *, subject: str, body: str) -> None:
        self.texts.append((subject, body))


def _write_manifest(projects_dir: Path, name: str, source_path: Path) -> None:
    yaml_text = (
        f"name: {name}\n"
        f"description: test fixture\n"
        f"source:\n"
        f"  kind: local\n"
        f"  path: {source_path}\n"
        f"  default_branch: main\n"
        f"weekly_budget_usd: 1.0\n"
        f"monthly_budget_usd: 4.0\n"
        f"owner: t@t\n"
    )
    (projects_dir / f"{name}.yaml").write_text(yaml_text)


@pytest.fixture
def fake_portfolio(tmp_path: Path) -> tuple[Path, Path]:
    """Two tiny local projects in their own directories under tmp_path."""
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir()

    proj_a = tmp_path / "alpha"
    proj_a.mkdir()
    (proj_a / "README.md").write_text("# alpha")
    (proj_a / "package.json").write_text(json.dumps({"dependencies": {"x": "1"}}))

    proj_b = tmp_path / "beta"
    proj_b.mkdir()
    (proj_b / "README.md").write_text("# beta")
    (proj_b / "openspec").mkdir()
    (proj_b / "openspec" / "tasks.md").write_text(
        "| 1 | a | ✅ Done | f |\n| 2 | b | ⬜ Todo | g |\n"
    )

    _write_manifest(projects_dir, "alpha", proj_a)
    _write_manifest(projects_dir, "beta", proj_b)

    return projects_dir, tmp_path


def test_daily_monitor_emits_one_entry_per_project(fake_portfolio: tuple[Path, Path]) -> None:
    projects_dir, _ = fake_portfolio
    report = run_daily_monitor(projects_dir=projects_dir)
    names = sorted(e.project for e in report.entries)
    assert names == ["alpha", "beta"]
    by_name = {e.project: e for e in report.entries}
    assert by_name["alpha"].status == "ok"
    assert by_name["beta"].status == "ok"
    assert by_name["beta"].tasks_remaining == 1


def test_daily_monitor_isolates_per_project_failure(
    fake_portfolio: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir, _ = fake_portfolio
    from minions.scheduled import daily_monitor as dm

    real = dm.build_profile

    def boom(manifest: Manifest, **kwargs: object) -> object:
        if manifest.name == "alpha":
            raise RuntimeError("forced failure")
        return real(manifest, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(dm, "build_profile", boom)
    report = run_daily_monitor(projects_dir=projects_dir)
    by_name = {e.project: e for e in report.entries}
    assert by_name["alpha"].status == "error"
    assert "forced failure" in (by_name["alpha"].error or "")
    assert by_name["beta"].status == "ok"


def test_crew_heartbeat_records_project_and_shared_checkins(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    activity_path = tmp_path / "activity.jsonl"
    set_log_path(activity_path)

    try:
        report = run_crew_heartbeat(
            projects_dir=projects_dir,
            now=datetime(2026, 12, 7, 8, tzinfo=UTC),
        )

        assert report.errored == 0
        assert report.checked_in == 3
        by_scope = {outcome.scope: outcome for outcome in report.outcomes}
        assert "project:alpha" in by_scope
        assert "project:beta" in by_scope
        assert "shared" in by_scope
        assert "product_owner" in by_scope["project:alpha"].roles
        assert "engineer" in by_scope["project:alpha"].roles
        assert "ceo" in by_scope["shared"].roles
        assert "code_auditor" in by_scope["shared"].roles

        events = [event for event in read_log(activity_path) if event.event == "crew_checkin"]
        assert len(events) == 3
        assert events[0].crew == "crew_heartbeat"
        assert "tech_team_lead" in events[0].agents
    finally:
        activity._log_path_override = None
        activity._force_jsonl = False


def test_heartbeat_records_missed_scrum_once_after_grace_window(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    activity_path = tmp_path / "activity.jsonl"
    set_log_path(activity_path)
    alpha_manifest_path = projects_dir / "alpha.yaml"
    alpha_manifest_path.write_text(alpha_manifest_path.read_text() + "tenant_id: tenant-a\n")
    now = datetime(2026, 12, 9, 15, 59, tzinfo=UTC)
    scheduled_planning = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
    planned_project = sorted(("alpha", "beta"))[scheduled_planning.isocalendar().week % 2]
    append(
        ActivityEntry(
            timestamp=scheduled_planning,
            event="sprint_planned",
            run_id="planning-success",
            crew="planning",
            project=planned_project,
            decision_id="decision-1",
            agents=(),
            tenant_id="tenant-a" if planned_project == "alpha" else None,
        ),
        path=activity_path,
    )
    append(
        ActivityEntry(
            timestamp=datetime(2026, 12, 9, 14, 30, tzinfo=UTC),
            event="scrum_created",
            run_id="other-tenant-scrum",
            crew="scrum",
            project="alpha",
            decision_id="",
            agents=(),
            tenant_id="tenant-b",
        ),
        path=activity_path,
    )

    try:
        before_grace = run_crew_heartbeat(
            projects_dir=projects_dir,
            activity_log_path=activity_path,
            now=now,
        )
        assert before_grace.missed == 0

        after_grace = run_crew_heartbeat(
            projects_dir=projects_dir,
            activity_log_path=activity_path,
            now=now + timedelta(minutes=1),
        )
        assert after_grace.missed == 2
        assert {ritual.ritual for ritual in after_grace.missed_rituals} == {"scrum"}
        assert {ritual.project for ritual in after_grace.missed_rituals} == {"alpha", "beta"}

        repeated = run_crew_heartbeat(
            projects_dir=projects_dir,
            activity_log_path=activity_path,
            now=now + timedelta(minutes=2),
        )
        assert repeated.missed == 0

        incidents = [
            json.loads(line)
            for line in activity_path.read_text().splitlines()
            if json.loads(line)["event"] == "ritual_missed"
        ]
        assert len(incidents) == 2
        assert all(item["ritual"] == "scrum" for item in incidents)
        assert all(item["expected_at"] == "2026-12-09T14:00:00+00:00" for item in incidents)
    finally:
        activity._log_path_override = None
        activity._force_jsonl = False


def test_ritual_schedule_config_matches_workflow_crons() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    schedules = json.loads((repo_root / "src/minions/scheduled/ritual_schedules.json").read_text())

    for ritual in schedules.values():
        workflow = (repo_root / ritual["workflow"]).read_text()
        pattern = rf"^\s*-\s*cron:\s*['\"]?{re.escape(ritual['cron'])}['\"]?\s*(?:#.*)?$"
        assert re.search(pattern, workflow, re.MULTILINE)


def test_weekly_planning_submits_one_decision_per_project(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    notifier = _RecordingNotifier()

    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=store,
        notifier=notifier,
        dry_run=True,
    )
    assert report.submitted == 2
    assert report.errored == 0
    assert len(notifier.approval_requests) == 2
    assert len(store.list_all()) == 2
    decision = store.list_all()[0]
    assert decision.diff_or_plan is not None
    assert "## Planning conversation" in decision.diff_or_plan
    assert "Product Owner → Principal Engineer" in decision.diff_or_plan
    assert "Principal Engineer → Manager" in decision.diff_or_plan
    assert "Manager → Operator" in decision.diff_or_plan


def test_weekly_planning_records_sprint_ritual(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    agile = AgileStore(tmp_path / "agile.json")

    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=store,
        notifier=_RecordingNotifier(),
        dry_run=True,
        projects=["alpha"],
        agile_store=agile,
        activity_log_path=tmp_path / "activity.jsonl",
    )

    assert report.submitted == 1
    rituals = agile.list_rituals("alpha")
    assert len(rituals) == 1
    assert rituals[0].ritual == "sprint_planning"
    assert rituals[0].related_decision_ids


def test_scrum_records_blockers_and_next_actions(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    agile = AgileStore(tmp_path / "agile.json")
    questions = QuestionStore(tmp_path / "questions.json")
    pending = Decision(
        project="alpha",
        type=DecisionType.FEATURE,
        summary="Needs approval",
        rationale="test",
        proposer_role="manager",
        proposer_agent_id="manager@alpha",
        status=DecisionStatus.PENDING,
    )
    decisions.save(pending)
    result = EngineerResult(
        decision_id=str(pending.id),
        pr_url="https://github.com/x/alpha/pull/1",
        pr_number=1,
        branch_name="minions/eng/test",
        files_changed=["README.md"],
    )
    run = runs.save(result, project="alpha")
    run.ci_conclusion = "failure"
    runs.update(run)
    q = QuestionRecord(
        project="alpha",
        asker_role="manager",
        asker_agent_id="manager@alpha",
        target_role="product_owner",
        question="What should ship next?",
        status=QuestionStatus.OPEN,
    )
    questions.save(q)

    report = run_scrum(
        projects_dir=projects_dir,
        store=decisions,
        engineer_runs_store=runs,
        agile_store=agile,
        questions_store=questions,
        activity_log_path=tmp_path / "activity.jsonl",
    )

    alpha = next(o for o in report.outcomes if o.project == "alpha")
    assert alpha.status == "recorded"
    assert any("failing CI" in b for b in alpha.blockers)
    assert any("waiting for your approval" in b for b in alpha.blockers)
    ritual = agile.list_rituals("alpha")[0]
    assert ritual.ritual == "scrum"
    assert "alpha scrum" in ritual.summary


def test_scrum_projects_filter_limits_to_named_projects(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    """Mirrors run_weekly_planning's existing projects= filter — used by the
    tenant-scoped bootstrap dispatch so only that tenant's projects run."""
    projects_dir, _ = fake_portfolio
    report = run_scrum(
        projects_dir=projects_dir,
        store=DecisionStore(tmp_path / "decisions.json"),
        engineer_runs_store=EngineerRunStore(tmp_path / "runs.json"),
        agile_store=AgileStore(tmp_path / "agile.json"),
        activity_log_path=tmp_path / "activity.jsonl",
        projects=["alpha"],
    )
    assert [o.project for o in report.outcomes] == ["alpha"]


def test_weekly_planning_can_scan_one_project(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    notifier = _RecordingNotifier()

    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=store,
        notifier=notifier,
        dry_run=True,
        projects=["beta"],
    )

    assert report.submitted == 1
    assert [o.project for o in report.outcomes] == ["beta"]
    assert [d.project for d in store.list_all()] == ["beta"]


def test_weekly_planning_rotate_plans_one_project(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    notifier = _RecordingNotifier()

    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=store,
        notifier=notifier,
        dry_run=True,
        rotate=True,
    )

    # Budget mode: exactly one project per run (cycling the portfolio by ISO
    # week), even though the fake portfolio has two active projects.
    assert report.submitted == 1
    assert len(report.outcomes) == 1
    assert report.outcomes[0].project in {"alpha", "beta"}


def test_weekly_planning_isolates_failure(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    notifier = _RecordingNotifier()

    from minions.scheduled import weekly_planning as wp

    real = wp.run_planning_crew

    def maybe_boom(manifest: Manifest, **kwargs: object) -> object:
        if manifest.name == "alpha":
            raise RuntimeError("forced planning failure")
        return real(manifest, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(wp, "run_planning_crew", maybe_boom)

    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=store,
        notifier=notifier,
        dry_run=True,
    )
    assert report.submitted == 1
    assert report.errored == 1
    by_proj = {o.project: o for o in report.outcomes}
    assert by_proj["alpha"].status == "error"
    assert by_proj["beta"].status == "submitted"


def test_friday_digest_aggregates_window_and_sends_via_notifier(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    notifier = _RecordingNotifier()

    # Seed two decisions: one pending, one approved.
    pending = Decision(
        project="alpha",
        type=DecisionType.FEATURE,
        summary="add thing",
        rationale="r",
        diff_or_plan="p",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="mgr@alpha#1",
    )
    approved = Decision(
        project="beta",
        type=DecisionType.BUG,
        summary="fix thing",
        rationale="r",
        diff_or_plan="p",
        risk="low",
        proposer_role="manager",
        proposer_agent_id="mgr@beta#1",
        status=DecisionStatus.APPROVED,
    )
    store.save(pending)
    store.save(approved)

    report = run_friday_digest(
        projects_dir=projects_dir,
        store=store,
        notifier=notifier,
    )
    assert report.pending == 1
    assert report.approved == 1
    assert "Awaiting your review" in report.body
    assert len(notifier.texts) == 1
    assert notifier.texts[0][0] == "Minions weekly digest"


def test_friday_digest_does_not_send_when_send_false(
    fake_portfolio: tuple[Path, Path], tmp_path: Path
) -> None:
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    notifier = _RecordingNotifier()
    run_friday_digest(
        projects_dir=projects_dir,
        store=store,
        notifier=notifier,
        send=False,
    )
    assert notifier.texts == []


def test_a_failed_owner_notification_leaves_the_proposal_submitted_and_loud(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#226: the proposal was created, but the run (and the job) reported a
    failure and went dead. Now it is submitted, with the notification failure
    named in the outcome, stored on the Decision, and in the activity log."""
    from minions import activity
    from minions.approval import service

    class DeadNotifier(_RecordingNotifier):
        def notify_approval_request(self, decision: Decision) -> None:
            raise ConnectionError("Connection unexpectedly closed")

    monkeypatch.setattr(service, "NOTIFY_RETRY_DELAYS", ())
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    log = tmp_path / "activity.jsonl"
    activity._log_path_override = log
    activity._force_jsonl = True
    try:
        report = run_weekly_planning(
            projects_dir=projects_dir, store=store, notifier=DeadNotifier(), dry_run=True
        )
    finally:
        activity._log_path_override = None
        activity._force_jsonl = False

    assert report.submitted == 2
    assert report.errored == 0
    for outcome in report.outcomes:
        assert outcome.error == "owner notification FAILED: Connection unexpectedly closed"
    for decision in store.list_all():
        assert decision.status is DecisionStatus.PENDING
        assert decision.notification_error == "ConnectionError: Connection unexpectedly closed"
    events = [json.loads(line)["event"] for line in log.read_text().splitlines()]
    assert events.count("notification_failed") == 2


# ---- #415: no repo profile, no plan ------------------------------------------


def test_a_real_planning_run_fails_loudly_when_the_repo_cannot_be_read(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.scheduled import weekly_planning as wp

    def unreadable(*_a: object, **_k: object) -> object:
        raise RuntimeError("clone failed: repository not found")

    monkeypatch.setattr(wp, "build_profile", unreadable)
    projects_dir, _ = fake_portfolio
    store = DecisionStore(tmp_path / "decisions.json")
    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=store,
        notifier=_RecordingNotifier(),
        dry_run=False,
        api_key="sk-test",
    )
    assert report.submitted == 0
    assert report.errored == 2
    assert "could not read the repo" in (report.outcomes[0].error or "")
    assert "clone failed" in (report.outcomes[0].error or "")
    assert store.list_all() == []


def test_a_dry_run_still_plans_without_a_profile(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.scheduled import weekly_planning as wp

    def unreadable(*_a: object, **_k: object) -> object:
        raise RuntimeError("clone failed")

    monkeypatch.setattr(wp, "build_profile", unreadable)
    projects_dir, _ = fake_portfolio
    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=DecisionStore(tmp_path / "decisions.json"),
        notifier=_RecordingNotifier(),
        dry_run=True,
    )
    assert report.submitted == 2


# ---- project-direction A1: the first profile is the baseline -----------------


def test_a_real_planning_run_records_the_baseline_before_the_crew_runs(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.baseline.store import BaselineStore
    from minions.scheduled import weekly_planning as wp
    from tests.test_plan_grounding import _profile

    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", "founder")
    monkeypatch.setattr(wp, "build_profile", lambda *_a, **_k: _profile(has_tests=True))

    def crew_down(*_a: object, **_k: object) -> object:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(wp, "run_planning_crew", crew_down)
    baselines = BaselineStore(tmp_path / "baselines.json")
    projects_dir, _ = fake_portfolio
    run_weekly_planning(
        projects_dir=projects_dir,
        store=DecisionStore(tmp_path / "decisions.json"),
        notifier=_RecordingNotifier(),
        dry_run=False,
        api_key="sk-test",
        baseline_store=baselines,
    )
    for name in ("alpha", "beta"):
        b = baselines.get("founder", name)
        assert b is not None and b.source == "onboarding" and b.facts.has_tests is True


def test_a_dry_run_writes_no_baseline(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.baseline.store import BaselineStore

    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", "founder")
    baselines = BaselineStore(tmp_path / "baselines.json")
    projects_dir, _ = fake_portfolio
    run_weekly_planning(
        projects_dir=projects_dir,
        store=DecisionStore(tmp_path / "decisions.json"),
        notifier=_RecordingNotifier(),
        dry_run=True,
        baseline_store=baselines,
    )
    assert not (tmp_path / "baselines.json").exists()


# ---- run-records task 4: a plan is a run -------------------------------------


def test_a_real_plan_is_a_run_that_succeeds_when_submitted(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.runs.store import RunStore
    from minions.scheduled import weekly_planning as wp

    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", "11111111-1111-1111-1111-111111111111")
    real = wp.run_planning_crew
    monkeypatch.setattr(wp, "run_planning_crew", lambda m, **kw: real(m, **{**kw, "dry_run": True}))
    runs = RunStore(tmp_path / "runs.json")
    projects_dir, _ = fake_portfolio
    report = run_weekly_planning(
        projects_dir=projects_dir,
        store=DecisionStore(tmp_path / "decisions.json"),
        notifier=_RecordingNotifier(),
        dry_run=False,
        api_key="sk-test",
        run_store=runs,
    )
    plans = [r for r in runs._runs() if r.kind == "plan"]
    assert len(plans) == report.submitted
    assert {"alpha", "beta"} <= {r.project for r in plans}
    assert all(r.state == "succeeded" for r in plans)


def test_a_crashed_plan_is_a_machinery_failure(
    fake_portfolio: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.runs.store import RunStore
    from minions.scheduled import weekly_planning as wp

    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", "11111111-1111-1111-1111-111111111111")

    def crew_down(*_a: object, **_k: object) -> object:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(wp, "run_planning_crew", crew_down)
    runs = RunStore(tmp_path / "runs.json")
    projects_dir, _ = fake_portfolio
    run_weekly_planning(
        projects_dir=projects_dir,
        store=DecisionStore(tmp_path / "decisions.json"),
        notifier=_RecordingNotifier(),
        dry_run=False,
        api_key="sk-test",
        run_store=runs,
    )
    plans = [r for r in runs._runs() if r.kind == "plan"]
    assert {"alpha", "beta"} <= {r.project for r in plans}
    assert all(r.failure is not None and r.failure.kind == "machinery" for r in plans)
