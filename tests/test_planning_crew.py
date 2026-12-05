from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from minions.crews import planning
from minions.crews.planning import _infer_risk, run_planning_crew
from minions.models.decision import DecisionStatus, DecisionType
from minions.models.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_dry_run_returns_pending_decision():
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    decision = run_planning_crew(manifest, dry_run=True)
    assert decision.project == "Demo"
    assert decision.type is DecisionType.FEATURE
    assert decision.status is DecisionStatus.PENDING
    assert "DRY RUN" in decision.summary
    assert decision.diff_or_plan is not None
    assert decision.proposer_role == "manager"


def test_dry_run_assigns_low_risk():
    manifest = load_manifest(REPO_ROOT / "projects" / "demo_three.yaml")
    decision = run_planning_crew(manifest, dry_run=True)
    assert decision.risk == "low"


def test_infer_risk_high():
    assert _infer_risk("Plan...\nRisk: high") == "high"


def test_infer_risk_medium():
    assert _infer_risk("...risk score: medium ...") == "medium"


def test_infer_risk_default_low():
    assert _infer_risk("Plan with no risk declaration") == "low"


def test_dry_run_with_profile_includes_grounding_signals(tmp_path: Path):
    """Profile context should be threaded into the dry-run plan text."""
    from minions.models.manifest import Manifest
    from minions.onboarding.profile import (
        PackageFile,
        ProjectProfile,
        TasksMdSummary,
    )

    manifest = Manifest.model_validate(
        {
            "name": "demo",
            "description": "test",
            "source": {"kind": "local", "path": str(tmp_path), "default_branch": "main"},
            "weekly_budget_usd": 1.0,
            "monthly_budget_usd": 4.0,
            "owner": "owner@example.com",
        }
    )
    profile = ProjectProfile(
        project="demo",
        source_kind="local",
        source_path=str(tmp_path),
        languages={"ts": 5},
        package_files=[PackageFile(path="package.json", kind="npm", dep_count=27)],
        tasks_md=TasksMdSummary(path="openspec/tasks.md", total=71, done=19, remaining=52),
        todo_count=3,
    )
    decision = run_planning_crew(manifest, dry_run=True, profile=profile)
    assert decision.diff_or_plan is not None
    plan = decision.diff_or_plan
    assert "Grounding signals" in plan
    assert "52 items remaining" in plan
    assert "npm" in plan
    assert "3 TODO/FIXME" in plan


def test_live_planning_preserves_grounded_plan_if_retry_has_no_items(monkeypatch):
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(
        planning,
        "_run_debate_planning_pipeline",
        lambda **kwargs: '{"goal":"g","docs":[{"title":"Add contributing guide"}]}',
    )

    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **kwargs: '{"goal":"g"}')
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert decision.structured_plan is not None
    assert decision.structured_plan.docs[0].title == "Add contributing guide"


@pytest.mark.parametrize(
    "initial", ["", '{"goal":"g"}', "unstructured output", '{"goal":"g","docs":[{"title":"  "}]}']
)
def test_live_planning_fails_instead_of_submitting_empty_sprint(monkeypatch, initial):
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **kwargs: initial)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **kwargs: '{"goal":"g"}')
    with pytest.raises(ValueError, match="no actionable structured sprint plan"):
        run_planning_crew(manifest, dry_run=False, api_key="test")


@pytest.mark.parametrize("initial", ['{"goal":"g"}', "unstructured output"])
def test_live_planning_uses_actionable_retry(monkeypatch, initial):
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **kwargs: initial)
    monkeypatch.setattr(
        planning,
        "_retry_manager_synthesis",
        lambda **kwargs: '{"goal":"g","bugs":[{"title":"Fix issue"}]}',
    )
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert decision.structured_plan is not None
    assert decision.structured_plan.bugs[0].title == "Fix issue"


def test_live_planning_uses_retry_for_risk_inference(monkeypatch):
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **kwargs: '{"goal":"g"}')
    monkeypatch.setattr(
        planning,
        "_retry_manager_synthesis",
        lambda **kwargs: '{"goal":"g","bugs":[{"title":"Fix issue","rationale":"Risk: high"}]}',
    )
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert decision.risk == "high"


def test_persistent_guidance_reaches_debate_and_synthesis(monkeypatch):
    import crewai

    from minions.crews import factory

    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    manifest.planning_guidance = "Prioritize the contributor guide."
    agent = SimpleNamespace(display_name="Test")
    descriptions = []

    def fake_task(**kwargs):
        descriptions.append(kwargs["description"])
        return SimpleNamespace(output=None)

    class FakeCrew:
        def __init__(self, **kwargs):
            pass

        def kickoff(self):
            return '{"goal":"g","docs":[{"title":"Guide"}]}'

    monkeypatch.setattr(crewai, "Task", fake_task)
    monkeypatch.setattr(crewai, "Crew", FakeCrew)
    monkeypatch.setattr(factory, "make_crewai_agent", lambda *args, **kwargs: object())
    monkeypatch.setattr(planning, "build_named_agent", lambda *args, **kwargs: agent)
    monkeypatch.setattr(planning, "crew_run", lambda **kwargs: nullcontext("run"))
    monkeypatch.setattr("minions.transcripts.capture.record_task_default", lambda **kwargs: None)
    planning._run_debate_planning_pipeline(
        project=manifest.name,
        manifest=manifest,
        profile=None,
        api_key="test",
        po_min=agent,
        princ_min=agent,
        mgr_min=agent,
    )
    assert "Prioritize the contributor guide." in descriptions[0]
    assert "Prioritize the contributor guide." in descriptions[-1]
    assert "do not assume it is approved" in descriptions[-1]


def test_persistent_guidance_reaches_fallback_and_retry(monkeypatch):
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    manifest.planning_guidance = "Prioritize the contributor guide."
    seen = []

    def failed_debate(**kwargs):
        raise RuntimeError("debate failed")

    def fallback(**kwargs):
        seen.append(kwargs["guidance"])
        return '{"goal":"g"}'

    def retry(**kwargs):
        seen.append(kwargs["guidance"])
        return '{"goal":"g","docs":[{"title":"Guide"}]}'

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", failed_debate)
    monkeypatch.setattr(planning, "_run_legacy_planning_pipeline", fallback)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", retry)
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert seen == [manifest.planning_guidance, manifest.planning_guidance]
    assert decision.structured_plan is not None
    assert decision.structured_plan.docs[0].title == "Guide"
