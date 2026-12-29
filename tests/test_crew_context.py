"""crew-context task 1: one bundle per project, from the stored records."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from minions.autonomy.risk import MAX_FILES, MAX_LINES
from minions.crew_context.build import ContextSources, build_context
from minions.crew_context.lines import CREW_WORDS
from minions.crew_context.model import SECTION_ORDER, render
from minions.crew_context.rules import ESCALATION, document
from minions.direction.model import DirectionRecord, ProjectDirection
from minions.generated_stamp import unstamped
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest, load_manifest
from minions.models.sprint_plan import StructuredSprintPlan
from minions.settings.model import Permissions, ProjectSettings, StoredSettings, TeamSettings
from tests.test_direction_model import body

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATED = REPO_ROOT / "web/lib/generated/crew-context.json"
TID = "t-1"


def _manifest(team: TeamSettings | None = None) -> Manifest:
    m = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    m.crew_team = team
    return m


class _Settings:
    def __init__(self, settings: ProjectSettings | None, fail: bool = False) -> None:
        self.settings, self.fail = settings, fail

    def get(self, tenant_id: str, project: str) -> StoredSettings | None:
        if self.fail:
            raise RuntimeError("db down")
        if self.settings is None:
            return None
        return StoredSettings(
            tenant_id=tenant_id, project=project, version=7, settings=self.settings,
            updated_at=datetime.now(UTC), updated_by="owner",
        )  # fmt: skip


class _Directions:
    def __init__(self, recs: list[DirectionRecord]) -> None:
        self.recs = recs

    def history(self, tenant_id: str, project: str) -> list[DirectionRecord]:
        return self.recs


class _Learning:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def list_relevant(self, **kw: Any) -> list[Any]:
        return self.rows


def _plan_decision(m: Manifest, sprint: int, goal: str, source: str | None) -> Decision:
    plan = StructuredSprintPlan.model_validate(
        {"goal": goal, "goal_source": source, "milestone": "Solid core"}
    )
    return Decision(
        id=uuid4(), project=m.name, type=DecisionType.FEATURE, summary=f"Sprint {sprint}",
        rationale="r", diff_or_plan="p", risk="low", proposer_role="manager",
        proposer_agent_id=f"manager@{m.name}", sprint_number=sprint, structured_plan=plan,
        status=DecisionStatus.APPROVED,
    )  # fmt: skip


def _sources(m: Manifest, **over: Any) -> ContextSources:
    settings = ProjectSettings(permissions=Permissions(merge="crew_low"))
    rec = DirectionRecord(
        tenant_id=TID, project=m.name, version=3, status="approved",
        body=ProjectDirection.model_validate(body()),
    )  # fmt: skip
    src = ContextSources(
        settings=_Settings(settings),
        dossiers=None,
        directions=_Directions([rec]),
        decisions=lambda: [
            _plan_decision(m, 2, "Old goal", "owner"),
            _plan_decision(m, 3, "Ship billing", "confirmed"),
        ],
        learning=_Learning([]),
    )
    for k, v in over.items():
        setattr(src, k, v)
    return src


def test_every_section_is_present_in_order() -> None:
    m = _manifest()
    ctx = build_context(TID, m, _sources(m))
    assert [s.key for s in ctx.sections] == list(SECTION_ORDER)


def test_the_three_questions_are_answered_by_the_stored_records() -> None:
    """The brief's acceptance check: goals, merges, design escalation."""
    m = _manifest(TeamSettings.from_preset("lean"))
    text = render(build_context(TID, m, _sources(m)))
    assert "Sprint 3: Ship billing" in text
    assert "The goal was confirmed by the owner." in text
    assert CREW_WORDS["merge"]["crew_low"] in text
    assert "(from project settings v7)" in text
    assert "Design or technical approach: Ask the Principal Engineer" in text


def test_an_unreadable_record_is_said_not_guessed() -> None:
    m = _manifest()
    ctx = build_context(TID, m, _sources(m, settings=_Settings(None, fail=True)))
    # load_settings reports the read as unreadable (task 5), distinct from
    # never-saved; the section still shows the derived settings.
    assert (
        ctx.section("permissions").source
        == "the project's setup (saved settings could not be read)"
    )
    broken = build_context(TID, m, _sources(m, decisions=None))
    goal = broken.section("goal")
    assert goal.lines == [] and goal.missing and "could not be read" in goal.missing
    dossier = build_context(TID, m, _sources(m)).section("dossier")
    assert dossier.missing and "could not be read" in dossier.missing


def test_the_plan_is_the_direction_in_use() -> None:
    m = _manifest()
    plan = build_context(TID, m, _sources(m)).section("plan")
    assert plan.source == "direction v3, approved"
    assert any("Solid core (sprints 4 to 6)" in ln for ln in plan.lines)


def test_the_crew_follows_the_chosen_team() -> None:
    m = _manifest(TeamSettings.from_preset("lean"))
    crew = build_context(TID, m, _sources(m)).section("crew")
    assert crew.source == "team: lean"
    assert any("QA Engineer (shared" in ln for ln in crew.lines)
    assert any("No Engineering Manager on this team" in ln for ln in crew.lines)
    legacy = build_context(TID, _manifest(), _sources(_manifest())).section("crew")
    assert legacy.source == "the project's manifest crew"


def test_knowledge_is_the_projects_confident_learning_newest_first() -> None:
    class R:
        def __init__(self, fact: str, conf: str, day: int) -> None:
            self.fact, self.confidence, self.role = fact, conf, "engineer"
            self.created_at = datetime(2026, 12, day, tzinfo=UTC)

    m = _manifest()
    src = _sources(
        m, learning=_Learning([R("old", "high", 1), R("new", "medium", 9), R("x", "low", 10)])
    )
    lines = build_context(TID, m, src).section("knowledge").lines
    assert lines == ["new (engineer)", "old (engineer)"]


def test_review_notes_are_not_knowledge() -> None:
    # ts-tally, Dec 25: an unmerged PR's review note ("index.ts exports
    # splitEvenly") read as a fact about main and blocked a correct PR.
    class R:
        def __init__(self, fact: str, source: str) -> None:
            self.fact, self.confidence, self.role = fact, "medium", "engineer"
            self.source_type = source
            self.created_at = datetime(2026, 12, 25, tzinfo=UTC)

    m = _manifest()
    src = _sources(
        m,
        learning=_Learning(
            [
                R("index.ts exports splitEvenly", "review"),
                R("PR review is changes_requested", "pr_review"),
                R("Deploys fail without the API key", "deploy_outcome"),
            ]
        ),
    )
    lines = build_context(TID, m, src).section("knowledge").lines
    assert lines == ["Deploys fail without the API key (engineer)"]


def test_the_risk_words_come_from_the_risk_floor() -> None:
    m = _manifest()
    risk = " ".join(build_context(TID, m, _sources(m)).section("risk").lines)
    assert f"more than {MAX_FILES} files" in risk and f"more than {MAX_LINES} lines" in risk
    assert "db migration" in risk


def test_escalation_names_the_principal_engineer_for_design() -> None:
    assert ESCALATION[0][1] == "principal_engineer"
    assert any(who == "owner" for _what, who, _how in ESCALATION)


def test_the_bundle_stays_small() -> None:
    m = _manifest(TeamSettings.from_preset("full"))
    assert len(render(build_context(TID, m, _sources(m)))) < 7_000


def test_the_web_copy_matches() -> None:
    # Regenerate with:
    #   PYTHONPATH=src python -c "import json; from minions.crew_context.rules import document as d;
    #   print(json.dumps(d(), indent=2))" > web/lib/generated/crew-context.json
    data = json.loads(GENERATED.read_text())
    assert data["_generated"]["generator"] == "minions.crew_context.rules.document"
    assert unstamped(data) == document()


def test_the_crew_wording_covers_every_setting_value() -> None:
    from typing import get_args

    from minions.settings.model import (
        ConsentState,
        DirectionPermission,
        MergePermission,
        SprintPlanPermission,
    )

    for key, lit in [
        ("merge", MergePermission), ("consent", ConsentState),
        ("sprint_plans", SprintPlanPermission), ("direction", DirectionPermission),
    ]:  # fmt: skip
        assert set(CREW_WORDS[key]) == set(get_args(lit)), key
