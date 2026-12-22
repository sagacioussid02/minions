"""team-presets task 1: the stored team, its seats and the stand-ins."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from minions.generated_stamp import unstamped
from minions.models.roles import Role
from minions.settings.model import ProjectSettings, TeamSettings, diff
from minions.team.presets import LEADERSHIP_ROLES, SEATS
from minions.team.seats import (
    acting_role,
    is_adjusted,
    seat_of,
    seats,
    team_document,
    workspace_seats,
)

GENERATED = Path(__file__).resolve().parents[1] / "web/lib/generated/team-presets.json"


def _kinds(team: TeamSettings, project: str = "p") -> list[str]:
    return [s.kind for s in seats(team, project)]


def test_lean_creates_exactly_its_seats() -> None:
    assert _kinds(TeamSettings.from_preset("lean")) == [
        "product_owner",
        "principal_engineer",
        "engineer",
        "engineer",
        "qa",
        "auditor",
        "security",
    ]


def test_full_creates_exactly_its_seats() -> None:
    assert _kinds(TeamSettings.from_preset("full")) == [
        "product_owner",
        "principal_engineer",
        "manager",
        "engineer",
        "engineer",
        "engineer",
        "qa",
        "auditor",
        "ui_healthchecker",
    ]


def test_seat_ids_are_the_runtime_agent_names() -> None:
    ids = [s.id for s in seats(TeamSettings.from_preset("full"), "p")]
    assert "engineer@p" in ids
    assert "engineer@p#1" in ids
    assert "engineer@p#2" in ids
    assert "manager@p" in ids
    assert "qa_engineer@org" in ids
    assert "chief_auditor@org" in ids


def test_shared_seats_appear_once_per_workspace() -> None:
    lean = TeamSettings.from_preset("lean")
    roster = workspace_seats({"a": lean, "b": lean})
    kinds = [s.kind for s in roster]
    assert kinds.count("qa") == 1
    assert kinds.count("auditor") == 1
    assert kinds.count("security") == 1
    assert kinds.count("engineer") == 4
    assert kinds.count("product_owner") == 2


def test_a_mixed_workspace_has_the_union_of_shared_seats() -> None:
    roster = workspace_seats(
        {"a": TeamSettings.from_preset("lean"), "b": TeamSettings.from_preset("full")}
    )
    shared = [s.kind for s in roster if s.scope == "shared"]
    assert shared == ["qa", "auditor", "security", "ui_healthchecker"]


def test_an_adjustment_keeps_the_preset() -> None:
    team = TeamSettings.from_preset("lean").model_copy(update={"engineers": 3})
    assert team.preset == "lean"
    assert is_adjusted(team)
    assert not is_adjusted(TeamSettings.from_preset("lean"))
    assert _kinds(team).count("engineer") == 3


@pytest.mark.parametrize("n", [0, 6])
def test_engineers_are_1_to_5(n: int) -> None:
    with pytest.raises(ValidationError):
        TeamSettings(
            preset="lean", engineers=n, manager=False, security=True, ui_healthchecker=False
        )


def test_a_settings_row_without_a_team_is_still_valid() -> None:
    assert ProjectSettings.model_validate({}).team is None


def test_a_team_change_is_tracked_seat_by_seat() -> None:
    before = ProjectSettings(team=TeamSettings.from_preset("lean"))
    after = ProjectSettings(team=before.team.model_copy(update={"manager": True}))  # type: ignore[union-attr]
    assert diff(before, after) == [("team.manager", False, True)]


def test_lean_hands_the_managers_steps_to_the_principal_engineer() -> None:
    lean = TeamSettings.from_preset("lean")
    assert acting_role(lean, Role.MANAGER) is Role.PRINCIPAL
    assert acting_role(lean, Role.SECURITY_CHAMPION) is Role.SECURITY_CHAMPION


def test_full_hands_the_security_pass_to_the_principal_engineer() -> None:
    full = TeamSettings.from_preset("full")
    assert acting_role(full, Role.SECURITY_CHAMPION) is Role.PRINCIPAL
    assert acting_role(full, Role.MANAGER) is Role.MANAGER


def test_no_team_keeps_every_role() -> None:
    for role in Role:
        assert acting_role(None, role) is role


def test_the_ui_healthchecker_has_no_stand_in() -> None:
    lean = TeamSettings.from_preset("lean")
    assert acting_role(lean, Role.UI_HEALTHCHECKER) is Role.UI_HEALTHCHECKER


def test_every_role_is_a_seat_or_leadership() -> None:
    for role in Role:
        assert (seat_of(role.value) is None) == (role.value in LEADERSHIP_ROLES), role


def test_each_role_belongs_to_one_seat() -> None:
    owned = [r for spec in SEATS.values() for r in spec["roles"]]
    assert len(owned) == len(set(owned))
    for spec in SEATS.values():
        assert spec["role"] in spec["roles"]
        Role(spec["role"])


def test_the_web_copy_matches_the_seat_model() -> None:
    # Regenerate with:
    #   PYTHONPATH=src python -c "import json; from minions.team.seats import team_document as d;
    #   print(json.dumps(d(), indent=2))" > web/lib/generated/team-presets.json
    data = json.loads(GENERATED.read_text())
    assert data["_generated"]["generator"] == "minions.team.seats.team_document"
    assert unstamped(data) == team_document()
