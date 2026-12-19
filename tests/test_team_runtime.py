"""team-presets task 2: the runtime crew follows the chosen team."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

import minions.config.portfolio_per_tenant as tenant_mod
from minions.agents.roster import build_named_agent, build_project_agents, project_role_slots
from minions.goals.wiring import _recorder
from minions.models.decision import Decision, DecisionType
from minions.models.manifest import Manifest, load_manifest
from minions.models.roles import Role
from minions.scheduled.pr_review_loop import _default_reviewers
from minions.settings.model import TeamSettings

REPO_ROOT = Path(__file__).resolve().parents[1]


def _manifest(team: TeamSettings | None) -> Manifest:
    m = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    m.crew_team = team
    return m


LEAN = TeamSettings.from_preset("lean")
FULL = TeamSettings.from_preset("full")


def test_without_a_team_the_crew_is_unchanged() -> None:
    m = _manifest(None)
    assert Role.SECURITY_CHAMPION in project_role_slots(m)
    assert Role.TTL in project_role_slots(m)


def test_lean_builds_exactly_its_project_seats() -> None:
    assert project_role_slots(_manifest(LEAN)) == [
        Role.PRODUCT_OWNER,
        Role.PRINCIPAL,
        Role.ENGINEER,
        Role.ENGINEER,
    ]


def test_full_builds_exactly_its_project_seats() -> None:
    m = _manifest(FULL)
    assert project_role_slots(m) == [
        Role.PRODUCT_OWNER,
        Role.PRINCIPAL,
        Role.MANAGER,
        Role.ENGINEER,
        Role.ENGINEER,
        Role.ENGINEER,
    ]
    names = [a.name for a in build_project_agents(m)]
    assert names[-3:] == [f"engineer@{m.name}", f"engineer@{m.name}#1", f"engineer@{m.name}#2"]


def test_an_adjusted_engineer_count_is_the_crew() -> None:
    m = _manifest(LEAN.model_copy(update={"engineers": 4}))
    assert project_role_slots(m).count(Role.ENGINEER) == 4


def test_lean_has_the_principal_engineer_stand_in_for_the_manager() -> None:
    m = _manifest(LEAN)
    agent = build_named_agent(Role.MANAGER, project=m.name, manifest=m)
    assert agent.role is Role.PRINCIPAL
    assert agent.stands_in_for is Role.MANAGER
    assert agent.name == f"principal_engineer@{m.name}"
    assert "Engineering Manager's work" in agent.backstory


def test_full_and_no_team_build_the_manager() -> None:
    for team in (FULL, None):
        m = _manifest(team)
        agent = build_named_agent(Role.MANAGER, project=m.name, manifest=m)
        assert agent.role is Role.MANAGER
        assert agent.stands_in_for is None


def test_the_goal_is_recorded_by_the_seat_that_does_the_managers_work() -> None:
    assert _recorder(_manifest(LEAN)) == "principal_engineer"
    assert _recorder(_manifest(FULL)) == "manager"
    assert _recorder(_manifest(None)) == "manager"


def _decision(risk: str) -> Decision:
    return Decision(
        project="demo",
        type=DecisionType.FEATURE,
        summary="s",
        rationale="r",
        diff_or_plan="p",
        risk=risk,  # type: ignore[arg-type]
        proposer_role="manager",
        proposer_agent_id="manager@demo",
    )


def _passes(team: TeamSettings | None, risk: str) -> list[tuple[str, str]]:
    return [(r.role, r.agent_id) for r in _default_reviewers(_decision(risk), team)]


def test_reviewers_without_a_team_are_unchanged() -> None:
    assert _passes(None, "medium") == [
        ("ttl", "ttl@demo"),
        ("qa_engineer", "qa_engineer@demo"),
        ("security_champion", "security_champion@demo"),
    ]


def test_lean_reviewers_are_its_seats() -> None:
    assert _passes(LEAN, "medium") == [
        ("ttl", "principal_engineer@demo"),
        ("qa_engineer", "qa_engineer@org"),
        ("security_champion", "security_champion@org"),
    ]


def test_full_has_the_principal_engineer_do_the_security_pass() -> None:
    reviewers = _default_reviewers(_decision("high"), FULL)
    assert [r.role for r in reviewers] == ["ttl", "qa_engineer", "security_champion"]
    assert reviewers[2].agent_id == "principal_engineer@demo"
    assert reviewers[2].display_name == "Principal Engineer (security pass)"


@pytest.mark.parametrize("team", [LEAN, FULL, None])
def test_every_team_gets_the_same_review_passes(team: TeamSettings | None) -> None:
    for risk in ("low", "medium", "high"):
        assert [r for r, _ in _passes(team, risk)] == [r for r, _ in _passes(None, risk)]


def test_a_stored_team_is_parsed_and_a_bad_one_is_ignored() -> None:
    assert tenant_mod.parse_team(None, "x") is None
    assert tenant_mod.parse_team(LEAN.model_dump(), "x") == LEAN
    assert tenant_mod.parse_team('{"preset": "lean"}', "x") is None
    assert tenant_mod.parse_team("null", "x") is None


def test_founder_teams_need_the_founder_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    assert tenant_mod.load_founder_teams(["demo"]) == {}


class _Cur:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.sql = ""

    def execute(self, sql: str, *_: object) -> None:
        self.sql = sql

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def __enter__(self) -> _Cur:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def test_tenant_manifests_carry_their_saved_team(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = {
        "name": "app",
        "description": "d",
        "owner": "owner@example.com",
        "weekly_budget_usd": 1,
        "monthly_budget_usd": 4,
        "source": {"kind": "github", "repo": "o/app"},
    }
    cur = _Cur(
        [("t1", "app", raw, FULL.model_dump()), ("t1", "other", {**raw, "name": "other"}, None)]
    )

    class _Conn:
        def cursor(self) -> _Cur:
            return cur

    @contextmanager
    def _connect() -> Any:
        yield _Conn()

    monkeypatch.setattr(tenant_mod, "connect", _connect)
    out = tenant_mod.load_tenant_manifests()
    assert "project_settings" in cur.sql
    assert out["t1:app"].crew_team == FULL
    assert out["t1:other"].crew_team is None
