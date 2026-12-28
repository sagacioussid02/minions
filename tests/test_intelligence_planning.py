"""company-knowledge K-3: planning reads one pinned baseline and cites it.

Each test names the scenario it covers in
openspec/changes/company-knowledge-sprint-contract/specs/company-knowledge/spec.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.crews import planning
from minions.crews.planning import run_planning_crew
from minions.intelligence.collect import GitHubInputs, GitSnapshot, OwnerInputs
from minions.intelligence.planning import (
    KnowledgeContext,
    knowledge_context,
    planning_knowledge,
    stamp_knowledge,
)
from minions.intelligence.refresh import SWITCH, refresh
from minions.intelligence.store import IntelligenceStore
from minions.models.manifest import load_manifest
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.startup.identity import ProjectRef
from tests.test_intelligence_refresh import GO_REPO, commit, repo

REPO_ROOT = Path(__file__).resolve().parents[1]
AT = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
T2 = "22042ccc-806e-4a95-97d8-cc3339d23023"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
P2 = "1a2b3c4d-5b1c-4c9e-9b8e-6a1f4c7d2e10"
REF = ProjectRef(tenant_id=T, project_id=P, name="go-tally")
OTHER = ProjectRef(tenant_id=T, project_id=P2, name="ts-tally")
OTHER_TENANT = ProjectRef(tenant_id=T2, project_id=P, name="go-tally")


@pytest.fixture(autouse=True)
def _switch_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SWITCH, raising=False)


def _gh(sha: str) -> GitHubInputs:
    return GitHubInputs(
        check_runs=[
            {"name": "ci", "head_sha": sha, "status": "completed", "conclusion": "success"}
        ],
        deployments=[],
        open_issues=[],
        open_prs=[],
        revision="r",
    )


def _write(store: Any, root: Path, sha: str, ref: ProjectRef, *, at: datetime = AT) -> Any:
    return refresh(
        store,
        ref,
        snapshot=GitSnapshot(root, sha),
        github=_gh(sha),
        owner=OwnerInputs(goals=["ship v1"], roster={"po": "po"}, revision="d"),
        reason="manual",
        now=at,
    )


def _plan(*items: PlanItem) -> StructuredSprintPlan:
    return StructuredSprintPlan(goal="g", features=list(items))


def test_planning_pins_and_shows_cited_facts(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    written = _write(store, root, sha, REF)
    ctx = knowledge_context(store, REF)
    assert ctx.pinned and (ctx.baseline_id, ctx.version, ctx.repo_sha) == (
        written.baseline_id,
        1,
        sha,
    )
    assert "## What we know about this project" in ctx.note
    some = next(iter(ctx.citable))
    assert f"[{some}]" in ctx.note or len(ctx.citable) > 20


def test_a_refresh_landing_mid_plan_keeps_the_pinned_version(tmp_path: Path) -> None:
    """Scenario: A refresh lands mid-plan."""
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    _write(store, root, sha, REF)
    ctx = knowledge_context(store, REF)
    sha2 = commit(root, {"a.go": "package main\n"})
    newer = _write(store, root, sha2, REF, at=AT + timedelta(hours=1))
    assert newer.version == 2
    cited = sorted(ctx.citable)[:2]
    plan = stamp_knowledge(_plan(PlanItem(title="Add rounding", evidence_facts=cited)), ctx)
    assert plan.knowledge["version"] == 1 and plan.knowledge["baseline_id"] == ctx.baseline_id
    assert plan.features[0].evidence_facts == cited and plan.knowledge["rejected"] == []
    # The newer version's ids are not citable from this pin.
    newer_ctx = knowledge_context(store, REF)
    assert not (newer_ctx.citable & ctx.citable)
    stale = stamp_knowledge(_plan(PlanItem(title="x", evidence_facts=cited)), newer_ctx)
    assert stale.features[0].evidence_facts == [] and stale.knowledge["rejected"] == sorted(cited)


def test_a_citation_from_another_project_or_tenant_is_rejected(tmp_path: Path) -> None:
    """Scenario: A citation from another project."""
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    _write(store, root, sha, REF)
    _write(store, root, sha, OTHER)
    mine, theirs = knowledge_context(store, REF), knowledge_context(store, OTHER)
    foreign = sorted(theirs.citable)[0]
    own = sorted(mine.citable)[0]
    plan = stamp_knowledge(
        _plan(PlanItem(title="x", evidence_facts=[own, foreign, "made-up"])), mine
    )
    assert plan.features[0].evidence_facts == [own]
    assert plan.knowledge["rejected"] == sorted([foreign, "made-up"])
    assert plan.knowledge["cited_items"] == 1 and plan.knowledge["items"] == 1
    assert knowledge_context(store, OTHER_TENANT).pinned is False


def test_no_baseline_plans_as_before_and_says_so(tmp_path: Path) -> None:
    """Scenario: No baseline yet."""
    store = IntelligenceStore(tmp_path / "i.json")
    ctx = knowledge_context(store, REF)
    assert not ctx.pinned and ctx.note == "" and ctx.missing
    plan = stamp_knowledge(_plan(PlanItem(title="x", evidence_facts=["anything"])), ctx)
    assert plan.features[0].evidence_facts == []
    assert plan.knowledge == {"missing": "no knowledge baseline yet", "rejected": ["anything"]}


def test_without_a_context_the_plan_is_untouched() -> None:
    plan = _plan(PlanItem(title="x"))
    assert stamp_knowledge(plan, None) is plan


def test_restricted_facts_are_neither_shown_nor_citable(tmp_path: Path) -> None:
    """Scenario: Restricted facts."""
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    written = _write(store, root, sha, REF)
    data = store._load()
    facts = data["facts"][written.baseline_id]
    facts[0]["sensitivity"] = "restricted"
    hidden_id, hidden_subject = facts[0]["id"], facts[0]["subject"]
    store._save(data)
    ctx = knowledge_context(store, REF)
    assert hidden_id not in ctx.citable and hidden_id not in ctx.note
    assert f"/{hidden_subject}:" not in ctx.note and ctx.withheld == 1


def test_uncited_orders_are_still_planned_in_shadow(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    _write(store, root, sha, REF)
    ctx = knowledge_context(store, REF)
    plan = stamp_knowledge(_plan(PlanItem(title="a"), PlanItem(title="b")), ctx)
    assert plan.total_items() == 2 and plan.knowledge["cited_items"] == 0


def test_evidence_facts_parse_leniently() -> None:
    assert PlanItem(title="x", evidence_facts=None).evidence_facts == []  # type: ignore[arg-type]
    assert PlanItem(title="x", evidence_facts=" f1 ").evidence_facts == ["f1"]  # type: ignore[arg-type]
    assert PlanItem(title="x", evidence_facts=["a", {"b": 1}, ""]).evidence_facts == ["a"]  # type: ignore[list-item]
    assert PlanItem(title="x").evidence_facts == []


def test_planning_knowledge_without_identity_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for k in ("MINIONS_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    assert planning_knowledge(manifest, dry_run=True) is None


def test_planning_knowledge_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.intelligence import live

    def boom(_m: Any) -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr(live, "resolve_ref", boom)
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    got = planning_knowledge(manifest, dry_run=True)
    assert got is not None and not got.pinned and "db down" in got.missing


# ---- the planning crew carries it end to end ------------------------------------------


def test_the_planning_crew_sees_the_section_and_stamps_the_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    _write(store, root, sha, REF)
    ctx = knowledge_context(store, REF)
    cite = sorted(ctx.citable)[0]
    seen: dict[str, Any] = {}

    def debate(**kwargs: Any) -> str:
        seen["direction_note"] = kwargs.get("direction_note", "")
        return (
            '{"goal":"g","docs":[{"title":"Document the split rule",'
            f'"evidence_facts":["{cite}","not-a-fact"]}}]}}'
        )

    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", debate)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **_k: None)
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    decision = run_planning_crew(manifest, dry_run=False, api_key="test", knowledge=ctx)
    assert "What we know about this project" in seen["direction_note"]
    plan = decision.structured_plan
    assert plan is not None
    assert plan.docs[0].evidence_facts == [cite]
    assert plan.knowledge["version"] == 1 and plan.knowledge["rejected"] == ["not-a-fact"]


def test_the_planning_crew_without_knowledge_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        planning,
        "_run_debate_planning_pipeline",
        lambda **_k: '{"goal":"g","docs":[{"title":"Document the split rule"}]}',
    )
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **_k: None)
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert decision.structured_plan is not None and decision.structured_plan.knowledge == {}


def test_the_context_is_frozen() -> None:
    ctx = KnowledgeContext("x")
    with pytest.raises(AttributeError):
        ctx.version = 2  # type: ignore[misc]
